"""Closing a Mac window that a test opened."""
from __future__ import annotations

import shiboken6
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication


def away(w) -> None:
    """Close ``w`` and delete it now, on the interface's own thread. The app has one window for as long as it runs; the
    tests open well over a hundred. Left to Python they pile up and go all at once, at any moment and on any thread."""
    w.shutdown()
    w.close()
    app = QApplication.instance()
    app.processEvents()
    for part in (w.marker, w):
        part.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    assert not shiboken6.isValid(w)
