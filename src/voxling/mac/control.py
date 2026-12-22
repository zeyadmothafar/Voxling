"""One reviewed click or navigation gesture in an ordinary macOS app."""

from __future__ import annotations

import math
import os
import secrets
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from ..core.text import N_

_EVENT_TAG = secrets.randbits(62) + 1
_FOCUS_TIMEOUT = .45
_PERMISSION = N_("Allow Voxling under Privacy & Security > Accessibility to control another app.")
_SYSTEM_UI = frozenset({
    "com.apple.controlcenter", "com.apple.dock", "com.apple.loginwindow",
    "com.apple.notificationcenterui", "com.apple.SecurityAgent", "com.apple.systemuiserver",
    "com.apple.WindowManager",
})

# macOS virtual key codes and, where needed, a single fixed modifier.
_NAVIGATION = {
    "back": (33, "command"),            # Command-[
    "forward": (30, "command"),         # Command-]
    "scroll_up": (116, None),           # Page Up
    "scroll_down": (121, None),         # Page Down
    "tab_next": (48, None),
    "tab_previous": (48, "shift"),
    "escape": (53, None),
    "page_up": (116, None),
    "page_down": (121, None),
    "home": (115, None),
    "end": (119, None),
}


class ControlError(RuntimeError):
    """A reviewed operation could not be performed safely."""


@dataclass(frozen=True)
class TargetApp:
    pid: int
    bundle_id: str
    name: str
    launched_at: float


def _quartz():
    if sys.platform != "darwin":
        raise ControlError("This feature requires macOS.")
    import Quartz

    return Quartz


def accessibility_allowed() -> bool:
    """Check both Accessibility and event-posting authorization without prompting."""
    try:
        quartz = _quartz()
        from HIServices import AXIsProcessTrusted

        return bool(AXIsProcessTrusted() and quartz.CGPreflightPostEventAccess())
    except Exception:
        return False


def request_accessibility() -> bool:
    """Request the system's Accessibility prompt from an explicit user action."""
    try:
        _quartz()
        from HIServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt

        AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
        return accessibility_allowed()
    except Exception:
        return False


