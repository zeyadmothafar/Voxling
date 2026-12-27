"""Read-only search of the primary Mac display through Accessibility and Vision."""
from __future__ import annotations

import math
import os
import re
import time
from dataclasses import dataclass, replace
from typing import Literal

from voxling.core.redact import scrub
from voxling.core.types import Display, Frame

from ..core.text import N_, join
from .capture import CaptureError, MacCapture, ScreenPermissionDenied, SecretsUnknown
from .screen_mask import PERMISSION

_AX_TIMEOUT = 0.15
_AX_SECONDS = 2.0
_AX_MAX_NODES = 800
_AX_PAGE = 128
_LABEL_LIMIT = 160
_OCR_MAX_EDGE = 3200
_CLICK_ACTIONS = {"AXPress", "AXPick"}
_SECURE_SUBROLES = {"AXSecureTextField", "AXPasswordField"}


class FindError(RuntimeError):
    """Neither local search method could complete."""


@dataclass(frozen=True)
class FindResult:
    """One match in global logical points, with a read-only source description."""

    point: tuple[int, int]
    label: str
    actionable: bool
    source: Literal["accessibility", "ocr"]
    pid: int | None = None


@dataclass(frozen=True)
class _Window:
    pid: int
    rect: tuple[float, float, float, float]

    def contains(self, point: tuple[int, int]) -> bool:
        x, y, width, height = self.rect
        return x <= point[0] < x + width and y <= point[1] < y + height


def _ax_modules():
    import ApplicationServices as ax
    import objc
    from CoreFoundation import CFEqual

    return ax, objc, CFEqual


def _vision_modules():
    import Foundation
    import Vision
    import objc
    return Foundation, Vision, objc


def _window_stack(display: Display) -> list[_Window]:
    import Quartz as cg

    options = cg.kCGWindowListOptionOnScreenOnly | cg.kCGWindowListExcludeDesktopElements
    windows = cg.CGWindowListCopyWindowInfo(options, cg.kCGNullWindowID)
    if windows is None:
        raise FindError(N_("macOS could not list windows on the screen."))
    stack = []
    for window in windows:
        if window.get(cg.kCGWindowLayer) != 0 or not window.get(cg.kCGWindowAlpha, 1):
            continue
        bounds = window.get(cg.kCGWindowBounds)
        pid = window.get(cg.kCGWindowOwnerPID)
        if bounds is None or not pid or pid == os.getpid():
            continue
        rect = tuple(float(bounds[key]) for key in ("X", "Y", "Width", "Height"))
        if all(math.isfinite(value) for value in rect) and _on_display(display, rect):
            stack.append(_Window(int(pid), rect))
    return stack


def _on_display(display: Display, rect: tuple[float, float, float, float]) -> bool:
    x, y, width, height = rect
    return (width > 0 and height > 0 and x < display.x + display.width and y < display.y + display.height
            and x + width > display.x and y + height > display.y)


def _owner_at(windows: list[_Window], point: tuple[int, int]) -> int | None:
    return next((window.pid for window in windows if window.contains(point)), None)


def _attribute(ax, element, name: str):
    status, value = ax.AXUIElementCopyAttributeValue(element, name, None)
    return None if status else value


def _ax_rect(ax, element) -> tuple[float, float, float, float] | None:
    position = _attribute(ax, element, "AXPosition")
    size = _attribute(ax, element, "AXSize")
    if position is None or size is None:
        return None
    has_position, position = ax.AXValueGetValue(position, ax.kAXValueCGPointType, None)
    has_size, size = ax.AXValueGetValue(size, ax.kAXValueCGSizeType, None)
    if not (has_position and has_size):
        return None
    x, y = position
    width, height = size
    if not all(math.isfinite(value) for value in (x, y, width, height)) or min(width, height) <= 0:
        return None
    return x, y, width, height


def _hit_matches(ax, equal, application, element, point: tuple[int, int]) -> bool:
    status, hit = ax.AXUIElementCopyElementAtPosition(application, *point, None)
    if status:
        return False
    for _ in range(8):
        if hit is None:
            break
        if equal(hit, element):
            return True
        ax.AXUIElementSetMessagingTimeout(hit, _AX_TIMEOUT)
        hit = _attribute(ax, hit, "AXParent")
    return False


