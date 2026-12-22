"""The screen worker: precise, multi-step screen jobs in apps that have no skill.

The live model is built for fast conversation: it sees a shrunken picture about
once a second and is poor at exact pointing. For a job such as "drag the chart
title below the chart" or "set the slider to 75" it hands the whole job here
(the live tool ``screen_job``) and keeps talking. The worker then works like a
careful person:

1. **Looks closely.** A full-resolution picture of the window in front after
   every step (``Shot``), the accessible controls of that window with their
   values, and a zoomed piece when the model asks for one.
2. **Uses a model made for the screen.** A computer-use model of the user's own
   provider (``voxling.brain.computer_use``), else the planner model.
3. **Prefers exact controls.** When UI Automation offers a pattern that does the
   job (RangeValue, Value, SelectionItem, ExpandCollapse, Transform), the model
   can use it instead of the pointer (the ``control`` function).
4. **Drags like a hand** (``Hand``): press, move in small steps with pauses,
   slow down near the end, look, release. A drag the window showed no sign of
   following is reported as such. Every press, move and release goes through
   the executor, so the safety gate, the kill switch and the "use my mouse"
   permission apply to each one; in "In the background" mode the user is asked
   once for the whole job.
5. **Checks before saying done.** When the model says it is finished, an
   independent check compares the window before the job with the window now;
   only a "yes" is reported as done. Otherwise the model is told why and may
   carry on; if it still cannot, the worker says so plainly.
6. **Keeps the conversation informed** with short progress lines (``progress``).

Nothing here logs what is on the screen, what is typed, or the job's words.
"""
from __future__ import annotations

import asyncio
import io
import logging
import math
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..core import spending
from ..core.commands import parse_line
from ..core.text import N_
from ..core.types import ActionResult, Command, Element, ElementTable, Frame, Usage, WindowInfo
from .computer_use import CONTROL, CONTROL_ACTIONS, FINISH, ZOOM, Action, ComputerUseError, Picture, request_text
from ..win.handback import give_back
from .executor import UNCHECKED, TurnContext

log = logging.getLogger("voxling.worker")

MAX_TURNS = 24  # model turns in one job
MAX_SECONDS = 240.0
MAX_EDGE = 1600  # longest side of the window picture the model gets
MAX_REJECTED = 2  # "done" claims the check turned down before the job ends as not done
SNAPSHOT_S = 2.5
SETTLE_S = 0.35  # after an action: at most this long for the window to react and settle...
SETTLE_QUIET_S = 0.08  # ...and done sooner, once it changed and then stayed still this long
PROGRESS_EVERY_S = 6.0
ZOOM_SIZE = 0.3  # a zoom shows this share of the window's width and height, enlarged
DRAG_STEP_PX = 14
DRAG_PAUSE_S = 0.016
DRAG_SLOW_SHARE = 0.2  # the last part of a drag goes slower, like a hand landing
CONTROLS_LISTED = 40
CHANGE_THRESHOLD = 28  # per-channel difference that counts as changed
STALE_NOTE = 3  # turns in a row that changed nothing: the model is told to try another way
STALE_END = 5  # ... and then the job ends as not done, rather than burning time and money

STOPPED = N_("Stopped.")
POINTER_QUESTION = N_("Use the mouse and keyboard for this job")  # tr: a question's title: may Voxling use the real mouse and keyboard for a whole job on the screen


@dataclass
class Shot:
    """The window in front, at full resolution."""

    frame: Frame  # region = the window's rect in screen px; width/height = picture px
    png: bytes
    window: WindowInfo | None
    table: ElementTable | None = None
    image: Any = None  # PIL image (RGB) of the picture

    def picture(self, caption: str = "") -> Picture:
        return Picture(self.png, self.frame.width, self.frame.height, caption)


@dataclass
class WorkerOutcome:
    state: str  # done | failed | stopped | declined | refused
    summary: str
    turns: int = 0
    actions: int = 0
    seconds: float = 0.0
    checked: str = ""  # the final check's answer: yes | no | unsure | ""
    usage: Usage = field(default_factory=Usage)
    model: str = ""
    steps: list[str] = field(default_factory=list)  # what was done and what came of it (may quote typed text)
    ended: str = ""  # "gave_up" when Voxling stopped trying (out of steps or time, nothing changing)

    @property
    def ok(self) -> bool:
        return self.state == "done"


# --------------------------------------------------------------------------- the hand


