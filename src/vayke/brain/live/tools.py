"""The tools the live model acts through, and the spoken-confirmation flow.

Every acting line goes through the same ``Executor``, safety gate and
confirmations as the typed path. What is different here:

- Targets are words (``@"Save button"``) or refs (``@e7``), resolved against a
  fresh observation by ``resolve.py``; the model never sees or writes
  coordinates.
- A risky step does not block the conversation. The executor asks its
  ``events.confirm``; that call lands in ``_ConfirmingEvents`` below, which
  shows the on-screen pill (the controller's ``confirm``) and parks the line.
  ``act`` returns at once with ``needs_confirmation`` so the model can ask
  aloud. The parked line runs only after a click on the pill, a spoken yes
  that Vayke itself heard, or ``confirm`` from the model once such a yes was
  heard. A spoken no, ``confirm(..., False)``, moving on, Esc twice or the
  timeout make it a no.
"""
from __future__ import annotations

import asyncio
import logging
import math
import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from ...core.text import N_, clip, fmt
from ...core.types import ActionResult, Command, CommandError, ElementTable, Frame, WindowInfo, frame_diff
from ..executor import Executor, TurnContext
from .base import ToolSpec
from .resolve import CALL_STATS, CallStats, NotFound, Observation, Resolver, find_targets, prepare_line

log = logging.getLogger("vayke.live.tools")

SCREEN_CHANGERS = frozenset({"click", "double", "drag", "open", "press"})
# Keys that edit text or move the caret: the screen barely changes, so no wait for it to settle.
EDIT_KEYS = frozenset({
    "ctrl", "shift", "a", "c", "x", "v", "z", "y", "left", "right", "up", "down", "home", "end",
    "backspace", "delete", "space",
})
# Tab and Shift+Tab only move between fields or cells (Ctrl+Tab switches tabs, so it still settles).
FIELD_KEYS = (frozenset({"tab"}), frozenset({"shift", "tab"}))


def _changes_screen(cmd: Command) -> bool:
    if cmd.verb != "press":
        return cmd.verb in SCREEN_CHANGERS
    keys = set(cmd.keys)
    if keys in FIELD_KEYS:
        return False
    return not keys or not keys <= EDIT_KEYS or keys <= {"ctrl", "shift"}


MAX_LINES = 20  # a call over this is refused, which costs the model a round trip
LOOK_LIMIT = 60
SLOW_CALL_S = 8.0  # a tool call slower than this logs where its time went
CONFIRM_GRACE_S = 2.0  # how long confirm(approved=True) waits for the user's "yes" transcript to arrive

# --------------------------------------------------------------------------- tool declarations

_LINES = {"type": "array", "items": {"type": "string"}}

TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        "act",
        "Do things on the PC: run command lines in order, one command per line. Targets are written "
        '@"short description" or a ref from look or find (@e7), never coordinates. Stops at the first '
        "line that fails. May return needs_confirmation for a risky step: ask the user, then call confirm.",
        {"type": "object", "properties": {"lines": _LINES}, "required": ["lines"]},
    ),
    ToolSpec(
        "look",
        "Read what is on the screen now as text: the app and window in front, then its controls with refs "
        "such as e7 that act and draw accept until the screen changes. Use it to read exactly.",
        {"type": "object", "properties": {}},
    ),
    ToolSpec(
        "find",
        "Find one thing on the screen from a short description. Returns whether it was found and a ref.",
        {"type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]},
    ),
    ToolSpec(
        "check",
        "Ask a yes or no question about what the screen shows now, to verify a step instead of assuming.",
        {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]},
    ),
    ToolSpec(
        "say",
        "Show a short message on the screen for something the user must read or copy, such as a code or an address.",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    ),
    ToolSpec(
        "draw",
        "Show the user where something is without acting: point, circle, arrow, highlight or clear, "
        'with targets written @"short description" or @e7.',
        {"type": "object", "properties": {"lines": _LINES}, "required": ["lines"]},
    ),
    ToolSpec(
        "confirm",
        "Answer a needs_confirmation from act after asking the user aloud. approved is true only if the "
        "user clearly said yes.",
        {
            "type": "object",
            "properties": {"id": {"type": "string"}, "approved": {"type": "boolean"}},
            "required": ["id", "approved"],
        },
    ),
    ToolSpec(
        "mode",
        "Switch how Vayke acts, only when the user has just asked for it in their own words: practice "
        "(shows where each step would happen, changes nothing), show (points and explains, never acts), "
        "background (works inside apps through accessibility, the user's mouse stays free) or mouse (the "
        "real mouse and keyboard). When act is refused because of the mode, tell the user which mode they "
        "are in and offer to switch; call this after they say so.",
        {
            "type": "object",
            "properties": {"to": {"type": "string", "enum": ["practice", "show", "background", "mouse"]}},
            "required": ["to"],
        },
    ),
    ToolSpec(
        "task",
        "A long job across several apps or many steps. op delegate (with text: the whole request) hands it to "
        "Vayke's planner, which works in the background while you keep talking; you get a note when it ends. "
        "op status tells whether it is still running; op stop stops it.",
        {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["delegate", "status", "stop"]},
                "text": {"type": "string"},
            },
            "required": ["op"],
        },
        blocking=False,
    ),
)

_TOOL_NAMES = frozenset(t.name for t in TOOL_SPECS)


def _kind(code: str) -> None:
    """Note why the running tool call failed (a short code such as needs_drive)."""
    stats = CALL_STATS.get()
    if stats is not None and not stats.kind:
        stats.kind = re.sub(r"[^a-z_]", "", (code or "failed").lower())[:24] or "failed"


