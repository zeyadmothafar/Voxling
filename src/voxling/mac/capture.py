"""Capture macOS displays on a worker via ScreenCaptureKit (macOS 14+).

Quartz uses a desktop coordinate space in logical points, with (0, 0) at
the top-left of the primary display. Display rectangles, cursor coordinates
and Frame.region use that space. Captured images use backing pixels, capped
at max_edge, and Frame maps between the two spaces.
"""
from __future__ import annotations

import io
import math
import os
import sys
import threading
import time
from functools import partial
from dataclasses import dataclass

from voxling.core.types import Display, Frame, Rect

_CALLBACK_TIMEOUT = 5.0
_PERMISSION_MESSAGE = (
    "Allow Voxling in System Settings → Privacy & Security → Screen & System Audio Recording."
)


class CaptureError(RuntimeError):
    """The screen could not be captured."""


class ScreenPermissionDenied(PermissionError, CaptureError):
    """macOS has not granted permission to record the screen."""


def _quartz():
    if sys.platform != "darwin":
        raise CaptureError("This screen capture backend requires macOS.")
    try:
        import Quartz
    except ImportError as exc:
        raise CaptureError("macOS capture requires PyObjC Quartz bindings.") from exc
    return Quartz


def _capture_modules():
    try:
        import CoreFoundation
        import objc
        import ScreenCaptureKit
    except ImportError as exc:
        raise CaptureError("macOS capture requires PyObjC ScreenCaptureKit bindings.") from exc
    if not hasattr(ScreenCaptureKit, "SCScreenshotManager"):
        raise CaptureError("Screen capture requires macOS 14 or later.")
    return CoreFoundation, objc, ScreenCaptureKit


def screen_allowed() -> bool:
    """Check Screen Recording permission without prompting."""
    try:
        return bool(_quartz().CGPreflightScreenCaptureAccess())
    except (CaptureError, AttributeError):
        return False


def request_screen_access() -> bool:
    """Ask macOS for Screen Recording permission after a user action."""
    try:
        return bool(_quartz().CGRequestScreenCaptureAccess())
    except (CaptureError, AttributeError):
        return False


def _bounds(quartz, display_id: int) -> Rect:
    origin, size = quartz.CGDisplayBounds(display_id)
    x, y = origin
    width, height = size
    if not all(math.isfinite(value) for value in (x, y, width, height)):
        return 0, 0, 0, 0
    return round(x), round(y), round(width), round(height)


def _distance(display: Display, x: int, y: int) -> int:
    dx = max(display.x - x, 0, x - (display.x + display.width - 1))
    dy = max(display.y - y, 0, y - (display.y + display.height - 1))
    return dx * dx + dy * dy


def _capture_result(start, operation: str):
    completed = threading.Event()
    result = None
    failed = False

    def receive(value, error):
        nonlocal result, failed
        result = value
        failed = error is not None
        completed.set()

    start(receive)
    received = completed.wait(_CALLBACK_TIMEOUT)
    if not screen_allowed():
        raise ScreenPermissionDenied(_PERMISSION_MESSAGE)
    if not received:
        raise CaptureError(f"macOS timed out while {operation}.")
    if failed or result is None:
        raise CaptureError(f"macOS reported an error while {operation}.")
    return result


def _encode_image(native_image, quartz, foundation, *, quality: int):
    from PIL import Image

    # Image I/O handles the native pixel layout and color profile.
    data = foundation.CFDataCreateMutable(None, 0)
    dest = quartz.CGImageDestinationCreateWithData(data, "public.png", 1, None)
    if dest is None:
        raise CaptureError("macOS could not create a screen image encoder.")
    quartz.CGImageDestinationAddImage(dest, native_image, None)
    if not quartz.CGImageDestinationFinalize(dest):
        raise CaptureError("macOS could not encode the captured screen image.")

    output = io.BytesIO()
    with Image.open(io.BytesIO(bytes(data))) as image:
        rgb = image.convert("RGB")
        rgb.save(output, "JPEG", quality=max(1, min(95, int(quality))))
        thumb = rgb.convert("L").resize((Frame.THUMB_W, Frame.THUMB_H), Image.Resampling.BILINEAR)
        return output.getvalue(), rgb.width, rgb.height, thumb.tobytes()


@dataclass(frozen=True)
class WindowRef:
    pid: int
    number: int
    app: str
    title: str


def _available_windows(kit):
    if not screen_allowed():
        raise ScreenPermissionDenied(_PERMISSION_MESSAGE)
    content = _capture_result(
        partial(kit.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_,
                True, True), "listing visible windows",
    )
    for window in content.windows():
        owner = window.owningApplication()
        if owner is None or window.windowLayer() != 0 or not window.isOnScreen():
            continue
        pid = owner.processID()
        if pid <= 0 or pid == os.getpid():
            continue
        yield WindowRef(pid, window.windowID(), str(owner.applicationName() or ""),
                        str(window.title() or "")), window


