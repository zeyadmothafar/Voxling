"""Command -> low-level input events. Pure and deterministic.

Drive mode posts the events; Dry-run shows them. Both call ``plan_events``, so
a preview is exactly what a live run would do. Every coordinate in the result
is screen px.

A ``paste`` line (``type`` with ``keys == PASTE_KEYS``) becomes one ``paste``
event: the input backend puts the text on the clipboard, presses Ctrl+V and
puts the previous clipboard text back afterwards.
"""
from __future__ import annotations

from .commands import MOUSE, is_paste
from .types import INK_VERBS, TALK_VERBS, Command, CommandError, Element, ElementTable, Frame, InputEvent

# Timings in milliseconds, tuned to look like a person without being slow.
SETTLE_MS = 20  # pointer arrives -> button goes down
CLICK_HOLD_MS = 30  # button down -> button up
MULTI_CLICK_GAP_MS = 80  # between the clicks of a double or triple click
DRAG_GRIP_MS = 60  # button down -> first movement, so the app starts a drag
DRAG_STEPS = 10  # intermediate pointer positions during a drag
DRAG_STEP_MS = 12
DRAG_DROP_MS = 40  # pointer arrives at the end -> button goes up
SCROLL_STEP_MS = 10
SCROLL_MAX_STEPS = 20  # a large scroll is sent as at most this many wheel events
FOCUS_SETTLE_MS = 60  # click on a field -> first typed character
TYPE_CHUNK = 200  # characters per text event

_NO_INPUT: frozenset[str] = INK_VERBS | TALK_VERBS | {"open"}

Point = tuple[int, int]


def _element_point(n: int, table: ElementTable | None) -> Point:
    if table is None:
        raise CommandError(f"there is no element list for #{n}; use coordinates")
    element: Element | None = table.get(n)
    if element is None:
        raise CommandError(f"there is no element #{n} on screen now")
    _, _, w, h = element.screen_rect
    if w <= 0 or h <= 0:
        raise CommandError(f"element #{n} has no visible area to act on")
    return element.screen_center


def _frame_point(frame: Frame | None, x: int, y: int) -> Point:
    if frame is None:
        raise CommandError("there is no screenshot to place these coordinates on")
    if not frame.contains_frame_point(x, y):
        raise CommandError(f"the point ({x}, {y}) is outside the {frame.width}x{frame.height} screenshot")
    return frame.to_screen(x, y)


def _resolve(cmd: Command, frame: Frame | None, table: ElementTable | None) -> Point | None:
    """The command's own target in screen px, ``None`` when it names none. Raises when it cannot be placed."""
    if cmd.n is not None:
        return _element_point(cmd.n, table)
    if cmd.x is not None and cmd.y is not None:
        return _frame_point(frame, cmd.x, cmd.y)
    return None


def target_point(cmd: Command, frame: Frame | None, table: ElementTable | None) -> tuple[int, int] | None:
    """Where a command acts, in screen px: the element's centre for ``#N``,
    the converted point for coordinates (the start point of a drag or arrow).

    Never raises: ``None`` means the command has no target of its own (a bare
    ``click``, ``press``, ``say``) or the target cannot be placed (no frame,
    no such element). ``plan_events`` reports those cases as errors.
    """
    try:
        return _resolve(cmd, frame, table)
    except CommandError:
        return None


def _press_release(point: Point, button: str) -> list[InputEvent]:
    x, y = point
    return [
        InputEvent("mouse_down", x, y, button=button),
        InputEvent("sleep", ms=CLICK_HOLD_MS),
        InputEvent("mouse_up", x, y, button=button),
    ]


def _click(point: Point, button: str, count: int, *, move: bool) -> list[InputEvent]:
    events: list[InputEvent] = []
    if move:
        events += [InputEvent("mouse_move", point[0], point[1]), InputEvent("sleep", ms=SETTLE_MS)]
    for i in range(count):
        if i:
            events.append(InputEvent("sleep", ms=MULTI_CLICK_GAP_MS))
        events += _press_release(point, button)
    return events


def _ease(t: float) -> float:
    """Smoothstep: slow start, slow finish."""
    return t * t * (3.0 - 2.0 * t)


