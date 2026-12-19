"""The update check, for the tray and Settings > About (the network part is ``voxling.core.updates``).

One checker per process. ``check_now()`` asks GitHub on a worker thread and
``changed`` fires on the UI thread with the result. ``check_if_due()`` is the
daily check: only in the installed app (from source, ``git pull`` is the update),
only while the setting is on, and at most once a day.
"""
from __future__ import annotations

import logging
import threading
import time

from PySide6.QtCore import QObject, Signal

from ..core import updates as U
from ..core.frozen import is_frozen
from . import widgets as W

log = logging.getLogger("voxling.ui.updates")

# state: idle | checking | current | available | failed
_checker: "UpdateChecker | None" = None


class UpdateChecker(QObject):
    changed = Signal()  # state or latest changed (UI thread)
    _finished = Signal(object, bool)  # (Update | None, failed): from the worker thread

    def __init__(self, version: str, fetch=None):
        super().__init__()
        self.version = version
        self.state = "idle"
        self.latest: U.Update | None = None
        self._fetch = fetch or U.check
        self._busy = threading.Lock()
        self._finished.connect(self._on_finished)

    def check_now(self) -> bool:
        """Start a check unless one is running. True when one was started."""
        if not self._busy.acquire(blocking=False):
            return False
        self.state = "checking"
        self.changed.emit()
        threading.Thread(target=self._work, name="voxling-update-check", daemon=True).start()
        return True

    def check_if_due(self, settings, now: float | None = None) -> bool:
        if not (settings.check_updates and is_frozen()):
            return False
        last = W.load_ui_state().get("update_checked_at", 0)
        if not U.due(float(last) if isinstance(last, (int, float)) else 0.0, now or time.time()):
            return False
        return self.check_now()

    def _work(self) -> None:
        try:
            update = self._fetch(self.version)
        except Exception as exc:  # offline, GitHub busy: try again tomorrow
            log.info("update check failed: %s", type(exc).__name__)
            self._finished.emit(None, True)
            return
        self._finished.emit(update, False)

    def _on_finished(self, update, failed: bool) -> None:
        try:
            if not failed:
                W.save_ui_state(update_checked_at=time.time())
            self.latest = update if isinstance(update, U.Update) else None
            self.state = "failed" if failed else ("available" if self.latest else "current")
            if self.latest:
                log.info("a newer Voxling is available: %s", self.latest.version)
        finally:
            self._busy.release()
        self.changed.emit()

    def announce_once(self) -> U.Update | None:
        """The available update, the first time it is asked for each version (the tray's notification)."""
        if self.latest is None:
            return None
        if W.load_ui_state().get("update_announced") == self.latest.version:
            return None
        W.save_ui_state(update_announced=self.latest.version)
        return self.latest


def checker(version: str) -> UpdateChecker:
    global _checker
    if _checker is None:
        _checker = UpdateChecker(version)
    return _checker
