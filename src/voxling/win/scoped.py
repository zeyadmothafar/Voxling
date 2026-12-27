"""Screen capture, UI Automation and "the window in front", limited to what the user shares.

The controller wraps its three backends once; every path that sees the screen
gets them from there (Live frames, screen summaries, look and find, check, the
resolver's sharp crops, the screen worker and the typed-request planner), so
the limits of ``voxling.core.access`` hold everywhere without each caller
knowing about them:

* ``ScopedCapture.grab``: everything but the shared window's visible part (and
  every window of a hidden app) is masked before the picture is encoded. While
  the shared window is closed or minimised it raises ``SharedWindowGone`` and no
  picture goes out. Password fields, PIN and code boxes and the Windows
  credential dialogs are painted over in every picture, shared or not
  (``voxling.win.secret_mask``); when the window in front cannot be read for
  them it raises ``SecretsUnknown`` and no picture goes out.
* ``ScopedElements``: the UI Automation tree of a window that is not shared, or
  of a hidden app, reads as empty; controls under something masked are dropped.
* ``ScopedShell.foreground``: while one window is shared, it is "the window in
  front" (so the right display is captured and the right window read and
  acted in), unless one of its own dialogs or menus is in front.

With nothing limited each call goes straight to the backend it wraps, password
fields still painted over.
"""
from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

from voxling.core import access as _access
from voxling.core.types import ElementTable, Rect, WindowInfo
from voxling.win.capture import (CaptureError, ScreenCapture, SecretsUnknown, blank_image, mask_frame, mask_image,
                               nearest_display)
from voxling.win.secret_mask import UNKNOWN, SecretMask

log = logging.getLogger("voxling.scoped")


class SharedWindowGone(CaptureError, _access.SharedWindowGone):
    """The shared window is closed or minimised: no picture of the screen goes out."""

    def __init__(self, message: str, repeated: bool = False, minimised: bool = False) -> None:
        CaptureError.__init__(self, message)
        self.repeated = repeated
        self.minimised = minimised


def _gone(exc: _access.SharedWindowGone) -> SharedWindowGone:
    return SharedWindowGone(str(exc), repeated=exc.repeated, minimised=exc.minimised)


class _Wrapper:
    def __init__(self, inner: Any, access: _access.Access | None) -> None:
        self._inner = inner
        self.access = access

    @property
    def unscoped(self) -> Any:
        return self._inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def _limited(self) -> bool:
        return self.access is not None and self.access.limited()


