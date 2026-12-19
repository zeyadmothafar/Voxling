"""Motion: one easing, a few durations, and respect for people who turned animation off.

Motion in Voxling says what changed: a control was pressed, a pane arrived, the
orb started doing something else. Nothing moves for decoration. Durations and
the curve are in ``voxling.ui.theme``.
"""
from __future__ import annotations

import sys
import time
from typing import Any, Callable

from PySide6.QtCore import QEasingCurve, QObject, QPointF, QVariantAnimation

from . import theme

__all__ = ["enabled", "set_preference", "ease_out", "curve", "Animator", "duration"]

_preference = "system"  # system | on | off


def set_preference(value: str) -> None:
    """``settings.motion``: follow Windows, or force animation on or off."""
    global _preference
    _preference = value if value in ("system", "on", "off") else "system"


_system_cache: tuple[float, bool] = (-1e9, True)  # (when read, value)
SYSTEM_RECHECK_S = 2.0  # spinners ask every frame; Windows is asked at most this often


def _system_animations() -> bool:
    """Windows > Settings > Ease of Access > Display > "Show animations in Windows"."""
    global _system_cache
    if sys.platform != "win32":
        return True
    now = time.monotonic()
    if now - _system_cache[0] < SYSTEM_RECHECK_S:
        return _system_cache[1]
    try:
        from .overlay_win32 import client_animations_enabled  # prototyped user32, not the shared windll

        on = client_animations_enabled()
    except Exception:  # noqa: BLE001
        on = True
    _system_cache = (now, on)
    return on


def enabled() -> bool:
    """Should things move? When False, changes still happen, in a single step."""
    if _preference == "on":
        return True
    if _preference == "off":
        return False
    return _system_animations()


def duration(ms: int) -> int:
    """A duration from ``theme``, or 0 when animation is off."""
    return ms if enabled() else 0


def curve() -> QEasingCurve:
    """The one easing curve: out, exponential. Fast away from the start, gentle at the end."""
    c = QEasingCurve(QEasingCurve.Type.BezierSpline)
    x1, y1, x2, y2 = theme.EASE_OUT
    c.addCubicBezierSegment(QPointF(x1, y1), QPointF(x2, y2), QPointF(1.0, 1.0))
    return c


def ease_out(t: float) -> float:
    """The same curve for code that paints frame by frame (t and the result are 0..1)."""
    t = 0.0 if t < 0 else 1.0 if t > 1 else t
    return 1.0 - pow(2.0, -10.0 * t) if t < 1.0 else 1.0


class Animator(QObject):
    """Moves one number from where it is to a target and reports each step.

    ``Animator(parent, on_value)``; ``to(target, ms)`` starts from the current
    value, so a change of mind mid-flight is smooth. With animation off the
    value jumps and ``on_value`` is called once.
    """

    def __init__(self, parent: QObject, on_value: Callable[[float], Any], value: float = 0.0) -> None:
        super().__init__(parent)
        self._value = float(value)
        self._on_value = on_value
        self._rewinding = False
        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(curve())
        self._anim.valueChanged.connect(self._step)

    @property
    def value(self) -> float:
        return self._value

    def _step(self, v: Any) -> None:
        if self._rewinding:
            return
        self._value = float(v)
        self._on_value(self._value)

    def to(self, target: float, ms: int = theme.DUR_STATE) -> None:
        self._anim.stop()
        ms = duration(ms)
        if ms <= 0 or abs(target - self._value) < 1e-6:
            self._value = float(target)
            self._on_value(self._value)
            return
        start = self._value
        # A finished animation must be rewound before it runs again, and the
        # rewind itself reports a value (the old start); ignore that one.
        self._rewinding = True
        try:
            self._anim.setDuration(ms)
            self._anim.setStartValue(start)
            self._anim.setEndValue(float(target))
            self._anim.setCurrentTime(0)
        finally:
            self._rewinding = False
        self._value = start
        self._anim.start()

    def set(self, value: float) -> None:
        """Jump, without animating."""
        self._anim.stop()
        self._value = float(value)
        self._on_value(self._value)