def _ax_label(ax, element, role, title, description, pattern, exact) -> tuple[str, bool] | None:
    labels = [title, description]
    # Only static text may use AXValue as a label.
    if role == "AXStaticText":
        labels.append(_attribute(ax, element, "AXValue"))
    partial = None
    for label in labels:
        if not isinstance(label, str):
            continue
        label = label.strip()
        if len(label) > _LABEL_LIMIT or scrub(label) != label:
            continue
        if pattern.fullmatch(label):
            return label, True
        if not exact and partial is None and pattern.search(label):
            partial = label, False
    return partial


def _ax_search(
    display: Display, windows: list[_Window], pattern: re.Pattern[str],
    pid: int | None, exact: bool,
) -> FindResult | None:
    ax, objc, equal = _ax_modules()
    if not ax.AXIsProcessTrusted():
        raise FindError(N_("Allow Voxling in System Settings under Privacy & Security, then Accessibility."))

    with objc.autorelease_pool():
        # A system-wide hit test sees Voxling and other apps above the match.
        system = ax.AXUIElementCreateSystemWide() if exact else None
        return _walk_ax(ax, equal, system, display, windows, pattern, pid, exact)


def _walk_ax(ax, equal, system, display, windows, pattern, pid, exact) -> FindResult | None:
    fields = ("AXRole", "AXSubrole", "AXTitle", "AXDescription")
    pids = dict.fromkeys(window.pid for window in windows if pid is None or window.pid == pid)
    deadline = time.monotonic() + _AX_SECONDS
    remaining = _AX_MAX_NODES
    complete = True
    hits = {}
    for owner in pids:
        app = ax.AXUIElementCreateApplication(owner)
        ax.AXUIElementSetMessagingTimeout(app, _AX_TIMEOUT)
        stack = [(app, "AXWindows", 0)]
        visited = set()
        while stack:
            if not remaining or time.monotonic() >= deadline:
                complete = False
                break
            container, attribute, offset = stack.pop()
            status, children = ax.AXUIElementCopyAttributeValues(container, attribute, offset, _AX_PAGE, None)
            if status or children is None:
                if status == ax.kAXErrorCannotComplete:
                    complete = False
                continue
            if len(children) == _AX_PAGE:
                stack.append((container, attribute, offset + _AX_PAGE))
            for element in children:
                if not remaining or time.monotonic() >= deadline:
                    complete = False
                    break
                if element in visited:
                    continue
                visited.add(element)
                remaining -= 1
                ax.AXUIElementSetMessagingTimeout(element, _AX_TIMEOUT)
                rect = None
                if attribute == "AXWindows":
                    rect = _ax_rect(ax, element)
                    if rect is None or not _on_display(display, rect):
                        continue
                status, values = ax.AXUIElementCopyMultipleAttributeValues(element, fields, 0, None)
                if status or values is None or len(values) != len(fields):
                    if status == ax.kAXErrorCannotComplete:
                        complete = False
                    continue
                role, subrole, title, description = values
                if isinstance(subrole, str) and subrole in _SECURE_SUBROLES:
                    continue
                stack.append((element, "AXChildren", 0))
                label = _ax_label(ax, element, role, title, description, pattern, exact)
                if label is None:
                    continue
                text, full = label
                rect = rect or _ax_rect(ax, element)
                if rect is None:
                    continue
                x, y, width, height = rect
                point = math.floor(x + width / 2), math.floor(y + height / 2)
                if not display.contains(*point) or _owner_at(windows, point) != owner:
                    continue
                if not _hit_matches(ax, equal, app, element, point):
                    continue
                enabled = _attribute(ax, element, "AXEnabled")
                status, actions = ax.AXUIElementCopyActionNames(element, None)
                actionable = enabled in (True, 1) and not status and bool(
                    _CLICK_ACTIONS.intersection(actions or ())
                )
                if exact and actionable:
                    actionable = system is not None and _hit_matches(ax, equal, system, element, point)
                result = FindResult(point, text, actionable, "accessibility", owner)
                hits[element] = (full, result)
        if not complete:
            break

    if not hits:
        if not complete:
            raise FindError(N_("macOS Accessibility could not finish searching the screen."))
        return None
    _, best = max(hits.values(), key=lambda item: (item[0], item[1].actionable))
    if best.actionable:
        identical_controls = sum(
            result.actionable and result.pid == best.pid and result.label.casefold() == best.label.casefold()
            for _, result in hits.values()
        )
        if not complete or identical_controls > 1:
            best = replace(best, actionable=False)
    return best