class NativeControl:
    """Inspect context and post only a single approved gesture on the GUI thread.

    Keep the TargetApp from review time. Only the caller that collected approval
    should ask to restore focus from Voxling's review window.
    """

    def __init__(self, backend=None) -> None:
        self._backend = backend
        self._busy = threading.Lock()

    def _native(self):
        if self._backend is None:
            self._backend = _QuartzControl()
        return self._backend

    def frontmost(self) -> TargetApp | None:
        """Return the current eligible external app."""
        try:
            native = self._native()
            return native.application(native.frontmost_pid())
        except Exception:
            return None

    def previous_app(self) -> TargetApp | None:
        """Return the frontmost eligible app, or the first visible one behind Voxling."""
        try:
            native = self._native()
            front = native.frontmost_pid()
            if front != os.getpid():
                return native.application(front)
            for pid, layer, _ in native.windows():
                if layer == 0:
                    app = native.application(pid)
                    if app is not None:
                        return app
        except Exception:
            return None
        return None

    def click(
        self,
        target: TargetApp,
        x: int | float,
        y: int | float,
        *,
        restore_focus: bool = False,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        if not all(type(value) in (int, float) and -1e6 <= value <= 1e6 for value in (x, y)):
            raise ControlError(N_("macOS could not complete the reviewed input."))
        point = float(x), float(y)
        self._perform(target, point, None, restore_focus, cancelled)

    def navigate(
        self,
        target: TargetApp,
        action: str,
        *,
        restore_focus: bool = False,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        if not isinstance(action, str) or action not in _NAVIGATION:
            raise ControlError(N_("macOS could not complete the reviewed input."))
        self._perform(target, None, _NAVIGATION[action], restore_focus, cancelled)

    def _perform(self, target, point, key, restore_focus, cancelled) -> None:
        if not isinstance(target, TargetApp) or target.pid <= 0 or target.pid == os.getpid():
            raise ControlError(N_("Review an action in an eligible app first."))
        if not self._busy.acquire(blocking=False):
            raise ControlError(N_("Another reviewed action is already in progress."))
        try:
            self._post(target, point, key, restore_focus, cancelled)
        except ControlError:
            raise
        except Exception:
            raise ControlError(N_("macOS could not complete the reviewed input.")) from None
        finally:
            self._busy.release()

    def _post(self, target, point, key, restore_focus, cancelled) -> None:
        native = self._native()
        if not native.allowed():
            raise ControlError(_PERMISSION)
        if native.application(target.pid) != target:
            raise ControlError(N_("The reviewed app has changed. Review the action again."))

        original_activity = native.activity()
        self._check_activity(native, original_activity, cancelled)
        front = native.frontmost_pid()
        if front != target.pid:
            if not restore_focus or front != os.getpid():
                raise ControlError(N_("The reviewed app is no longer in front."))
            if not native.activate(target):
                raise ControlError(N_("macOS could not return focus to the reviewed app."))
            self._await_focus(native, target.pid, original_activity, cancelled)

        if point is not None:
            if not native.point_in_window(point, target.pid):
                raise ControlError(N_("The reviewed point is no longer visible in that app."))
            events = native.click_events(point)
        else:
            events = native.key_events(*key)

        if native.frontmost_pid() != target.pid or native.application(target.pid) != target:
            raise ControlError(N_("The reviewed app is no longer in front."))
        if not native.allowed():
            raise ControlError(_PERMISSION)
        self._check_activity(native, original_activity, cancelled)
        native.post(target.pid, events)

    @staticmethod
    def _check_activity(native, original_activity, cancelled) -> None:
        if (cancelled is not None and cancelled()) or native.activity() != original_activity:
            raise ControlError(N_("You took over before the reviewed input was sent."))

    def _await_focus(self, native, target_pid, original_activity, cancelled) -> None:
        deadline = time.monotonic() + _FOCUS_TIMEOUT
        while True:
            self._check_activity(native, original_activity, cancelled)
            current = native.frontmost_pid()
            if current == target_pid:
                return
            if current != os.getpid() or time.monotonic() >= deadline:
                raise ControlError(N_("The reviewed app is no longer in front."))
            native.wait_for_focus()


class _QuartzControl:
    def __init__(self) -> None:
        self.quartz = _quartz()
        import AppKit
        import CoreFoundation

        self.appkit = AppKit
        self.cf = CoreFoundation

    @staticmethod
    def allowed() -> bool:
        return accessibility_allowed()

    def frontmost_pid(self) -> int | None:
        front = self.appkit.NSWorkspace.sharedWorkspace().frontmostApplication()
        return None if front is None else int(front.processIdentifier())

    def _running(self, pid: int | None):
        if pid is None or pid <= 0 or pid == os.getpid():
            return None
        app = self.appkit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is None or app.isTerminated() or app.isHidden():
            return None
        if app.activationPolicy() != self.appkit.NSApplicationActivationPolicyRegular:
            return None
        return app

    def application(self, pid: int | None) -> TargetApp | None:
        app = self._running(pid)
        if app is None:
            return None
        bundle = app.bundleIdentifier()
        launched = app.launchDate()
        if not bundle or bundle in _SYSTEM_UI or launched is None:
            return None
        return TargetApp(int(app.processIdentifier()), str(bundle),
                         str(app.localizedName() or bundle), float(launched.timeIntervalSince1970()))

    def activate(self, target: TargetApp) -> bool:
        target_app = self._running(target.pid)
        if target_app is None or self.application(target.pid) != target:
            return False
        if self.frontmost_pid() != os.getpid() or threading.current_thread() is not threading.main_thread():
            return False
        app = self.appkit.NSApplication.sharedApplication()
        app.yieldActivationToApplication_(target_app)
        return bool(target_app.activateFromApplication_options_(
            self.appkit.NSRunningApplication.currentApplication(), 0,
        ))

    def wait_for_focus(self) -> None:
        # AppKit publishes activation changes on the main run loop.
        self.cf.CFRunLoopRunInMode(self.cf.kCFRunLoopDefaultMode, .01, True)

    def windows(self):
        """Yield visible window rectangles in Quartz front-to-back order."""
        q = self.quartz
        options = q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements
        windows = q.CGWindowListCopyWindowInfo(options, q.kCGNullWindowID)
        if windows is None:
            raise ControlError(N_("macOS could not complete the reviewed input."))
        for record in windows:
            if record[q.kCGWindowAlpha] <= 0:
                continue
            bounds = record[q.kCGWindowBounds]
            x, y = float(bounds["X"]), float(bounds["Y"])
            width, height = float(bounds["Width"]), float(bounds["Height"])
            if not all(map(math.isfinite, (x, y, width, height))):
                raise ControlError(N_("macOS could not complete the reviewed input."))
            if width > 0 and height > 0:
                yield int(record[q.kCGWindowOwnerPID]), int(record[q.kCGWindowLayer]), (x, y, width, height)

    def point_in_window(self, point, pid: int) -> bool:
        q = self.quartz
        error, _, count = q.CGGetDisplaysWithPoint(point, 1, None, None)
        if error or not count:
            return False
        x, y = point
        for owner, layer, (left, top, width, height) in self.windows():
            if left <= x < left + width and top <= y < top + height:
                return owner == pid and layer == 0
        return False

    def activity(self):
        q = self.quartz
        state = q.kCGEventSourceStateHIDSystemState
        kinds = (
            q.kCGEventKeyDown, q.kCGEventFlagsChanged, q.kCGEventMouseMoved,
            q.kCGEventLeftMouseDown, q.kCGEventRightMouseDown, q.kCGEventOtherMouseDown,
            q.kCGEventLeftMouseDragged, q.kCGEventRightMouseDragged, q.kCGEventOtherMouseDragged,
            q.kCGEventScrollWheel,
        )
        return tuple(q.CGEventSourceCounterForEventType(state, kind) for kind in kinds)

    def click_events(self, point):
        q = self.quartz
        events = tuple(q.CGEventCreateMouseEvent(None, kind, point, q.kCGMouseButtonLeft)
                       for kind in (q.kCGEventLeftMouseDown, q.kCGEventLeftMouseUp))
        self._prepare_events(events, 0)
        for event in events:
            q.CGEventSetIntegerValueField(event, q.kCGMouseEventClickState, 1)
        return events

    def key_events(self, keycode: int, modifier: str | None):
        q = self.quartz
        flags = {None: 0, "command": q.kCGEventFlagMaskCommand, "shift": q.kCGEventFlagMaskShift}
        events = tuple(q.CGEventCreateKeyboardEvent(None, keycode, down) for down in (True, False))
        self._prepare_events(events, flags[modifier])
        return events

    def _prepare_events(self, events, flags: int) -> None:
        if any(event is None for event in events):
            raise ControlError(N_("macOS could not complete the reviewed input."))
        q = self.quartz
        for event in events:
            q.CGEventSetFlags(event, flags)
            q.CGEventSetIntegerValueField(event, q.kCGEventSourceUserData, _EVENT_TAG)

    def post(self, pid: int, events) -> None:
        # Both events are prepared before posting, and the release goes to the same PID.
        for event in events:
            self.quartz.CGEventPostToPid(pid, event)