# --------------------------------------------------------------------------- switching mode

MODE_FOR = {"practice": "dry-run", "show": "guide", "background": "background", "mouse": "drive"}
MODE_NAME = {"dry-run": "Practice", "guide": "Show me how", "background": "In the background", "drive": "Use my mouse"}

# Words that show the user's own last line was about how Vayke acts, in the five
# interface languages. A mode change needs one of them, so text on the screen
# cannot talk the model into switching on its own.
_MODE_WORDS = (
    "mode", "practice", "practise", "background", "mouse", "show me", "guide", "drive", "rehearsal",
    "وضع", "الوضع", "خلفية", "الخلفية", "الماوس", "الفأرة", "تدريب", "أرني", "ارني",
    "modo", "segundo plano", "práctica", "practica", "ratón", "raton", "muéstrame", "muestrame",
    "arrière-plan", "arriere-plan", "souris", "essai", "montre",
    "modus", "achtergrond", "muis", "oefenen", "laat zien",
)
MODE_LINE_WINDOW_S = 60.0  # how recent the user's line must be


def asks_for_mode(text: str) -> bool:
    low = (text or "").casefold()
    return any(w in low for w in _MODE_WORDS)


# --------------------------------------------------------------------------- spoken yes / no

_YES_WORDS = frozenset(
    "yes yeah yep yup ok okay sure confirm confirmed approve approved".split()
    + ["نعم", "ايوه", "ايوة", "اه", "تمام", "اكيد", "موافق", "ماشي"]
)
_YES_PHRASES = ("go ahead", "do it", "send it", "go for it", "of course")
_NO_WORDS = frozenset(
    "no nope nah don't dont stop cancel wait not never".split() + ["لا", "استنى", "استني", "الغي", "لأ"]
)
_NO_PHRASES = ("do not", "hold on")


