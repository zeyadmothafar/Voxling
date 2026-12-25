"""Closing a Mac window or dialog that a test opened."""
from __future__ import annotations

import shiboken6
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication


def away(w) -> None:
    """Close ``w`` and delete it now, on the interface's own thread. The app has one window for as long as it runs; the
    tests open well over a hundred. Left to Python they go at any moment and on any thread, and on a Mac Qt then crashed
    in a later test."""
    if hasattr(w, "shutdown"):
        w.shutdown()
    w.close()
    app = QApplication.instance()
    app.processEvents()
    for part in (getattr(w, "marker", None), w):
        if part is not None:
            part.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    assert not shiboken6.isValid(w)
