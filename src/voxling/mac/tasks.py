"""Finite local tasks. Results are delivered on the owning window's Qt thread."""
from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from ..core.text import N_
from .actions import MacActionError


class LocalTask(QThread):
    result = Signal(object)
    update = Signal(str, str)

    def __init__(self, fn, *, partial=False):
        super().__init__()
        self.fn = fn
        # The operation watches Stop itself and then says how far it got, so its result still counts.
        self.partial = partial
        self.stopped = False

    def stop(self):
        # A system dialog or operation already dispatched cannot be recalled.
        self.stopped = True
        self.requestInterruption()

    def run(self):
        try:
            if not self.stopped:
                value = self.fn()
                if self.partial or not self.stopped:
                    self.result.emit(value)
        except MacActionError as error:
            self.update.emit("error", str(error))
        except Exception:
            self.update.emit("error", N_("The local request failed. Check permissions and try again."))
        finally:
            self.fn = None