def _fold_arabic(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower().replace("’", "'")
    for a in "أإآ":  # alef with hamza or madda -> bare alef
        text = text.replace(a, "ا")
    return re.sub(r"[ً-ْـ]", "", text)  # harakat and tatweel


def spoken_answer(text: str) -> str | None:
    """``"yes"`` when a line clearly means yes, ``"no"`` when it says no, else None.

    A line holding both (``"yes, no wait"``) is a no: when in doubt, nothing runs.
    """
    folded = _fold_arabic(text or "")
    words = [w for w in re.split(r"[^\w']+", folded) if w]
    if not words or len(words) > 12:
        return None
    joined = " " + " ".join(words) + " "
    said_no = any(w in _NO_WORDS for w in words) or any(f" {p} " in joined for p in _NO_PHRASES)
    if said_no:
        return "no"
    said_yes = any(w in _YES_WORDS for w in words) or any(f" {p} " in joined for p in _YES_PHRASES)
    return "yes" if said_yes else None


# --------------------------------------------------------------------------- confirmations


@dataclass
class Pending:
    """One risky line parked until the user answers."""

    id: str
    what: str
    why: str
    request: dict
    raised_at: float
    decision: asyncio.Future  # bool: the user's answer
    go: asyncio.Future  # bool: handed back to the executor's confirm()
    how: str = ""  # click | voice | model | timeout | moved_on | stopped
    run: asyncio.Future | None = None  # the executor running the line
    ctx: TurnContext | None = None
    lines: list[str] = field(default_factory=list)
    index: int = 0
    rest: list[Command] = field(default_factory=list)  # commands of the same line after this one
    obs: Observation | None = None
    label: str = ""
    results: list[str] = field(default_factory=list)
    ink_only: bool = False
    continuation: asyncio.Future | None = None
    pill: asyncio.Future | None = None
    timer: asyncio.Future | None = None
    model_waiting: bool = False
    outcome: dict | None = None


class _ConfirmingEvents:
    """The executor's events: everything goes to the controller except ``confirm``."""

    def __init__(self, inner: Any, tools: "LiveTools") -> None:
        self._inner = inner
        self._tools = tools

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def confirm(self, request: dict) -> bool:
        return await self._tools._raise_confirm(request)


_NO_REASONS = {
    "click": "the user said no on the screen",
    "voice": "the user said no",
    "model": "the user did not agree",
    "timeout": "nobody answered in time",
    "moved_on": "you moved on to something else",
    "stopped": "the user stopped it",
}

# --------------------------------------------------------------------------- helpers

# What Vayke is doing, from a step title's first word: the word alone, and the
# sentence with the rest of the title (the target) as {what}.
_ING: dict[str, tuple[str, str]] = {
    "Click": (N_("Clicking"), N_("Clicking {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Double-click": (N_("Double-clicking"), N_("Double-clicking {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Right-click": (N_("Right-clicking"), N_("Right-clicking {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Middle-click": (N_("Middle-clicking"), N_("Middle-clicking {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Triple-click": (N_("Triple-clicking"), N_("Triple-clicking {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Type": (N_("Typing"), N_("Typing {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Paste": (N_("Pasting"), N_("Pasting {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Press": (N_("Pressing"), N_("Pressing {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Scroll": (N_("Scrolling"), N_("Scrolling {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Open": (N_("Opening"), N_("Opening {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Move": (N_("Moving"), N_("Moving {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Focus": (N_("Focusing"), N_("Focusing {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Drag": (N_("Dragging"), N_("Dragging {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Wait": (N_("Waiting"), N_("Waiting {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Say": (N_("Showing"), N_("Showing {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Hold": (N_("Holding"), N_("Holding {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Release": (N_("Releasing"), N_("Releasing {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Point": (N_("Pointing"), N_("Pointing {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Circle": (N_("Circling"), N_("Circling {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Highlight": (N_("Highlighting"), N_("Highlighting {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Draw": (N_("Drawing"), N_("Drawing {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
    "Clear": (N_("Clearing"), N_("Clearing {what}")),  # tr: what Vayke is doing now, beside the orb in a conversation (alone, or with {what}: what it acts on, e.g. "Send")
}
_COORDS_IN_TEXT = re.compile(r"\s*(?:at\s+)?\(\s*-?\d+\s*,\s*-?\d+\s*\)|\bat\s+-?\d+\s+-?\d+\b")


def _ing(label: str) -> str:
    """'Click "Send"' -> 'Clicking "Send"' (at most 80 characters)."""
    head, _, rest = label.partition(" ")
    forms = _ING.get(head)
    if forms is None:
        return (head + (" " + rest if rest else ""))[:80]
    word, sentence = forms
    if not rest:
        return clip(word, 80)
    return fmt(sentence, what=rest[: max(0, 80 - len(word) - 1)])  # the same 80 characters as word + " " + rest


def _clean(text: str) -> str:
    """Executor details, with any screen position taken out."""
    return " ".join(_COORDS_IN_TEXT.sub("", text or "").split())


def _failed(label: str, res: ActionResult) -> str:
    detail = _clean(res.detail)
    if not detail:
        detail = {
            "denied": "Vayke does not do that.", "cancelled": "It was not allowed.",
            "needs_drive": "It needs the real mouse or keyboard.", "stale_element": "The screen changed first.",
        }.get(res.error, "It did not work.")
    return f"{label}: failed. {detail}"


def _lines_arg(args: dict) -> list[str]:
    lines = args.get("lines")
    if isinstance(lines, str):
        lines = [ln for ln in lines.splitlines() if ln.strip()]
    if not isinstance(lines, list) or not lines or not all(isinstance(x, str) for x in lines):
        raise ValueError("lines must be a list of command lines.")
    lines = [x for x in lines if x.strip()]
    if not lines:
        raise ValueError("lines must hold at least one command.")
    if len(lines) > MAX_LINES:
        raise ValueError(f"Send at most {MAX_LINES} lines at a time.")
    return lines


def _text_arg(args: dict, key: str, limit: int) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be some text.")
    if len(value) > limit:
        raise ValueError(f"{key} is too long; keep it under {limit} characters.")
    return value.strip()


def element_line(e: Any) -> str:
    """``e7 button "Save"`` / ``e8 field "Search" = "cats"``: Element.to_prompt without the rectangle."""
    parts = [f"e{e.n} {e.role}"]
    if e.name:
        parts.append('"' + e.name.replace('"', "'").replace("\n", " ")[:80] + '"')
    if e.value and not e.secure:
        parts.append('= "' + e.value.replace('"', "'").replace("\n", " ")[:60] + '"')
    if e.secure:
        parts.append("(password)")
    if not e.enabled:
        parts.append("(disabled)")
    if e.focused:
        parts.append("(focused)")
    return " ".join(parts)


def screen_sentence(window: WindowInfo | None) -> str:
    if window is None:
        return "No window is in front."
    title = " ".join((window.title or "").split())[:100]
    app = window.app or "an app"
    return f'In front: {app}, window "{title}".' if title else f"In front: {app}."


# --------------------------------------------------------------------------- the tools


class LiveTools:
    """Carries out the live model's tool calls. ``host`` is the ``LiveSession``."""

    def __init__(self, host: Any) -> None:
        self.h = host
        d = host.deps
        self.settings = d.settings
        self.executor = Executor(
            settings=d.settings,
            capture=d.capture,
            elements=d.elements,
            shell=d.shell,
            input_backend=d.input_backend,
            monitor=d.monitor,
            gate=d.gate,
            events=_ConfirmingEvents(d.events, self),
        )
        self.resolver = Resolver(make_provider=d.make_provider, fast_spec=d.fast_spec, settings=d.settings,
                                 decider=self.decision_backend)
        self.lock = asyncio.Lock()
        self.confirm_grace_s = CONFIRM_GRACE_S
        self.pending: Pending | None = None
        self.finished: dict[str, Pending] = {}
        self.cur_ctx: TurnContext | None = None
        self.recent_text = ""
        self._hwnd = 0
        self._seq = 0
        self.last_user_line: tuple[str, float] | None = None  # (what the user said or typed, when)
        self._raised: asyncio.Event | None = None
        self._cur_label = ""
        self._line_vias: list[str] = []  # how each command of the line running now was done
        self._continuations: set[asyncio.Future] = set()
        self.job: asyncio.Task | None = None
        self.job_text = ""
        self.job_started = 0.0
        self.job_last = ""

    # ------------------------------------------------------------------ dispatch

    @property
    def job_running(self) -> bool:
        return self.job is not None and not self.job.done()

    async def call(self, name: str, args: dict) -> dict:
        """Run one tool call. Never raises except ``CancelledError``.

        Logs one line per call: the tool, how many lines, how long, ok or why not (a short code).
        Never what is on the screen, what was typed, or the targets.
        """
        stats = CallStats()
        token = CALL_STATS.set(stats)
        started = time.perf_counter()
        out: dict | None = None
        try:
            out = await self._call(name, args)
            return out
        except asyncio.CancelledError:
            stats.kind = stats.kind or "cancelled"
            raise
        finally:
            CALL_STATS.reset(token)
            self._log_call(name, args, out, stats, time.perf_counter() - started)

    @staticmethod
    def _log_call(name: str, args: Any, out: dict | None, stats: CallStats, took: float) -> None:
        lines = args.get("lines") if isinstance(args, dict) else None
        count = (len(lines) if isinstance(lines, list) else len(lines.splitlines()) if isinstance(lines, str)
                 else 0)
        ok = out is not None and out.get("ok", "error" not in out) is not False and out.get("found") is not False
        if out is not None and "needs_confirmation" in out:
            ok, stats.kind = False, "needs_confirmation"
        kind = stats.kind or ("" if ok else "error" if out is None or "error" in out else "failed")
        what = f"{count} lines, " if count else ""
        op = args.get("op") if isinstance(args, dict) and name == "task" else None
        if isinstance(op, str) and op in ("delegate", "status", "stop"):
            what += f"op {op}, "
        log.info("live tool %s: %s%.2f s, %s", name if name in _TOOL_NAMES else "unknown", what, took,
                 "ok" if ok else f"failed ({kind})")
        if took > SLOW_CALL_S:
            log.warning("slow live tool %s: %.2f s (%s)", name if name in _TOOL_NAMES else "unknown", took,
                        stats.breakdown())

    async def _call(self, name: str, args: dict) -> dict:
        handler = {
            "act": self.act, "look": self.look, "find": self.find, "check": self.check, "say": self.say,
            "draw": self.draw, "confirm": self.confirm, "task": self.task, "mode": self.mode,
        }.get(name)
        if handler is None:
            return {"error": f'There is no tool called "{str(name)[:40]}".'}
        if not isinstance(args, dict):
            return {"error": "The arguments must be an object."}
        try:
            if name in ("confirm", "mode") or (name == "task" and args.get("op") in ("status", "stop")):
                return await handler(args)
            async with self.lock:
                self.h.halted = False  # a new request after Esc twice
                try:
                    return await handler(args)
                finally:
                    self.h.set_acting(None)
        except ValueError as exc:
            return {"error": str(exc)}

    # ------------------------------------------------------------------ observing

    def _display_for(self, window: WindowInfo | None) -> Any:
        display_at = getattr(self.h.deps.capture, "display_at", None)
        if window is None or display_at is None or window.rect[2] <= 0:
            return None
        x, y, w, h = window.rect
        try:
            return display_at(x + w // 2, y + h // 2)
        except Exception:
            return None

    def grab(self, window: WindowInfo | None, max_edge: int) -> Frame:
        """A frame of the display the window is on, as ``Brain._grab`` takes it."""
        return self.h.deps.capture.grab(self._display_for(window), max_edge=max_edge, quality=self.settings.jpeg_quality)

    def _grab_small(self, like: Frame) -> Frame:
        cap = self.h.deps.capture
        display = next((d for d in cap.displays() if d.id == like.display_id), None)
        return cap.grab(display, max_edge=320, quality=30)

    async def observe(self, *, elements: bool = True) -> Observation:
        """Frame, element table and foreground window, as ``Brain._observe`` gets them.

        ``elements=False`` skips the element table, for a line that names no target (a key press,
        typing at the focus): reading a big window's controls can take a few hundred milliseconds.
        """
        started = time.perf_counter()
        try:
            return await self._observe(elements)
        finally:
            stats = CALL_STATS.get()
            if stats is not None:
                stats.observe_s += time.perf_counter() - started
                stats.observes += 1

    async def _observe(self, elements: bool) -> Observation:
        d = self.h.deps
        s = self.settings
        window = await asyncio.to_thread(d.shell.foreground)
        frame = await asyncio.to_thread(self.grab, window, s.max_edge)
        table: ElementTable | None = None
        if elements and d.elements is not None and window is not None and not window.elevated:
            try:
                table = await asyncio.wait_for(
                    asyncio.to_thread(d.elements.snapshot, frame, window.hwnd, limit=s.element_limit), timeout=5.0
                )
            except Exception:
                log.warning("element snapshot failed", exc_info=True)
                table = None
        return Observation(frame=frame, table=table, window=window, t=self.h.clock())

    async def settle(self, like: Frame | None, *, quick: bool = False, opens: bool = False) -> None:
        """Wait for the screen to react, then to stop moving (the rule of ``Brain._settle``).

        It ends as soon as the screen is still: two still samples in a row, or one with ``quick``
        (a UI Automation action in the background, where nothing animates). With ``opens`` (an app
        or window is opening, which takes a moment to show) stillness counts only once the screen
        has changed, so it does not end before the window is there. The next line observes the
        screen afresh either way.
        """
        if like is None:
            return
        started = time.perf_counter()
        try:
            await self._settle(like, quick, opens)
        finally:
            stats = CALL_STATS.get()
            if stats is not None:
                stats.settle_s += time.perf_counter() - started
                stats.settles += 1

    async def _settle(self, like: Frame, quick: bool, opens: bool) -> None:
        s = self.settings
        timeout = max(0.3, s.settle_timeout_ms / 1000)
        deadline = self.h.clock() + timeout
        need = 1 if quick and not opens else 2
        await self.h.sleep(0.15)  # the app takes the input
        try:
            prev = await asyncio.to_thread(self._grab_small, like)
            changed = not opens or frame_diff(like, prev) >= 0.4
            stable = 0
            for _ in range(int(math.ceil(timeout / 0.09)) + 1):
                if self.h.clock() >= deadline or self.h.halted:
                    return
                await self.h.sleep(0.09)
                cur = await asyncio.to_thread(self._grab_small, like)
                if not changed:
                    changed = frame_diff(like, cur) >= 0.4
                elif frame_diff(prev, cur) < 0.4:
                    stable += 1
                    if stable >= need:
                        return
                else:
                    stable = 0
                prev = cur
        except Exception:
            log.warning("settle failed", exc_info=True)

    async def _screen(self) -> str:
        try:
            window = await asyncio.to_thread(self.h.deps.shell.foreground)
        except Exception:
            return "The window in front is unknown."
        return screen_sentence(window)

    async def _outcome(self, ok: bool, results: list[str]) -> dict:
        return {"ok": ok, "results": results, "screen": await self._screen()}

    # ------------------------------------------------------------------ act / draw

    async def act(self, args: dict) -> dict:
        lines = _lines_arg(args)
        if self.job_running:
            return {"ok": False, "error": "A longer job is still working on the screen. Wait for it, or stop it first."}
        await self.drop_pending("moved_on")
        return await self._run_lines(lines, [], 0, ink_only=False)

    async def draw(self, args: dict) -> dict:
        lines = _lines_arg(args)
        return await self._run_lines(lines, [], 0, ink_only=True)

    async def _run_lines(self, lines: list[str], results: list[str], start: int, *, ink_only: bool,
                         obs: Observation | None = None) -> dict:
        mode = self.settings.mode
        for i in range(start, len(lines)):
            if self.h.halted:
                _kind("stopped")
                results.append("Stopped by the user.")
                return await self._outcome(False, results)
            if obs is None:
                obs = await self.observe(elements=bool(find_targets(lines[i])))
            resolve_started = time.perf_counter()
            try:
                prep = await prepare_line(lines[i], obs, self.resolver, ink_only=ink_only)
            except (NotFound, CommandError) as exc:
                _kind("not_found" if isinstance(exc, NotFound) else "bad_line")
                results.append(f"Line {i + 1} not done: {exc}")
                return await self._outcome(False, results)
            finally:
                stats = CALL_STATS.get()
                if stats is not None:
                    stats.resolve_s += time.perf_counter() - resolve_started
            if mode == "guide" and any(c.acts for c in prep.commands):
                _kind("mode")
                results.append(
                    f"{prep.label}: not done. The mode is Show me how, where Vayke only points and explains. "
                    "Show it with draw and explain aloud, or tell the user they are in Show me how and offer "
                    "to switch to In the background with the mode tool if they want it done for them."
                )
                return await self._outcome(False, results)
            hwnd = obs.window.hwnd if obs.window is not None else 0
            if hwnd != self._hwnd:
                self.recent_text = ""  # typed text belongs to the window it was typed in
                self._hwnd = hwnd
            out = await self._run_commands(prep.commands, obs, prep.label, lines, i, results, ink_only)
            if out is not None:
                return out
            obs = await self._after(prep.commands, obs)
        return await self._outcome(True, results)

    async def _after(self, commands: list[Command], obs: Observation) -> Observation | None:
        """Settle after a line that may have changed the screen. None = observe again."""
        if not any(c.acts for c in commands) or self.settings.mode not in ("background", "drive"):
            return obs  # nothing changed (or a rehearsal, where nothing can)
        if any(_changes_screen(c) for c in commands):
            vias = self._line_vias
            quick = bool(vias) and all(v.startswith("uia-") for v in vias)
            await self.settle(obs.frame, quick=quick, opens=any(c.verb == "open" for c in commands))
        else:
            await self.h.sleep(0.06)  # let the app take the input before the next line
        return None

    async def _run_commands(self, cmds: list[Command], obs: Observation, label: str, lines: list[str], i: int,
                            results: list[str], ink_only: bool) -> dict | None:
        """Run the commands of one line. A dict ends the call (failure or a parked line); None = go on."""
        self._cur_label = label
        self.h.set_acting(_ing(label))
        self._line_vias = []
        for k, cmd in enumerate(cmds):
            res, pc = await self._exec(cmd, obs)
            if pc is not None:
                _kind("needs_confirmation")
                pc.lines, pc.index, pc.rest, pc.obs = lines, i, list(cmds[k + 1:]), obs
                pc.label, pc.results, pc.ink_only = label, results, ink_only
                results.append(f"{label}: waiting for the user's answer.")
                pc.continuation = asyncio.ensure_future(self._continue(pc))
                self._continuations.add(pc.continuation)
                pc.continuation.add_done_callback(self._continuations.discard)
                out = await self._outcome(False, list(results))
                out["needs_confirmation"] = {"id": pc.id, "what": pc.what, "why": pc.why}
                return out
            assert res is not None
            self._line_vias.append(res.via or "")
            if not res.ok:
                _kind(res.error)
                results.append(_failed(label, res))
                return await self._outcome(False, results)
        results.append(f"{label}: done.")
        return None

    async def _exec(self, cmd: Command, obs: Observation) -> tuple[ActionResult | None, Pending | None]:
        """Run one command; returns the result, or the parked line when it needs the user's answer."""
        ctx = TurnContext(
            mode=self.settings.mode, frame=obs.frame, table=obs.table, window=obs.window,
            recent_text=self.recent_text, should_stop=lambda: self.h.halted,
        )
        self.cur_ctx = ctx
        raised = asyncio.Event()
        self._raised = raised
        run = asyncio.ensure_future(self.executor.run(cmd, ctx))
        waiter = asyncio.ensure_future(raised.wait())
        started = time.perf_counter()
        try:
            await asyncio.wait({run, waiter}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            run.cancel()
            waiter.cancel()
            pc = self.pending
            if pc is not None and pc.run is None:
                self._decide(pc, False, "stopped")
            raise
        finally:
            if self._raised is raised:
                self._raised = None
            stats = CALL_STATS.get()
            if stats is not None:
                stats.execute_s += time.perf_counter() - started
        waiter.cancel()
        if run.done():
            res = run.result()
            self._absorb(ctx)
            return res, None
        pc = self.pending
        assert pc is not None
        pc.run, pc.ctx = run, ctx
        return None, pc

    def _absorb(self, ctx: TurnContext) -> None:
        self.recent_text = ctx.recent_text  # a keyboard approval is never carried to the next step

    def posted_input(self) -> bool:
        """Real input was injected by the action running now."""
        ctx = self.cur_ctx
        return ctx is not None and ctx.posted_input

    # ------------------------------------------------------------------ confirmations

    async def _raise_confirm(self, request: dict) -> bool:
        """The executor wants the user's yes for the line it is running."""
        loop = asyncio.get_running_loop()
        self._seq += 1
        request = dict(request)
        label = self._cur_label or str(request.get("title") or "this step")
        request["title"] = label  # the words the model used, never a position
        if request.get("kind") == "drive":
            what, why = f"Use your mouse and keyboard for: {label}", "This step needs the real mouse and keyboard."
        else:
            what, why = label, _clean(str(request.get("detail") or ""))
        pc = Pending(
            id=f"c{self._seq}", what=what, why=why, request=request, raised_at=self.h.clock(),
            decision=loop.create_future(), go=loop.create_future(),
        )
        self.pending = pc
        pc.pill = asyncio.ensure_future(self._pill(pc))
        pc.timer = asyncio.ensure_future(self._timeout(pc))
        if self._raised is not None:
            self._raised.set()
        return bool(await pc.go)

    async def _pill(self, pc: Pending) -> None:
        try:
            approved = await self.h.deps.events.confirm(pc.request)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("the confirmation pill failed", exc_info=True)
            approved = False
        self._decide(pc, bool(approved), "click")

    async def _timeout(self, pc: Pending) -> None:
        await asyncio.sleep(max(0.0, float(self.settings.confirm_timeout_s)))
        self._decide(pc, False, "timeout")

    @staticmethod
    def _decide(pc: Pending, approved: bool, how: str) -> None:
        if not pc.decision.done():
            pc.how = how
            pc.decision.set_result(approved)

    async def _continue(self, pc: Pending) -> dict:
        """Wait for the answer, then run the parked line (and the rest of its call) or drop it."""
        try:
            approved = await pc.decision
        except asyncio.CancelledError:
            self._release(pc, False)
            raise
        for t in (pc.pill, pc.timer):
            if t is not None and not t.done():
                t.cancel()  # the controller hides the pill when its confirm() is cancelled
        self.h.tool_started()
        try:
            if approved:
                async with self.lock:
                    out = await self._resume(pc)
            else:
                self._release(pc, False)
                if pc.run is not None:
                    try:
                        await pc.run
                    except BaseException:
                        pass
                reason = _NO_REASONS.get(pc.how, "it was not allowed")
                results = list(pc.results)
                if results:
                    results[-1] = f"{pc.label}: not done, because {reason}."
                out = await self._outcome(False, results)
                out["error"] = f"Not done, because {reason}."
        except asyncio.CancelledError:
            self._release(pc, False)
            if pc.run is not None:
                pc.run.cancel()
            raise
        finally:
            self.h.tool_ended()
            self.h.set_acting(None)
            if self.pending is pc:
                self.pending = None
            self.finished[pc.id] = pc
            while len(self.finished) > 20:
                self.finished.pop(next(iter(self.finished)))
        pc.outcome = out
        if not pc.model_waiting:
            self.h.note(self._note_for(pc, out))
        return out

    def _release(self, pc: Pending, value: bool) -> None:
        if not pc.go.done():
            pc.go.set_result(value)

    async def _resume(self, pc: Pending) -> dict:
        self.h.halted = False
        self._cur_label = pc.label
        self.h.set_acting(_ing(pc.label))
        if pc.ctx is not None and self.settings.drive_fallback != "never":
            pc.ctx.drive_ok = True  # the user said yes to this one step, mouse included
        self.cur_ctx = pc.ctx
        self._release(pc, True)
        assert pc.run is not None and pc.ctx is not None and pc.obs is not None
        res = await pc.run
        self._absorb(pc.ctx)
        results = pc.results
        if results:
            results.pop()  # "waiting for the user's answer"
        if not res.ok:
            results.append(_failed(pc.label, res))
            return await self._outcome(False, results)
        out = await self._run_commands(pc.rest, pc.obs, pc.label, pc.lines, pc.index, results, pc.ink_only)
        if out is not None:
            return out
        await self._after([Command("click")], pc.obs)  # it acted: let the screen settle
        return await self._run_lines(pc.lines, results, pc.index + 1, ink_only=pc.ink_only)

    @staticmethod
    def _note_for(pc: Pending, out: dict) -> str:
        if pc.how in ("click", "voice") and pc.decision.result():
            how = "on the screen" if pc.how == "click" else "aloud"
            state = "It is done." if out.get("ok") else "; ".join(out.get("results", [])[-1:]) or "It did not work."
            extra = " Another step needs an answer: " + out["needs_confirmation"]["what"] + "." \
                if "needs_confirmation" in out else ""
            return f"[Vayke] The user said yes {how} to: {pc.what}. {state}{extra}"
        reason = _NO_REASONS.get(pc.how, "it was not allowed")
        return f"[Vayke] Not done: {pc.what}, because {reason}."

    def on_user_line(self, text: str) -> None:
        """A finished line the user said (or typed). A clear yes or no answers a waiting step."""
        self.last_user_line = (text, self.h.clock())
        pc = self.pending
        if pc is None or pc.decision.done():
            return
        answer = spoken_answer(text)
        if answer == "yes":
            self._decide(pc, True, "voice")
        elif answer == "no":
            self._decide(pc, False, "voice")

    async def mode(self, args: dict) -> dict:
        """Switch mode, only as the user just asked: their own last line must be about the mode."""
        to = str(args.get("to") or "").strip().lower()
        if to not in MODE_FOR:
            raise ValueError("to must be practice, show, background or mouse.")
        target = MODE_FOR[to]
        line = self.last_user_line
        heard = line is not None and self.h.clock() - line[1] <= MODE_LINE_WINDOW_S and asks_for_mode(line[0])
        if not heard:
            return {"ok": False, "error": "I did not hear the user ask to change the mode. Ask them first."}
        if target == "drive" and not self.settings.drive_allowed:
            return {"ok": False, "error": "The user has not allowed Vayke to use their mouse. They can allow it in "
                                          "Settings > Safety. In the background works without it."}
        if self.settings.mode == target:
            return {"ok": True, "mode": MODE_NAME[target], "note": "That was already the mode."}
        setter = getattr(self.h.deps.events, "set_mode", None)
        if setter is not None:
            setter(target)  # saves it, updates the panel and tells the user on screen
        else:
            self.settings.mode = target
        self.last_user_line = None  # one request, one switch
        return {"ok": True, "mode": MODE_NAME[target]}

    async def drop_pending(self, how: str) -> None:
        """Make a waiting step a no and wait until it is cleared away."""
        pc = self.pending
        if pc is None:
            return
        self._decide(pc, False, how)
        if pc.decision.result():
            return  # already approved: it runs as soon as the current tool is finished
        pc.model_waiting = pc.model_waiting or how == "moved_on"
        if pc.continuation is not None:
            try:
                await asyncio.shield(pc.continuation)
            except BaseException:
                pass

    def halt(self) -> None:
        """Esc twice: a waiting step becomes a no, the job is told to stop."""
        pc = self.pending
        if pc is not None:
            self._decide(pc, False, "stopped")
        if self.job_running:
            try:
                self.h.deps.brain.stop()
            except Exception:
                log.warning("stopping the job failed", exc_info=True)

    async def shutdown(self) -> None:
        """The conversation ends: drop the waiting step, stop the job, cancel continuations."""
        self.halt()
        tasks = [t for t in list(self._continuations) if not t.done()]
        if self.job_running and self.job is not None:
            tasks.append(self.job)
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def confirm(self, args: dict) -> dict:
        cid = str(args.get("id") or "").strip()
        approved = args.get("approved")
        if not isinstance(approved, bool):
            raise ValueError("approved must be true or false.")
        pc = self.pending if self.pending is not None and self.pending.id == cid else self.finished.get(cid)
        if pc is None:
            return {"ok": False, "error": "No step is waiting for an answer with that id."}
        if pc.outcome is not None:
            return self._stored_answer(pc, approved)
        if not approved:
            pc.model_waiting = True
            self._decide(pc, False, "model")
            return await self._await_continuation(pc)
        pc.model_waiting = True
        if not pc.decision.done():
            # The model heard the audio; Vayke's own transcript of the "yes" may be a moment behind.
            try:
                await asyncio.wait_for(asyncio.shield(pc.decision), self.confirm_grace_s)
            except asyncio.TimeoutError:
                pass
        if not pc.decision.done():
            pc.model_waiting = False
            return {"ok": False, "error": "I did not hear the user say yes. Ask them."}
        return await self._await_continuation(pc)

    async def _await_continuation(self, pc: Pending) -> dict:
        if pc.continuation is None:
            return {"ok": False, "error": "That step is no longer waiting."}
        self.h.set_acting(_ing(pc.label))
        try:
            return dict(await asyncio.shield(pc.continuation))
        except asyncio.CancelledError:
            raise
        except Exception:
            return {"ok": False, "error": "That step could not be finished."}

    @staticmethod
    def _stored_answer(pc: Pending, approved: bool) -> dict:
        out = dict(pc.outcome or {})
        if approved and not pc.decision.result():
            out["ok"] = False
            out.setdefault("error", f"Not done, because {_NO_REASONS.get(pc.how, 'it was not allowed')}.")
        return out

    # ------------------------------------------------------------------ look / find / check / say

    async def look(self, args: dict) -> dict:
        self.h.set_acting(N_("Reading the screen"))
        obs = await self.observe()
        self.resolver.refs.name_all(obs)
        lines: list[str] = []
        more = False
        frame = obs.frame
        if obs.table is not None:
            for e in obs.table.elements:
                x, y, w, h = e.rect
                if w <= 0 or h <= 0 or (frame is not None and not frame.contains_frame_point(x + w // 2, y + h // 2)):
                    continue
                if len(lines) >= LOOK_LIMIT:
                    more = True
                    break
                lines.append(element_line(e))
            more = more or obs.table.truncated
        out: dict[str, Any] = {
            "screen": screen_sentence(obs.window),
            "elements": "\n".join(lines) if lines else "(nothing readable in this window; rely on the picture)",
        }
        if obs.window is not None and obs.window.elevated:
            out["note"] = "This window runs as administrator, so Vayke cannot read or act inside it."
        if more:
            out["more"] = "More controls are not listed. Use find for a specific one."
        return out

    async def find(self, args: dict) -> dict:
        target = _text_arg(args, "target", 200)
        self.h.set_acting(fmt('Looking for "{what}"', what=target[:40]))  # tr: {what} is the user's or the model's words
        obs = await self.observe()
        try:
            t = await self.resolver.resolve(target, obs)
        except NotFound as exc:
            _kind("not_found")
            return {"found": False, "why": str(exc)}
        ref = self.resolver.refs.name(t, obs)
        el = t.element
        return {"found": True, "ref": ref, "role": el.role if el is not None else "spot",
                "name": (el.name if el is not None and el.name else t.description)[:80]}

    async def check(self, args: dict) -> dict:
        from .prompt import check_messages, parse_check

        question = _text_arg(args, "question", 400)
        self.h.set_acting(N_("Checking the screen"))
        d = self.h.deps
        provider = None
        try:
            window = await asyncio.to_thread(d.shell.foreground)
            frame = await asyncio.to_thread(self.grab, window, min(self.settings.max_edge, 1024))
            decided = await self._check_by_decision(question, frame, window)
            if decided is not None:
                return decided
            provider = d.make_provider(d.fast_spec(self.settings.provider))
            reply = ""
            asked = time.perf_counter()
            async for delta in provider.stream(check_messages(question, frame), max_tokens=120, effort="low"):
                reply += delta
                if len(reply) > 600:
                    break
            stats = CALL_STATS.get()
            if stats is not None:
                stats.model_s += time.perf_counter() - asked
                stats.models += 1
            answer, why = parse_check(reply)
            return {"answer": answer, "why": why[:200]}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("check failed: %s", type(exc).__name__)
            return {"error": "I could not check the screen just now."}
        finally:
            if provider is not None:
                try:
                    await provider.aclose()
                except Exception:
                    pass

    def decision_backend(self) -> Any:
        """The decision model, or None when the fast chat model answers quick questions."""
        make = getattr(self.h.deps, "decider", None)
        if make is None:
            return None
        try:
            return make()
        except Exception as exc:
            log.warning("the decision model is not usable (%s)", type(exc).__name__)
            return None

    async def _check_by_decision(self, question: str, frame: Any, window: WindowInfo | None) -> dict | None:
        """check through the decision model: P(yes) >= 0.6 is yes, <= 0.4 no, else unsure.
        None when there is no decision model or it failed (the chat model answers instead)."""
        from ..decide import Question, ask_or_none, yes_no_verdict

        backend = self.decision_backend()
        if backend is None or frame is None or not getattr(frame, "jpeg", b""):
            return None
        asked = time.perf_counter()
        answers = await ask_or_none(backend, frame.jpeg, "A screenshot of a Windows PC. " + screen_sentence(window),
                                    [Question("answer", "yes_no", question)])
        stats = CALL_STATS.get()
        if stats is not None:
            stats.model_s += time.perf_counter() - asked
            stats.models += 1
        if answers is None:
            return None
        a = answers.get("answer")
        verdict = yes_no_verdict(a)
        yes = a.yes if a is not None and a.yes is not None else 0.5
        if a is None or a.refused:
            why = "Decision model could not answer this one."
        elif verdict == "unsure":
            why = f"Decision model, not sure ({round(yes * 100)}% yes)."
        else:
            why = f"Decision model, {round(max(yes, 1 - yes) * 100)}% sure."
        return {"answer": verdict, "why": why, "confidence": round(max(yes, 1 - yes), 2)}

    async def say(self, args: dict) -> dict:
        text = _text_arg(args, "text", 500)
        self.h.deps.events.say(text)
        return {"ok": True}

    # ------------------------------------------------------------------ delegated jobs

    async def task(self, args: dict) -> dict:
        op = args.get("op")
        if op == "delegate":
            text = _text_arg(args, "text", 2000)
            if self.job_running:
                return {"started": False, "error": "Another job is still running. Ask for its status or stop it first."}
            await self.drop_pending("moved_on")
            self.job_text = text
            self.job_started = self.h.clock()
            self.job_last = ""
            self.job = asyncio.ensure_future(self._job(text))
            return {"started": True}
        if op == "status":
            if self.job_running:
                return {"running": True, "job": self.job_text[:200], "seconds": int(self.h.clock() - self.job_started)}
            return {"running": False, "last": self.job_last or "No job has run in this conversation."}
        if op == "stop":
            if not self.job_running:
                return {"stopped": False, "error": "No job is running."}
            self.h.deps.brain.stop()
            return {"stopped": True}
        raise ValueError('op must be "delegate", "status" or "stop".')

    async def _job(self, text: str) -> None:
        brain = self.h.deps.brain
        try:
            outcome = await brain.run(text, self.settings.mode)
        except asyncio.CancelledError:
            try:
                brain.stop()
            except Exception:
                pass
            self.job_last = "The job was stopped."
            raise
        except Exception as exc:
            log.warning("delegated job crashed: %s", type(exc).__name__)
            self.job_last = "The job failed because of a problem inside Vayke."
            self.h.note("[Vayke] The job failed because of a problem inside Vayke.")
            return
        state = getattr(outcome, "state", "failed")
        summary = (getattr(outcome, "summary", "") or "").strip()
        if state == "done":
            note = f"[Vayke] The job finished: {summary or 'done.'}"
        elif state == "waiting":
            note = f"[Vayke] The job stopped to ask the user: {getattr(outcome, 'question', '') or summary}"
        elif state == "stopped":
            note = "[Vayke] The job was stopped."
        else:
            note = f"[Vayke] The job failed: {summary or 'it did not work.'}"
        self.job_last = note.removeprefix("[Vayke] ")
        self.h.note(note)
