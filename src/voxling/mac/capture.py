"""Capture macOS displays on a worker via ScreenCaptureKit (macOS 14+).

Quartz uses a desktop coordinate space in logical points, with (0, 0) at
the top-left of the primary display. Display rectangles, cursor coordinates
and Frame.region use that space. Captured images use backing pixels, capped
at max_edge, and Frame maps between the two spaces.

``MacCapture._snapshot`` is the only place that takes a picture of the screen, and nothing gets one before
password fields, password managers and banking apps are painted over in it (``screen_mask``).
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

from ..core.paint import blank_image
from ..core.text import N_
from .screen_mask import PRIVATE_WINDOW, UNREAD_WINDOW, MaskError, ScreenMask

_CALLBACK_TIMEOUT = 5.0
_PERMISSION_MESSAGE = (
    N_("Allow Voxling in System Settings → Privacy & Security → Screen & System Audio Recording.")
)


class CaptureError(RuntimeError):
    """The screen could not be captured."""


class ScreenPermissionDenied(PermissionError, CaptureError):
    """macOS has not granted permission to record the screen."""


class SecretsUnknown(CaptureError):
    """There is no picture, because what has to be painted over in it is not known or is all of it."""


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
        raise CaptureError(N_("Screen capture requires macOS 14 or later."))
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


def _capture_result(start):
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
        raise CaptureError(N_("macOS took too long to answer. Try again."))
    if failed or result is None:
        raise CaptureError(N_("macOS could not share the screen. Try again."))
    return result


def _encode_image(native_image, quartz, foundation, *, quality: int, paint=(), region: Rect):
    """``paint``: the places to paint over, in the points of ``region``, which is what the image shows."""
    from PIL import Image

    # Image I/O handles the native pixel layout and color profile.
    data = foundation.CFDataCreateMutable(None, 0)
    dest = quartz.CGImageDestinationCreateWithData(data, "public.png", 1, None)
    if dest is None:
        raise CaptureError(N_("macOS could not share the screen. Try again."))
    quartz.CGImageDestinationAddImage(dest, native_image, None)
    if not quartz.CGImageDestinationFinalize(dest):
        raise CaptureError(N_("macOS could not share the screen. Try again."))

    output = io.BytesIO()
    with Image.open(io.BytesIO(bytes(data))) as image:
        rgb = blank_image(image.convert("RGB"), paint, region)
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
                True, True),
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
        self._mask = ScreenMask()

    def displays(self) -> list[Display]:
        quartz = _quartz()
        status, display_ids, count = quartz.CGGetActiveDisplayList(32, None, None)
        if status:
            raise CaptureError(N_("macOS could not share the screen. Try again."))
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
            raise CaptureError(N_("macOS could not share the screen. Try again."))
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
            raise CaptureError(N_("macOS could not share the screen. Try again."))

        if display is None:
            x, y = self.cursor_pos()
            selected = min(available, key=lambda candidate: _distance(candidate, x, y))
        else:
            selected = next((candidate for candidate in available if candidate.id == display.id), None)
            if selected is None:
                raise CaptureError(N_("The selected display is no longer available."))

        content = _capture_result(
            partial(kit.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_,
                    False, False),
        )
        screen = next((candidate for candidate in content.displays()
                       if candidate.displayID() == selected.id), None)
        if screen is None:
            raise CaptureError(N_("macOS could not share the screen. Try again."))

        pid = os.getpid()
        own_apps = [app for app in content.applications() if app.processID() == pid]
        if not own_apps:
            raise CaptureError(N_("macOS could not share the screen. Try again."))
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
                raise CaptureError(N_("The window changed or closed. Select it again."))
            capture_filter = kit.SCContentFilter.alloc().initWithDesktopIndependentWindow_(window)
            (x, y), (width, height) = window.frame()
            place = math.floor(x), math.floor(y), math.ceil(width), math.ceil(height)
            return self._snapshot(_quartz(), foundation, kit, capture_filter, None, 1600, 85, ref=ref, place=place)

    def _snapshot(self, quartz, foundation, kit, capture_filter, selected, max_edge, quality, *, ref=None, place=None):
        if capture_filter is None:
            raise CaptureError(N_("macOS could not share the screen. Try again."))
        width, height = capture_filter.contentRect().size
        place = selected.rect if selected is not None else place
        # A picture that holds more than the window (its shadow, say) would put every place in it off.
        fits = abs(width - place[2]) <= 1 and abs(height - place[3]) <= 1
        scale = capture_filter.pointPixelScale()
        width, height = round(width * scale), round(height * scale)
        if min(width, height) <= 0:
            raise CaptureError(N_("macOS could not share the screen. Try again."))
        if 0 < max_edge < max(width, height):
            ratio = max_edge / max(width, height)
            width, height = max(1, round(width * ratio)), max(1, round(height * ratio))

        config = kit.SCStreamConfiguration.alloc().init()
        config.setWidth_(width)
        config.setHeight_(height)
        config.setShowsCursor_(False)
        if ref is not None:
            # So the picture is the window and nothing around it: no shadow, no popover that reaches outside.
            config.setIgnoreShadowsSingleWindow_(True)
            alone = getattr(config, "setIncludeChildWindows_", None)  # macOS 14.2
            if alone is not None:
                alone(False)
        config.setColorSpaceName_(quartz.kCGColorSpaceSRGB)
        captured_at = 0.0

        def take():
            nonlocal captured_at
            image = _capture_result(
                partial(kit.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_,
                        capture_filter, config),
            )
            captured_at = time.monotonic()
            return image

        try:
            image, look = self._mask.around(take, place, (ref.pid, ref.number) if ref is not None else None)
        except MaskError as exc:
            raise SecretsUnknown(str(exc)) from None
        if ref is not None and look.whole(ref.number):
            raise SecretsUnknown(PRIVATE_WINDOW if ref.number in look.private else UNREAD_WINDOW)
        if look.paint and not (fits and (ref is None or look.is_at(ref.number, place))):
            raise SecretsUnknown(UNREAD_WINDOW if ref is not None else
                                 N_("macOS could not share the screen. Try again."))
        if selected is not None and _bounds(quartz, selected.id) != selected.rect:
            raise CaptureError(N_("The display layout changed during capture."))
        jpeg, width, height, thumb = _encode_image(image, quartz, foundation, quality=quality, paint=look.paint,
                                                   region=place)
        self._seq += 1
        if selected is None:
            return Frame(jpeg, width, height, (0, 0, width, height), seq=self._seq, t=captured_at, thumb=thumb)
        return Frame(jpeg, width, height, selected.rect, selected.id, self._seq, captured_at, thumb)
