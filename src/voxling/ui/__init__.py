"""Voxling's windows: overlay, tray, panel, onboarding, settings, history."""
from __future__ import annotations

import os
import sys


def prepare_qt() -> None:
    """Set Qt up before the QApplication exists. Safe to call more than once.

    Voxling's windows must never appear in the screenshots the model sees, so each
    one is hidden from capture with ``SetWindowDisplayAffinity`` (for the length
    of each of Voxling's grabs, or all the time when "Let screenshots show Voxling"
    is off: ``voxling.win.capture``). Windows refuses
    that call (error 8) for a see-through window drawn the default way, through
    ``UpdateLayeredWindow``. Composing widgets on the GPU instead keeps the same
    look and click-through behaviour and lets the call succeed. Measured on
    Windows 10 22H2.

    ``VOXLING_NO_GPU=1`` turns this off for a machine where it misbehaves; the
    overlay may then show up in screenshots.
    """
    if sys.platform != "win32" or os.environ.get("VOXLING_NO_GPU") == "1":
        return
    if os.environ.get("QT_QPA_PLATFORM", "windows").split(":")[0] != "windows":
        return  # offscreen and other test platforms have no GPU surface
    os.environ.setdefault("QT_WIDGETS_RHI", "1")