class Hand:
    """Mouse and keyboard through the executor, one small command at a time, in picture px."""

    def __init__(self, worker: "ScreenWorker") -> None:
        self.w = worker
        self.down = False
        self.at: tuple[int, int] | None = None

    async def _run(self, line: str, shot: Shot) -> ActionResult:
        return await self.w.run_command(line, shot)

    @staticmethod
    def _pt(shot: Shot, x: Any, y: Any) -> tuple[int, int]:
        fx = int(round(float(x)))
        fy = int(round(float(y)))
        return max(0, min(shot.frame.width - 1, fx)), max(0, min(shot.frame.height - 1, fy))

    async def move(self, shot: Shot, x: Any, y: Any) -> ActionResult:
        px, py = self._pt(shot, x, y)
        if self.down and self.at is not None:
            return await self.glide(shot, self.at, (px, py))
        r = await self._run(f"move {px} {py}", shot)
        if r.ok:
            self.at = (px, py)
        return r

    async def press(self, shot: Shot, x: Any, y: Any, button: str = "left") -> ActionResult:
        r = await self.move(shot, x, y)
        if not r.ok:
            return r
        await asyncio.sleep(0.04)
        r = await self._run(f"hold mouse {button}" if button != "left" else "hold mouse", shot)
        if r.ok:
            self.down = True
            await asyncio.sleep(0.08)  # a hand grips before it moves; apps wait for this to start a drag
        return r

    async def release(self, shot: Shot, x: Any = None, y: Any = None) -> ActionResult:
        if x is not None and y is not None:
            r = await self.move(shot, x, y)
            if not r.ok:
                return r
        await asyncio.sleep(0.06)
        r = await self._run("release mouse", shot)
        if r.ok:
            self.down = False
        return r

    async def glide(self, shot: Shot, start: tuple[int, int], end: tuple[int, int]) -> ActionResult:
        """Move with the button held: small steps, short pauses, slower at the end."""
        dist = math.hypot(end[0] - start[0], end[1] - start[1])
        steps = max(4, min(60, int(dist / DRAG_STEP_PX)))
        slow_from = 1.0 - DRAG_SLOW_SHARE
        last = start
        for i in range(1, steps + 1):
            if self.w.stopping():
                return ActionResult(False, error="cancelled", detail=STOPPED)
            k = i / steps
            x = round(start[0] + (end[0] - start[0]) * k)
            y = round(start[1] + (end[1] - start[1]) * k)
            if (x, y) == last:
                continue
            r = await self._run(f"move {x} {y}", shot)
            if not r.ok:
                return r
            last = (x, y)
            self.at = last
            await asyncio.sleep(DRAG_PAUSE_S * (3 if k > slow_from else 1))
        return ActionResult(True, via="sendinput")

    async def drag(self, shot: Shot, points: list[tuple[Any, Any]]) -> tuple[ActionResult, str]:
        """Press on the first point, glide through the rest, look, release on the last.

        Returns the result and a note on whether the window followed the pointer while it moved."""
        pts = [self._pt(shot, x, y) for x, y in points]
        r = await self.press(shot, *pts[0])
        if not r.ok:
            return r, ""
        before = shot.image
        note = ""
        try:
            for a, b in zip(pts, pts[1:]):
                if len(pts) == 2:
                    # Most of the way, then a look at whether anything is coming along.
                    mid = (round(a[0] + (b[0] - a[0]) * 0.85), round(a[1] + (b[1] - a[1]) * 0.85))
                    r = await self.glide(shot, a, mid)
                    if not r.ok:
                        return r, ""
                    look = await self.w.peek(shot)
                    if look is not None and before is not None:
                        moved = changed_box(before, look)
                        note = "" if moved else " While the button was held, nothing in the window moved with the pointer."
                    r = await self.glide(shot, mid, b)
                else:
                    r = await self.glide(shot, a, b)
                if not r.ok:
                    return r, ""
            await asyncio.sleep(0.08)
        finally:
            if self.down:
                released = await self.release(shot)
                if not released.ok and r.ok:
                    r = released
        return r, note

    async def click(self, shot: Shot, x: Any, y: Any, button: str = "left", count: int = 1) -> ActionResult:
        px, py = self._pt(shot, x, y)
        if count == 2:
            line = f"double {px} {py}"
        else:
            line = f"click {px} {py}" + (f" {button}" if button != "left" else "") + (f" x{count}" if count > 2 else "")
        r = await self._run(line, shot)
        if r.ok:
            self.at = (px, py)
        return r

    async def let_go(self, shot: Shot | None) -> None:
        """Never leave the button down (the job ended, failed or was stopped)."""
        if not self.down:
            return
        self.down = False
        try:
            release = getattr(self.w.executor.input, "release_all", None)
            if release is not None:
                await asyncio.to_thread(release)
        except Exception:
            log.warning("could not release the mouse button", exc_info=True)


# --------------------------------------------------------------------------- picture helpers


def changed_box(a: Any, b: Any) -> tuple[int, int, int, int] | None:
    """The box (x0, y0, x1, y1) in picture px where two pictures of the window differ, or None."""
    from PIL import ImageChops

    if a is None or b is None:
        return None
    if a.size != b.size:
        return (0, 0, b.size[0], b.size[1])
    k = 4
    small_a = a.reduce(k) if min(a.size) > 64 * k else a
    small_b = b.reduce(k) if min(b.size) > 64 * k else b
    f = a.size[0] / small_a.size[0]
    diff = ImageChops.difference(small_a, small_b).convert("L").point(lambda v: 255 if v > CHANGE_THRESHOLD else 0)
    box = diff.getbbox()
    if box is None:
        return None
    return (int(box[0] * f), int(box[1] * f), int(box[2] * f), int(box[3] * f))


def _png(img: Any) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=False, compress_level=3)
    return buf.getvalue()


