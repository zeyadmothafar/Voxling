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
   carry on; if it still cannot, the worker says so plainly. The decision model
   is asked first and only its very sure "yes" counts; the slower model has the
   last word on everything else (``model_checker``).
6. **Keeps the conversation informed** with short progress lines (``progress``).
7. **Asks once for one action** (``core.consent``): the model's question, the safety gate's and the app's own
   "are you sure?" about the same deletion are one question, which names what will go.
8. **Gets out of a wrong state by itself.** After every step it compares the window with what was there: a click
   that turned a title into a text box is taken back with Escape before anything is typed, the model hears what came
   up (a menu, a dialog, another window), and the rest of a reply is dropped when the screen is no longer the one it
   was planned on.
9. **Takes the plain steps quickly** (``brain.fast_press``). The screen model needs 3 to 6 s to choose a step. So the
   decision model is asked first which listed control comes next. Only when it is sure, and the control has one exact
   press, is that press made, through the same gate as any other. Every other step is the screen model's, and so is
   the one after a quick press that did not do what that control does. A job the decision model calls finished is
   checked by the slower model, never by itself.
10. **Types so that it sticks** (``brain.typed``). After text goes into a text box the page gets a moment, and then
    Voxling looks at what it did with the text: a suggestion that is the text itself is picked at once, the Enter the
    model asked for is pressed only then (not together with the text, before the page has offered anything), and the
    steps so far say what the box holds and whether the page took it. A box that takes no value directly is typed
    into with the keyboard without another reply of the model. The same text never goes into the same box again
    while it is still there or once it is in, and a run of steps done twice on the same screen is not done a third
    time: the model is told to go another way, and the job ends plainly when it does not.

Nothing here logs what is on the screen, what is typed, or the job's words.
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import math
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..core import consent, features, service, spending
from ..core.commands import describe, parse_line
from ..core.safety import label_risk
from ..core.text import N_
from ..core.types import (ActionResult, Command, Element, ElementTable, Frame, ProviderError, Usage, WindowInfo,
                          one_line)
from .computer_use import (CONTROL, CONTROL_ACTIONS, FINISH, ZOOM, Action, ComputerUseError, Picture, Turn,
                           request_text)
from ..win.handback import give_back, keeper_of
from .executor import UNCHECKED, TurnContext
from . import keypad, page_view
from .stall import look, within
from .providers.base import error_kind
from .fast_press import Pick, Presser, describe as describe_option, leave_to_model, measured, press_for
from .typed import AGAIN, Repeats, Typing, came_up, fold, offered

log = logging.getLogger("voxling.worker")

MAX_TURNS = 24  # model turns in one job
MAX_SECONDS = 240.0
MAX_EDGE = 1600  # longest side of the window picture the model gets
MAX_REJECTED = 2  # "done" claims the check turned down before the job ends as not done
CONTROLS_S = 2.5  # reading the window's controls: not read by then, the picture has to do
LOOK_S = 5.0  # one picture of the window (the check for password fields and the reading of its text included)...
LOOKS = 2  # ...and this many tries: the second goes another way when the first hangs in the GPU (``win.capture``)
WINDOW_S = 2.0  # asking Windows which window is in front, and on which display
MODEL_S = 30.0  # a reply of the screen model takes 3 to 6 s; none by then: asked once more, on a new connection
MODEL_LOCAL_S = 120.0  # ... of a model on this PC
SETTLE_S = 0.35  # after an action: at most this long for the window to react and settle...
LATE_S = 2.0  # a press that changed nothing yet gets this long before it counts as one that did nothing: in the real
# Teams a form went 1.0 to 2.1 s after its Save (25 Dec 2026)
BIG_SHARE = 0.15  # a "button" that takes this share of the window is a drawing: where it is pressed matters
SETTLE_QUIET_S = 0.08  # ...and done sooner, once it changed and then stayed still this long
PROGRESS_EVERY_S = 6.0
ZOOM_SIZE = 0.3  # a zoom shows this share of the window's width and height, enlarged
DRAG_STEP_PX = 14
DRAG_PAUSE_S = 0.016
DRAG_SLOW_SHARE = 0.2  # the last part of a drag goes slower, like a hand landing
CONTROLS_LISTED = 40
MORE_LISTED = 40  # ... and of those past them, for the screen model only: a calculator has 58, and its "=" came last (27 Dec 2026)
SNAPSHOT_LIMIT = 160
GRID = 12  # more controls than this of one kind and size are a grid (a small month's days, a palette): listed last
NEW_LISTED = 8  # controls that came up with a step, told to the model
CHANGE_THRESHOLD = 28  # per-channel difference that counts as changed
STALE_NOTE = 3  # turns in a row that changed nothing: the model is told to try another way
STALE_END = 5  # ... and then the job ends as not done, rather than burning time and money
STEPS_A_REPLY = 8  # steps of one reply that are carried out, each after a look at the screen
OFFER_S = 1.2  # after text went into a box: at most this long for the page to react (its suggestions come late)...
OFFER_QUIET_S = 0.45  # ...and done once the window has held still this long
CIRCLES_END = 2  # steps kept from going round once more before the job ends as not done
FOCUS_S = 0.5  # after a click into a text box: at most this long for the keyboard to be seen in it
KEYS_ELSEWHERE = ("Not pressed: the keyboard is not in that control any more. Look at the window as it is now.")
SEARCHED_S = 4.0  # after a site's search was sent: at most this long for the page's address to be the results'
FULL_TEXT_S = 1.5  # at most this long to read all of a long box (a look keeps its first 200 characters)

STOPPED = N_("Stopped.")
POINTER_QUESTION = N_("Use the mouse and keyboard for this job")  # tr: a question's title: may Voxling use the real mouse and keyboard for a whole job on the screen


@dataclass
class Shot:
    """The window in front, at full resolution."""

    frame: Frame  # region = the window's rect in screen px; width/height = picture px
    png: bytes = field(repr=False)  # (asyncio prints what a task gave: that must not pack it)
    window: WindowInfo | None
    table: ElementTable | None = None
    image: Any = None  # PIL image (RGB) of the picture
    focus: Element | None = None  # what the keyboard would type into, also when the table does not list it
    page: Any = None  # the web page the window shows, read from the page itself (``page_view.PageLook``); None: no page
    zoom: float = 1.0  # picture px for one px at 100% display scaling (a box 32 px high is 64 at 200%)

    def __post_init__(self) -> None:
        if not self.png and self.image is not None:
            del self.png  # packed when it is first asked for (``__getattr__``): a quick step never needs it

    def __getattr__(self, name: str) -> Any:
        if name != "png":
            raise AttributeError(name)
        self.png = _png(self.image)
        return self.png

    def picture(self, caption: str = "") -> Picture:
        return Picture(self.png, self.frame.width, self.frame.height, caption, self.image)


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
    settled: tuple[str, str] | None = None  # (skill, its step in words): a skill's step that this job got done
    settles: dict[str, str] | None = None  # the same for the check at the end: that skill, and its event's name and start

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
_CLICKS = frozenset({"click", "double_click", "triple_click", "right_click", "middle_click"})
_PICKS = frozenset({"invoke", "select", "toggle", "expand", "collapse"})  # control actions that stand for a click
_FIELDS = frozenset({"field", "combobox"})
_OFFERED = frozenset({"row", "menuitem"})  # what a box's list of suggestions is made of
_DIALOG_ROLES = frozenset({"button", "link", "menuitem"})
# The job, or the step's own words, ask for a text to be changed: a title that turns into a text box is meant then.
_RENAMES = re.compile(
    r"\brenam|\bretitl|\b(?:edit|chang|set|fix|correct|translat|typ|writ|replac)\w*\b.{0,60}\b(?:titles?|names?|text|labels?|"
    r"captions?|headings?|words?)\b|\bcall it\b|"
    r"غي[ّ]?ر.{0,40}(?:اسم|عنوان|نص)|(?:اعد|أعد|إعادة|اعادة) تسمية|سم[ّ]?ه[اه]?\b|"
    r"\bcambi\w*.{0,40}(?:nombre|t[ií]tulo|texto)|\brenombr|"
    r"\b(?:chang|modifi)\w*.{0,40}(?:nom|titre|texte)|\brenomm|"
    r"\b(?:wijzig|verander|pas)\w*.{0,40}(?:naam|titel|tekst)|\bhernoem", re.I)


# --------------------------------------------------------------------------- the worker


# Words of a job that name no thing on the screen: a control is not listed first for holding one.
_PLAIN_WORDS = frozenset(
    "the and for with from this that then there into onto your you its app window click press open button please make "
    "sure delete remove calendar outlook teams microsoft event today tomorrow".split())

Progress = Callable[[str], Any]
Checker = Callable[[str, Shot, Shot, str], Awaitable[tuple[str, str]]]