class MacCapture:
    """Thread-safe capture of one Mac display at a time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seq = 0

    def displays(self) -> list[Display]:
        quartz = _quartz()
        status, display_ids, count = quartz.CGGetActiveDisplayList(32, None, None)
        if status:
            raise CaptureError(f"macOS could not enumerate its displays ({status}).")
        primary_id = quartz.CGMainDisplayID()
        displays = []
        for display_id in display_ids[:count]:
            x, y, width, height = _bounds(quartz, display_id)
            if width <= 0 or height <= 0:
                continue
            mode = quartz.CGDisplayCopyDisplayMode(display_id)
            scale = 1.0
            if mode is not None:
                mode_width = quartz.CGDisplayModeGetWidth(mode)
                if mode_width:
                    scale = quartz.CGDisplayModeGetPixelWidth(mode) / mode_width
            displays.append(Display(
                id=display_id, x=x, y=y, width=width, height=height,
                scale=scale, primary=display_id == primary_id,
            ))
        return sorted(displays, key=lambda display: not display.primary)

    def cursor_pos(self) -> tuple[int, int]:
        quartz = _quartz()
        event = quartz.CGEventCreate(None)
        if event is None:
            raise CaptureError("macOS could not locate the pointer.")
        x, y = quartz.CGEventGetLocation(event)
        return math.floor(x), math.floor(y)

    def grab(self, display: Display | None = None, *, max_edge: int = 1280, quality: int = 70) -> Frame:
        """Capture the specified display, or the display under the pointer."""
        with self._lock:
            if not screen_allowed():
                raise ScreenPermissionDenied(_PERMISSION_MESSAGE)
            quartz = _quartz()
            foundation, objc, kit = _capture_modules()
            with objc.autorelease_pool():
                return self._grab(quartz, foundation, kit, display, max_edge, quality)

    def _grab(self, quartz, foundation, kit, display, max_edge, quality) -> Frame:
        available = self.displays()
        if not available:
            raise CaptureError("macOS reported no active displays.")

        if display is None:
            x, y = self.cursor_pos()
            selected = min(available, key=lambda candidate: _distance(candidate, x, y))
        else:
            selected = next((candidate for candidate in available if candidate.id == display.id), None)
            if selected is None:
                raise CaptureError("The selected display is no longer available.")

        content = _capture_result(
            partial(kit.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_,
                    False, False),
            "looking up available displays",
        )
        screen = next((candidate for candidate in content.displays()
                       if candidate.displayID() == selected.id), None)
        if screen is None:
            raise CaptureError("ScreenCaptureKit could not access the selected display.")

        pid = os.getpid()
        own_apps = [app for app in content.applications() if app.processID() == pid]
        if not own_apps:
            raise CaptureError("macOS could not exclude the Voxling window from capture.")
        capture_filter = kit.SCContentFilter.alloc().initWithDisplay_excludingApplications_exceptingWindows_(
            screen, own_apps, []
        )
        return self._snapshot(quartz, foundation, kit, capture_filter, selected, max_edge, quality)

    def windows(self) -> list[WindowRef]:
        _, objc, kit = _capture_modules()
        with objc.autorelease_pool():
            return [ref for ref, _ in _available_windows(kit)]

    def grab_window(self, ref: WindowRef) -> Frame:
        """One isolated window. Never substitute a desktop or another window."""
        foundation, objc, kit = _capture_modules()
        with self._lock, objc.autorelease_pool():
            window = next((w for key, w in _available_windows(kit) if key == ref), None)
            if window is None:
                raise CaptureError("The window changed or closed. Select it again.")
            capture_filter = kit.SCContentFilter.alloc().initWithDesktopIndependentWindow_(window)
            return self._snapshot(_quartz(), foundation, kit, capture_filter, None, 1600, 85)

    def _snapshot(self, quartz, foundation, kit, capture_filter, selected, max_edge, quality):
        if capture_filter is None:
            raise CaptureError("macOS could not create a screen capture filter.")
        width, height = capture_filter.contentRect().size
        scale = capture_filter.pointPixelScale()
        width, height = round(width * scale), round(height * scale)
        if min(width, height) <= 0:
            raise CaptureError("macOS reported an empty capture area.")
        if 0 < max_edge < max(width, height):
            ratio = max_edge / max(width, height)
            width, height = max(1, round(width * ratio)), max(1, round(height * ratio))

        config = kit.SCStreamConfiguration.alloc().init()
        config.setWidth_(width)
        config.setHeight_(height)
        config.setShowsCursor_(False)
        config.setColorSpaceName_(quartz.kCGColorSpaceSRGB)
        image = _capture_result(
            partial(kit.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_,
                    capture_filter, config),
            "taking a screenshot",
        )
        captured_at = time.monotonic()
        if selected is not None and _bounds(quartz, selected.id) != selected.rect:
            raise CaptureError("The display layout changed during capture.")
        jpeg, width, height, thumb = _encode_image(image, quartz, foundation, quality=quality)
        self._seq += 1
        if selected is None:
            return Frame(jpeg, width, height, (0, 0, width, height), seq=self._seq, t=captured_at, thumb=thumb)
        return Frame(jpeg, width, height, selected.rect, selected.id, self._seq, captured_at, thumb)