def _short_args(a: Action) -> str:
    keep = []
    for k, v in a.args.items():
        if k in ("modifiers",) and not v:
            continue
        if k == "text":
            v = (str(v)[:30] + "...") if len(str(v)) > 30 else v
            keep.append(f'text "{v}"')
            continue
        if k == "path":
            v = f"{len(v)} points"
        keep.append(f"{k}={v}")
    return ", ".join(keep)


_ROLE_ORDER = {"slider": 0, "spinner": 0, "field": 1, "combobox": 1, "checkbox": 2, "radio": 2, "tab": 3,
               "menuitem": 3, "listitem": 4, "treeitem": 4, "button": 5}
_USEFUL = frozenset({"set_value", "select", "expand", "toggle", "invoke", "move_to", "resize"})


# --------------------------------------------------------------------------- the worker


Progress = Callable[[str], Any]
Checker = Callable[[str, Shot, Shot, str], Awaitable[tuple[str, str]]]


class ScreenWorker:
    def __init__(self, *, executor: Any, capture: Any, elements: Any, shell: Any, settings: Any, events: Any,
                 client: Any, checker: Checker | None = None, progress: Progress | None = None,
                 should_stop: Callable[[], bool] | None = None, max_turns: int = MAX_TURNS,
                 max_seconds: float = MAX_SECONDS, clock: Callable[[], float] = time.monotonic) -> None:
        self.executor = executor
        self.capture = capture
        self.elements = elements
        self.shell = shell
        self.settings = settings
        self.events = events
        self.client = client
        self.checker = checker
        self.progress_cb = progress
        self._should_stop = should_stop or (lambda: False)
        self.max_turns = max_turns
        self.max_seconds = max_seconds
        self.clock = clock
        self.hand = Hand(self)
        self.usage = Usage()
        self.pointer_ok = False  # the user allowed the real mouse for this job
        self._said = ""
        self._said_at = -1e9
        self.actions = 0
        self.recent_text = ""

    # ------------------------------------------------------------ small parts

    def stopping(self) -> bool:
        try:
            return bool(self._should_stop())
        except Exception:
            return False

    def progress(self, text: str, *, force: bool = False) -> None:
        if self.progress_cb is None or not text:
            return
        now = self.clock()
        if not force and (text == self._said or now - self._said_at < PROGRESS_EVERY_S):
            return
        self._said, self._said_at = text, now
        try:
            self.progress_cb(text)
        except Exception:
            log.debug("progress callback failed", exc_info=True)

    def _window(self, hwnd: int = 0) -> WindowInfo | None:
        try:
            front = self.shell.foreground()
        except Exception:
            front = None
        return front

    async def shoot(self, window: WindowInfo | None = None, *, table: bool = True) -> Shot:
        """The window in front as a full-resolution picture (and its accessible controls)."""
        from PIL import Image

        win = window or await asyncio.to_thread(self._window)
        display = None
        display_at = getattr(self.capture, "display_at", None)
        if win is not None and display_at is not None and win.rect[2] > 0:
            x, y, w, h = win.rect
            try:
                display = display_at(x + w // 2, y + h // 2)
            except Exception:
                display = None
        if display is None:
            displays = self.capture.displays()
            display = displays[0] if displays else None
        grab_image = getattr(self.capture, "grab_image", None)
        if display is not None and callable(grab_image):
            shot = await self._shoot_pixels(grab_image, display, win, table)
            if shot is not None:
                return shot
        edge = max(display.width, display.height) if display is not None else 4096
        full = await asyncio.to_thread(self.capture.grab, display, max_edge=edge, quality=92)
        img = Image.open(io.BytesIO(full.jpeg)).convert("RGB")
        rx, ry, rw, rh = full.region
        sx, sy = img.width / max(1, rw), img.height / max(1, rh)
        if win is not None and win.rect[2] > 0 and win.rect[3] > 0:
            wx, wy, ww, wh = win.rect
            x0, y0 = max(rx, wx), max(ry, wy)
            x1, y1 = min(rx + rw, wx + ww), min(ry + rh, wy + wh)
        else:
            x0, y0, x1, y1 = rx, ry, rx + rw, ry + rh
        if x1 - x0 < 8 or y1 - y0 < 8:
            x0, y0, x1, y1 = rx, ry, rx + rw, ry + rh
        crop = img.crop((round((x0 - rx) * sx), round((y0 - ry) * sy), round((x1 - rx) * sx), round((y1 - ry) * sy)))
        scale = min(1.0, MAX_EDGE / max(crop.width, crop.height))
        if scale < 1.0:
            crop = crop.resize((max(1, round(crop.width * scale)), max(1, round(crop.height * scale))), Image.LANCZOS)
        frame = Frame(jpeg=b"", width=crop.width, height=crop.height, region=(x0, y0, x1 - x0, y1 - y0),
                      display_id=full.display_id, seq=full.seq, t=full.t)
        shot = Shot(frame=frame, png=_png(crop), window=win, image=crop)
        if table and self.elements is not None:
            shot.table = await self._snapshot(frame, win)
        return shot

    async def _shoot_pixels(self, grab_image: Callable, display: Any, win: WindowInfo | None,
                            table: bool) -> Shot | None:
        """``shoot`` from the captured pixels themselves (no JPEG made and read back), with the window's
        controls read while the screen is captured. None when the capture cannot give pixels."""
        from dataclasses import replace

        from PIL import Image

        rx, ry, rw, rh = display.rect
        x0, y0, x1, y1 = rx, ry, rx + rw, ry + rh
        if win is not None and win.rect[2] > 0 and win.rect[3] > 0:
            wx, wy, ww, wh = win.rect
            cx0, cy0, cx1, cy1 = max(rx, wx), max(ry, wy), min(rx + rw, wx + ww), min(ry + rh, wy + wh)
            if cx1 - cx0 >= 8 and cy1 - cy0 >= 8:
                x0, y0, x1, y1 = cx0, cy0, cx1, cy1
        cw, ch = x1 - x0, y1 - y0
        scale = min(1.0, MAX_EDGE / max(cw, ch))
        size = (max(1, round(cw * scale)), max(1, round(ch * scale))) if scale < 1.0 else (cw, ch)
        frame = Frame(jpeg=b"", width=size[0], height=size[1], region=(x0, y0, cw, ch), display_id=display.id)
        reading = None
        if table and self.elements is not None:  # the controls are read while the screen is captured
            reading = asyncio.ensure_future(self._snapshot(frame, win))
        try:
            full = await asyncio.to_thread(grab_image, display)
        except BaseException:
            if reading is not None:
                reading.cancel()
            raise
        if full is None or getattr(full, "image", None) is None or tuple(full.region) != tuple(display.rect):
            if reading is not None:
                reading.cancel()
            return None
        crop = full.image.crop((x0 - rx, y0 - ry, x1 - rx, y1 - ry))
        if crop.size != size:
            crop = crop.resize(size, Image.LANCZOS)
        frame = replace(frame, seq=full.seq, t=full.t)
        shot = Shot(frame=frame, png=_png(crop), window=win, image=crop)
        if reading is not None:
            got = await reading
            shot.table = replace(got, frame_seq=frame.seq) if got is not None else None
        return shot

    async def _snapshot(self, frame: Frame, win: WindowInfo | None) -> ElementTable | None:
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self.elements.snapshot, frame, win.hwnd if win is not None else None, limit=120),
                SNAPSHOT_S)
        except (asyncio.TimeoutError, Exception):
            return None

    async def peek(self, shot: Shot) -> Any:
        """A quick picture of the same window area (no controls), for looking during a drag."""
        try:
            now = await self.shoot(shot.window, table=False)
            return now.image if now.image.size == shot.image.size else None
        except Exception:
            return None

    def _scale(self) -> int:
        return int(getattr(self.client, "scale", 0) or 0)

    def _coords(self, shot: Shot, x: float, y: float) -> str:
        """A point in the model's own coordinates."""
        s = self._scale()
        if s:
            return f"{round(x * s / shot.frame.width)},{round(y * s / shot.frame.height)}"
        return f"{round(x)},{round(y)}"

    def controls(self, shot: Shot) -> tuple[str, dict[str, Element]]:
        table = shot.table
        if table is None:
            return "", {}
        rows = []
        for e in table.elements:
            if e.secure or not e.enabled:
                continue
            acts = set(e.actions) & _USEFUL
            x, y, w, h = e.rect
            if w <= 0 or h <= 0 or x >= shot.frame.width or y >= shot.frame.height or x + w <= 0 or y + h <= 0:
                continue
            if not acts and e.role not in _ROLE_ORDER:
                continue
            rows.append(e)
        rows.sort(key=lambda e: (_ROLE_ORDER.get(e.role, 6), e.rect[1], e.rect[0]))
        lines, ids = [], {}
        for e in rows[:CONTROLS_LISTED]:
            cid = f"c{e.n}"
            ids[cid] = e
            name = (e.name or "").replace('"', "'")[:60]
            value = f" value={str(e.value)[:40]!r}" if e.value not in (None, "") else ""
            acts = sorted(set(e.actions) & _USEFUL)
            if "expand" in acts:
                acts.append("collapse")
            cx, cy = e.center
            lines.append(f'{cid} {e.role} "{name}"{value} at {self._coords(shot, cx, cy)} [{", ".join(acts) or "-"}]')
        return "\n".join(lines), ids

    def _ctx(self, shot: Shot) -> TurnContext:
        ctx = TurnContext(mode=self.settings.mode, frame=shot.frame, table=shot.table, window=shot.window,
                          recent_text=self.recent_text, should_stop=self.stopping)
        ctx.drive_ok = self.pointer_ok
        return ctx

    async def run_command(self, line: str, shot: Shot) -> ActionResult:
        """One command line through the executor (the safety gate, the kill switch, the mode)."""
        if self.stopping():
            return ActionResult(False, error="cancelled", detail=STOPPED)
        cmd = parse_line(line)
        ctx = self._ctx(shot)
        if not self.pointer_ok and ctx.mode == "background":
            # Prefer no mouse: the executor tries UI Automation first, and only a step that truly needs the real
            # mouse or keyboard asks, once for the whole job, with the job's own question.
            ctx.drive_label = POINTER_QUESTION
        result = await self.executor.run(cmd, ctx)
        if ctx.drive_granted:
            self.pointer_ok = True
        self.recent_text = ctx.recent_text
        return result

    async def _ask_risk(self, a: Action, shot: Shot) -> tuple[bool, ActionResult | None]:
        """The question the computer-use model wants asked before ``a``: (the answer, why the step can't go on as
        it was: the window moved while the question was open)."""
        x, y = a.args.get("x", a.args.get("start_x")), a.args.get("y", a.args.get("start_y"))
        if x is None and a.args.get("path"):
            x, y = a.args["path"][0]
        cmd = point = seen = None
        if x is not None and y is not None:
            px, py = self.hand._pt(shot, x, y)
            cmd, point = Command("click", raw=f"click {px} {py}", x=px, y=py), shot.frame.to_screen(px, py)
            seen = shot.table.at(px, py) if shot.table is not None else None
        return await self.executor.ask({"kind": "risk", "title": a.intent or a.name, "detail": a.confirm, "x": None,
                                        "y": None}, cmd, self._ctx(shot), seen, point)

    async def _ask_pointer(self, cmd: Any, ctx: TurnContext) -> ActionResult | bool:
        """In "In the background" mode the worker needs the real mouse: ask once for the whole job,
        the way any step that needs the mouse asks (``drive_fallback``)."""
        allow = getattr(self.executor, "_allow_drive", None)
        if allow is None:
            return ActionResult(False, error="needs_drive", detail="This job needs your mouse and keyboard.")
        why = N_("This job needs the real mouse and keyboard.")  # tr: why a step did not work, shown under the step
        res = await allow(cmd, ctx, POINTER_QUESTION, None, why)
        if res is True:
            self.pointer_ok = True
        return res

    # ------------------------------------------------------------ accessible controls

    async def control(self, shot: Shot, ids: dict[str, Element], a: Action) -> ActionResult:
        cid = str(a.args.get("id") or "").strip().lower()
        if cid and not cid.startswith("c"):
            cid = "c" + cid.lstrip("#e")
        element = ids.get(cid)
        action = str(a.args.get("action") or "")
        value = str(a.args.get("value") or "")
        if element is None:
            return ActionResult(False, error="no_element", detail=f"There is no control {cid or '(none)'} in the list.")
        if action not in CONTROL_ACTIONS:
            return ActionResult(False, error="bad_command", detail=f"Unknown control action {action}.")
        # The safety gate judges it as the click or typing it stands for, through the executor's own checks
        # (the mode, the copy-only rule, the gate with the same context, the question, the mode again after it,
        # whether the control is still there). The command is built, never parsed from text: any quote or line
        # break in ``value`` stays in ``text``. If judging fails, the step is refused.
        verb = "click" if action in ("invoke", "select", "toggle", "expand", "collapse") else \
            "type" if action == "set_value" else "move"
        probe = Command(verb, raw=f"{verb} #{element.n}", n=element.n, text=value if verb == "type" else "")
        ctx = self._ctx(shot)
        guard = getattr(self.executor, "guard", None)
        if guard is None:
            log.warning("the executor has no guard; control step refused")
            return ActionResult(False, error="denied", detail=UNCHECKED)
        try:
            stop = await guard(probe, ctx, element)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("the safety check for a control step failed; the step was refused")
            return ActionResult(False, error="denied", detail=UNCHECKED)
        if stop is not None:
            return stop
        if action == "move_to" or action == "resize":
            nums = [float(n) for n in value.replace(",", " ").split() if _is_number(n)]
            if len(nums) < 2:
                return ActionResult(False, error="bad_command", detail="move_to and resize need two numbers.")
            if action == "move_to":
                sx, sy = shot.frame.to_screen(nums[0], nums[1])
                arg = f"{sx} {sy}"
            else:
                kx = shot.frame.region[2] / max(1, shot.frame.width)
                ky = shot.frame.region[3] / max(1, shot.frame.height)
                arg = f"{round(nums[0] * kx)} {round(nums[1] * ky)}"
            return await asyncio.to_thread(self.elements.act, element, action, arg)
        uia = {"collapse": "expand"}.get(action, action)
        text = action if action in ("expand", "collapse") else value
        if action == "set_value" and value.strip():
            # Filling a field is typing: Enter in a chat asks before it sends this (core/safety.py). Noted before the
            # try, because a field can hold the text even when it reports a failure.
            self.recent_text = f"{self.recent_text}\n{value}" if self.recent_text else value
        return await asyncio.to_thread(self.elements.act, element, uia, text)

    # ------------------------------------------------------------ one action

    async def do(self, a: Action, shot: Shot, ids: dict[str, Element]) -> tuple[ActionResult, str]:
        """Carry out one action. Returns the result and an extra note for the model."""
        n, args, hand = a.name, a.args, self.hand
        self.actions += 1
        try:
            if n in ("click", "double_click", "triple_click", "right_click", "middle_click"):
                button = {"right_click": "right", "middle_click": "middle"}.get(n, "left")
                count = {"double_click": 2, "triple_click": 3}.get(n, 1)
                mods = [m for m in (args.get("modifiers") or []) if m]
                if mods:
                    held = await self._keys(shot, mods, down=True)
                    try:
                        return await hand.click(shot, args["x"], args["y"], button, count), ""
                    finally:
                        if held:
                            await self._keys(shot, mods, down=False)
                return await hand.click(shot, args["x"], args["y"], button, count), ""
            if n == "mouse_down":
                return await hand.press(shot, args["x"], args["y"]), ""
            if n == "move":
                return await hand.move(shot, args["x"], args["y"]), ""
            if n == "mouse_up":
                return await hand.release(shot, args.get("x"), args.get("y")), ""
            if n == "drag_and_drop":
                return await hand.drag(shot, [(args["start_x"], args["start_y"]), (args["end_x"], args["end_y"])])
            if n == "drag_path":
                return await hand.drag(shot, list(args.get("path") or []))
            if n == "type":
                text = str(args.get("text") or "")
                r = await self.run_command(f"type {_quote(text)}", shot) if text else ActionResult(True, via="noop")
                if r.ok and args.get("press_enter"):
                    r = await self.run_command("press enter", shot)
                return r, ""
            if n in ("press_key", "key_down", "key_up", "hotkey"):
                # The computer-use model sends "key" or "keys" (a list, or "shift+a") for any of the four: a
                # key_down with "keys" was refused as bad_command (21 Dec 2026).
                keys = _keys_arg(args)
                names = [_key_name(k) for k in keys if k]
                if not names:
                    return ActionResult(False, error="bad_command", detail="No key given."), ""
                if n == "key_down":
                    return await self.run_command("hold " + "+".join(names), shot), ""
                if n == "key_up":
                    return await self.run_command("release " + "+".join(names), shot), ""
                return await self.run_command("press " + "+".join(names), shot), ""
            if n == "scroll":
                d = str(args.get("direction") or "down")
                notches = max(1, min(15, round(float(args.get("magnitude_in_pixels") or 300) / 100)))
                dx, dy = {"up": (0, -notches), "down": (0, notches), "left": (-notches, 0),
                          "right": (notches, 0)}.get(d, (0, notches))
                if "x" in args and "y" in args:
                    px, py = Hand._pt(shot, args["x"], args["y"])
                    return await self.run_command(f"scroll {px} {py} {dx} {dy}", shot), ""
                return await self.run_command(f"scroll {dx} {dy}", shot), ""
            if n == "wait":
                await asyncio.sleep(max(0.0, min(5.0, float(args.get("seconds") or 1))))
                return ActionResult(True, via="noop"), ""
            if n == CONTROL:
                return await self.control(shot, ids, a), ""
            return ActionResult(False, error="bad_command", detail=f"Voxling cannot do {n} here."), ""
        except (KeyError, TypeError, ValueError) as exc:
            return ActionResult(False, error="bad_command", detail=f"{n} needs {exc}"), ""

    async def _keys(self, shot: Shot, mods: list, *, down: bool) -> bool:
        names = "+".join(_key_name(m) for m in mods)
        r = await self.run_command(("hold " if down else "release ") + names, shot)
        return r.ok

    def _zoom(self, shot: Shot, a: Action) -> Picture | None:
        from PIL import Image

        try:
            x, y = Hand._pt(shot, a.args["x"], a.args["y"])
        except (KeyError, TypeError, ValueError):
            return None
        img = shot.image
        w, h = max(80, int(img.width * ZOOM_SIZE)), max(60, int(img.height * ZOOM_SIZE))
        x0 = max(0, min(img.width - w, x - w // 2))
        y0 = max(0, min(img.height - h, y - h // 2))
        piece = img.crop((x0, y0, x0 + w, y0 + h)).resize((w * 2, h * 2), Image.LANCZOS)
        a0, b0 = self._coords(shot, x0, y0), self._coords(shot, x0 + w, y0 + h)
        return Picture(_png(piece), piece.width, piece.height,
                       f"ZOOM: the area from {a0} to {b0} of the window, enlarged twice. Point using the "
                       "coordinates of the full window picture, not of this zoom.")

    # ------------------------------------------------------------ the loop

    async def run(self, job: str) -> WorkerOutcome:
        started = self.clock()
        out = WorkerOutcome(state="failed", summary="", model=getattr(self.client, "model", ""))
        shot: Shot | None = None
        kind = spending.set_kind_token("screen")  # its steps and checks are booked as screen work
        try:
            out = await self._run(job, started)
        except asyncio.CancelledError:
            out = WorkerOutcome(state="stopped", summary="The screen job was stopped.")
            raise
        except ComputerUseError as exc:
            out.state, out.summary = "failed", str(exc)
        except Exception as exc:  # a bug here must never leave the button down or kill the conversation
            log.exception("screen worker failed")
            out.state, out.summary = "failed", ("The screen job failed because of a problem inside Voxling "
                                                   f"({type(exc).__name__}).")
        finally:
            spending.reset_kind(kind)
            await self.hand.let_go(shot)
            await give_back(getattr(self.executor, "input", None))
            out.seconds = self.clock() - started
            out.usage = self.usage
            out.actions = self.actions
            out.model = getattr(self.client, "model", "")
            out.steps = list(getattr(self, "history", []))
            log.info("screen job: %s after %d turns, %d actions, %.1f s", out.state, out.turns, out.actions,
                     out.seconds)
        return out

    async def _run(self, job: str, started: float) -> WorkerOutcome:
        mode = getattr(self.settings, "mode", "")
        if mode in ("dry-run", "guide"):
            return WorkerOutcome(state="refused", summary=("Screen jobs act on the screen, and the current mode "
                                                             "does not act."))
        first = await self.shoot()
        shot = first
        title = (first.window.title if first.window is not None else "") or ""
        self.progress(f'Working on it in "{title[:60]}".' if title else "Working on it.",
                      force=True)
        history: list[str] = []
        self.history = history
        rejected = 0
        stale = 0  # turns in a row whose actions changed nothing
        zoom: Picture | None = None
        out = WorkerOutcome(state="failed", summary="")
        for turn_no in range(1, self.max_turns + 1):
            out.turns = turn_no
            if self.stopping():
                return WorkerOutcome(state="stopped", summary="The screen job was stopped.", turns=turn_no)
            if self.clock() - started > self.max_seconds:
                return WorkerOutcome(state="failed", turns=turn_no, ended="gave_up",
                                     summary="The screen job took too long, so Voxling stopped it before it was done.")
            controls, ids = self.controls(shot)
            pictures = [shot.picture()] + ([zoom] if zoom is not None else [])
            zoom = None
            notes = []
            if self.hand.down and self.hand.at is not None:
                notes.append(f"The left mouse button is HELD DOWN now, at {self._coords(shot, *self.hand.at)}. Move "
                             "to where the thing should go, then mouse_up.")
            if stale >= STALE_NOTE:
                notes.append(f"Your last {stale} steps changed nothing on the screen. Do not repeat them: try a "
                             "different way, or finish with success false.")
            turn = await self.client.next(request_text(job, history, controls, " ".join(notes)), pictures)
            self.usage.add(turn.usage)
            if not turn.actions:
                # Words and no action: the model thinks it is finished (or is stuck).
                turn.actions = [Action(FINISH, {"success": True, "summary": turn.text or "Finished."})]
            acted = False
            acted_at = time.monotonic()
            changed_now = False
            look_again = False  # what the picture shows has moved: the next turn needs a new one
            before = shot
            for a in turn.actions[:6]:
                if a.name == FINISH:
                    success = bool(a.args.get("success"))
                    summary = str(a.args.get("summary") or turn.text or "").strip()
                    if not success:
                        return WorkerOutcome(state="failed", turns=turn_no,
                                             summary=summary or "Voxling could not do this on the screen.")
                    if acted:
                        await self._settle(shot, acted_at)
                        shot = await self.shoot()
                    answer, why = await self._check(job, first, shot)
                    if answer == "yes":
                        self.progress("Done, and checked on the screen.", force=True)
                        return WorkerOutcome(state="done", turns=turn_no, checked="yes",
                                             summary=summary or "Done.")
                    rejected += 1
                    history.append(f"{len(history) + 1}. finish(success) -> Voxling looked at the screen and it does "
                                   f"NOT show the job done ({answer}: {why}). Keep going, or finish with success "
                                   "false if it cannot be done.")
                    if rejected > MAX_REJECTED:
                        return WorkerOutcome(state="failed", turns=turn_no, checked=answer,
                                             summary=f"Voxling could not confirm on the screen that it worked: {why or answer}")
                    self.progress("Not done yet; trying again.", force=True)
                    break
                if a.name == ZOOM:
                    zoom = self._zoom(shot, a)
                    history.append(f"{len(history) + 1}. zoom at {_short_args(a)} -> shown below the window picture.")
                    continue
                if a.confirm:
                    yes, moved = await self._ask_risk(a, shot)
                    if not yes:
                        return WorkerOutcome(state="declined", turns=turn_no,
                                             summary="You did not allow that step, so the job stopped.")
                    if moved is not None:
                        history.append(f"{len(history) + 1}. {a.name}({_short_args(a)}) -> not done: {moved.detail}")
                        look_again = True
                        break
                if a.intent:
                    self.progress(a.intent[:120])
                acted_at = time.monotonic()
                result, extra = await self.do(a, shot, ids)
                if result.ok or result.error != "bad_command":
                    log.info("screen job turn %d: %s %s", turn_no, a.name, "ok" if result.ok else result.error)
                else:  # which argument names came, never their values (nothing typed or seen is logged)
                    log.info("screen job turn %d: %s bad_command (arguments: %s)", turn_no, a.name,
                             ", ".join(sorted(str(k) for k in (a.args or {}))[:8]) or "none")
                acted = acted or result.ok
                line = f"{len(history) + 1}. {a.name}({_short_args(a)})"
                if not result.ok:
                    history.append(f"{line} -> did not work: {result.detail or result.error}")
                    look_again = result.error == "stale_element"
                    if result.error in ("cancelled", "no_kill_switch", "refused", "elevated_window", "denied",
                                        "not_in_front"):
                        if result.error == "cancelled":
                            state = "stopped" if self.stopping() else "declined"
                        else:
                            state = "failed"
                        return WorkerOutcome(state=state, turns=turn_no, summary=result.detail or result.error)
                    break
                await self._settle(shot, acted_at)
                new = await self.shoot()
                box = changed_box(shot.image, new.image) if new.image.size == shot.image.size else (0, 0, 1, 1)
                if box is None:
                    change = "nothing on the screen changed."
                elif new.window is not None and shot.window is not None and new.window.hwnd != shot.window.hwnd:
                    change = f'another window is now in front: "{(new.window.title or "")[:60]}".'
                else:
                    change = (f"the window changed between {self._coords(new, box[0], box[1])} and "
                              f"{self._coords(new, box[2], box[3])}.")
                history.append(f"{line} -> done; {change}{extra}")
                changed_now = changed_now or box is not None
                shot = new
            if look_again or (shot is before and acted):
                shot = await self.shoot()
            if any(a.name not in (FINISH, ZOOM) for a in turn.actions):
                stale = 0 if changed_now else stale + 1
            if stale >= STALE_END:
                return WorkerOutcome(state="failed", turns=turn_no, ended="gave_up",
                                     summary=f"Nothing on the screen changed in the last {stale} steps, so Voxling "
                                             "stopped without finishing the job.")
        return WorkerOutcome(state="failed", turns=self.max_turns, ended="gave_up",
                             summary="Voxling ran out of steps before the screen job was done.")

    async def _settle(self, shot: Shot | None = None, since: float | None = None) -> None:
        """Let the window react to an action: until it changed and then held still for
        ``SETTLE_QUIET_S``, at most ``SETTLE_S``. Where the capture cannot tell when the screen
        changes (GDI, WGC), the whole ``SETTLE_S``."""
        wait = getattr(self.capture, "wait_change", None)
        area = tuple(shot.frame.region) if shot is not None else None
        if not callable(wait) or area is None or since is None or area[2] <= 0 or area[3] <= 0:
            await asyncio.sleep(SETTLE_S)
            return
        end = time.monotonic() + SETTLE_S
        try:
            changed = await asyncio.to_thread(wait, area, since, SETTLE_S)
        except Exception:  # noqa: BLE001
            changed = None
        if changed is None:
            await asyncio.sleep(max(0.0, end - time.monotonic()))
            return
        while changed and time.monotonic() < end:
            left = end - time.monotonic()
            try:
                changed = await asyncio.to_thread(wait, area, time.monotonic(), min(SETTLE_QUIET_S, left))
            except Exception:  # noqa: BLE001
                return

    async def _check(self, job: str, before: Shot, now: Shot) -> tuple[str, str]:
        if self.checker is None:
            return "unsure", "nothing to check with"
        try:
            state = "\n".join(_state_line(e) for e in (now.table.elements if now.table else [])[:60])
            return await self.checker(job, before, now, state)
        except Exception as exc:
            log.info("screen job check failed: %s", type(exc).__name__)
            return "unsure", "the check did not answer"


def _state_line(e: Element) -> str:
    name = (e.name or "").replace("\n", " ")[:60]
    value = "" if e.secure or e.value in (None, "") else f" value={str(e.value)[:60]!r}"
    return f"{e.role} \"{name}\"{value}"


def _is_number(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t") + '"'


_KEY_ALIASES = {"control": "ctrl", "return": "enter", "esc": "escape", "arrowleft": "left", "arrowright": "right",
                "arrowup": "up", "arrowdown": "down", "meta": "win", "super": "win", "cmd": "win", "del": "delete",
                "pgup": "pageup", "pgdn": "pagedown", "page_up": "pageup", "page_down": "pagedown", " ": "space"}


def _keys_arg(args: dict) -> list[Any]:
    """The keys of a key action, whichever way the model wrote them: "key" or "keys", a list or "ctrl+c"."""
    for name in ("keys", "key", "key_combination", "combination"):
        value = args.get(name)
        if isinstance(value, (list, tuple)):
            return [k for k in value if k]
        if isinstance(value, str) and value.strip():
            text = value.strip()
            return [p for p in text.split("+") if p.strip()] if "+" in text.strip("+") else [text]
    return []


def _key_name(key: Any) -> str:
    k = str(key).strip()
    low = k.lower().replace(" ", "") or " "
    return _KEY_ALIASES.get(low, low)


def model_checker(make_provider: Callable[[str], Any], spec: str, effort: str = "low", *,
                  usage: Usage | None = None) -> Checker:
    """The done-check: the same yes / no / unsure question ``check`` asks, before and after the job."""
    from .live.base import close_stream
    from .live.prompt import check_messages, parse_check

    async def check(job: str, before: Shot, now: Shot, state: str) -> tuple[str, str]:
        question = (f"The user asked: {job!r}. Comparing BEFORE (when the job started) with NOW, is this job "
                    "completely done as asked? Judge only what you see.")
        messages = check_messages(question, _jpeg(now), state=state, before=_jpeg(before))
        provider = make_provider(spec)
        reply = ""
        try:
            stream = provider.stream(messages, max_tokens=160, effort=effort)
            try:
                async for delta in stream:
                    reply += delta
                    if len(reply) > 800:
                        break
            finally:
                await close_stream(stream)
        finally:
            spent = getattr(provider, "last_usage", None)
            if usage is not None and isinstance(spent, Usage):
                usage.add(spent)
            try:
                await provider.aclose()
            except Exception:
                pass
        return parse_check(reply)

    return check


def _jpeg(shot: Shot) -> bytes:
    buf = io.BytesIO()
    shot.image.save(buf, "JPEG", quality=88)
    return buf.getvalue()