class ScreenWorker:
    # A worker that is made by hand (``__new__``, a test's or a tool's own) has no page reader and knows no job:
    # every step then goes exactly as it did before web pages were read. Never a crash for want of one.
    pages: Any = None
    _job_words: frozenset[str] = frozenset()

    def __init__(self, *, executor: Any, capture: Any, elements: Any, shell: Any, settings: Any, events: Any,
                 client: Any, checker: Checker | None = None, progress: Progress | None = None,
                 should_stop: Callable[[], bool] | None = None, max_turns: int = MAX_TURNS,
                 max_seconds: float = MAX_SECONDS, clock: Callable[[], float] = time.monotonic,
                 decider: Callable[[], Any] | None = None, pages: Any = None) -> None:
        self.executor = executor
        self.pages = pages  # reads the web page of a browser window (``page_view.Pages``); None: the picture alone
        self.capture = capture
        self.elements = elements
        self.shell = shell
        self.settings = settings
        self.events = events
        self.client = client
        self.checker = checker
        self.presser = Presser(decider) if decider is not None else None  # the quick step (``fast_press``)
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
        self.consent = consent.Consent(clock=clock)  # the user's one yes for one action, in this job
        self.renaming = False  # the job itself asks for a text to be changed
        self.stray: tuple | None = None  # a text box that opened by accident and is still there (``_field_key``)
        self._fresh: frozenset[tuple[str, str]] = frozenset()  # controls that came up with the last step
        self._new_here: frozenset[tuple] = frozenset()  # the same, a second "Delete" at another place too
        self._job_words: frozenset[str] = frozenset()
        self._pressed: set[tuple] = set()  # (what the window showed, the control) of every quick press in this job
        self._last_press: tuple | None = None  # the control the last step pressed, whoever chose it
        self._no_use: set[tuple] = set()  # controls whose press changed nothing in this job, whoever chose it
        self._drawn: set[tuple] = set()  # surfaces an app draws on: only a real click says where
        self._model_next = False  # a quick press did not do what was expected: the screen model takes the next step
        self._hidden: frozenset[str] = frozenset()  # ids in the last list whose control is scrolled out of view
        self._scrolling = False  # the last step was a scroll: something is being looked for
        self._no_beyond = False  # this window does not say what it has out of view
        self._cold = 0  # times in a row the decision model named no control
        self._quick_row = 0  # quick presses in a row
        self._done_asked = False  # its "finished" was looked at once and was not so
        self.typing = Typing()  # what went into which text box in this job, and what the page did with it
        self.repeats = Repeats()  # the steps so far, to tell a job that goes round in a circle
        self._circles = 0  # steps that were not done because they would have been the same again
        self._rest: tuple | None = None  # steps of a reply that wait for a line of a list to be picked
        self.turns = 0  # replies asked for so far (also when the job is stopped from outside)
        self.spent: Counter = Counter()  # seconds by what they went into: model, quick, look, settle, check, act
        self.counts: Counter = Counter()  # steps by who chose them: model, quick; and the replies asked for
        self.timeline: list[tuple[str, float, str]] = []  # every wait of the job in order: (what, seconds, how it went)
        self._quick_how = ""  # how the last quick step went, in a word (for that list)
        # What each step of this job changed on a web page, as the page itself tells it ("": nothing it tells; None:
        # no plain press or scroll on a page, so only a look at the picture can say what came of it).
        self._effects: list[str | None] = []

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
        with self._timed("look"):
            return await self._shoot(window, table)

    async def _shoot(self, window: WindowInfo | None, table: bool) -> Shot:
        try:
            win, display = await look(self._where, window, limit_s=WINDOW_S, name="window")
        except TimeoutError as exc:
            raise NoLook("Windows did not say in time which window is in front") from exc
        grab_image = getattr(self.capture, "grab_image", None)
        if display is not None and callable(grab_image):
            shot = await self._shoot_pixels(grab_image, display, win, table)
            if shot is not None:
                return shot
        edge = max(display.width, display.height) if display is not None else 4096
        shot = await self._picture(self._take, display, win, edge)
        if table and self.elements is not None:
            shot.table = await self._snapshot(shot.frame, win)
            shot.focus = await self._focus(shot.frame, win, shot.table)
        if table:
            shot.page = await self._page(shot.frame, win)
        return shot

    def _where(self, window: WindowInfo | None) -> tuple[WindowInfo | None, Any]:
        """The window in front (or ``window``) and the display it is on."""
        win = window or self._window()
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
        return win, display

    async def _picture(self, take: Callable[..., Any], *args: Any) -> Any:
        """``take(*args)``, which copies the screen and makes the picture of it: off the loop, each try with a limit."""
        for left in range(LOOKS - 1, -1, -1):
            try:
                return await look(take, *args, limit_s=LOOK_S, name="picture")
            except TimeoutError as exc:
                log.warning("screen job: %s%s", exc, "; once more" if left else "")
                if not left:
                    raise NoLook("Windows gave no picture of it in time") from exc
        raise AssertionError("unreachable")

    def _take(self, display: Any, win: WindowInfo | None, edge: int) -> Shot:
        """The window's picture from a JPEG of the display (a capture that gives no pixels). On a thread."""
        from PIL import Image

        full = self.capture.grab(display, max_edge=edge, quality=92)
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
        return Shot(frame=frame, png=b"", window=win, image=crop, zoom=_zoom_of(display, frame))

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
        reading = paging = None
        if table and self.elements is not None:  # the controls are read while the screen is captured
            reading = asyncio.ensure_future(self._snapshot(frame, win))
        if table and getattr(self, "pages", None) is not None:  # ... and so is the web page a browser window shows
            paging = asyncio.ensure_future(self._page(frame, win))

        def take() -> Shot | None:  # on a thread: the crop and the resize take a moment on a big screen
            full = grab_image(display)
            if full is None or getattr(full, "image", None) is None or tuple(full.region) != tuple(display.rect):
                return None
            crop = full.image.crop((x0 - rx, y0 - ry, x1 - rx, y1 - ry))
            if crop.size != size:
                crop = crop.resize(size, Image.LANCZOS)
            made = replace(frame, seq=full.seq, t=full.t)
            return Shot(frame=made, png=b"", window=win, image=crop, zoom=_zoom_of(display, made))

        shot = None
        try:
            shot = await self._picture(take)
        finally:
            if shot is None:
                for task in (reading, paging):
                    if task is not None:
                        task.cancel()
        if shot is None:
            return None
        frame = shot.frame
        if reading is not None:
            got = await reading
            shot.table = replace(got, frame_seq=frame.seq) if got is not None else None
            shot.focus = await self._focus(frame, win, shot.table)
        if paging is not None:
            shot.page = await paging
        return shot

    async def _page(self, frame: Frame, win: WindowInfo | None) -> Any:
        """The web page this window shows, read from the page itself; None when it is no browser's window, shows no
        page that can be read, or did not answer in time (the job then goes by the picture, as it always did)."""
        if self.pages is None or win is None:
            return None
        try:
            return await look(self.pages.look, frame, win, limit_s=page_view.PAGE_S, name="page")
        except Exception:  # noqa: BLE001 - not read: the picture and the window's own list have to do
            return None

    async def _snapshot(self, frame: Frame, win: WindowInfo | None) -> ElementTable | None:
        try:
            return await look(self.elements.snapshot, frame, win.hwnd if win is not None else None,
                              limit=SNAPSHOT_LIMIT, limit_s=CONTROLS_S, name="controls")
        except Exception:
            return None

    async def _focus(self, frame: Frame, win: WindowInfo | None, table: ElementTable | None) -> Element | None:
        """The control with the keyboard focus. A text box inside a button (a title being renamed in place) is not
        in the table, so it is asked for by itself."""
        found = next((e for e in (table.elements if table is not None else ()) if e.focused), None)
        ask = getattr(self.elements, "focused_element", None)
        if (found is not None and found.role in _FIELDS) or ask is None or win is None:
            return found
        try:
            own = await look(ask, frame, win.hwnd, limit_s=1.0, name="focus")
        except Exception:  # noqa: BLE001 - not known
            return found
        return own if own is not None else found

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
        return self._lines(shot, self._rows(shot)[:CONTROLS_LISTED])

    def _rows(self, shot: Shot) -> list[Element]:
        """The window's controls that a step can be about, those that matter most first."""
        table = shot.table
        if table is None:
            return []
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
        alike = Counter((e.role, e.rect[2], e.rect[3]) for e in rows if e.role in ("button", "cell"))

        def order(e: Element) -> tuple:
            rank = self._rank(e)
            if rank and alike[(e.role, e.rect[2], e.rect[3])] > GRID:
                rank = 9
            return rank, _ROLE_ORDER.get(e.role, 6), e.rect[1], e.rect[0]

        return sorted(rows, key=order)

    def _lines(self, shot: Shot, rows: list[Element]) -> tuple[str, dict[str, Element]]:
        lines, ids = [], {}
        for e in rows:
            cid = f"c{e.n}"
            ids[cid] = e
            name = one_line(e.name)[:60]
            value = f" value={str(e.value)[:40]!r}" if e.value not in (None, "") else ""
            acts = sorted(set(e.actions) & _USEFUL)
            if "expand" in acts:
                acts.append("collapse")
            cx, cy = e.center
            value += " (has the focus)" if e.focused else ""
            lines.append(f'{cid} {e.role} "{name}"{value} at {self._coords(shot, cx, cy)} [{", ".join(acts) or "-"}]')
        return "\n".join(lines), ids

    def _rank(self, e: Element) -> int:
        """Which controls come first when a window has more than are listed: what the job names, what the last step
        brought up, the commands a job ends with (Delete, Send, Save), then the rest by kind."""
        if e.focused or (e.role, consent.fold(e.name)) in self._fresh:
            return 0
        words = set(re.findall(r"\w{3,}", consent.fold(e.name)))
        if words & self._job_words:
            return 0
        return 1 if e.role in ("button", "link", "menuitem") and consent.is_command(e.name) else 2

    # ------------------------------------------------------------ the quick step

    def begin_job(self, job: str) -> None:
        """What the job's own words say about the window's controls, before the first step."""
        self.renaming = bool(_RENAMES.search(job))
        self._job_words = frozenset(w for w in re.findall(r"\w{3,}", consent.fold(job)) if w not in _PLAIN_WORDS)

    def options(self, shot: Shot, ids: dict[str, Element]) -> dict[str, str]:
        """The listed controls that one exact press works, as the decision model's options."""
        out = {}
        for cid, e in ids.items():
            if self._press_of(shot, e):
                out[cid] = describe_option(e, self._coords(shot, *e.center), new=_press_key(e) in self._new_here)
        return out

    def _press_of(self, shot: Shot, e: Element) -> str:
        """The one press for a control, as the quick step may make it. On a web page a button that also says it
        opens something is ONE button (a menu's, a panel's), not the two halves of a split button: pressing it is
        the press. A thing of the page's own list says no press at all, and is pressed by a click."""
        act = press_for(e)
        page = getattr(shot, "page", None)
        if act or page is None or e.secure or not e.enabled:
            return act
        if e.n in page.own:
            return "invoke" if e.role in _PAGE_QUICK else ""
        if e.role in ("button", "link", "menuitem") and "invoke" in e.actions and page.item(e) is not None:
            return "invoke"
        return ""

    def _page_named(self, shot: Shot, ids: dict[str, Element]) -> tuple[dict[str, Element], set[str]]:
        """The things of the web page that the job names and the window's own list leaves out (that list is
        short, and a page is long), for the quick step: (id -> thing, the ids that are out of view). In view: what
        shares a word with the job; out of view: only what the job names whole, which the page has once
        (``page_view.chosen``). So a job that names a control of the page is a choice the decision model can make."""
        page = getattr(shot, "page", None)
        if page is None or not self._job_words:
            return {}, set()
        listed = {_press_key(e) for e in ids.values()}
        found: dict[str, Element] = {}
        hidden: set[str] = set()
        for e in page_view.chosen(page, self._job_words, lambda e: _press_key(e) in listed, limit=PAGE_QUICK * 6):
            whole = page_view.names(self._job_words, e.name)
            if not whole and not page_view._words(e.name) & self._job_words:
                break  # from here on: what the job does not name
            shown = page.shown(e)
            if e.role not in _PAGE_QUICK or not (whole or shown):
                continue
            pid = f"p{len(found) + 1}"
            found[pid] = e
            if not shown:
                hidden.add(pid)
            if len(found) >= PAGE_QUICK:
                break
        return found, hidden

    def _page_option(self, shot: Shot, e: Element, hidden: bool) -> str:
        if not hidden:
            return describe_option(e, self._coords(shot, *e.center), new=False)
        name = " ".join((e.name or "").replace('"', "'").split())[:80]
        return (f'{e.role} "{name}", further {"up" if shot.page.where(e) == "above" else "down"} the page than the '
                "picture shows (Voxling scrolls to it)")

    def _quick_now(self, stale: int, zoomed: bool) -> bool:
        """May the decision model name this step? Not while the button is held or something went another way than
        meant, and not again and again in a job it has no press for (unless something new came up)."""
        if self.presser is None or self._model_next or stale or zoomed or self.hand.down or self.stray is not None:
            return False
        if self.presser.failed >= QUICK_FAILS or self._quick_row >= QUICK_ROW or (self._cold >= QUICK_COLD and not self._fresh):
            return False
        return self.presser.backend() is not None

    async def _quick(self, job: str, history: list[str], shot: Shot, ids: dict[str, Element], note: str) -> Turn | None:
        """The next step from the decision model, or None: the screen model takes it. (``_quick_how`` says in a
        word how it went.) A thing of a web page that it chose is put into ``ids`` under its own id."""
        options = self.options(shot, ids)
        acts = {cid: self._press_of(shot, ids[cid]) for cid in options}
        more, hidden = self._page_named(shot, ids)
        for pid, e in more.items():
            options[pid], acts[pid] = self._page_option(shot, e, pid in hidden), "invoke"
        self._quick_how = "nothing to choose from"
        if not options:
            return None
        pick: Pick = await self.presser.pick(job, history, {**ids, **more}, options, shot.image, note, acts)  # type: ignore[union-attr]
        self._quick_how = pick.why or ("press" if pick.element is not None else "")
        if pick.element is not None and not pick.done and leave_to_model(pick.element, self._asks_on_page(shot, pick.element)):
            self._cold += 1  # a press that is asked about on a web page: never the quick step's own
            self._quick_how = "a press that is asked about"
            return None
        if pick.element is not None and not pick.done:
            key, now = _press_key(pick.element), (_shows(shot), _press_key(pick.element))
            if key == self._last_press or key in self._no_use or now in self._pressed or self._one_of_many(pick.element, shot):
                self._cold += 1  # that led nowhere, or round in a circle, or its name does not say which one it is
                self._quick_how = "one of several of that name" if self._one_of_many(pick.element, shot) else \
                    "a press that led nowhere before"
                return None
            self._cold = 0
            self._quick_row += 1
            self._pressed.add(now)
            if pick.cid in more:
                ids[pick.cid] = more[pick.cid]
                self._hidden = (self._hidden - set(more)) | (hidden & {pick.cid})
                self._quick_how = "press, from the page's own list" + (", out of view" if pick.cid in hidden else "")
            return Turn(actions=[Action(CONTROL, {"id": pick.cid, "action": pick.action}, by=QUICK)])
        self._cold += 1
        if pick.done and pick.why == "other" and history and not self._done_asked:
            self._done_asked = True
            self._quick_how = "finished"
            return Turn(actions=[Action(FINISH, {"success": True}, by=QUICK)])
        return None

    def _sum(self, job: str, shot: Shot, ids: dict[str, Element]) -> Turn | None:
        """The first turn of a job that is one sum on a calculator (``keypad``): its keys, then the look at the result.
        None: a model takes the step. A longer sum is the screen model's from the start, which names all its keys in one
        reply; the decision model needs a second or more for each."""
        elements = _elements(shot)
        what = keypad.the_sum(job)
        keys = keypad.presses(what, elements) if what is not None else []
        if not keys:
            if len(re.findall(r"\d+", job)) > 1 and keypad.has_keys(elements):
                self._model_next = True
            return None
        ids.update({f"c{e.n}": e for e in keys})
        log.info("screen job: a sum on the window's keys, %d presses", len(keys))
        return Turn(actions=[*(Action(CONTROL, {"id": f"c{e.n}", "action": "invoke"}, by=KEYS) for e in keys),
                             Action(FINISH, {"success": True, "sum": what}, by=KEYS)])

    async def _site_search(self, job: str, shot: Shot, history: list[str]) -> tuple[WorkerOutcome | None, Shot]:
        """"Search this site for X" as ONE flow, with no screen model: the page's own search box (found by what it
        is: a field whose label is wholly search words), the words put into it ONCE and read back from the page,
        sent with Enter (or the search's own button), and the end read from the page's address.

        A real page may put another element in the box's place the moment it takes the words (a box that grows a
        list of suggestions): the press then reports a failure although the words landed. So the box is found
        again by what it is and where it stands and READ, and nothing is typed a second time into a box that holds
        the words (31 Dec 2026: 47 s, four replies of the screen model and two questions for one search).

        Every step goes through the same checks as a model's step (``do``): the gate, its questions, the modes.
        Returns the job's end when the page shows the results, else None with the look to go on from: whatever
        this cannot do, or cannot see done, is the models' as before, and they are told what was done."""
        if not features.WEB_SITE_SEARCH_FLOW:
            return None, shot  # switched off in this release (``core.features``): the models do the search
        page = getattr(shot, "page", None)
        if page is None or self.pages is None:
            return None, shot
        # (Whether the job is more than one search is ``search_words``'s to say, by the job's own language: the
        # Dutch "en" is "in" in Spanish, and stopped every Spanish search here.)
        was, was_title = page_view.address(page), (shot.window.title if shot.window is not None else "") or ""
        text = page_view.search_words(job, was) if was else ""
        boxes = page_view.search_boxes(page) if text else []
        if len(boxes) != 1:
            return None, shot
        box = boxes[0]
        try:
            judged = await asyncio.to_thread(self.pages.judge, page, box, text, True, self._job_words)
        except Exception:  # noqa: BLE001 - not judged: the models' job, with every check they have
            return None, shot
        if judged.secret or judged.cls != "search":
            return None, shot
        log.info("screen job: a search of the site's own, as one flow")

        def told(what: str) -> tuple[None, Shot]:
            history.append(f"{len(history) + 1}. (Voxling did this itself: {what} Look at the window as it is now, "
                           "and go on from there; do not type the words a second time into a box that holds them.)")
            self._effects.append(None)
            self._model_next = True
            return None, shot

        async def step(a: Action, e: Element) -> ActionResult:
            self.consent.begin()
            with self._timed("act"):
                r, _extra = await self.do(a, shot, {"p1": e})
            self.counts["keys"] += 1
            return r

        async def held() -> str | None:
            """What the box holds now, read from the page (None: not told), after a new look at the window."""
            nonlocal shot, page, box
            shot = await self.shoot()
            page = getattr(shot, "page", None)
            box = page_view.search_box_again(page, box) if page is not None else None
            raw = page.own.get(box.n) if box is not None else None
            if raw is None:
                return None
            try:
                value = await asyncio.wait_for(asyncio.to_thread(self.pages.hands.value, raw), page_view.PAGE_S)
            except Exception:  # noqa: BLE001 - not told
                return None
            return None if value is None else str(value)

        wanted = consent.fold(text)
        put = Action(CONTROL, {"id": "p1", "action": "set_value", "value": text}, by=KEYS)
        result = await step(put, _listed(shot, page, box))
        if result.error in _ENDS:
            return self._over(result, 1), shot
        now = await held()
        if box is None:
            return told(f'it put "{text}" into the site\'s search box, and cannot find that box any more.')
        if now is not None and consent.fold(now) != wanted:
            # Once more, into the box as it is now; never a third time.
            result = await step(put, _listed(shot, page, box))
            if result.error in _ENDS:
                return self._over(result, 1), shot
            now = await held()
            if box is None or (now is not None and consent.fold(now) != wanted):
                return told(f'it tried twice to put "{text}" into the site\'s search box, which now holds '
                            f"{(now or '')[:60]!r}.")
        if now is None and not result.ok:
            return told(f'it tried to put "{text}" into the site\'s search box, and cannot read what the box holds.')
        # Sent: Enter where the keyboard is in the box (as a person would), else the search's own button.
        el = _listed(shot, page, box)
        sent_at = time.monotonic()
        if await self._keyboard_in(shot, el, most=min(FOCUS_S, 0.3)):
            self.consent.begin()
            with self._timed("act"):
                result = await self.run_command("press enter", shot)
            self.actions += 1
            self.counts["keys"] += 1
            how = "pressed Enter"
        else:
            button = page_view.search_button(page, box, self.pages.hands)
            if button is None:
                return told(f'it put "{text}" into the site\'s search box. It is not sent yet: the keyboard is not in '
                            "the box, and Voxling found no search button beside it.")
            result = await step(Action(CONTROL, {"id": "p1", "action": "invoke"}, by=KEYS), _listed(shot, page, button))
            how = f'pressed "{_short(button.name)}"'
        if result.error in _ENDS:
            return self._over(result, 1), shot
        if not result.ok and not result.sent:
            return told(f'it put "{text}" into the site\'s search box; sending it did not work '
                        f"({result.detail or result.error}).")
        # The end, from the page itself: its address is the results' (no model has to look at pictures for that).
        end = time.monotonic() + SEARCHED_S
        while True:
            await self._settle(shot, sent_at)
            shot = await self.shoot()
            page = getattr(shot, "page", None)
            title = (shot.window.title if shot.window is not None else "") or ""
            if page is not None and page_view.went_to_results(
                    was, page_view.address(page), title, text, was_title,
                    secure=int(getattr(page.live, "secure", 0) or 0) > 0):
                self._spend("check", 0.0, "the page shows it")
                self.counts["page_checks"] += 1
                self.progress("Done, and checked on the screen.", force=True)
                return WorkerOutcome(state="done", turns=1, checked="yes", summary=(
                    f'Searched the site for "{text}": the window now says "{one_line(title)[:120]}".')), shot
            if self.stopping() or time.monotonic() >= end:
                break
            sent_at = time.monotonic()
        return told(f'it put "{text}" into the site\'s search box and {how}. The page\'s address does not show '
                    "the results of that search (yet).")

    def _one_of_many(self, e: Element, shot: Shot) -> bool:
        """Do other controls of the window have this one's name (the "Remove" of every row)? Not when this one alone
        came up with the last step: the "Delete" of the question about it, over the page's own."""
        name = consent.fold(e.name)
        page = getattr(shot, "page", None)
        if page is not None and e.n in page.own:  # a thing of the page's own list: by that list
            return sum(1 for o in page.items if o.role == e.role and consent.fold(o.name) == name) > 1
        same = [_press_key(o) for o in (shot.table.elements if shot.table is not None else ())
                if o.role == e.role and consent.fold(o.name) == name]
        return len(same) > 1 and [k for k in same if k in self._new_here] != [_press_key(e)]

    def _step_text(self, a: Action, seen: Element | None) -> str:
        """A step in the list of steps so far. A control's id is good for one look only, so its name goes with it."""
        name = " ".join((seen.name or "").replace('"', "'").split())[:60] if a.name == CONTROL and seen is not None else ""
        return f"{a.name}({_short_args(a)})" + (f' on {seen.role} "{name}"' if name else "")  # type: ignore[union-attr]

    def step_line(self, a: Action, seen: Element, shot: Shot, new: Shot) -> str:
        """A step that worked, as the list of steps so far tells it (the benchmark's labelled set uses it too)."""
        return f"{self._step_text(a, seen)} -> done; {self._change(shot, new, changed_box(shot.image, new.image))}"

    def _change(self, shot: Shot, new: Shot, box: Any, *, stray: bool = False) -> str:
        """What a step changed, for the list of steps so far."""
        if box is None:
            change = "nothing on the screen changed."
        elif new.window is not None and shot.window is not None and new.window.hwnd != shot.window.hwnd:
            change = f'another window is now in front: "{one_line(new.window.title)[:60]}".'
        else:
            change = (f"the window changed between {self._coords(new, box[0], box[1])} and "
                      f"{self._coords(new, box[2], box[3])}.")
        came = self._came_up(shot, new)
        if came and not stray:
            change += " New on it: " + ", ".join(
                f'{e.role} "{" ".join(e.name.split())[:50]}"' + (" (has the focus)" if e.focused else "")
                for e in came[:NEW_LISTED]).replace("\n", " ") + "."
        return change

    def _ctx(self, shot: Shot) -> TurnContext:
        ctx = TurnContext(mode=self.settings.mode, frame=shot.frame, table=shot.table, window=shot.window,
                          recent_text=self.recent_text, should_stop=self.stopping)
        ctx.drive_ok = self.pointer_ok
        ctx.consent = self.consent
        return ctx

    async def run_command(self, line: str, shot: Shot, over: bool = False) -> ActionResult:
        """One command line through the executor (the safety gate, the kill switch, the mode). ``over``: the text
        of this line replaces what the field holds (it was selected just before)."""
        if self.stopping():
            return ActionResult(False, error="cancelled", detail=STOPPED)
        cmd = parse_line(line)
        ctx = self._ctx(shot)
        ctx.over = over
        if not self.pointer_ok and ctx.mode == "background":
            # Prefer no mouse: the executor tries UI Automation first, and only a step that truly needs the real
            # mouse or keyboard asks, once for the whole job, with the job's own question.
            ctx.drive_label = POINTER_QUESTION
        result = await self.executor.run(cmd, ctx)
        if ctx.drive_granted:
            self.pointer_ok = True
        self.recent_text = ctx.recent_text
        return result

    def _target(self, a: Action, shot: Shot, ids: dict[str, Element]) -> tuple[Element | None, tuple[int, int] | None]:
        """What an action lands on: (the control there, its place in the picture); (None, None) for keys and text."""
        if a.name == CONTROL:
            element = ids.get(_control_id(a))
            return element, None
        x, y = a.args.get("x", a.args.get("start_x")), a.args.get("y", a.args.get("start_y"))
        if x is None and a.args.get("path"):
            x, y = a.args["path"][0]
        if x is None or y is None:
            return None, None
        try:
            px, py = self.hand._pt(shot, x, y)
        except (TypeError, ValueError):
            return None, None
        return (shot.table.at(px, py) if shot.table is not None else None), (px, py)

    @staticmethod
    def _kind(a: Action, seen: Element | None) -> str:
        """The kind of risk a step the model wants allowed is about, as the safety gate names it."""
        kinds = [label_risk(seen.name, seen.role) if seen is not None else "", label_risk(a.intent),
                 label_risk(a.confirm)]
        found = [k for k in kinds if k]
        others = [k for k in found if k != "delete"]
        if others:  # a deletion that tells other people, or a payment: a yes to a deletion alone does not cover it
            return others[0]
        if found or _DELETING.search(f"{a.intent} {a.confirm}") or (
                a.name in _KEY_ACTIONS and "delete" in {_key_name(k) for k in _keys_arg(a.args)}):
            return "delete"
        return consent.OTHER

    async def _ask_risk(self, a: Action, shot: Shot, ids: dict[str, Element] | None = None
                        ) -> tuple[bool, ActionResult | None]:
        """The question the computer-use model wants asked before ``a``: (the answer, why the step can't go on as
        it was: the window moved while the question was open). Not asked when the user's yes to this same action
        answered it already (``core.consent``); a yes answers the safety gate's question for the step too."""
        seen, at = self._target(a, shot, ids or {})
        ctx, kind = self._ctx(shot), self._kind(a, seen)
        name, role = (seen.name, seen.role) if seen is not None else ("", "button")
        if self.consent.covers(kind, name, role, around=_names(shot), strict=self.executor.asks_each_time(ctx)):
            return True, None
        cmd = point = None
        if at is not None:
            cmd, point = Command("click", raw=f"click {at[0]} {at[1]}", x=at[0], y=at[1]), shot.frame.to_screen(*at)
        label = a.intent or (describe(Command("click", raw="click", n=seen.n), seen) if seen is not None else a.name)
        if kind in ("pay", "credentials"):
            # Its yes covers the gate's own question for this step, so the card names the step itself, never the model's
            # words for it ("Carry on?"): a page can choose those.
            label = describe(Command("click", raw="click", n=seen.n), seen) if seen is not None else describe(cmd) \
                if cmd is not None else a.name
        title = self.executor._risk_title(ctx, kind, label, seen)
        yes, moved = await self.executor.ask({"kind": "risk", "risk": kind, "title": title, "detail": a.confirm,
                                              "by_model": True, "x": None, "y": None}, cmd, ctx, seen, point)
        if yes:
            self.consent.give(kind, f"{title} {a.confirm}")
        return yes, moved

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
        cid = _control_id(a)
        element = ids.get(cid)
        action = str(a.args.get("action") or "")
        value = str(a.args.get("value") or "")
        if element is None:
            return ActionResult(False, error="no_element", detail=f"There is no control {cid or '(none)'} in the list.")
        if action not in CONTROL_ACTIONS:
            return ActionResult(False, error="bad_command", detail=f"Unknown control action {action}.")
        page = getattr(shot, "page", None)
        if page is not None and self.pages is not None and page.holds(element) and action in (*_PICKS, "set_value"):
            done = await self._on_page(shot, page, element, action, value)
            if done is not None:
                return done
            shot = _with(shot, element)  # (the checks below look the control up in the window's list)
        # The safety gate judges it as the click or typing it stands for, through the executor's own checks
        # (the mode, the copy-only rule, the gate with the same context, the question, the mode again after it,
        # whether the control is still there). The command is built, never parsed from text: any quote or line
        # break in ``value`` stays in ``text``. If judging fails, the step is refused.
        verb = "click" if action in ("invoke", "select", "toggle", "expand", "collapse") else \
            "type" if action == "set_value" else "move"
        if action == "invoke":
            # "open" makes it a double-click, and so does pressing a file's name cell: judged as one.
            value = "open" if value.strip().lower() in ("open", "activate", "double") else ""
            if value or element.role in ("field", "cell"):
                verb = "double"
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
        held = await self._held_by_user(ctx)  # their touch pauses these steps too, though no pointer moves
        if held is not None:
            return held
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
        typed_before = self.recent_text
        if action == "set_value" and value.strip():
            # Filling a field is typing: Enter in a chat asks before it sends this (core/safety.py). Noted before the
            # try, because a field can hold the text even when it reports a failure.
            self.recent_text = f"{self.recent_text}\n{value}" if self.recent_text else value
        result = await asyncio.to_thread(self.elements.act, element, uia, text)
        if action == "set_value" and not result.ok and result.error == "needs_drive" and element.role in _FIELDS:
            # A page's box that keeps its own idea of what it holds: it is typed into, as a person would, without
            # another reply of the model only to say so (24 Dec 2026: each such refusal cost a turn of 4 to 7 s).
            self.recent_text = typed_before  # the executor notes what the keyboard types
            return await self._type_into(shot, element, value)
        return result

    async def _on_page(self, shot: Shot, page: Any, element: Element, action: str, value: str) -> ActionResult | None:
        """A press or a typed value on a web page, the way that works on a real page: a real click at the control's
        middle, after the page itself said that this control is what is at that point (a banner or a box may lie
        over it); for text, a click into the field, then the keyboard, then a look at what the field holds. The
        click and the keys go through the executor like any step, so its gate, its questions and the modes apply.

        Before that, the page is asked what the press may do. It can only add: a press that itself pays, deletes,
        sends a form that holds something typed, agrees to terms or downloads (``page_view._own_risk``) is asked about here
        whatever the models thought, and a field for a password, a code or a card is not typed into.

        None: this step goes the way it always went (through the app's accessibility): the control is not one of
        the page's own things, or the job runs "in the background" and the user has not allowed the mouse for it."""
        thing = page.item(element)
        typing = action == "set_value"
        if thing is None or (not typing and thing.role not in page_view.CLICKED):
            return None  # not one of the page's own things, or not one that a click presses
        # Judged before anything decides which way the step goes: a press with a word beside it ("open"), and a
        # value set into a list box, go through the app's accessibility, and are asked about and refused all the same.
        with self._timed("look"):
            judged = await asyncio.to_thread(self.pages.judge, page, thing, value if typing else None, True,
                                             self._job_words)
        if judged.secret:
            log.info("screen job: nothing is typed into a field for a secret on a web page")
            return ActionResult(False, error="failed", detail=SECRET_FIELD)
        if typing and thing.role != "field":
            return None  # (a list box takes its value through the app; only a secret is refused here)
        if self._page_asks(judged):
            stop = await self._ask_page(shot, thing, judged)
            if stop is not None:
                return stop
        if (not typing and value.strip()) or (self.settings.mode == "background" and not self.pointer_ok):
            return None
        # The safety gate judges THIS thing (its own name and kind), as it does for any control that is pressed by
        # its number, and asks here. The real click below is judged once more by what the look's list has under
        # the pointer, and on a page that moved since the look that is another control: a "Remove" that slid to
        # where "Edit" stood was clicked with no question (second review, 31 Dec 2026).
        # EVERY question comes before the control is placed and before the page is asked what lies at the point:
        # a banner's button that came to lie over the control while the user read the gate's question took the
        # click, unasked (third review). After the last question nothing waits for a person any more.
        stop = await self._guard_thing(_with(shot, thing), thing, "type" if typing else "click", value if typing else "")
        if stop is not None:
            return stop
        # Where it is NOW, by its own answer: a page moves when a picture above loads, and the user may have taken
        # a while over a question. The same control, never "the one of that name".
        with self._timed("look"):
            at = await asyncio.to_thread(self.pages.place, page, thing)
        if at is None:
            log.info("screen job: a control of a web page is gone since the look; not clicked")
            return ActionResult(False, error="stale_element", detail=GONE)
        if not page_view._same_place(at, thing.screen_rect):
            thing = page.moved(thing, at, shot.frame)
            log.info("screen job: a control of a web page had moved since the look; it was found again")
            if not page.shown(thing):
                return ActionResult(False, error="stale_element", detail=MOVED_AWAY)
        spot = page.point(thing)
        if spot is None:
            log.info("screen job: a control of a web page has another one inside it wherever it could be clicked")
            return ActionResult(False, error="failed", detail=INSIDE)
        with self._timed("look"):
            free = await asyncio.to_thread(self.pages.on_top, page, thing, shot.frame.to_screen(*spot))
        if free is False:
            log.info("screen job: a control of a web page is covered, or the page did not say; not clicked")
            return ActionResult(False, error="failed", detail=COVERED)
        there = _with(shot, thing)
        if typing:
            return await self._type_into(there, thing, value, real=True, at=spot)
        return await self._by_hand(there, *spot)

    async def _guard_thing(self, shot: Shot, thing: Element, verb: str, text: str = "") -> ActionResult | None:
        """The executor's own checks for a step on this very control (the mode, the gate, its question): None = go
        ahead. A check that cannot be made refuses the step."""
        guard = getattr(self.executor, "guard", None)
        if guard is None:
            log.warning("the executor has no guard; a step on a web page was refused")
            return ActionResult(False, error="denied", detail=UNCHECKED)
        probe = Command(verb, raw=f"{verb} #{thing.n}", n=thing.n, text=text)
        try:
            return await guard(probe, self._ctx(shot), thing)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("the safety check for a step on a web page failed; the step was refused")
            return ActionResult(False, error="denied", detail=UNCHECKED)

    async def _ask_page(self, shot: Shot, thing: Element, judged: Any) -> ActionResult | None:
        """The question ``web_safe`` adds before a press on a web page; None: go on (the user said yes, or their yes
        to this same thing a moment ago covers it). Its yes also answers the gate's own question for the step."""
        ctx = self._ctx(shot)
        if self.consent.covers(judged.risk, thing.name, thing.role, around=_names(shot),
                               strict=self.executor.asks_each_time(ctx)):
            return None
        plain = judged.risk == consent.OTHER
        if plain and self._gate_asks(ctx, thing):
            # The safety gate has a question of its own for this press (deleting, in a word this rule has no class
            # for): that one is asked, by the step itself, and not a plainer one in its place.
            return None
        at = thing.center
        cmd, point = Command("click", raw=f"click {at[0]} {at[1]}", x=at[0], y=at[1]), shot.frame.to_screen(*at)
        label = describe(Command("click", raw="click", n=thing.n), thing)
        title = self.executor._risk_title(ctx, judged.risk, label, thing)
        yes, moved = await self.executor.ask({"kind": "risk", "risk": judged.risk, "title": title, "detail": judged.why,
                                              "by_model": False, "x": None, "y": None}, cmd, ctx, thing, point)
        if not yes:
            return ActionResult(False, error="cancelled", detail="You did not allow that step, so the job stopped.")
        if not plain:  # a yes to a plain "click this?" answers no question of the gate's
            self.consent.give(judged.risk, f"{title} {judged.why}")
        return moved

    def _gate_asks(self, ctx: Any, thing: Element) -> bool:
        """Would the safety gate ask (or refuse) a click on this thing by itself?"""
        try:
            verdict = self.executor.gate.check(Command("click", raw=f"click #{thing.n}", n=thing.n), mode=ctx.mode,
                                               element=thing, window=ctx.window, recent_text=ctx.recent_text)
        except Exception:  # noqa: BLE001 - not known: the added question is asked, and the step keeps its own
            return False
        return verdict.decision in ("confirm", "deny")

    async def _ask_at(self, shot: Shot, x: Any, y: Any) -> ActionResult | None:
        """The same added question for a click at a place of the picture that lands on a thing of a web page,
        with whatever button, with or without a key held, and for the place a drag starts at. None: go on
        (nothing of the page that is pressed is there, the press is not one that is asked about, or the user
        said yes)."""
        page = getattr(shot, "page", None)
        if page is None or self.pages is None:
            return None
        at = Hand._pt(shot, x, y)
        thing = page.at(*at)
        if thing is None or thing.role not in page_view.CLICKED:
            return None
        with self._timed("look"):
            judged = await asyncio.to_thread(self.pages.judge, page, thing, None, True, self._job_words)
        asks = self._page_asks(judged)
        if not asks and not self._gate_asks(self._ctx(shot), thing):
            return None
        if asks:
            stop = await self._ask_page(shot, thing, judged)
            if stop is not None:
                return stop
        # The gate's own question for this thing is asked here too, so that no question is open any more when the
        # click is made; then the thing is looked for once more where the click will land.
        stop = await self._guard_thing(_with(shot, thing), thing, "click")
        if stop is not None:
            return stop
        return await self._still_there(shot, page, thing, at)

    async def _still_there(self, shot: Shot, page: Any, thing: Element, at: tuple[int, int]) -> ActionResult | None:
        """After a question about a thing of a web page: is that very thing still where the click will land, with
        nothing over it? None: yes. A page moves and a banner comes up while a person reads a question; the click
        is then not made, and the window is looked at again."""
        with self._timed("look"):
            place = await asyncio.to_thread(self.pages.place, page, thing)
        if place is None:
            return ActionResult(False, error="stale_element", detail=GONE)
        if not page_view._same_place(place, thing.screen_rect):
            return ActionResult(False, error="stale_element", detail=MOVED_AWAY)
        if self.settings.mode == "background" and not self.pointer_ok:
            return None  # (that press goes through the app, to the control itself)
        with self._timed("look"):
            free = await asyncio.to_thread(self.pages.on_top, page, thing, shot.frame.to_screen(*at))
        return ActionResult(False, error="failed", detail=COVERED) if free is False else None

    def _page_asks(self, judged: Any) -> bool:
        """Is this press on a web page asked about by the worker itself? Only where the press itself pays, deletes,
        sends a form that holds something typed, agrees to terms or downloads (``page_view._own_risk``). Those are
        asked about under "Allow everything" too, as everywhere. Whatever the safety gate asks about by its own
        words is asked as before, on top of this (``_guard_thing``)."""
        return bool(judged.asks)

    def _asks_on_page(self, shot: Shot, e: Element) -> bool:
        """Is a press of this control one that a web page's rule asks about (by its own words and kind)?"""
        page = getattr(shot, "page", None)
        if page is None or self.pages is None or not page.holds(e):
            return False
        try:
            judged = self.pages.judge(page, e, deep=False, job_words=self._job_words)
        except Exception:  # noqa: BLE001 - not judged: left to the screen model, which has the gate
            return True
        return bool(judged.asks or judged.careful)

    async def _scroll_page(self, shot: Shot, direction: str, args: dict) -> tuple[ActionResult, str] | None:
        """A scroll of a web page in ONE step, by the page's own scroll position, however far it goes (the wheel
        takes a step for every few lines, and a look after each). None: this scroll is the wheel's, as before: no
        page, a page that does not say where it is, a sideways scroll, a point outside the page or over a thing
        that scrolls by itself, or a held button."""
        page = getattr(shot, "page", None)
        if page is None or self.pages is None or page.place is None or direction not in ("up", "down") or self.hand.down:
            return None
        vx, vy, vw, vh = page.view
        if vw <= 0 or vh <= 0:
            return None
        if "x" in args and "y" in args:
            px, py = Hand._pt(shot, args["x"], args["y"])
            if not (vx <= px < vx + vw and vy <= py < vy + vh):
                return None
            for e in (*_elements(shot), *page.items):
                x, y, w, h = e.rect
                if e.role in _OWN_SCROLL and e.n not in page.off and x <= px < x + w and y <= py < y + h \
                        and w * h < 0.9 * vw * vh:  # (the page's own frame is as large as the page: that is the page)
                    return None
            if page.scrolls_alone(*shot.frame.to_screen(px, py)):
                return None  # a list in a box, a map: it need not have a name, and the wheel there is its own
        ctx = self._ctx(shot)
        stop = await self.executor.guard(Command("scroll", raw="scroll 0 1", dy=1), ctx, None) \
            or await self._held_by_user(ctx)
        if stop is not None:
            return stop, ""
        asked = float(args.get("magnitude_in_pixels") or 300)
        scale = self._scale()
        pixels = asked * shot.frame.height / scale if scale else asked
        screens = max(0.1, min(PAGE_SCREENS, pixels / vh)) * (1 if direction == "down" else -1)
        got = await asyncio.to_thread(self.pages.scroll, page, screens)
        if "at" not in got:
            return None
        was, at = round(got["was"]), round(got["at"])
        if abs(got["at"] - got["was"]) < 0.05:
            end = "bottom" if direction == "down" else "top"
            return ActionResult(True, via="uia-scroll"), f" (The page did not move: it is at its {end}, {at}% of its length.)"
        log.info("screen job: a web page was scrolled in one step")
        return ActionResult(True, via="uia-scroll"), f" (The page went from {was}% to {at}% of its length in one step.)"

    async def _type_into(self, shot: Shot, box: Element, text: str, real: bool = False,
                         at: tuple[int, int] | None = None) -> ActionResult:
        """Put ``text`` into a text box with the mouse and keyboard: click it, and type over what it held. Nothing is
        typed before the keyboard is seen to be in that very box: keys that go anywhere else are shortcuts of the
        app (a letter can archive a mail), and Ctrl+A there would select a whole page. ``real``: the first click is
        the real mouse's already (a field of a web page), at ``at``."""
        r = await (self._by_hand(shot, *(at or box.center)) if real else self.hand.click(shot, *box.center))
        if not r.ok:
            return r
        if not await self._keyboard_in(shot, box):
            if not real:
                # A click made through the app's accessibility may put no keyboard there: the real mouse does.
                r = await self.hand.press(shot, *box.center)
                if r.ok:
                    r = await self.hand.release(shot, *box.center)
                if not r.ok:
                    return r
            if real or not await self._keyboard_in(shot, box):
                return ActionResult(False, error="failed", detail=(
                    f'Voxling clicked into "{_short(box.name)}" and could not see the keyboard go into it, so it '
                    "typed nothing. Click into the box yourself, see that it has the keyboard, then type."))
        # (A thing of a web page carries no value: what its field holds is not known here, so it counts as held.)
        held = real or bool(str(box.value or "").strip())
        if text or held:
            # Also when the box read empty: a value set through the app a moment ago may land late (it reported a
            # failure and the box was read at once), and the keys would be put after it ("a@b.coa@b.co").
            r = await self.run_command("press ctrl+a", shot)
            if not r.ok:
                return r
        if not text:
            return await self.run_command("press delete", shot) if held else r
        # Over what was selected: "in the background" the text is set through the app, which puts it AFTER what the
        # field holds whatever is selected (a search box that had taken the words a moment ago held them twice).
        return await self.run_command(f"type {_quote(text)}", shot, over=True)

    async def _keyboard_in(self, shot: Shot, box: Element, most: float = FOCUS_S) -> bool:
        """Is the keyboard in this text box? Looked at for up to ``most`` seconds: an app moves it a moment after the
        click."""
        end = time.monotonic() + most
        asks = callable(getattr(self.elements, "focused_element", None))
        while True:
            if asks:
                focus = await self._focus(shot.frame, shot.window, None)
            else:  # the app's list of controls says which one has it
                focus = await self._focus(shot.frame, shot.window, await self._snapshot(shot.frame, shot.window))
            if focus is not None and _same_box(focus, box):
                return True
            if time.monotonic() >= end:
                return False
            await asyncio.sleep(0.05)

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
                # Whatever the button, and with or without a key held: on a web page each of them presses.
                stop = await self._ask_at(shot, args["x"], args["y"])
                if stop is not None:
                    return stop, ""
                if mods:
                    held = await self._keys(shot, mods, down=True)
                    try:
                        return await hand.click(shot, args["x"], args["y"], button, count), ""
                    finally:
                        if held:
                            await self._keys(shot, mods, down=False)
                seen = self._target(a, shot, ids)[0]
                if n == "click" and seen is not None and seen.role not in _FIELDS \
                        and _press_key(seen) in self._no_use | self._drawn:
                    # Asked for again after a press through accessibility that changed nothing: the real mouse this time.
                    return await self._by_hand(shot, args["x"], args["y"]), ""
                return await hand.click(shot, args["x"], args["y"], button, count), ""
            if n == "mouse_down":
                stop = await self._ask_at(shot, args["x"], args["y"])
                if stop is not None:
                    return stop, ""
                return await hand.press(shot, args["x"], args["y"]), ""
            if n == "move":
                return await hand.move(shot, args["x"], args["y"]), ""
            if n == "mouse_up":
                return await hand.release(shot, args.get("x"), args.get("y")), ""
            if n in ("drag_and_drop", "drag_path"):
                path = [(args["start_x"], args["start_y"]), (args["end_x"], args["end_y"])] \
                    if n == "drag_and_drop" else list(args.get("path") or [])
                if path:  # a drag that goes nowhere is a click on what it starts at
                    stop = await self._ask_at(shot, *path[0])
                    if stop is not None:
                        return stop, ""
                return await hand.drag(shot, path)
            if n == "type":
                # An Enter that was asked for with the text is pressed after the page had its moment (``_typed``).
                text = str(args.get("text") or "")
                box = _focused_field(shot)
                no = self._secret_has_keys(shot) if text else ""
                if no:
                    return ActionResult(False, error="failed", detail=no), ""
                page = getattr(shot, "page", None)
                if text and box is not None and page is not None and self.pages is not None \
                        and page.holds(box) and self.pages.judge(page, box, text, False).secret:
                    return ActionResult(False, error="failed", detail=SECRET_FIELD), ""
                r = await self.run_command(f"type {_quote(text)}", shot) if text else ActionResult(True, via="noop")
                if r.ok and args.get("press_enter") and not text:
                    r = await self._enter(shot)
                return r, ""
            if n in ("press_key", "key_down", "key_up", "hotkey"):
                # The computer-use model sends "key" or "keys" (a list, or "shift+a") for any of the four: a
                # key_down with "keys" was refused as bad_command (21 Dec 2026).
                keys = _keys_arg(args)
                names = [_key_name(k) for k in keys if k]
                if not names:
                    return ActionResult(False, error="bad_command", detail="No key given."), ""
                no = self._secret_has_keys(shot) if n != "key_up" and _puts_text(names) else ""
                if no:
                    # A digit at a time, or a paste, is typing too.
                    return ActionResult(False, error="failed", detail=no), ""
                if n == "key_up":
                    return await self.run_command("release " + "+".join(names), shot), ""
                stop = await self._ask_keys(shot, names)
                if stop is not None:
                    return stop, ""
                if n == "key_down":
                    return await self.run_command("hold " + "+".join(names), shot), ""
                return await self.run_command("press " + "+".join(names), shot), ""
            if n == "scroll":
                d = str(args.get("direction") or "down")
                fast = await self._scroll_page(shot, d, args)
                if fast is not None:
                    return fast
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

    def _secret_has_keys(self, shot: Shot) -> str:
        """Why nothing is typed on this web page now ("": it may be): the keyboard is in a field for a password, a
        code or a card (named for one, or a protected box: the control with the keyboard itself is asked, also
        where the list leaves such a box out); or where the keyboard is cannot be told, and such a field is among
        what the page shows. With the keyboard seen in an ordinary field, or on a page that shows no such field,
        typing goes on to the checks it always had."""
        page = getattr(shot, "page", None)
        if page is None or self.pages is None:
            return ""
        from ..skills import web_safe

        box = getattr(shot, "focus", None)
        try:
            if box is None:
                return SECRET_NEAR if page_view.secret_in_view(page) else ""
            if box.role not in (*_FIELDS, "combobox") or not page.holds(box):
                return ""
            return SECRET_FIELD if page_view.secret(page, box) else ""
        except Exception:  # noqa: BLE001 - not told: the checks every step has stand
            return ""

    async def _enter(self, shot: Shot) -> ActionResult:
        """Enter, as a model asked for it: on a web page judged as the press it stands for (``_ask_keys``)."""
        stop = await self._ask_keys(shot, ["enter"])
        return stop if stop is not None else await self.run_command("press enter", shot)

    async def _ask_keys(self, shot: Shot, names: list[str]) -> ActionResult | None:
        """Enter or Space on a web page is a press: of the button, link or box that has the keyboard, or (Enter in
        a field) of the ONE button of the field's own form. It is judged as the click it stands for: the same added
        question where that control's own words name a risk, and the gate on the control itself (second review,
        31 Dec 2026: Enter on a focused "Download" and Enter in a filled form went with no question where a
        click on the same button asked). After a question the keyboard is looked for once more. None: go on (no
        page, the keyboard is not seen in one of its things, the keys are others, the site's own search box, a
        form with several buttons or none, or nothing there asks)."""
        page, box = getattr(shot, "page", None), getattr(shot, "focus", None)
        if page is None or self.pages is None or box is None or not page.holds(box):
            return None
        keys = [k for name in names for k in str(name).lower().split("+") if k]
        held = [k for k in keys if k in _HELD_KEYS]
        rest = [k for k in keys if k not in _HELD_KEYS]
        if rest not in (["enter"], ["space"]) or (held and (rest == ["space"] or set(held) & {"alt", "win", "cmd", "meta"})):
            return None
        from ..skills import web_safe

        thing = page.item(box) or box
        try:
            in_field = False
            if box.role in page_view.CLICKED and box.role != "combobox":
                if rest == ["space"] and box.role == "link":
                    return None  # (Space scrolls there)
                target = thing
            elif rest == ["enter"] and box.role in (*_FIELDS, "combobox") \
                    and not web_safe.search_field(box.name, str(box.automation_id or ""), page_view.address(page)):
                with self._timed("look"):
                    buttons = await asyncio.to_thread(self.pages.senders, page, thing)
                # Enter presses the form's own sending button, and a browser does not say which one that is. With
                # ONE button in the form it is that one. With more, nothing here can tell, and nothing is added:
                # the user was asked to allow a "Delete" that Enter was never going to press (third review).
                if len(buttons) != 1:
                    return None
                target, in_field = buttons[0], True
            else:
                return None
            ctx = self._ctx(shot)
            with self._timed("look"):
                judged = await asyncio.to_thread(self.pages.judge, page, target, None, True, self._job_words)
            if in_field:
                # Enter in a field is judged only where the form holds something typed and its one button is the
                # form's own sending or paying button. An empty field, or a helper button ("Remove tag"), adds
                # nothing, as in the released version (fourth review).
                if not (self._page_asks(judged) and judged.typed and judged.risk in ("send", "pay")):
                    return None
            elif not self._page_asks(judged) and not self._gate_asks(ctx, target):
                return None
            if self._page_asks(judged):
                stop = await self._ask_page(shot, target, judged)
                if stop is not None:
                    return stop
            stop = await self._guard_thing(_with(shot, target), target, "click")
            if stop is not None:
                return stop
            # A question may have been open for a while: the key goes to whatever has the keyboard NOW, so that
            # is looked at once more, and the key is not pressed where the keyboard has gone elsewhere.
            now = getattr(await self.shoot(), "focus", None)
            if now is None or now.role != box.role or consent.fold(now.name) != consent.fold(box.name) \
                    or not page_view._same_place(now.screen_rect, box.screen_rect, by=6):
                return ActionResult(False, error="failed", detail=KEYS_ELSEWHERE)
            return None
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - not judged: the key keeps every check it had
            log.info("screen job: a key on a web page could not be judged as a press", exc_info=True)
        return None

    async def _by_hand(self, shot: Shot, x: Any, y: Any) -> ActionResult:
        """A left click with the real mouse, through the same gate and questions as any step."""
        r = await self.hand.press(shot, x, y)
        return await self.hand.release(shot, x, y) if r.ok else r

    # ------------------------------------------------------------ a control that is elsewhere, or an app that is slow

    async def _named(self, shot: Shot, ids: dict[str, Element]) -> tuple[str, dict[str, Element]]:
        """What the list leaves out, as more lines for the screen model (``_named_window``), and in a browser the
        web page's own part of the list (``page_view``): its things by name, kind and place, in view or not, what
        the job names first, with how far down the page is. So "which control" is a choice from a list, and not a
        hunt in the picture."""
        text, more = await self._named_window(shot, ids)
        page = getattr(shot, "page", None)
        if page is None:
            return text, more
        listed = {_press_key(e) for e in (*ids.values(), *more.values())}
        rows = page_view.chosen(page, self._job_words, lambda e: _press_key(e) in listed)
        block, found, hidden = page_view.lines(page, rows, lambda x, y: self._coords(shot, x, y))
        self._hidden = self._hidden | frozenset(hidden)
        return "\n".join(x for x in (text, block) if x), {**more, **found}

    async def _named_window(self, shot: Shot, ids: dict[str, Element]) -> tuple[str, dict[str, Element]]:
        """What the list leaves out, as more lines for the screen model: the next controls of a window with many, and
        those the job names that are scrolled out of view or far down a long list. Without them the model goes by the
        picture alone, or scrolls and looks, a reply each time."""
        self._hidden = frozenset()
        find, table = getattr(self.elements, "named", None), shot.table
        rows = self._rows(shot)
        end = CONTROLS_LISTED + MORE_LISTED
        rest, past = self._lines(shot, rows[CONTROLS_LISTED:end])
        if table is not None and (table.truncated or len(rows) > end):
            rest += ("\n" if rest else "") + "(The window has more controls than are listed here: look at the picture for them.)"
        if not callable(find) or table is None or shot.window is None or not (self._job_words or self._scrolling):
            return rest, past
        words = sorted(self._job_words, key=lambda w: (-len(w), w))[:NAMED_WORDS]
        found, others = [], []
        try:
            with self._timed("look"):
                if words:
                    found = await look(find, shot.frame, shot.window.hwnd, words, limit_s=NAMED_S, name="named")
                if self._scrolling and not self._no_beyond:
                    # The model is looking for something the job calls by another name: it hears what else the page has.
                    others = await look(find, shot.frame, shot.window.hwnd, (), BEYOND_LISTED, limit_s=NAMED_S, name="named")
        except Exception:  # noqa: BLE001 - the list has to do
            self._no_beyond = self._scrolling
        self._no_beyond = self._no_beyond or (self._scrolling and not others)  # a window that does not say: not asked again
        listed = {_press_key(e) for e in (*ids.values(), *past.values())}
        rows = []
        for e, hidden in found:
            says = set(re.findall(r"\w{3,}", consent.fold(e.name)))
            hits = len(says & self._job_words)
            acts = set(e.actions) & _USEFUL
            if hits and acts and not e.secure and _press_key(e) not in listed and (hits > 1 or len(says) <= 3):
                rows.append((-hits, len(says), e, hidden, acts))
        rows = sorted(rows, key=lambda r: r[:2])[:NAMED_LISTED]
        have = {_press_key(r[2]) for r in rows} | listed
        names = Counter((e.role, consent.fold(e.name)) for e in (*(e for e, _h in others), *_elements(shot)))
        rows += [(0, 0, e, True, set(e.actions) & _USEFUL) for e, hidden in others
                 if hidden and set(e.actions) & _USEFUL and not e.secure and _press_key(e) not in have
                 and names[e.role, consent.fold(e.name)] == 1]  # one of many of that name could not be told apart there
        lines, more, out = [], {}, set()
        for i, (_hits, _len, e, hidden, acts) in enumerate(rows):
            cid = f"c{NAMED_FROM + i}"
            more[cid] = e
            if hidden:
                out.add(cid)
            where = "out of view" if hidden else f"at {self._coords(shot, *e.center)}"
            lines.append(f'{cid} {e.role} "{one_line(e.name)[:60]}" {where} [{", ".join(sorted(acts))}]')
        self._hidden = frozenset(out)
        if out:
            lines.append("(Out of view means that the page has to be scrolled to it, so it is not in the picture. Use it "
                         "with the control function: Voxling scrolls it into view first.)")
        return "\n".join([*lines, *([rest] if rest else [])]), {**past, **more}

    async def _bring(self, cid: str, shot: Shot, ids: dict[str, Element]) -> tuple[Shot, Element | None, str]:
        """Scroll a control into view: the window then, the control there, and why not ("" = it is there). The step on
        it is judged after that, on what is on the screen, by the same checks as any."""
        e, ctx = ids[cid], self._ctx(shot)
        stop = await self.executor.guard(Command("scroll", raw="scroll 0 1", dy=1), ctx, None) \
            or await self._held_by_user(ctx)
        if stop is not None:
            return shot, None, stop.detail or stop.error
        began = time.monotonic()
        page = getattr(shot, "page", None)
        on_page = page is not None and self.pages is not None and e.n in page.own
        with self._timed("act"):
            if on_page:
                shown = await asyncio.to_thread(self.pages.show, page, e)
                r = ActionResult(True, via="uia-scroll") if shown else \
                    ActionResult(False, error="failed", detail="The page did not scroll to it.")
            else:
                r = await asyncio.to_thread(self.elements.act, e, "scroll", "")
        if not r.ok:
            return shot, None, r.detail or r.error
        self._hidden -= {cid}
        now = await self._own(shot, began)
        if on_page:
            # The control itself says where it is now; the new look's thing at that very place is it. Never the
            # one with the same number among those of its name: a list that draws its rows anew has another there.
            there = None
            if now.page is not None:
                at = await asyncio.to_thread(self.pages.place, page, e)
                there = now.page.again(e, now.frame.rect_from_screen(at)) if at is not None else None
            if there is not None and not now.page.shown(there):
                return now, None, "Voxling scrolled the page, and it is still out of view. Look at the picture."
        else:
            there = _the_one(e, now)
        if there is None:
            return now, None, "Voxling scrolled to it, but cannot tell it from the rest there. Look at the picture."
        log.info("screen job: a control was scrolled into view")
        return now, there, ""

    async def _find_again(self, a: Action, seen: Element, shot: Shot) -> tuple[Shot, Element | None]:
        """A control that moved or was drawn anew while the model thought: the window now, and the same control there
        when there is no doubt about it. None: the model decides, as after any step that did not work."""
        if a.name not in (CONTROL, *_CLICKS) or not seen.name or seen.secure or self.hand.down \
                or _the_one(seen, shot) is None:  # a "Remove" in every row: which row it is now can't be told
            return shot, None
        page = getattr(shot, "page", None)
        if page is not None and self.pages is not None and page.holds(seen):
            # A thing of a web page that is gone was drawn anew, and a page draws its rows anew with other content:
            # the one "Remove" the window lists now may be another row's (second review, 31 Dec 2026). Never found
            # again by its name: the window is looked at again, and the model chooses from what is there.
            return await self._look(), None
        now = await self._look()
        self._came_up(shot, now)
        if shot.window is None or now.window is None or shot.window.hwnd != now.window.hwnd or self._dialog_up():
            return now, None
        there = _the_one(seen, now)
        if there is None or there.enabled != seen.enabled or (seen.role not in _FIELDS and there.value != seen.value):
            return now, None
        return now, there

    async def _gone(self, a: Action, seen: Element | None) -> bool:
        """Is the control that a click on a place was meant for not there any more? The mouse would hit whatever is
        there now."""
        ask = getattr(self.elements, "is_current", None)
        if a.name not in _CLICKS or not callable(ask) or seen is None or not seen.name or self.hand.down \
                or seen.role in ("text", "image"):
            return False
        try:
            return not await look(ask, seen, limit_s=NAMED_S, name="current")
        except Exception:  # noqa: BLE001 - not told: as before, the click goes ahead
            return False

    def _may_be_late(self, a: Action, seen: Element | None) -> bool:
        """Is this a press an app may answer only after a moment? Not one that did nothing before, nor a click into a
        text box, which shows little."""
        if self.hand.down or (seen is not None and (seen.role in _FIELDS or _press_key(seen) in self._no_use)):
            return False
        if a.name in _KEY_ACTIONS:
            return {_key_name(k) for k in _keys_arg(a.args)} == {"enter"}
        return a.name in _CLICKS or (a.name == CONTROL and str(a.args.get("action") or "") in _PICKS)

    async def _late(self, shot: Shot, new: Shot, since: float) -> Shot:
        """The window after a press that has shown nothing yet: looked at until it changes, ``LATE_S`` at most.
        "Nothing changed" makes the model press again, and an app that was only slow then does it twice."""
        end = since + LATE_S
        wait, area = getattr(self.capture, "wait_change", None), tuple(new.frame.region)
        moved: bool | None = None
        with self._timed("settle"):
            left = end - time.monotonic()
            if callable(wait) and left > 0:
                try:
                    moved = await look(wait, area, new.frame.t or time.monotonic(), left, limit_s=left + 1.0, name="settle")
                except Exception:  # noqa: BLE001 - not told: looked at below
                    moved = None
        while moved is None and time.monotonic() < end and not self.stopping():  # a capture that cannot tell
            await asyncio.sleep(0.15)
            now = await self.peek(new)
            moved = True if now is not None and changed_box(new.image, now) is not None else None
        if not moved:
            return new
        await self._settle(new, time.monotonic())
        return await self._look()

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

    # ------------------------------------------------------------ what a step really did

    async def _held_by_user(self, ctx: TurnContext) -> ActionResult | None:
        """The user's touch has Voxling paused: wait for their "continue". They may have changed anything meanwhile,
        so the step planned before is not done then: "paused" makes the job look again first. None = not paused."""
        keeper = keeper_of(getattr(self.executor, "input", None))
        if keeper is None or not keeper.paused:
            return None
        return await self.executor._pause_gate(ctx) or ActionResult(False, error="paused", detail=LOOK_AGAIN)

    def _picked(self, a: Action, seen: Element | None, shot: Shot) -> None:
        """Remember which thing is picked now: the question about deleting it names it, and a yes covers it only."""
        if a.name in _CLICKS or a.name in ("mouse_down", "drag_and_drop", "drag_path") or (
                a.name == CONTROL and str(a.args.get("action") or "") in _PICKS):
            known = seen is not None and seen.role not in ("document", "window", "toolbar", "list", "menu")
            self.consent.picked(seen.name if known else "", seen.role if known else "text")
        elif a.name in _KEY_ACTIONS and {_key_name(k) for k in _keys_arg(a.args)} - _KEEPS_PICK:
            self.consent.lost()
        elif a.name == "type" and _focused_field(shot) is None:
            self.consent.lost()  # letters outside a text box can move a list's selection

    def _came_up(self, before: Shot, after: Shot) -> list[Element]:
        """The controls that came up with a step, the telling ones first; remembered for the next list."""
        was = {(e.role, consent.fold(e.name)) for e in (before.table.elements if before.table is not None else ())}
        new = [e for e in (after.table.elements if after.table is not None else ())
               if e.name and e.enabled and not e.secure and (e.role, consent.fold(e.name)) not in was]
        self._fresh = frozenset((e.role, consent.fold(e.name)) for e in new)
        here = {_press_key(e) for e in (after.table.elements if after.table is not None else ()) if e.name}
        there = {_press_key(e) for e in (before.table.elements if before.table is not None else ())}
        moved = len(here - there) > max(MOVED_AT_ONCE, len(here) // 2)  # it scrolled, or is another size: names only
        self._new_here = frozenset(_press_key(e) for e in new) if moved else frozenset(here - there)
        useful = [e for e in new if e.role in _ROLE_ORDER or e.role == "link"]
        return sorted(useful, key=lambda e: (not e.focused, not consent.is_dialog_button(e.name, "delete"),
                                             e.role != "menuitem", e.role not in _FIELDS))

    def _stray_field(self, a: Action, seen: Element | None, before: Shot, after: Shot) -> Element | None:
        """The text box a click opened by accident: the title of the thing that was clicked, now being edited in its
        place (a second click on something selected renames it). None when the text was meant to be changed, or
        when the click opened something else (a form has more than one new field)."""
        clicked = a.name in _CLICKS or (a.name == CONTROL and str(a.args.get("action") or "") in _PICKS)
        if not clicked or seen is None or seen.role in _FIELDS or self.renaming or _RENAMES.search(a.intent or ""):
            return None
        box = _focused_field(after)
        if box is None or before.table is None or after.table is None:
            return None
        olds = {_field_key(e) for e in _fields(before)}
        if _field_key(box) in olds or sum(_field_key(e) not in olds for e in _fields(after)) != 1:
            return None
        text = consent.fold(box.value)
        return box if len(text) > 1 and text in consent.fold(seen.name) and _inside(box.rect, seen.rect) else None

    async def _take_back(self, box: Element, seen: Element, shot: Shot) -> tuple[Shot, str, ActionResult]:
        """Leave a text box that opened by accident: Escape, then a look at whether the text is still what it was."""
        result = await self.run_command("press escape", shot)
        if not result.ok:
            self.stray = _field_key(box)
            return shot, _STRAY_OPEN, result
        await self._settle(shot, time.monotonic())
        now = await self.shoot()
        log.info("screen job: left a text box that a click had opened by accident")
        names = {consent.fold(e.name) for e in (now.table.elements if now.table is not None else ())}
        still = _focused_field(now)
        if still is not None and _field_key(still) == _field_key(box):
            self.stray = _field_key(box)
            return now, _STRAY_OPEN, result
        kept = "nothing was changed" if consent.fold(seen.name) in names else "check that its name is still the same"
        return now, _STRAY_LEFT.format(kept=kept), result

    def _in_stray(self, a: Action, shot: Shot, ids: dict[str, Element]) -> bool:
        """Would this step type into a text box that opened by accident (or press a key in it, but Escape)?"""
        if self.stray is None:
            return False
        box = next((e for e in _fields(shot) if _field_key(e) == self.stray), None)
        if box is None:
            self.stray = None  # it is gone
            return False
        if a.name == CONTROL:
            return str(a.args.get("action") or "") == "set_value" and ids.get(_control_id(a)) is not None \
                and _field_key(ids[_control_id(a)]) == self.stray
        focus = _focused_field(shot)
        if focus is None or _field_key(focus) != self.stray:
            return False
        return a.name == "type" or (a.name in _KEY_ACTIONS and
                                    {_key_name(k) for k in _keys_arg(a.args)} != {"escape"})

    def _as_planned(self, a: Action, planned: Shot, now: Shot, ids: dict[str, Element]) -> bool:
        """Is the screen still the one a later step of the same reply was planned on? The same window, no dialog that
        came up in between, and the same thing at the step's own place."""
        if now is planned or self.hand.down:  # with the button held, what is under it moves along
            return True
        if planned.window is not None and now.window is not None and planned.window.hwnd != now.window.hwnd:
            return False
        if self.stray is None and a.name in ("wait", ZOOM):
            return True
        if self._dialog_up():
            return False  # the text and the Enter planned for the page would go to the question
        then, at = self._target(a, planned, ids)
        if at is None or planned.frame.width != now.frame.width or planned.frame.height != now.frame.height:
            return at is None  # keys, text and controls: ``control`` checks that its control is still there itself
        there = now.table.at(*at) if now.table is not None else None
        if then is not None or there is not None:
            return then is not None and there is not None and (then.role, consent.fold(then.name)) == (
                there.role, consent.fold(there.name))
        return changed_box(_around(planned.image, at), _around(now.image, at)) is None

    def _dialog_up(self) -> bool:
        """Did a question come up with the last step? Its buttons are new then: "OK", "Cancel", "Yes" (one is enough),
        or two that name something risky ("Send" and "Don't send", "Delete" and "Keep it")."""
        plain = sum(consent.is_dialog_button(name) for role, name in self._fresh if role in _DIALOG_ROLES)
        named = sum(consent.is_dialog_button(name) or bool(label_risk(name, role)) for role, name in self._fresh)
        return plain > 0 or named > 1

    # ------------------------------------------------------------ typing that sticks, and no going round in circles

    @staticmethod
    def _text_put(a: Action, seen: Element | None, shot: Shot) -> tuple[Element | None, str, bool] | None:
        """(the text box, the text, whether Enter was asked for with it) of a step that puts text into a text box;
        None for every other step. The box is None when Voxling does not know which one has the keyboard."""
        if a.name == "type":
            text = str(a.args.get("text") or "")
            box = _focused_field(shot)
            if box is not None:  # as the list of controls has it, so that it is the same box whichever way it is named
                box = next((e for e in _elements(shot) if e.role in _FIELDS and not e.secure and _same_box(e, box)), box)
            return (box, text, bool(a.args.get("press_enter"))) if text.strip() else None
        if a.name == CONTROL and str(a.args.get("action") or "") == "set_value" and seen is not None \
                and seen.role in _FIELDS and not seen.secure:
            text = str(a.args.get("value") or "")
            return (seen, text, False) if text.strip() else None
        return None

    def _signature(self, a: Action, seen: Element | None, shot: Shot) -> tuple:
        """A step as what it does, to what, with which text, on a window that shows what: the same four again is the
        same step again, however the model words it."""
        if a.name == CONTROL:
            what: tuple = ("control", str(a.args.get("action") or ""), str(a.args.get("value") or ""))
        elif a.name in _KEY_ACTIONS:
            what = (a.name, tuple(sorted(_key_name(k) for k in _keys_arg(a.args))))
        elif a.name == "type":
            what = ("type", str(a.args.get("text") or ""), bool(a.args.get("press_enter")))
        elif a.name == "scroll":
            what = ("scroll", str(a.args.get("direction") or ""))
        else:
            what = (a.name,)
        where: tuple = ()
        if seen is not None:
            where = _press_key(seen)
        else:
            x, y = a.args.get("x", a.args.get("start_x")), a.args.get("y", a.args.get("start_y"))
            try:
                where = (int(float(x)) // 12, int(float(y)) // 12) if x is not None and y is not None else ()
            except (TypeError, ValueError):
                where = ()
        focus = _focused_field(shot)
        state = hash((_shows(shot), _field_key(focus) if focus is not None else None,
                      str(focus.value or "") if focus is not None else "", _fingerprint(shot, focus)))
        return what, where, state

    def _not_again(self, a: Action, shot: Shot, put: tuple | None, sig: tuple) -> str:
        """Why this step is not done ("" = do it): the same text into the same box once more, or the same steps a
        third time on a screen that looks the same."""
        if put is not None and put[0] is not None and _one_line(put[0], shot.zoom):
            box, text, _enter = put
            key = self._box_key(box, shot)
            if self.typing.state(key, text) == "chip" and not _shown(shot, box, text):
                # What the page made of it is not on this page: another chat, another event. A new start.
                self.typing.forget(key, text)
            why = self.typing.why_not(key, text, _has(str(box.value or ""), text))
            if why:
                return why
        return AGAIN if self.repeats.third(sig) else ""

    @staticmethod
    def _box_key(box: Element, shot: Shot) -> tuple:
        """A text box as the typing guard knows it: where the job is (the window's title) and the box itself. The
        same message to the next person, in the next chat, is not "the same text into the same box"."""
        return (_title_key(shot), *_field_key(box))

    def _stuck(self, a: Action, seen: Element | None, put: tuple | None, shot: Shot) -> str:
        """What blocks a job that kept going round, for the user."""
        if put is not None and put[0] is not None and self.typing.times(self._box_key(put[0], shot), put[1]):
            return (f'Voxling stopped instead of typing the same text into "{_short(put[0].name)}" again and again: '
                    "the page did not use it the times before. The job is not finished.")
        return ("Voxling kept coming back to the same screen with the same steps, so it stopped instead of doing them "
                f"again. The job is not finished. The step it could not get past: {self._step_text(a, seen)[:160]}.")

    async def _read(self, box: Element, text: str, before: Shot, now: Shot, offers: list[Element], *,
                    entered: bool = False) -> tuple[str, str]:
        """``_holds``, with all of a long box read first: a look keeps the first 200 characters of what a box holds,
        and a longer text would be told "not in it" and typed again."""
        same = _box_now(box, now)
        full = None
        read = getattr(self.elements, "full_text", None)
        if same is not None and callable(read) and _cut(str(same.value or "")):
            try:
                full = await look(read, same, limit_s=FULL_TEXT_S, name="text")
            except Exception:  # noqa: BLE001 - not read: what the look kept is what is known
                full = None
        return self._holds(box, text, before, now, offers, entered=entered, full=full)

    def _holds(self, box: Element, text: str, before: Shot, now: Shot, offers: list[Element], *,
               entered: bool = False, full: str | None = None) -> tuple[str, str]:
        """What the page did with text that went into ``box``: the state and the same in words for the model.
        "open": the suggestions that came up are still showing, so nothing is taken yet. "chip": the box let go of
        the text and something new on the page shows it. "holds": the box holds it. "empty": neither.
        "unread": Voxling cannot tell."""
        want = fold(text)
        name = _short(box.name)
        here = _elements(now)
        was = {_press_key(e) for e in _elements(before)}
        listed = {_press_key(e) for e in offers}
        still = [e for e in here if e.role in _OFFERED and _press_key(e) in listed]
        same = _box_now(box, now)
        value = str(same.value or "") if same is not None else None
        if value is not None and full is not None:
            value = full
        has = _has(value, text)
        if still:
            names = ", ".join(f'"{_short(e.name, 50)}"' for e in still[:5])
            return "open", (f'the box "{name}" holds {(value or "")[:60]!r} and a list of suggestions is open under it '
                            f"({names}). The page has not taken the text yet: pick the right line with a click, or "
                            "press Enter for the first one")
        shown = [e for e in here if e.name and not e.secure and _press_key(e) not in was and _press_key(e) not in listed
                 and (same is None or _field_key(e) != _field_key(same))
                 and (want in fold(e.name) if len(want) >= 3 else fold(e.name) == want)]
        new = f'{shown[0].role} "{_short(shown[0].name)}"' if shown else ""
        if has:
            hint = (" (a box with a list of its own: the page may use the text only after Enter or a pick)"
                    if box.role == "combobox" else "")
            if len(want) >= 3 and fold(value).count(want) > 1:
                hint += " (the text is in it more than once: select all of it and type it once)"
            return "holds", f'the box "{name}" holds {value[:60]!r} now' + (f", and new on the page is {new}" if new else "") + hint
        if shown:
            return "chip", f"the page took the text: new on it is {new}" + ("" if value is None else ", and the box is empty again")
        if value is None:
            return "unread", "Voxling cannot find the box where it was: look at the picture for what became of the text"
        if has is None:
            return "unread", (f'the box "{name}" holds more than Voxling reads at once (it begins {value[:60]!r}): '
                              "look at the picture for whether the text is in it, and do not type it again unseen")
        if entered and not value:
            return "empty", (f'the box "{name}" is empty again after Enter, and nothing new in the list of controls '
                             "shows the text: look at the picture for whether the page took it")
        return "empty", f'the box "{name}" holds {value[:60]!r} now: the text is not in it'

    async def _own(self, now: Shot, since: float) -> Shot:
        """The window after a step Voxling took by itself (a pick, an Enter)."""
        self.actions += 1
        self.counts["own"] += 1
        await self._settle(now, since)
        return await self._look()

    async def _typed(self, box: Element | None, text: str, enter: bool, before: Shot, now: Shot
                     ) -> tuple[Shot, str, ActionResult | None, str]:
        """After text went into a text box and the page had its moment: pick the suggestion that is the text itself,
        press the Enter the model asked for with the text, and say what the box holds now. Returns the window now,
        what to tell the model, the result of a step of its own that did not work (None when all did), and whether
        why the rest of the reply has to wait ("": it goes on; "pick": a list of suggestions is open and one has to
        be chosen; "look": the text is not in, and the steps after it were planned on it being in)."""
        if box is None:  # no text box Voxling knows: the Enter that was asked for, and nothing to read back
            if not enter:
                return now, "", None, ""
            began = time.monotonic()
            r = await self._enter(now)
            if not r.ok:
                return now, f" The text was typed, but Enter after it did not work ({r.detail or r.error}).", r, "look"
            return await self._own(now, began), " Enter was pressed after it.", None, ""
        offers = came_up(_elements(before), _elements(now), _press_key, _OFFERED)
        did: list[str] = []
        failed: ActionResult | None = None
        state, how = await self._read(box, text, before, now, offers)
        pick = offered(text, [e.name for e in offers]) if state == "open" else None
        if pick is not None:
            began = time.monotonic()
            r = await self.hand.click(now, *offers[pick].center)
            if r.error in _ENDS:
                return now, "", r, "look"
            if r.ok or r.sent:
                now = await self._own(now, began)
                did.append(f'its list offered "{_short(offers[pick].name)}", which Voxling picked')
                state, how = await self._read(box, text, before, now, offers)
        took = pick is not None and state in ("chip", "holds")
        # Enter: only the one the model asked for with the text, and not when the pick has done its work. Never one
        # of Voxling's own: in a form with no list, Enter sends the form.
        entered = False
        if enter and not took and state != "chip":
            began = time.monotonic()
            r = await self._enter(now)
            if r.error in _ENDS:
                return now, "", r, "look"
            if r.ok:
                now = await self._own(now, began)
                entered = True
                did.append("Voxling pressed Enter once the page had reacted")
                state, how = await self._read(box, text, before, now, offers, entered=True)
            else:
                failed = r
                did.append(f"Enter did not work ({r.detail or r.error})")
        self.typing.note(self._box_key(box, now), text, state, how)
        log.info("screen job: text into a box: %s, %d own steps", state, len(did))
        wait = "pick" if state == "open" and failed is None else \
            "look" if failed is not None or state == "open" or (state == "empty" and not entered) else ""
        return now, " After the text went in: " + "; ".join([*did, how]) + ".", failed, wait

    def _over(self, result: ActionResult, turn_no: int) -> WorkerOutcome:
        """The job's end after a step that may not go on: the user said no or stopped it, or Voxling may not act."""
        if result.error == "cancelled":
            state = "stopped" if self.stopping() else "declined"
        else:
            state = "failed"
        return WorkerOutcome(state=state, turns=turn_no, summary=result.detail or result.error)

    @contextlib.contextmanager
    def _timed(self, part: str) -> Any:
        """Books the seconds of one wait. What it yields takes a word on how the wait went (``said.append``), for the
        list of what took how long."""
        began = time.perf_counter()
        said: list[str] = []
        try:
            yield said
        finally:
            self._spend(part, time.perf_counter() - began, said[-1] if said else "")

    def _spend(self, part: str, seconds: float, how: str = "") -> None:
        spent = getattr(self, "spent", None)  # a worker a test made by hand has no counters
        if spent is not None:
            spent[part] += seconds
        line = getattr(self, "timeline", None)
        if line is not None and len(line) < TIMELINE_MOST:
            line.append((part, round(seconds, 3), how))

    # ------------------------------------------------------------ the loop

    async def run(self, job: str) -> WorkerOutcome:
        started = self.clock()
        out = WorkerOutcome(state="failed", summary="", model=getattr(self.client, "model", ""))
        shot: Shot | None = None
        kind = spending.set_kind_token("screen")  # its steps and checks are booked as screen work
        self.handed: consent.Yes | None = None  # the yes a skill gave this job, and what it had pressed already
        try:
            out = await self._run(job, started)
        except asyncio.CancelledError:
            out = WorkerOutcome(state="stopped", summary="The screen job was stopped.", turns=self.turns)
            raise
        except ComputerUseError as exc:
            out.state, out.summary = "failed", str(exc)
        except NoLook as exc:
            out.state, out.checked, out.ended = "failed", "unsure", "gave_up"
            out.summary = (f"Voxling could not look at the screen: {exc}. {self._did()}, and what came of it was not seen: "
                           "it may be done.") if self.actions else f"Voxling could not look at the screen: {exc}."
        except Exception as exc:  # a bug here must never leave the button down or kill the conversation
            log.exception("screen worker failed")
            out.state, out.summary = "failed", ("The screen job failed because of a problem inside Voxling "
                                                   f"({type(exc).__name__}).")
        finally:
            spending.reset_kind(kind)
            try:  # the button and the keys first: closing the page reader may take a moment, or be cut short
                await self.hand.let_go(shot)
                await give_back(getattr(self.executor, "input", None))
            finally:
                close = getattr(self.pages, "close", None)
                if callable(close):
                    await asyncio.to_thread(close)
            out.seconds = self.clock() - started
            out.usage = self.usage
            out.actions = self.actions
            out.model = getattr(self.client, "model", "")
            out.steps = list(getattr(self, "history", []))
            out.turns = max(out.turns, self.turns)  # also of a job that was stopped from outside or by a fault
            log.info("screen job: %s after %d turns, %d actions, %.1f s", out.state, out.turns, out.actions,
                     out.seconds)
            spent, n = self.spent, self.counts
            log.info("screen job: %d steps by the model in %d replies, %d quick of %d asked, %d keys of a sum, %d own, "
                     "%d not done again; model %.1f s, quick %.1f s, look %.1f s, settle %.1f s, check %.1f s, act %.1f s",
                     n["model"], n["replies"], n["quick"], n["asked"], n["keys"], n["own"], self._circles, spent["model"],
                     spent["quick"], spent["look"], spent["settle"], spent["check"], spent["act"])
        await self._settle_handed(out)
        return out

    async def _settle_handed(self, out: WorkerOutcome) -> None:
        """A skill's deletion that went on here. "There is no such event" is no failure when Delete had been pressed for that
        very event: the skill's own look at the calendar decides (23 Dec 2026)."""
        yes = self.handed
        if yes is None:
            return
        if out.state == "failed":
            try:
                seen = await yes.settle()
            except Exception as exc:  # noqa: BLE001 - it stays what the job found
                log.info("the last look after the screen job failed (%s)", type(exc).__name__)
                return
            if not seen:
                return
            log.info("screen job: nothing was left to do; Delete had been pressed for it, and it is gone")
            out.state, out.checked, out.ended = "done", "yes", ""
            out.summary = f"Deleted: Voxling had pressed Delete for it, and looked at the calendar again: {seen}."
        if out.state == "done" and yes.skill:
            out.settled = (yes.skill, yes.step_text)
            out.settles = {"skill": yes.skill, "title": yes.thing, "start": yes.clock}

    async def _run(self, job: str, started: float) -> WorkerOutcome:
        mode = getattr(self.settings, "mode", "")
        if mode in ("dry-run", "guide"):
            return WorkerOutcome(state="refused", summary=("Screen jobs act on the screen, and the current mode "
                                                             "does not act."))
        first = await self._look()  # an app builds its list of controls when it is first asked for it
        shot = first
        title = (first.window.title if first.window is not None else "") or ""
        self.progress(f'Working on it in "{title[:60]}".' if title else "Working on it.",
                      force=True)
        history: list[str] = []
        self.history = history
        self.begin_job(job)
        self.handed = consent.take(job, clock=self.clock)
        self.consent = consent.Consent(clock=self.clock, job=consent.fold(job), yes=self.handed)
        waited = float(getattr(self.executor, "waited", 0.0) or 0.0)
        rejected = 0
        stale = 0  # turns in a row whose actions changed nothing
        zoom: Picture | None = None
        out = WorkerOutcome(state="failed", summary="")
        for turn_no in range(1, self.max_turns + 1):
            out.turns = self.turns = turn_no
            if self.stopping():
                return WorkerOutcome(state="stopped", summary="The screen job was stopped.", turns=turn_no)
            theirs = float(getattr(self.executor, "waited", 0.0) or 0.0) - waited  # the user's own time is not the job's
            if self.clock() - started - theirs > self.max_seconds:
                return WorkerOutcome(state="failed", turns=turn_no, ended="gave_up",
                                     summary="The screen job took too long, so Voxling stopped it before it was done.")
            if turn_no == 1:
                found, shot = await self._site_search(job, shot, history)
                if found is not None:
                    return found
            controls, ids = self.controls(shot)
            zoomed, zoom = zoom, None
            notes = []
            if self.hand.down and self.hand.at is not None:
                notes.append(f"The left mouse button is HELD DOWN now, at {self._coords(shot, *self.hand.at)}. Move "
                             "to where the thing should go, then mouse_up.")
            focus = _focused_field(shot)
            if focus is not None:
                notes.append(f'The keyboard types into the text box "{one_line(focus.name)[:60]}" now, which holds '
                             f"{str(focus.value or '')[:40]!r}.")
            if stale >= STALE_NOTE:
                notes.append(f"Your last {stale} steps changed nothing on the screen. Do not repeat them: try a "
                             "different way, or finish with success false.")
            turn = self._sum(job, shot, ids) if turn_no == 1 else None
            if turn is None and self._quick_now(stale, zoomed is not None):
                self.counts["asked"] += 1
                with self._timed("quick") as said:
                    turn = await self._quick(job, history, shot, ids, " ".join(notes))
                    said.append(self._quick_how)
                if self.stopping():
                    return WorkerOutcome(state="stopped", summary="The screen job was stopped.", turns=turn_no)
            if turn is None:
                self.counts["replies"] += 1
                with self._timed("list"):
                    more, found = await self._named(shot, ids)
                controls, ids = "\n".join(x for x in (controls, more) if x), {**ids, **found}
                pictures = [await asyncio.to_thread(shot.picture)] + ([zoomed] if zoomed is not None else [])
                with self._timed("model"):
                    turn = await self._reply(request_text(job, history, controls, " ".join(notes)), pictures)
                self._model_next, self._quick_row = False, 0
            self.usage.add(turn.usage)
            if not turn.actions:
                # Words and no action: the model thinks it is finished (or is stuck).
                turn.actions = [Action(FINISH, {"success": True, "summary": turn.text or "Finished."})]
            acted = False
            acted_at = time.monotonic()
            changed_now = False
            look_again = False  # what the picture shows has moved: the next turn needs a new one
            before = shot
            if not any(a.by == KEYS for a in turn.actions):
                turn.actions = list(turn.actions[:STEPS_A_REPLY])
            steps = turn.actions
            planned: dict[int, Shot] = {}  # the look a step was planned on, where that is not this reply's own
            rest, self._rest = self._rest, None  # what the reply before left when a box's list had to be picked from
            for a in steps:  # (it grows when those steps go on after the pick)
                self.consent.begin()
                if a.name == FINISH:
                    success = bool(a.args.get("success"))
                    summary = str(a.args.get("summary") or turn.text or "").strip()
                    if not success:
                        return WorkerOutcome(state="failed", turns=turn_no,
                                             summary=summary or "Voxling could not do this on the screen.")
                    told = self._page_shows(a, acted) or self._search_shows(job, a, acted, first, shot)
                    if told:
                        # A model called it finished on a look at the result, and the page itself shows what the
                        # last press did: no second model has to look at the pictures (2 to 10 s each time).
                        self._spend("check", 0.0, "the page shows it")
                        self.counts["page_checks"] += 1
                        self.progress("Done, and checked on the screen.", force=True)
                        return WorkerOutcome(state="done", turns=turn_no, checked="yes",
                                             summary=told if a.by == QUICK or not summary else summary)
                    if acted:
                        await self._settle(shot, acted_at)
                    # Always the window as it is now: the last look is a whole reply old when the model said "finished" in a
                    # reply of its own, and an app may have been done only after it (File Explorer, 27 Dec 2026).
                    shot = await self.shoot()
                    if a.by == KEYS:
                        seen_text = keypad.shown(a.args["sum"], _elements(first), _elements(shot))
                        if not seen_text:  # not there yet, or another result: the screen model has a look
                            history.append(f"{len(history) + 1}. (Voxling pressed these keys itself. The window does not "
                                           "show the result it expected: look at it as it is now.)")
                            self._model_next = look_again = True
                            break
                        summary = f'The window shows the result: "{seen_text}".'
                    answer, why = await self._check(job, first, shot, alone=a.by == QUICK)
                    look_again = answer != "yes"  # the check takes a moment too: the next reply gets a new look
                    if answer == UNANSWERED and a.by != QUICK:
                        # Nobody could say. "Not done yet" would be a guess, and the step after it could undo what was
                        # done (full screen pressed once more ends full screen).
                        return WorkerOutcome(state="failed", turns=turn_no, checked="unsure", ended="gave_up",
                                             summary=_NOT_CHECKED.format(did=self._did() if self.actions else
                                                                         "No step was done"))
                    if a.by == QUICK and answer != "yes":
                        # The screen model has claimed nothing: it takes the next step, and hears what the check saw.
                        history.append(f"{len(history) + 1}. (Voxling looked whether the job is done already: {answer}: "
                                       f"{why})")
                        self._model_next = True
                        break
                    if answer == "yes":
                        self.progress("Done, and checked on the screen.", force=True)
                        # Said in the same reply as the last step, its summary was written before that step ran:
                        # what the check saw is what is true.
                        return WorkerOutcome(state="done", turns=turn_no, checked="yes",
                                             summary=(why if why and a.by != KEYS and (acted or a.by == QUICK) else summary)
                                             or _AS_ASKED.format(job=job[:200]))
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
                if a.name == CONTROL and _control_id(a) in self._hidden and not self.hand.down:
                    shot, there, why = await self._bring(_control_id(a), shot, ids)
                    look_again = False
                    if why:
                        history.append(f"{len(history) + 1}. {self._step_text(a, ids[_control_id(a)])} -> not done: {why}")
                        changed_now = True
                        break
                    ids[_control_id(a)] = there
                    planned[id(a)] = shot
                if not self._as_planned(a, planned.get(id(a), before), shot, ids):
                    history.append(f"{len(history) + 1}. (the rest of that reply was not done: the screen is not the "
                                   "one it was planned on any more. Look at it as it is now.)")
                    break
                held = await self._held_by_user(self._ctx(shot))
                if held is not None and held.error != "paused":
                    return WorkerOutcome(state="stopped" if self.stopping() else "declined", turns=turn_no,
                                         summary=held.detail or held.error)
                if held is not None:
                    history.append(f"{len(history) + 1}. {LOOK_AGAIN}")
                    look_again = True
                    break
                if self._in_stray(a, shot, ids):
                    history.append(f"{len(history) + 1}. {a.name}({_short_args(a)}) -> not done: {_STRAY_BLOCK}")
                    break
                seen = self._target(a, shot, ids)[0]
                put = self._text_put(a, seen, shot)
                sig = self._signature(a, seen, shot)
                unseen = _unseen(a)
                again = "" if unseen else self._not_again(a, shot, put, sig)
                if again:
                    # The same once more: not done, and not asked about. The model hears why; a second time ends it.
                    self._circles += 1
                    log.info("screen job turn %d: %s not done again (%d)", turn_no, a.name, self._circles)
                    history.append(f"{len(history) + 1}. {self._step_text(a, seen)} -> NOT done: {again}")
                    if self._circles >= CIRCLES_END:
                        return WorkerOutcome(state="failed", turns=turn_no, ended="gave_up",
                                             summary=self._stuck(a, seen, put, shot))
                    self._model_next = True
                    break
                if a.confirm:
                    yes, moved = await self._ask_risk(a, shot, ids)
                    if not yes:
                        return WorkerOutcome(state="declined", turns=turn_no,
                                             summary="You did not allow that step, so the job stopped.")
                    if moved is not None:
                        history.append(f"{len(history) + 1}. {a.name}({_short_args(a)}) -> not done: {moved.detail}")
                        look_again = True
                        break
                if a.intent:
                    self.progress(a.intent[:120])
                proof = await self._one_press_before(job, a, seen, shot, steps)
                acted_at = time.monotonic()
                with self._timed("act"):
                    if await self._gone(a, seen):
                        result, extra = ActionResult(False, error="stale_element", detail=_GONE), ""
                    else:
                        result, extra = await self.do(a, shot, ids)
                looked = False  # the window was looked at again after a step that did not work
                if result.error == "stale_element" and not result.sent and seen is not None:
                    now, there = await self._find_again(a, seen, shot)
                    looked = now is not shot
                    shot = now
                    if there is not None:
                        acted_at, was, seen = time.monotonic(), seen, there
                        if a.name == CONTROL:
                            ids[_control_id(a)] = there
                        with self._timed("act"):
                            result, extra = await self.do(_aimed(a, was, there), shot, ids)
                        extra += " (It had moved since the last look; Voxling found it again.)"
                        looked = False
                self.counts["quick" if a.by == QUICK else "keys" if a.by == KEYS else "model"] += 1
                if result.ok or result.error != "bad_command":
                    log.info("screen job turn %d: %s%s %s", turn_no, a.name, f" ({a.by})" if a.by else "",
                             "ok" if result.ok else "raised" if result.sent else result.error)
                else:  # which argument names came, never their values (nothing typed or seen is logged)
                    log.info("screen job turn %d: %s bad_command (arguments: %s)", turn_no, a.name,
                             ", ".join(sorted(str(k) for k in (a.args or {}))[:8]) or "none")
                # The app raised for a press it had: it is looked at like one that went through, and never pressed again unseen.
                maybe = not result.ok and result.sent
                acted = acted or result.ok or maybe
                self._scrolling = a.name == "scroll" and result.ok
                line = f"{len(history) + 1}. {self._step_text(a, seen)}"
                self._last_press = _press_key(seen) if seen is not None and a.name in _CLICKS | {CONTROL} else None
                if not result.ok and not maybe:
                    if not unseen:
                        self.repeats.did(sig, False)
                    self._model_next = a.by in (QUICK, KEYS)
                    history.append(f"{line} -> did not work: {result.detail or result.error}")
                    look_again = result.error in ("stale_element", "paused") and not looked
                    if result.error in _ENDS:
                        return self._over(result, turn_no)
                    break
                if put is not None and (put[2] or (put[0] is not None and _one_line(put[0], shot.zoom))):
                    # A page offers its suggestions a moment after the last key, and Enter is for what it offers.
                    # (Text into a document or a box of many lines keeps the pace it had.)
                    await self._settle(shot, acted_at, quiet=OFFER_QUIET_S, most=OFFER_S)
                else:
                    await self._settle(shot, acted_at)
                new = await self._look() if _names(shot) else await self.shoot()
                if self._may_be_late(a, seen) and _alike(shot, new):
                    new = await self._late(shot, new, acted_at)
                    if a.name == "click" and result.via.startswith("uia") and _drawing(seen, shot) and _alike(shot, new):
                        # Its press through accessibility says nothing of the place, which is all a drawing goes by.
                        hit = await self._by_hand(shot, a.args["x"], a.args["y"])
                        if hit.error in _ENDS:
                            return self._over(hit, turn_no)
                        if hit.ok:
                            self._drawn.add(_press_key(seen))
                            new = await self._own(shot, time.monotonic())
                            extra += " (Pressing it did nothing, so Voxling clicked that very place with the mouse.)"
                self._picked(a, seen, shot)
                stray = self._stray_field(a, seen, shot, new)
                cut = False  # a step of Voxling's own after this one did not work: the rest of the reply waits
                if stray is not None:
                    new, extra, left = await self._take_back(stray, seen, new)  # type: ignore[arg-type]
                    if left.error == "cancelled":
                        return WorkerOutcome(state="stopped" if self.stopping() else "declined", turns=turn_no,
                                             summary=left.detail or left.error)
                elif put is not None:
                    new, said, failed, wait = await self._typed(put[0], put[1], put[2], shot, new)
                    extra += said
                    if failed is not None and failed.error in _ENDS:
                        return self._over(failed, turn_no)
                    cut = bool(wait)
                    if wait == "pick":  # once the line is picked, the steps after this one are as good as they were
                        at = next(i for i, b in enumerate(steps) if b is a)
                        self._rest = (steps[at + 1:], ids, planned.get(id(a), before))
                box = changed_box(shot.image, new.image) if new.image.size == shot.image.size else (0, 0, 1, 1)
                if not unseen:
                    self.repeats.did(sig, box is not None)
                if box is not None:
                    self._circles = 0  # the job got somewhere since: the next refusal is a first one again
                change = self._change(shot, new, box, stray=stray is not None)
                if a.by == QUICK and (box is None or stray is not None or not _took(seen, shot, new)):
                    self._model_next = True
                if box is None and self._last_press is not None:
                    self._no_use.add(self._last_press)
                self.consent.looked(shot.table.elements if shot.table is not None else (),
                                    new.table.elements if new.table is not None else (), changed=box is not None)
                self._model_next = self._model_next or (maybe and a.by == QUICK)
                history.append(f"{line} -> {_MAYBE if maybe else 'done'}; {change}{extra}")
                self._effects.append(None if maybe or stray is not None or put is not None else
                                     self._page_effect(a, seen, shot, new))
                changed_now = changed_now or box is not None
                shot = new
                told = await self._one_press_done(proof, new) if proof is not None and result.ok \
                    and stray is None and put is None else ""
                if told:
                    # The job was one press of a control it names, that press is made, and the control itself
                    # shows that it did what the job asks: no model has to be asked whether anything is left (a
                    # decision answer, and where that one was not sure a reply of the screen model, only to hear
                    # "finished": 31 Dec 2026).
                    self._spend("check", 0.0, "the page shows it")
                    self.counts["page_checks"] += 1
                    self.progress("Done, and checked on the screen.", force=True)
                    return WorkerOutcome(state="done", turns=turn_no, checked="yes", summary=told)
                if rest is not None and a.by == QUICK and seen is not None and seen.role in _OFFERED and not cut \
                        and _press_key(seen) not in {_press_key(e) for e in _elements(new)}:
                    # The decision model picked the line and the list is gone: the reply that was waiting goes on,
                    # without another reply of the screen model only to say the same steps again.
                    left, old_ids, old_shot = rest
                    for k, b in enumerate(left):
                        if b.name == CONTROL and old_ids.get(_control_id(b)) is not None:
                            ids[f"cx{k}"] = old_ids[_control_id(b)]  # a control's number is good for one look only
                            b = Action(b.name, {**b.args, "id": f"cx{k}"}, b.call_id, b.intent, b.confirm, b.by)
                        planned[id(b)] = old_shot
                        steps.append(b)
                    log.info("screen job: a line was picked; %d steps of the reply before go on", len(left))
                rest = None
                if stray is not None or cut or (maybe and a is not turn.actions[-1]):
                    break  # whatever came after it was planned on something else
                if a is turn.actions[-1] and self.consent.finished() and not _SEVERAL.search(job):
                    # What the user said yes to is gone from the screen, and the job names one thing: look at once
                    # whether that was it, without a reply of the model only to say so.
                    answer, why = await self._check(job, first, shot)
                    if answer == "yes":
                        self.progress("Done, and checked on the screen.", force=True)
                        return WorkerOutcome(state="done", turns=turn_no, checked="yes",
                                             summary=why or _AS_ASKED.format(job=job[:200]))
                    history.append(f"{len(history) + 1}. (Voxling looked: that went through, "
                                   + (f"and the job is not all done yet: {why})" if answer != UNANSWERED else
                                      "but it could not check whether the job is all done.)"))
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

    async def _reply(self, text: str, pictures: list[Picture]) -> Turn:
        """The screen model's next reply. One that does not come within the limit is asked for once more, on a new
        connection: the old one may have died with the network (25 Dec 2026). Not with a Voxling key: both would count in
        the person's month."""
        limit = MODEL_LOCAL_S if getattr(self.client, "local", False) is True else MODEL_S
        for left in (0,) if service.is_voxling_key(getattr(self.client, "key", "")) else (1, 0):
            try:
                return await within(self.client.next(text, pictures), limit, what="a reply of the screen model",
                                    logger=log)
            except TimeoutError:
                if self.stopping() or not left:
                    break
                self.progress("The model has not answered; asking it again.", force=True)
            except (ComputerUseError, ProviderError) as exc:
                passing = exc.passing if isinstance(exc, ComputerUseError) else exc.retryable
                if passing and left and not self.stopping():  # busy for a moment, or a connection that broke
                    log.info("screen job: the model could not be reached; asked once more")
                    await asyncio.sleep(AGAIN_S)
                    continue
                raise exc if isinstance(exc, ComputerUseError) else ComputerUseError(str(exc)) from exc
        raise ComputerUseError("The service that works out the next step did not answer in time. Check the internet "
                               "connection.")

    def _did(self) -> str:
        return "One step was done" if self.actions == 1 else f"{self.actions} steps were done"

    def _page_shows(self, a: Action, acted: bool) -> str:
        """What the web page itself shows of a job that a model has just called finished, or "": then a model looks
        at the pictures, as always.

        Only where all of this holds: the finish was said on a look at the result (the decision model's own, or a
        reply of the screen model that did nothing before it), every step of the job was a plain press or a scroll
        on the page (text, keys and drags leave what only a picture shows), and the page tells what the LAST press
        did: another address, the control's own state, or buttons and links that came or went."""
        if acted or a.by == KEYS or not self._effects or any(e is None for e in self._effects):
            return ""
        return self._effects[-1] or ""

    async def _one_press_before(self, job: str, a: Action, seen: Element | None, shot: Shot,
                                steps: list[Action]) -> dict[str, Any] | None:
        """Before a press: is the job ONE press of this very control, and what does the control say of itself now
        (a link's own address, whether it is open, whether it is the selected tab)? None: no, or it cannot be
        told; then the models go on after the press, as always.

        Only where all of this holds: it is the first step of the job that is carried out; a plain press of one
        of the page's own things; the reply holds no further step; and every word of the job, as it was written,
        is a word of this control's name or a word that names no second thing to do (``page_view.only_names``)."""
        if not features.WEB_ONE_PRESS_ENDING:
            return None  # switched off in this release (``core.features``): the models say when a job is finished
        page = getattr(shot, "page", None)
        if page is None or self.pages is None or seen is None or self._effects or a.by == KEYS or self.hand.down \
                or self.stray is not None or not _plain_press(a) or not page.holds(seen):
            return None
        after = False
        for b in steps:
            if after and b.name != FINISH:
                return None
            after = after or b is a
        thing = page.item(seen)
        raw = page.own.get(thing.n) if thing is not None else None
        way = page_view.only_names(job, thing.name) if raw is not None else ""
        if not way:
            return None

        def read() -> tuple[str, dict[str, str]]:
            from ..skills import web_act

            link = web_act._link_address(self.pages.hands, page.live, raw) if thing.role == "link" else ""
            return str(link or ""), dict(self.pages.hands.states(raw) or {})

        try:
            with self._timed("look"):
                link, states = await asyncio.wait_for(asyncio.to_thread(read), page_view.PAGE_S)
        except Exception:  # noqa: BLE001 - not told: no proof, so the models look
            return None
        return {"way": way, "role": thing.role, "name": _short(thing.name), "raw": raw, "link": link,
                "states": states, "here": page_view.address(page), "hwnd": page.hwnd}

    async def _one_press_done(self, proof: dict[str, Any], new: Shot) -> str:
        """After that press: what the pressed control ITSELF shows of the job being done, or "" (then the models go
        on, as always). Only the control's own evidence counts:

        - a link: the page is now at the address the page gave for that very link before the press (any other
          address, a wall to sign in at say, is not that);
        - a thing that opens: the job said to open it and it was closed and says "open" now, or the job said to
          close it and it was open and says "closed" now;
        - a tab: it was not the selected one and is now.
        How many buttons and links came or went proves nothing (a page that is still loading brings its own), and
        neither does a control that says nothing of itself (third review, 31 Dec 2026)."""
        now = getattr(new, "page", None)
        if now is None or self.pages is None or now.hwnd != proof["hwnd"]:
            return ""
        name, way, role = proof["name"], proof["way"], proof["role"]
        if role == "link":
            there = page_view.address(now)
            if way == "close" or not proof["link"] or not page_view.same_address(there, proof["link"]) \
                    or page_view.same_address(there, proof["here"]):
                return ""
            title = one_line(new.window.title)[:80] if new.window is not None and new.window.title else ""
            return f'"{name}" was pressed, and the page went to that link\'s own address' + (
                f': the window now says "{title}".' if title else ".")
        try:
            with self._timed("look"):
                states = dict(await asyncio.wait_for(asyncio.to_thread(self.pages.hands.states, proof["raw"]),
                                                     page_view.PAGE_S) or {})
        except Exception:  # noqa: BLE001 - not told
            return ""
        was, is_now = proof["states"].get("expanded"), states.get("expanded")
        if way == "open" and was == "closed" and is_now == "open":
            return f'"{name}" was pressed, and it says it is open now (before: closed).'
        if way == "close" and was == "open" and is_now == "closed":
            return f'"{name}" was pressed, and it says it is closed now (before: open).'
        if role == "tab" and way != "close" and proof["states"].get("selected") == "off" and states.get("selected") == "on":
            return f'"{name}" was pressed, and it is the selected tab now.'
        return ""

    def _search_shows(self, job: str, a: Action, acted: bool, first: Shot, shot: Shot) -> str:
        """What the web page shows of a search of the site that a model has just called finished on a look at the
        result, or "": the page's address is another one, and it (or the window's title) carries the words the
        job asked to search for. Text was typed in such a job, which ``_page_shows`` leaves to the pictures; where
        the page went says it here."""
        if acted or a.by == KEYS:
            return ""
        if not features.WEB_SITE_SEARCH_FLOW:
            return ""  # (it reads what was searched for from the job's words, as the flow does: the same switch)
        was, now = getattr(first, "page", None), getattr(shot, "page", None)
        if was is None or now is None or was.hwnd != now.hwnd:
            return ""
        here = page_view.address(was)
        text = page_view.search_words(job, here) if here else ""
        title = (shot.window.title if shot.window is not None else "") or ""
        old = (first.window.title if first.window is not None else "") or ""
        if not text or not page_view.went_to_results(here, page_view.address(now), title, text, old,
                                                     secure=int(getattr(now.live, "secure", 0) or 0) > 0):
            return ""
        return f'Searched the site for "{text}": the window now says "{one_line(title)[:120]}".'

    def _page_effect(self, a: Action, seen: Element | None, shot: Shot, new: Shot) -> str | None:
        """What a step changed on a web page, as the page itself tells it: "" when nothing it tells changed; None for
        a step that is no plain press or scroll on a page."""
        was, now = getattr(shot, "page", None), getattr(new, "page", None)
        if was is None or now is None or was.hwnd != now.hwnd:
            return None
        if a.name == "scroll":
            return ""
        if not _plain_press(a) or seen is None or not was.holds(seen):
            return None
        name = _short(seen.name)
        here, there = page_view.address(was), page_view.address(now)
        if here and there and here != there:
            title = one_line(new.window.title)[:80] if new.window is not None and new.window.title else ""
            return f'"{name}" was pressed, and the page went to another address' + (
                f': the window now says "{title}".' if title else ".")
        before, after = _value_on(shot, seen), _value_on(new, seen)
        if before is not None and after is not None and before != after:
            return f'"{name}" was pressed, {_NOW_SAYS} "{after[:40]}" (before: "{before[:40]}").'
        came, went = page_view.came_and_went(was, now)
        if came or went:
            return (f'"{name}" was pressed, and the page changed: {came} of its buttons and links are new, and '
                    f"{went} are gone.")
        return ""

    async def _look(self) -> Shot:
        """The window now; once more when its controls could not be read (an app that is busy redrawing)."""
        shot = await self.shoot()
        if not _names(shot):
            await asyncio.sleep(READ_AGAIN_S)
            shot = await self.shoot()
        return shot

    async def _settle(self, shot: Shot | None = None, since: float | None = None, *, quiet: float = SETTLE_QUIET_S,
                      most: float = SETTLE_S) -> None:
        """Let the window react to an action: until it changed and then held still for ``quiet``, at most
        ``most``. Where the capture cannot tell when the screen changes (GDI, WGC), the whole ``SETTLE_S`` (after
        text went into a box, ``quiet`` more: a page's suggestions come a moment after the last key)."""
        with self._timed("settle"):
            await self._settled(shot, since, quiet, most)

    async def _settled(self, shot: Shot | None, since: float | None, quiet: float, most: float) -> None:
        wait = getattr(self.capture, "wait_change", None)
        area = tuple(shot.frame.region) if shot is not None else None
        blind = SETTLE_S + (quiet if quiet > SETTLE_QUIET_S else 0.0)
        if not callable(wait) or area is None or since is None or area[2] <= 0 or area[3] <= 0:
            await asyncio.sleep(blind)
            return
        end = time.monotonic() + most
        try:
            changed = await look(wait, area, since, min(most, SETTLE_S), limit_s=most + 1.0, name="settle")
        except Exception:  # noqa: BLE001
            changed = None
        if changed is None:
            await asyncio.sleep(max(0.0, min(blind, end - time.monotonic())))
            return
        if not changed and quiet > SETTLE_QUIET_S:
            changed = True  # nothing yet: the page still gets its moment of quiet
        while changed and time.monotonic() < end:
            left = end - time.monotonic()
            try:
                changed = await look(wait, area, time.monotonic(), min(quiet, left), limit_s=left + 1.0,
                                     name="settle")
            except Exception:  # noqa: BLE001
                return

    async def _check(self, job: str, before: Shot, now: Shot, *, alone: bool = False) -> tuple[str, str]:
        """Is the job done? ``alone``: the decision model is what called it finished, so another model must say it."""
        if self.checker is None:
            return "unsure", "nothing to check with"
        try:
            checker = getattr(self.checker, "slow", self.checker) if alone else self.checker
            state = "\n".join(_state_line(e) for e in (now.table.elements if now.table else [])[:60])
            with self._timed("check"):
                return await checker(job, before, now, state)
        except Exception as exc:
            log.info("screen job check failed: %s", error_kind(exc))
            return UNANSWERED, "the check did not answer"


# A job with more than one part, in the languages Voxling speaks: only the model knows when all of it is done.
_SEVERAL = re.compile(r"[;\n]|\b(?:and|then|both|all|each|every|also|two|three|y|luego|ambos|todos|cada|et|puis|tous|toutes|"
                      r"chaque|en|dan|beide|alle|elke)\b|(?<!\w)(?:ثم|كل|جميع|وبعد\w*)(?!\w)|\sو\w", re.I)
_DELETING = re.compile(r"\bdelet(?:e|es|ed|ing|ion)\b|\bremov(?:e|es|ed|ing|al)\b", re.I)  # in the model's own words
_KEY_ACTIONS = frozenset({"press_key", "key_down", "key_up", "hotkey"})
# Keys that leave what is picked as it is: what they do is done to that very thing.
_KEEPS_PICK = frozenset({"escape", "delete", "enter", "f2", "apps", "menu", "contextmenu", "shift", "ctrl", "alt"})
READ_AGAIN_S = 0.4
_NOW_SAYS = "and it now says"  # in what a page shows of a press: the control's own state or words changed
_GONE = "The screen changed and that element is gone or has moved."  # for the model, never shown
# For the model, about a web page (never shown):
COVERED = ("Not clicked: the page did not say that this control is what is at its place. Something may lie over it (a "
           "banner, a box, a menu), or it is drawn another way. Look at the picture: close what covers it, or click "
           "where you see it.")
GONE = ("Not clicked: that control is not on the page any more (the page drew that part anew, or went elsewhere). "
        "Look at the page as it is now.")
MOVED_AWAY = ("Not clicked: the page moved, and that control is out of view now. Look at the page as it is now.")
INSIDE = ("Not clicked: another control lies inside that one wherever Voxling could click it (a button in a card that "
          "is one link), and the click would press that other one. Press the inner control itself, or look at the "
          "picture.")
SECRET_NEAR = ("Voxling cannot tell where the keyboard is, and this page shows a field for a password, a code or a "
               "card: nothing is typed until the keyboard is seen in an ordinary field. Click into the field you "
               "mean first; a password, a code or a card number the user types themself.")
SECRET_FIELD = ("Not typed: that field is for a password, a code, or a card, account or identity number, and Voxling "
                "never types one. Finish with success false and say that the user has to type it themself.")
PAGE_SCREENS = 30.0  # the most screens one scroll of a web page goes
PAGE_QUICK = 6  # things of a web page's own list that the quick step is offered beside the window's controls
_PAGE_QUICK = frozenset({"button", "link", "tab", "menuitem", "checkbox", "radio"})  # those of them a click presses
_PLAIN_PRESSES = frozenset({"invoke", "toggle", "select", "expand", "collapse"})
TIMELINE_MOST = 400  # waits of one job that are kept in its list
_OWN_SCROLL = frozenset({"list", "tree", "combobox", "slider", "field", "document", "menu"})  # these take a scroll for themselves
AGAIN_S = 1.0  # before a question to the screen model that broke off is asked once more
NAMED_S = 1.5  # looking for the controls a job names outside the list: not found by then, the list has to do
NAMED_WORDS = 6  # the job's longest words looked for
NAMED_LISTED = 8
BEYOND_LISTED = 60  # what else is out of view, once the model scrolls
NAMED_FROM = 901  # their numbers in the list: past any of a snapshot
UNANSWERED = "unanswered"  # ``_check``: nobody said yes, no or unsure
QUICK_STANDS_AT = 0.90  # P(done) of the decision model that stands when the second look does not answer (24 done and
# not done cases: done 0.967 to 0.995, not done 0.21 at most; ``judge.DONE_YES_AT`` alone needs no second look)
SECOND_LOOK_S = 4.0  # that second look: it takes about 1.8 s, 2.7 s at the slowest tenth
SLOW_CHECK_S = 8.0  # the slower model where the decision model was not sure or silent; once more on a new connection
LOCAL_CHECK_S = 90.0  # a model on this PC
_NOT_CHECKED = ("{did}, but Voxling could not check the result: the service that looks at the screen did not answer. "
                "It may be done: look before doing any of it again, and do not say it is done.")
DECIDED_S = 3.0  # the decision model's part of the last check: no answer by then, and the slower model looks
QUICK = "quick"  # ``Action.by``: the decision model chose this step
MOVED_AT_ONCE = 12
QUICK_FAILS = 2  # times in a row without an answer: it is not asked again in this job
KEYS = "keys"  # the keys of a sum, which the job's own words name (``keypad``)
QUICK_ROW = 8  # quick presses in a row before the screen model has a look at where the job is
QUICK_COLD = 2  # times in a row it named no control: asked again only when something new came up
_AS_ASKED = 'It is done as asked: "{job}".'
_MAYBE = "the app gave an error, but it may have worked (look before you do it again)"
LOOK_AGAIN = "The user used the mouse or keyboard and then said continue: look at the screen as it is now, then go on."
_STRAY_LEFT = (" It opened a text box on the name (a second click on something selected renames it), which was not "
               "meant: Voxling pressed Escape and {kept}. Do not click it again: use its card, a toolbar button or "
               "its right-click menu.")
_STRAY_OPEN = (" It opened a text box on the name by accident (a second click on something selected renames it), and "
               "it is still open: press Escape first. Nothing else is typed or pressed until it is gone.")
_STRAY_BLOCK = ("That text box opened by accident, and typing there would rename the thing. Press Escape first, then "
                "use another way.")


def _control_id(a: Action) -> str:
    cid = str(a.args.get("id") or "").strip().lower()
    if re.fullmatch(r"#?p\d+", cid):  # a thing of a web page, from the page's own part of the list
        return cid.lstrip("#")
    return "c" + cid.lstrip("#e") if cid and not cid.startswith("c") else cid


def _with(shot: Shot, e: Element) -> Shot:
    """The same look, with this thing of a web page among the window's controls: the executor's checks look a step's
    control up there (its name is what the safety gate reads), and a page's own thing may not be in that list."""
    import copy

    table = shot.table
    if table is not None and table.get(e.n) is not None:
        return shot
    out = copy.copy(shot)
    out.table = ElementTable(elements=[*(table.elements if table is not None else ()), e],
                             window=table.window if table is not None else shot.window,
                             frame_seq=table.frame_seq if table is not None else shot.frame.seq,
                             truncated=bool(table is not None and table.truncated),
                             scrolls=bool(table is not None and table.scrolls))
    return out


def _press_key(e: Element) -> tuple:
    """A control as itself, whatever number it has in the next list: its kind, name and place."""
    return e.role, consent.fold(e.name), e.rect[0] // 8, e.rect[1] // 8


def _plain_press(a: Action) -> bool:
    """One plain press: a click with no key held, or a press of a control by its number with no value."""
    return (a.name == "click" and not a.args.get("modifiers")) or (
        a.name == CONTROL and str(a.args.get("action") or "").strip().lower() in _PLAIN_PRESSES
        and not str(a.args.get("value") or "").strip())


def _value_on(shot: Shot, e: Element) -> str | None:
    """What the window's own list says this control holds or is (ticked, expanded) in this look; None when the list
    does not have it, or has it without saying."""
    rows = [o for o in (shot.table.elements if shot.table is not None else ())
            if o.role == e.role and consent.fold(o.name) == consent.fold(e.name)]
    if len(rows) > 1:
        rows = [o for o in rows if _press_key(o) == _press_key(e)]
    if len(rows) != 1 or rows[0].secure or rows[0].value in (None, ""):
        return None
    return one_line(str(rows[0].value))


def _took(pressed: Element | None, shot: Shot, new: Shot) -> bool:
    """Did a press do what pressing that control does? A switch that is still as it was, a row that is not picked, or
    another app's window in front: something else happened."""
    if shot.window is not None and new.window is not None and shot.window.pid != new.window.pid:
        return False
    if pressed is None or pressed.role not in ("checkbox", "radio", "row", "tab"):
        return True
    key = _press_key(pressed)
    after = next((e for e in (new.table.elements if new.table is not None else ()) if _press_key(e) == key), None)
    if after is None or pressed.value in (None, "") and after.value in (None, ""):
        return True  # gone with the page it was on, or it does not say
    return after.value != pressed.value


def _shows(shot: Shot) -> frozenset:
    """What the window shows, as its controls tell it: the same twice means a press led round in a circle."""
    return frozenset((e.role, consent.fold(e.name), str(e.value or "")[:60]) for e in
                     (shot.table.elements if shot.table is not None else ()))


def _names(shot: Shot) -> str:
    return " ".join(e.name for e in shot.table.elements if e.name) if shot.table is not None else ""


_ENDS = frozenset({"cancelled", "no_kill_switch", "refused", "elevated_window", "denied", "not_in_front"})
ONE_LINE_PX = 64  # a text box up to this high (at 100% scaling) holds one line: what is typed into it is typed once


def _short(name: Any, most: int = 60) -> str:
    return " ".join(str(name or "").replace('"', "'").split())[:most]


def _elements(shot: Shot) -> list[Element]:
    return list(shot.table.elements) if shot.table is not None else []


def _one_line(box: Element, zoom: float = 1.0) -> bool:
    return 0 < box.rect[3] <= ONE_LINE_PX * zoom


def _zoom_of(display: Any, frame: Frame) -> float:
    """Picture px for one px at 100% scaling: the display's own scaling, times how much the picture was made smaller."""
    try:
        scale = float(getattr(display, "scale", 1.0) or 1.0)
    except (TypeError, ValueError):
        scale = 1.0
    return max(0.5, min(4.0, scale * frame.width / max(1, frame.region[2])))


def _cut(value: str) -> bool:
    """Is this what a look kept of a longer text (``win.uia`` keeps 199 characters and puts "…" after them)?"""
    return len(value) >= 199 and value.endswith("\u2026")


def _has(value: str | None, text: str) -> bool | None:
    """Does a box that reads ``value`` hold ``text``? None when that cannot be told: the box was not read, or only
    its beginning was and the text is not in that."""
    if value is None:
        return None
    want = fold(text)
    if not want:
        return False
    if not _cut(value):
        return want in fold(value)
    head = fold(value[:-1])
    return True if want in head or (head and want.startswith(head)) else None


def _title_key(shot: Shot) -> str:
    """The window's title as a name for where a job is: another chat or another page has another one. A count of
    new messages in it is left out."""
    title = (shot.window.title if shot.window is not None else "") or ""
    return consent.fold(re.sub(r"^\(\d+\+?\)\s*|\s*\(\d+\+?\)$", "", title.strip()))


def _shown(shot: Shot, box: Element, text: str) -> bool:
    """Does anything in the window but the box itself show this text (a guest's chip, a message that was sent)?"""
    want = fold(text)
    return any(e.name and not e.secure and _field_key(e) != _field_key(box)
               and (want in fold(e.name) if len(want) >= 3 else fold(e.name) == want) for e in _elements(shot))


def _unseen(a: Action) -> bool:
    """A step that shows nothing in the window when it works: a wait, the volume and media keys. Doing one a third
    time is not going round in a circle."""
    if a.name == "wait":
        return True
    keys = {re.sub(r"[\s_\-]", "", _key_name(k)) for k in _keys_arg(a.args) if k} if a.name in _KEY_ACTIONS else set()
    return bool(keys) and all(k.startswith(("vol", "mute", "media", "nexttrack", "prevtrack", "playpause")) for k in keys)


def _the_one(e: Element, shot: Shot) -> Element | None:
    """The only control of the window with this one's kind and name; None when there is none, or more than one."""
    same = [o for o in _elements(shot) if _named_as(o, e)]
    return same[0] if len(same) == 1 else None


def _named_as(a: Element, b: Element) -> bool:
    return a.role == b.role and consent.fold(a.name) == consent.fold(b.name)


def _aimed(a: Action, was: Element, at: Element) -> Action:
    """The same step on a control that is somewhere else now: a click goes to the same part of it."""
    if a.name == CONTROL:
        return a
    x, y = (new + (float(p) - old) * size / max(1, before) for p, old, before, new, size in zip(
        (a.args["x"], a.args["y"]), was.rect[:2], was.rect[2:], at.rect[:2], at.rect[2:]))
    return Action(a.name, {**a.args, "x": x, "y": y}, a.call_id, a.intent, a.confirm, a.by)


def _alike(a: Shot, b: Shot) -> bool:
    """Does the window look the same in both, and list the same?"""
    return (a.window.hwnd if a.window else 0) == (b.window.hwnd if b.window else 0) \
        and changed_box(a.image, b.image) is None and _shows(a) == _shows(b)


def _drawing(e: Element | None, shot: Shot) -> bool:
    """A "button" that takes much of the window is a surface an app draws on (a menu bar, a time line, a map). Not one
    whose name says that pressing it is a risk."""
    return e is not None and e.role == "button" and not label_risk(e.name, e.role) \
        and e.rect[2] * e.rect[3] >= BIG_SHARE * shot.frame.width * shot.frame.height


def _listed(shot: Shot, page: Any, thing: Element) -> Element:
    """The window's own control for a thing of the page, where its list has one (that is what a step through the
    app acts on, as it always did); else the page's thing itself."""
    for e in (shot.table.elements if shot.table is not None else ()):
        if e.role == thing.role:
            same = page.item(e)
            if same is not None and same.n == thing.n:
                return e
    return thing


def _same_box(a: Element, b: Element) -> bool:
    """Is this the same text box, read twice (once from the list of controls, once as the one with the keyboard)?"""
    return _field_key(a) == _field_key(b) or (a.role in _FIELDS and b.role in _FIELDS and _inside(a.rect, b.rect)
                                              and _inside(b.rect, a.rect))


def _box_now(box: Element, shot: Shot) -> Element | None:
    """The same text box in a later look: at its place, or the only one of its name when it has moved (a box that
    makes chips of what is typed moves along with them)."""
    boxes = _fields(shot)
    at = next((e for e in boxes if _field_key(e) == _field_key(box)), None)
    if at is not None:
        return at
    named = [e for e in boxes if (e.role, e.automation_id, consent.fold(e.name)) ==
             (box.role, box.automation_id, consent.fold(box.name))]
    return named[0] if len(named) == 1 and (box.name or box.automation_id) else None


def _fingerprint(shot: Shot, skip: Element | None = None) -> bytes:
    """The window's picture, coarse: the same again means it looks the same. The text box with the keyboard is left
    out (its caret blinks; what it holds is told apart by its value)."""
    try:
        from PIL import Image, ImageDraw

        small = shot.image.convert("L")
        if skip is not None and skip.rect[2] > 0 and skip.rect[3] > 0:
            x, y, w, h = skip.rect
            ImageDraw.Draw(small).rectangle((x, y, x + w, y + h), fill=0)
        return bytes(v >> 4 for v in small.resize((48, 30), Image.BOX).tobytes())
    except Exception:  # noqa: BLE001 - no picture to compare: the controls alone tell
        return b""


def _focused_field(shot: Shot) -> Element | None:
    e = shot.focus
    return e if e is not None and e.role in _FIELDS and not e.secure else None


def _fields(shot: Shot) -> list[Element]:
    """The window's text boxes, with the one that has the focus wherever it sits."""
    out = [e for e in (shot.table.elements if shot.table is not None else ()) if e.role in _FIELDS]
    own = _focused_field(shot)
    return out if own is None or _field_key(own) in {_field_key(e) for e in out} else [*out, own]


def _field_key(e: Element) -> tuple:
    return e.role, e.automation_id, consent.fold(e.name), e.rect[0] // 8, e.rect[1] // 8


def _inside(inner: tuple, outer: tuple, margin: int = 12, share: float = 0.6) -> bool:
    """Does ``inner`` lie mostly in ``outer`` (x, y, w, h; a little larger is fine)?"""
    x0, y0 = max(inner[0], outer[0] - margin), max(inner[1], outer[1] - margin)
    x1 = min(inner[0] + inner[2], outer[0] + outer[2] + margin)
    y1 = min(inner[1] + inner[3], outer[1] + outer[3] + margin)
    area = inner[2] * inner[3]
    return area > 0 and x1 > x0 and y1 > y0 and (x1 - x0) * (y1 - y0) >= share * area


def _around(image: Any, at: tuple[int, int], reach: int = 14) -> Any:
    x, y = at
    return image.crop((max(0, x - reach), max(0, y - reach), min(image.width, x + reach), min(image.height, y + reach)))


def _state_line(e: Element) -> str:
    name = one_line(e.name)[:60]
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


_HELD_KEYS = frozenset({"ctrl", "control", "alt", "win", "shift", "cmd", "meta"})


def _puts_text(names: list[str]) -> bool:
    """Do these keys put a character into a field (a letter, a digit, a space, a sign by its name), or text that
    was there before: a paste (Ctrl+V, Shift+Insert, Win+V: the clipboard's history), or what Ctrl+Z and Ctrl+Y
    bring back? Enter, Tab, the arrows and any other shortcut with Ctrl or Alt do not."""
    from ..core import keys as key_table

    keys = [k for name in names for k in str(name).lower().split("+") if k.strip()]
    if any(str(name).strip() == "+" or str(name).endswith("++") for name in names):
        keys.append("plus")  # ("+" by itself, or "shift++": the sign is lost where the keys are split at it)
    held: set[str] = set()
    rest: list[str] = []
    for k in keys:
        try:  # by the key table's own names: "spacebar" is space, "forwardslash" is "/", "leftbracket" is "["
            known = key_table.canonical(k)
        except (ValueError, TypeError):  # (a name the table does not have)
            known = re.sub(r"(?<=[a-z0-9])[\s_\-]+(?=[a-z0-9])", "", k.strip()) or k
        side = key_table.base_modifier(known) or (known if known in _HELD_KEYS else None)
        if known in ("ralt", "altgr"):
            held |= {"ctrl", "alt"}  # AltGr: Ctrl and Alt at once on most keyboards
        elif side:
            held.add({"control": "ctrl", "cmd": "win", "meta": "win"}.get(side, side))
        else:
            rest.append(known)

    def sign(k: str) -> bool:
        return len(k) == 1 or k in _SIGN_KEYS or (k.startswith("num") and k[-1:].isdigit())

    if ("ctrl" in held and set(rest) & {"v", "y", "z"} and "alt" not in held) or ("shift" in held and "insert" in rest):
        return True
    if "win" in held:  # the clipboard's history, dictation, the panel of signs and faces
        return bool(set(rest) & {"v", "h", ".", ";", "period", "semicolon"})
    if "alt" in held:
        # A character by its number (Alt and digits of the number pad), or one of a key's third signs (Ctrl+Alt,
        # which is AltGr). Alt with a letter alone is a menu's shortcut.
        numbers = bool(rest) and all(k.startswith("num") and k[-1:].isdigit() for k in rest)
        return numbers or ("ctrl" in held and any(sign(k) for k in rest))
    if held - {"shift"}:
        return False
    # Insert, alone too: with Shift it pastes, and Shift may be held by an earlier step (fourth review). Alone it
    # only switches overwriting on, so nothing is lost by not pressing it in a secret field.
    return any(sign(k) or k == "insert" for k in rest)


# Keys that put a sign into a field, by the names a model gives them.
_SIGN_KEYS = frozenset(
    "space period dot fullstop minus hyphen dash comma plus slash backslash semicolon colon equals equal apostrophe "
    "quote underscore at hash asterisk add subtract decimal multiply divide tilde grave backtick bracketleft "
    "bracketright numpad_add numpad_subtract numpad_decimal oem_period oem_comma oem_minus oem_plus "
    # ... and by the key table's own names (``core.keys``), which the list above did not have (third review).
    "numpadadd numpadsubtract numpaddecimal numpadmultiply numpaddivide forwardslash leftbracket rightbracket lbracket "
    "rbracket spacebar oemperiod oemcomma oemminus oemplus numpad_multiply numpad_divide".split())


def _key_name(key: Any) -> str:
    k = str(key).strip()
    low = k.lower().replace(" ", "") or " "
    low = re.sub(r"^(control|ctrl|alt|shift|super|meta|win)_[lr]$", r"\1", low)  # "Control_L", as a Linux desktop says it
    return _KEY_ALIASES.get(low, low)


class NoLook(Exception):
    """Windows gave no look at the screen within the limits."""


def _done_question(job: str) -> str:
    return (f"The user asked: {job!r}. Comparing BEFORE (when the job started) with NOW, is this job "
            "completely done as asked? Judge only what you see.")


def model_checker(make_provider: Callable[[str], Any], spec: str, effort: str = "low", *,
                  usage: Usage | None = None, decider: Callable[[], Any] | None = None) -> Checker:
    """The done-check: the same yes / no / unsure question ``check`` asks, before and after the job.

    With ``decider`` the decision model is asked first (``decided_done``). Only its sure yes counts, with nothing to say
    why; anything else goes to the slower model, whose word it then is, as without one. ``slow`` on the result is that
    slower check alone, for a job that the decision model itself called finished.

    Every way out is bounded (25 Dec 2026: the slower model's connection died, and a job whose result had been seen
    waited 41 s for it, until the user gave up): the decision model has ``DECIDED_S``. Was it sure enough
    (``QUICK_STANDS_AT``), the slower one has ``SECOND_LOOK_S`` to say otherwise, and the quick yes stands when it does
    not answer. Else the slower one has ``SLOW_CHECK_S``, twice (with a Voxling key, where both would count, the time of
    both at once); ``TimeoutError`` after that, or its own error."""
    from .live.base import close_stream
    from .live.prompt import check_messages, parse_check

    async def ask(provider: Any, job: str, before: Shot, now: Shot, state: str) -> tuple[str, str]:
        messages = check_messages(_done_question(job), await asyncio.to_thread(_jpeg, now), state=state,
                                  before=await asyncio.to_thread(_jpeg, before))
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

    async def slow(job: str, before: Shot, now: Shot, state: str, *, limit_s: float = 0.0,
                   tries: int = 2) -> tuple[str, str]:
        while True:
            provider = make_provider(spec)
            local = getattr(provider, "local", False) is True
            limit = LOCAL_CHECK_S if local else (limit_s or SLOW_CHECK_S)
            if tries > 1 and service.is_voxling_key(getattr(provider, "_key", "")):
                limit, tries = limit * tries, 1
            tries = 1 if local else tries
            try:
                return await within(ask(provider, job, before, now, state), limit, what="the check of a screen job",
                                    logger=log)
            except TimeoutError:
                tries -= 1
                if tries <= 0:
                    raise

    if decider is None:
        return slow

    async def check(job: str, before: Shot, now: Shot, state: str) -> tuple[str, str]:
        from .live.judge import DONE_YES_AT

        sure = await decided_done(decider, job, before, now, state)
        if sure is None or sure < QUICK_STANDS_AT:
            return await slow(job, before, now, state)
        if sure >= DONE_YES_AT:
            return "yes", ""
        try:
            return await slow(job, before, now, state, limit_s=SECOND_LOOK_S, tries=1)
        except Exception as exc:  # noqa: BLE001 - it had its chance to say otherwise
            log.info("screen job: the second look did not answer (%s); the quick check's yes stands", error_kind(exc))
            return "yes", ""

    check.slow = slow  # type: ignore[attr-defined]
    return check


async def decided_done(decider: Callable[[], Any], job: str, before: Shot, now: Shot, state: str) -> float | None:
    """P(the job is done) by the decision model, from both pictures and the text read from the window now; None when
    there is no such model or it did not answer in time."""
    from .live.judge import Evidence, ask_decision

    try:
        backend = decider()
        if not measured(backend):
            return None
        ev = Evidence(question=_done_question(job), now=await asyncio.to_thread(_jpeg, now),
                      before=await asyncio.to_thread(_jpeg, before), state=state)
        got = await asyncio.wait_for(ask_decision(backend, ev), DECIDED_S)
    except Exception as exc:  # noqa: BLE001 - the slower check does it then
        log.info("screen job: the quick check did not answer (%s)", error_kind(exc))
        return None
    if got is None:
        return None
    log.info("screen job: quick check %.3f (%.0f ms)", got[0], got[2])
    return got[0]


def _jpeg(shot: Shot) -> bytes:
    buf = io.BytesIO()
    shot.image.save(buf, "JPEG", quality=88)
    return buf.getvalue()