def _vision_point(frame: Frame, bounds) -> tuple[int, int] | None:
    (x, y), (width, height) = bounds
    x, y = x + width / 2, 1 - (y + height / 2)
    if not (0 <= x < 1 and 0 <= y < 1 and width > 0 and height > 0):
        return None
    return frame.to_screen(x * frame.width - 0.5, y * frame.height - 0.5)


def _ocr_search(
    frame: Frame, pattern: re.Pattern[str], pid: int | None, windows: list[_Window],
) -> FindResult | None:
    foundation, vision, objc = _vision_modules()
    with objc.autorelease_pool():
        request = vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(vision.VNRequestTextRecognitionLevelAccurate)
        request.setUsesLanguageCorrection_(False)
        request.setAutomaticallyDetectsLanguage_(True)
        data = foundation.NSData.dataWithBytes_length_(frame.jpeg, len(frame.jpeg))
        handler = vision.VNImageRequestHandler.alloc().initWithData_options_(data, {})
        if handler is None or not handler.performRequests_error_([request], None)[0]:
            raise FindError(N_("Apple Vision could not read the screen."))
        best = None
        for observation in request.results() or ():
            candidates = observation.topCandidates_(1)
            if not candidates:
                continue
            candidate = candidates[0]
            text = str(candidate.string())
            if scrub(text) != text:
                continue
            for match in pattern.finditer(text):
                location = len(text[:match.start()].encode("utf-16-le")) // 2
                length = len(match.group().encode("utf-16-le")) // 2
                box, _ = candidate.boundingBoxForRange_error_((location, length), None)
                if box is None and text.strip() != match.group():
                    continue
                bounds = observation.boundingBox() if box is None else box.boundingBox()
                point = _vision_point(frame, bounds)
                if point is None or (pid is not None and _owner_at(windows, point) != pid):
                    continue
                result = FindResult(point, match.group(), False, "ocr")
                if text.strip() == match.group():
                    return result
                if best is None:
                    best = result
        return best


def find_on_screen(
    query: str, *, capture: MacCapture | None = None, pid: int | None = None,
    exact: bool = False,
) -> FindResult | None:
    """Run on a worker. Search literal text locally without prompting or saving it.

    Use exact=True to revalidate an Accessibility label after closing Voxling's
    prompt. It requires Accessibility and uses the current screen position.
    An optional PID restricts both methods to windows of that application.
    """
    query = query.strip()
    if not query or len(query) > _LABEL_LIMIT or scrub(query) != query or pid == os.getpid():
        return None
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    capture = MacCapture() if capture is None else capture
    try:
        display = next((candidate for candidate in capture.displays() if candidate.primary), None)
    except CaptureError as exc:
        raise FindError(str(exc)) from None
    if display is None:
        raise FindError(N_("macOS could not share the screen. Try again."))

    windows = None
    ax_error = None
    try:
        windows = _window_stack(display)
        result = _ax_search(display, windows, pattern, pid, exact)
        if result is not None or exact:
            return result
    except FindError as exc:
        ax_error = str(exc)
    except Exception:
        ax_error = N_("macOS Accessibility could not search the screen.")
    if exact:
        raise FindError(ax_error)
    if pid is not None:
        if windows is None:
            raise FindError(ax_error)
        if not any(window.pid == pid for window in windows):
            return None

    try:
        frame = capture.grab(display, max_edge=_OCR_MAX_EDGE, quality=92)
        return _ocr_search(frame, pattern, pid, windows or [])
    except SecretsUnknown as exc:  # nothing was searched, so "no match" would be wrong
        error = str(exc)
        # Without Accessibility both ways ask for it. This one says why.
        raise FindError(join(error, ax_error) if ax_error and error != PERMISSION else error) from None
    except ScreenPermissionDenied as exc:
        error = str(exc)
    except FindError as exc:
        error = str(exc)
    except Exception:
        error = N_("Apple Vision could not search the screen.")
    if ax_error:
        raise FindError(join(error, ax_error))
    return None