class ScopedCapture(_Wrapper):
    """A ``CaptureBackend`` whose pictures show only what the user shares, and never a secret field.

    ``secrets``: what to paint over (``SecretMask``); None for a backend that is not the real screen
    and has nothing to read controls with (test doubles, the benchmark's sandbox)."""

    def __init__(self, inner: Any, access: _access.Access | None, secrets: SecretMask | None = None) -> None:
        super().__init__(inner, access)
        self.secrets = secrets

    def _keep(self, area: Rect) -> list[Rect] | None:
        assert self.access is not None
        try:
            return self.access.keep_rects(area)
        except _access.SharedWindowGone as exc:
            raise _gone(exc) from None

    def _display(self, display: Any) -> Any:
        if display is not None:
            return display
        assert self.access is not None
        try:
            layer = self.access.check_shared()
        except _access.SharedWindowGone as exc:
            raise _gone(exc) from None
        if layer is not None:
            x, y, w, h = layer.rect
            return nearest_display(self._inner.displays(), x + w // 2, y + h // 2)
        try:
            return self._inner.display_at(*self._inner.cursor_pos())
        except Exception:  # noqa: BLE001 - the secure desktop, or a backend without a pointer
            return self._inner.displays()[0]

    def grab(self, display: Any = None, *, max_edge: int = 1280, quality: int = 70) -> Any:
        return self._grab(display, max_edge, quality, False)

    def grab_image(self, display: Any = None) -> Any:
        """``grab`` at full resolution as a masked picture (``Frame.image``, no JPEG) for the screen worker,
        with the same limits and secret painting; None when the wrapped capture cannot give one."""
        if not callable(getattr(self._inner, "grab_image", None)):
            return None
        return self._grab(display, 0, 0, True)

    def _grab(self, display: Any, max_edge: int, quality: int, image: bool) -> Any:
        keep = None
        if self._limited():
            display = self._display(display)
            keep = self._keep(tuple(display.rect))
        if self.secrets is None:
            return self._encode(display, keep, None, max_edge, quality, image)
        region = tuple(display.rect) if display is not None else None
        # Asked before anything is captured: a window that cannot be read gives no picture at all.
        blank, reused = self.secrets.lookup(region)
        frame = self._encode(display, keep, blank, max_edge, quality, image)
        if self.secrets.moved(frame, reused):
            # The screen moved under an earlier read (a scroll, a new page): read again, paint again.
            self.secrets.forget()
            blank, _ = self.secrets.lookup(region)
            frame = self._encode(display, keep, blank, max_edge, quality, image)
            self.secrets.moved(frame, False)
        return frame

    def _encode(self, display: Any, keep: list[Rect] | None, blank: list[Rect] | None, max_edge: int,
                quality: int, image: bool = False) -> Any:
        if image:  # the pixels themselves, masked and painted exactly as a JPEG frame would be
            return self._inner.grab_image(display, keep=keep, blank=blank or None)
        if keep is None and not blank:
            return self._inner.grab(display, max_edge=max_edge, quality=quality)
        if isinstance(self._inner, ScreenCapture):
            return self._inner.grab(display, max_edge=max_edge, quality=quality, keep=keep, blank=blank or None)
        return mask_frame(self._inner.grab(display, max_edge=max_edge, quality=quality), keep, quality=quality,
                          blank=blank)

    def region_grabber(self) -> Any:
        """A full-resolution grab of a screen rectangle as a PIL image, masked like every frame (for the
        resolver's sharp crops), or None when the wrapped capture cannot grab one."""
        inner = self._inner
        if not isinstance(inner, ScreenCapture) or not hasattr(inner, "_grab_raw"):
            return None

        def grab(rect: tuple[int, int, int, int], display_id: int = 0) -> Any:
            from PIL import Image

            from voxling.core.types import Display

            keep = self._keep(tuple(rect)) if self._limited() else None
            blank = self.secrets.areas(tuple(rect)) if self.secrets is not None else None
            x, y, w, h = rect
            raw = inner._grab_raw(Display(id=display_id, x=x, y=y, width=w, height=h))
            image = Image.frombuffer("RGB", (w, h), bytes(raw), "raw", "BGRX", 0, 1)
            image = mask_image(image, keep, tuple(rect)) if keep is not None else image
            if blank:
                image = blank_image(image.copy() if image.readonly else image, blank, tuple(rect))
            return image

        return grab


class ScopedShell(_Wrapper):
    """A ``ShellBackend`` whose window in front is the shared one while one window is shared."""

    def _layer(self, hwnd: int) -> Any:
        get = getattr(self._inner, "layer", None)
        if get is None:
            return None
        try:
            return get(hwnd)
        except Exception:  # noqa: BLE001
            return None

    def foreground(self) -> WindowInfo | None:
        real = self._inner.foreground()
        if not self._limited():
            return real
        a = self.access
        assert a is not None
        shared = a.shared
        if shared is not None:
            if real is not None and (real.hwnd == shared.hwnd or a.in_scope(self._layer(real.hwnd) or real)):
                return real
            layer = a.shared_layer()
            if layer is None:  # closed or minimised: nothing to look at or act in
                return WindowInfo(hwnd=shared.hwnd, pid=shared.pid, app=shared.app, title=shared.title)
            info = None
            get = getattr(self._inner, "window_info", None)
            if get is not None:
                try:
                    info = get(layer.hwnd)
                except Exception:  # noqa: BLE001
                    info = None
            return info or WindowInfo(hwnd=layer.hwnd, pid=layer.pid, app=layer.app, title=layer.title,
                                      rect=layer.rect)
        if real is not None and a.level(real.app) == _access.HIDE:
            return replace(real, title="")  # a hidden app's window title says nothing either
        return real


class ScopedElements(_Wrapper):
    """An ``ElementsBackend`` that reads only windows Voxling may see."""

    def __init__(self, inner: Any, access: _access.Access | None, shell: Any = None) -> None:
        super().__init__(inner, access)
        self._shell = shell

    def _window(self, hwnd: int | None) -> Any:
        if not hwnd:
            return None
        for name in ("layer", "window_info"):
            get = getattr(self._shell, name, None)
            if get is None:
                continue
            try:
                found = get(int(hwnd))
            except Exception:  # noqa: BLE001
                found = None
            if found is not None:
                return found
        return None

    def _may_read(self, hwnd: int | None) -> bool:
        a = self.access
        assert a is not None
        shared = a.shared
        if shared is not None and hwnd and int(hwnd) == shared.hwnd:
            return a.level(shared.app) != _access.HIDE
        window = self._window(hwnd)
        if window is None:
            return shared is None  # nothing known about it: readable only when nothing is shared
        return a.sees(window)

    def _visible(self, table: ElementTable, area: Rect | None) -> ElementTable:
        a = self.access
        assert a is not None
        try:
            keep = a.keep_rects(area or (-(1 << 20), -(1 << 20), 1 << 21, 1 << 21))
        except _access.SharedWindowGone:
            return ElementTable(elements=[], window=table.window, frame_seq=table.frame_seq)
        if keep is None:
            return table
        kept = [e for e in table.elements if _access.contains(keep, *e.screen_center)]
        if len(kept) != len(table.elements):
            table = replace(table, elements=kept)
        return table

    def snapshot(self, frame: Any, hwnd: int | None = None, *, limit: int = 160) -> ElementTable:
        if not self._limited():
            return self._inner.snapshot(frame, hwnd, limit=limit)
        if not self._may_read(hwnd):
            return ElementTable(elements=[], window=None, frame_seq=getattr(frame, "seq", 0) or 0)
        table = self._inner.snapshot(frame, hwnd, limit=limit)
        region = tuple(frame.region) if frame is not None and getattr(frame, "region", None) else None
        return self._visible(table, region)

    def named(self, frame: Any, hwnd: int, words: Any, limit: int = 8) -> list:
        """``UIAElements.named``, for a window Voxling may see only. What lies under something masked is left out; what
        is scrolled out of view lies under nothing."""
        if not self._limited():
            return self._inner.named(frame, hwnd, words, limit)
        if not self._may_read(hwnd):
            return []
        found = self._inner.named(frame, hwnd, words, limit)
        shown = self._visible(ElementTable(elements=[e for e, hidden in found if not hidden]), None).elements
        return [(e, hidden) for e, hidden in found if hidden or any(e is s for s in shown)]

    def secret_areas(self, hwnd: int) -> Any:
        """Where a window has secret fields (``UIAElements.secret_areas``). A window Voxling may not see is
        not read at all: it is masked whole in every picture already."""
        if self._limited() and not self._may_read(hwnd):
            from types import SimpleNamespace

            return SimpleNamespace(rects=[], fields=0, ready=True)
        return self._inner.secret_areas(hwnd)

    def focused_element(self, frame: Any, hwnd: int | None = None) -> Any:
        get = getattr(self._inner, "focused_element")
        if not self._limited():
            return get(frame, hwnd)
        if not self._may_read(hwnd):
            return None
        element = get(frame, hwnd)
        if element is None:
            return None
        try:
            keep = self.access.keep_rects((-(1 << 20), -(1 << 20), 1 << 21, 1 << 21))  # type: ignore[union-attr]
        except _access.SharedWindowGone:
            return None
        if keep is not None and not _access.contains(keep, *element.screen_center):
            return None
        return element


def secret_mask_for(capture: Any, shell: Any, elements: Any) -> SecretMask | None:
    """The ``SecretMask`` for pictures from ``capture``: reading ``elements`` (its ``secret_areas``) for the
    window ``shell`` puts in front. The real screen with nothing to read controls with gets a mask that
    lets no picture out; a stand-in capture with nothing to read gets none (nothing to hide)."""
    inner = getattr(elements, "unscoped", elements)
    scan = getattr(elements, "secret_areas", None) if callable(getattr(inner, "secret_areas", None)) else None
    real = isinstance(getattr(capture, "unscoped", capture), ScreenCapture)
    if shell is None:
        return SecretMask(_NoWindow(), None) if real else None
    if not callable(scan):
        return SecretMask(shell, None) if real else None
    fallback = None
    if real:
        from voxling.win.secret_ocr import for_screen

        # A window whose controls cannot be read this time: its picture is read on this PC instead.
        # (Nothing to read controls with at all stays as it was: no picture.)
        fallback = for_screen(capture)
    return SecretMask(shell, scan, fallback=fallback)


class _NoWindow:
    def foreground(self) -> None:
        raise SecretsUnknown(UNKNOWN)


def wrap(access: _access.Access | None, capture: Any, shell: Any, elements: Any) -> tuple[Any, Any, Any]:
    """(capture, shell, elements) limited by ``access``; a backend that is None stays None. Every
    picture from the capture has secret fields painted over (``secret_mask_for``)."""
    scoped_shell = ScopedShell(shell, access) if shell is not None else None
    scoped_elements = ScopedElements(elements, access, shell) if elements is not None else None
    secrets = secret_mask_for(capture, scoped_shell, scoped_elements) if capture is not None else None
    return (ScopedCapture(capture, access, secrets) if capture is not None else None, scoped_shell, scoped_elements)