def _drag(start: Point, end: Point) -> list[InputEvent]:
    (x1, y1), (x2, y2) = start, end
    events = [
        InputEvent("mouse_move", x1, y1),
        InputEvent("sleep", ms=SETTLE_MS),
        InputEvent("mouse_down", x1, y1),
        InputEvent("sleep", ms=DRAG_GRIP_MS),
    ]
    for i in range(1, DRAG_STEPS + 1):
        k = _ease(i / (DRAG_STEPS + 1))
        events.append(InputEvent("mouse_move", round(x1 + (x2 - x1) * k), round(y1 + (y2 - y1) * k)))
        events.append(InputEvent("sleep", ms=DRAG_STEP_MS))
    events += [
        InputEvent("mouse_move", x2, y2),
        InputEvent("sleep", ms=DRAG_DROP_MS),
        InputEvent("mouse_up", x2, y2),
    ]
    return events


def _split_evenly(total: int, steps: int) -> list[int]:
    """``total`` as ``steps`` integers that differ by at most one and sum to it."""
    sign, size = (-1 if total < 0 else 1), abs(total)
    return [sign * ((size * (i + 1)) // steps - (size * i) // steps) for i in range(steps)]


def _scroll(point: Point, dx: int, dy: int, *, move: bool) -> list[InputEvent]:
    x, y = point
    events: list[InputEvent] = []
    if move:
        events += [InputEvent("mouse_move", x, y), InputEvent("sleep", ms=SETTLE_MS)]
    steps = min(SCROLL_MAX_STEPS, max(abs(dx), abs(dy)))
    for i, (sx, sy) in enumerate(zip(_split_evenly(dx, steps), _split_evenly(dy, steps))):
        if i:
            events.append(InputEvent("sleep", ms=SCROLL_STEP_MS))
        events.append(InputEvent("scroll", x, y, dx=sx, dy=sy))
    return events


def _text(text: str, paste: bool = False) -> list[InputEvent]:
    if paste:
        return [InputEvent("paste", text=text)]  # one piece: half a block must never be pasted
    return [InputEvent("text", text=text[i:i + TYPE_CHUNK]) for i in range(0, len(text), TYPE_CHUNK)]


def _pointer(cmd: Command, cursor: Point | None) -> Point:
    if cursor is None:
        raise CommandError(f"{cmd.verb} without a target acts at the pointer, and its position is unknown")
    return cursor


def plan_events(
    cmd: Command,
    frame: Frame | None,
    table: ElementTable | None,
    *,
    cursor: tuple[int, int] | None = None,
) -> list[InputEvent]:
    """The input events that carry out ``cmd``, in order.

    ``cursor`` is the pointer position in screen px; a bare ``click``,
    ``double`` or ``scroll`` needs it. Commands that are not input (``open``,
    ``say``, ``ask``, ``done`` and the overlay verbs) return ``[]``. Raises
    ``CommandError`` when a target cannot be placed: no frame, a point outside
    the frame, an unknown element or one with no visible area.
    """
    v = cmd.verb
    if v in _NO_INPUT:
        return []
    if v == "wait":
        return [InputEvent("sleep", ms=cmd.ms)]
    if v == "press":
        downs = [InputEvent("key_down", key=k) for k in cmd.keys]
        return downs + [InputEvent("key_up", key=k) for k in reversed(cmd.keys)]
    if v in ("hold", "release"):
        down = v == "hold"
        if cmd.keys == (MOUSE,):
            x, y = cursor if cursor is not None else (None, None)
            return [InputEvent("mouse_down" if down else "mouse_up", x, y, button=cmd.button)]
        keys = cmd.keys if down else tuple(reversed(cmd.keys))
        return [InputEvent("key_down" if down else "key_up", key=k) for k in keys]

    target = _resolve(cmd, frame, table)
    if v in ("click", "double"):
        count = 2 if v == "double" else cmd.count
        point = target if target is not None else _pointer(cmd, cursor)
        return _click(point, cmd.button, count, move=target is not None)
    if v == "scroll":
        point = target if target is not None else _pointer(cmd, cursor)
        return _scroll(point, cmd.dx, cmd.dy, move=target is not None)
    if v == "type":
        paste = is_paste(cmd)
        if target is None:
            return _text(cmd.text, paste)
        return _click(target, "left", 1, move=True) + [InputEvent("sleep", ms=FOCUS_SETTLE_MS)] + _text(cmd.text, paste)
    if v == "focus":
        if target is None:
            raise CommandError("focus needs #N (an element number)")
        return _click(target, "left", 1, move=True)
    if v == "move":
        if target is None:
            raise CommandError("move needs X Y or #N")
        return [InputEvent("mouse_move", target[0], target[1])]
    if v == "drag":
        if target is None or cmd.x2 is None or cmd.y2 is None:
            raise CommandError("drag needs X1 Y1 X2 Y2")
        return _drag(target, _frame_point(frame, cmd.x2, cmd.y2))
    raise CommandError(f'unknown command "{v}"')
