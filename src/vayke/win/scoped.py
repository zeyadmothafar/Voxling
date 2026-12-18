"""Screen capture, UI Automation and "the window in front", limited to what the user shares.

The controller wraps its three backends once; every path that sees the screen
gets them from there (Live frames, screen summaries, look and find, check, the
resolver's sharp crops, the screen worker and the typed-request planner), so
the limits of ``vayke.core.access`` hold everywhere without each caller
knowing about them:

* ``ScopedCapture.grab``: everything but the shared window's visible part (and
  every window of a hidden app) is masked before the picture is encoded. While
  the shared window is closed or minimised it raises ``SharedWindowGone`` and no
  picture goes out.
* ``ScopedElements``: the UI Automation tree of a window that is not shared, or
  of a hidden app, reads as empty; controls under something masked are dropped.
* ``ScopedShell.foreground``: while one window is shared, it is "the window in
  front" (so the right display is captured and the right window read and
  acted in), unless one of its own dialogs or menus is in front.

With nothing limited each call goes straight to the backend it wraps.
"""
from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

from vayke.core import access as _access
from vayke.core.types import ElementTable, Rect, WindowInfo
from vayke.win.capture import CaptureError, ScreenCapture, mask_frame, mask_image, nearest_display

log = logging.getLogger("vayke.scoped")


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
    """A ``CaptureBackend`` whose pictures show only what the user shares."""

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
        if not self._limited():
            return self._inner.grab(display, max_edge=max_edge, quality=quality)
        display = self._display(display)
        keep = self._keep(tuple(display.rect))
        if keep is None:
            return self._inner.grab(display, max_edge=max_edge, quality=quality)
        if isinstance(self._inner, ScreenCapture):
            return self._inner.grab(display, max_edge=max_edge, quality=quality, keep=keep)
        return mask_frame(self._inner.grab(display, max_edge=max_edge, quality=quality), keep, quality=quality)

    def region_grabber(self) -> Any:
        """A full-resolution grab of a screen rectangle as a PIL image, masked like every frame (for the
        resolver's sharp crops), or None when the wrapped capture cannot grab one."""
        inner = self._inner
        if not isinstance(inner, ScreenCapture) or not hasattr(inner, "_grab_raw"):
            return None

        def grab(rect: tuple[int, int, int, int], display_id: int = 0) -> Any:
            from PIL import Image

            from vayke.core.types import Display

            keep = self._keep(tuple(rect)) if self._limited() else None
            x, y, w, h = rect
            raw = inner._grab_raw(Display(id=display_id, x=x, y=y, width=w, height=h))
            image = Image.frombuffer("RGB", (w, h), bytes(raw), "raw", "BGRX", 0, 1)
            return mask_image(image, keep, tuple(rect)) if keep is not None else image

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
    """An ``ElementsBackend`` that reads only windows Vayke may see."""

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


def wrap(access: _access.Access | None, capture: Any, shell: Any, elements: Any) -> tuple[Any, Any, Any]:
    """(capture, shell, elements) limited by ``access``; a backend that is None stays None."""
    scoped_shell = ScopedShell(shell, access) if shell is not None else None
    return (ScopedCapture(capture, access) if capture is not None else None, scoped_shell,
            ScopedElements(elements, access, shell) if elements is not None else None)
