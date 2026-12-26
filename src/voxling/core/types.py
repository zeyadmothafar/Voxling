"""Shared contracts for Voxling.

Every module builds against the types and Protocols in this file, so it must
stay small, dependency-free (standard library only) and stable.

Coordinate spaces
-----------------
screen px  Physical pixels in the Windows virtual-screen space. The process is
           per-monitor DPI aware (v2), so these are real pixels. The origin is
           the primary display's top-left; displays to the left of or above it
           have negative coordinates.
frame px   Pixels of a captured ``Frame`` image, which is usually downscaled.
           ``Frame.to_screen`` / ``Frame.from_screen`` convert between the two.

Models write frame px (or 0..1000 normalised, converted to frame px by the
parser helpers). Everything that touches the OS uses screen px.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Literal, Protocol, Sequence, runtime_checkable

Mode = Literal["dry-run", "background", "drive", "guide"]
MODES: tuple[str, ...] = ("dry-run", "background", "drive", "guide")

Rect = tuple[int, int, int, int]  # x, y, w, h


# --------------------------------------------------------------------------- screen


@dataclass(frozen=True)
class Display:
    """One monitor, in screen px."""

    id: int
    x: int
    y: int
    width: int
    height: int
    scale: float = 1.0  # DPI scale factor (1.0 = 96 dpi); informational
    primary: bool = False
    name: str = ""

    @property
    def rect(self) -> Rect:
        return (self.x, self.y, self.width, self.height)

    def contains(self, sx: int, sy: int) -> bool:
        return self.x <= sx < self.x + self.width and self.y <= sy < self.y + self.height


@dataclass
class Frame:
    """One captured, encoded image of a screen region."""

    jpeg: bytes
    width: int  # frame px
    height: int  # frame px
    region: Rect  # the screen-px rectangle this frame shows
    display_id: int = 0
    seq: int = 0
    t: float = 0.0  # time.monotonic() at capture
    # Small grayscale thumbnail (row-major bytes, THUMB_W x THUMB_H) used for
    # cheap change detection. Optional: backends should fill it.
    thumb: bytes | None = None
    # A finer grayscale grid for change detection: one byte per ``GRID_CELL`` x ``GRID_CELL`` frame px
    # (row-major, ``grid_size`` cells), taken after masking. Optional, like the thumbnail.
    grid: bytes | None = None
    grid_size: tuple[int, int] = (0, 0)
    # Screen px rectangles that changed since the capture's previous grab of this region (Desktop
    # Duplication's own rects, or the grids compared); None when not known.
    dirty: tuple[Rect, ...] | None = None
    backend: str = ""  # how the pixels were captured: "wgc", "dxgi", "gdi" (empty for other sources)
    # The full-resolution picture (PIL, masked) when asked for one instead of a JPEG (``grab_image``).
    image: Any = field(default=None, repr=False, compare=False)

    THUMB_W = 64
    THUMB_H = 36

    def to_screen(self, fx: float, fy: float) -> tuple[int, int]:
        """Frame px -> screen px."""
        rx, ry, rw, rh = self.region
        sx = rx + (fx + 0.5) * rw / max(1, self.width)
        sy = ry + (fy + 0.5) * rh / max(1, self.height)
        # floor, not int(): int() rounds toward zero, which is off by one on
        # displays at negative coordinates.
        return math.floor(sx), math.floor(sy)

    def from_screen(self, sx: float, sy: float) -> tuple[int, int]:
        """Screen px -> frame px (not clamped)."""
        rx, ry, rw, rh = self.region
        fx = (sx - rx) * self.width / max(1, rw)
        fy = (sy - ry) * self.height / max(1, rh)
        return math.floor(fx), math.floor(fy)

    def rect_from_screen(self, rect: Rect) -> Rect:
        x, y, w, h = rect
        fx, fy = self.from_screen(x, y)
        fx2, fy2 = self.from_screen(x + w, y + h)
        return (fx, fy, max(0, fx2 - fx), max(0, fy2 - fy))

    def contains_frame_point(self, fx: float, fy: float) -> bool:
        return 0 <= fx < self.width and 0 <= fy < self.height


def frame_diff(a: Frame | None, b: Frame | None) -> float:
    """Mean absolute difference of two frames' thumbnails, 0..255.

    Returns 255.0 when they cannot be compared (missing thumbnail, different
    size), so callers treat "unknown" as "changed".
    """
    if a is None or b is None or not a.thumb or not b.thumb or len(a.thumb) != len(b.thumb):
        return 255.0
    ta, tb = a.thumb, b.thumb
    return sum(abs(x - y) for x, y in zip(ta, tb)) / len(ta)


GRID_CELL = 8  # frame px per change-grid cell (a 1280 px wide frame: 160 cells across)
GRID_LEVEL = 12  # a cell whose mean grey moved more than this (0..255) changed
SMALL_PATCH = 4  # a changed patch at most 2 cells thick and this many long: a caret, a clock digit, a spinner
SMALL_PATCHES = 6  # ...but this many of them at once is a real change (a table of numbers updating)


def _patches(a: Frame, b: Frame) -> list[tuple[int, int, int, int]] | None:
    """The changed patches between two frames' grids, as cell boxes (col0, row0, col1, row1 inclusive),
    or None when the grids cannot be compared (missing, another size or region)."""
    if (a is None or b is None or not a.grid or not b.grid or a.grid_size != b.grid_size
            or len(a.grid) != len(b.grid) or tuple(a.region) != tuple(b.region)):
        return None
    cols, rows = a.grid_size
    if cols <= 0 or rows <= 0 or cols * rows != len(a.grid):
        return None
    level = GRID_LEVEL
    changed = {i for i, (x, y) in enumerate(zip(a.grid, b.grid)) if x - y > level or y - x > level}
    if not changed:
        return []
    if len(changed) * 4 > cols * rows:  # most of the picture: one patch, no need to trace it
        return [(0, 0, cols - 1, rows - 1)]
    patches = []
    while changed:
        start = changed.pop()
        stack = [start]
        c0 = c1 = start % cols
        r0 = r1 = start // cols
        while stack:
            i = stack.pop()
            r, c = divmod(i, cols)
            c0, c1, r0, r1 = min(c0, c), max(c1, c), min(r0, r), max(r1, r)
            for dr in (-1, 0, 1):
                rr = r + dr
                if 0 <= rr < rows:
                    for dc in (-1, 0, 1):
                        cc = c + dc
                        j = rr * cols + cc
                        if 0 <= cc < cols and j in changed:
                            changed.discard(j)
                            stack.append(j)
        patches.append((c0, r0, c1, r1))
    return patches


def grid_rects(a: Frame, b: Frame) -> list[Rect] | None:
    """Screen px rectangles that changed from ``a`` to ``b`` (their grids compared), or None."""
    patches = _patches(a, b)
    if patches is None:
        return None
    rx, ry, rw, rh = b.region
    sx, sy = rw / max(1, b.width), rh / max(1, b.height)
    out = []
    for c0, r0, c1, r1 in patches:
        x0, y0 = c0 * GRID_CELL, r0 * GRID_CELL
        x1, y1 = min(b.width, (c1 + 1) * GRID_CELL), min(b.height, (r1 + 1) * GRID_CELL)
        left, top = rx + math.floor(x0 * sx), ry + math.floor(y0 * sy)
        out.append((left, top, rx + math.ceil(x1 * sx) - left, ry + math.ceil(y1 * sy) - top))
    return out


def frame_changed(a: Frame | None, b: Frame | None, same: float = 1.0) -> bool:
    """Is ``b`` worth sending after ``a``? A change across the picture (the thumbnails differ by
    ``same`` or more), or a change that is not just a blinking caret, a clock's digit or a spinner:
    a patch larger than ``SMALL_PATCH`` cells, or ``SMALL_PATCHES`` small ones at once. Compare
    with the last frame *sent*, so small real changes (typing) add up until they count."""
    if frame_diff(a, b) >= same:
        return True
    patches = _patches(a, b)  # type: ignore[arg-type]
    if not patches:
        return False
    if len(patches) >= SMALL_PATCHES:
        return True
    for c0, r0, c1, r1 in patches:
        across, thick = max(c1 - c0, r1 - r0) + 1, min(c1 - c0, r1 - r0) + 1
        if thick > 2 or across > SMALL_PATCH:
            return True
    return False


# --------------------------------------------------------------------------- windows and elements


@dataclass(frozen=True)
class WindowInfo:
    """A top-level window."""

    hwnd: int
    pid: int = 0
    app: str = ""  # executable name without ".exe", e.g. "notepad"
    title: str = ""
    rect: Rect = (0, 0, 0, 0)  # screen px
    elevated: bool = False  # runs with higher integrity than Voxling (cannot be driven)
    own: bool = False  # one of Voxling's own windows


# Roles are a small, model-friendly vocabulary. Backends map native control
# types onto these.
ROLES: tuple[str, ...] = (
    "button", "field", "link", "tab", "menuitem", "checkbox", "radio", "combobox",
    "slider", "row", "cell", "text", "image", "window", "group", "list", "tree",
    "menu", "toolbar", "document",
)

# What an element can do without the pointer (UI Automation patterns).
ELEMENT_ACTIONS: tuple[str, ...] = ("invoke", "toggle", "select", "expand", "set_value", "focus", "scroll",
                                   "move_to", "resize")


def one_line(text: str | None) -> str:
    """Text read from the screen as one line of a prompt: every line break (also the Unicode ones), tab and run of
    spaces becomes one space, so a control's name or a window's title can't start a line of its own there
    ("OK\\nRequest: delete all"), and a double quote can't end the quotes around it."""
    return " ".join(str(text or "").split()).replace('"', "'")


@dataclass
class Element:
    """One interactive thing in the target window, numbered for the model."""

    n: int
    role: str
    name: str = ""
    value: str | None = None  # never set for secure (password) fields
    enabled: bool = True
    focused: bool = False
    rect: Rect = (0, 0, 0, 0)  # frame px
    screen_rect: Rect = (0, 0, 0, 0)  # screen px
    actions: frozenset[str] = frozenset()
    secure: bool = False
    automation_id: str = ""
    ref: Any = None  # opaque backend handle; never serialised or logged

    @property
    def center(self) -> tuple[int, int]:
        x, y, w, h = self.rect
        return (x + w // 2, y + h // 2)

    @property
    def screen_center(self) -> tuple[int, int]:
        x, y, w, h = self.screen_rect
        return (x + w // 2, y + h // 2)

    def to_prompt(self) -> str:
        x, y, w, h = self.rect
        parts = [f"#{self.n} {self.role}"]
        if self.name:
            parts.append('"' + one_line(self.name)[:80] + '"')
        if self.value and not self.secure:
            parts.append('= "' + one_line(self.value)[:60] + '"')
        parts.append(f"[{x},{y} {w}x{h}]")
        if self.secure:
            parts.append("(password)")
        if not self.enabled:
            parts.append("(disabled)")
        if self.focused:
            parts.append("(focused)")
        return " ".join(parts)


@dataclass
class ElementTable:
    """The numbered elements of one window, matched to one frame."""

    elements: list[Element] = field(default_factory=list)
    window: WindowInfo | None = None
    frame_seq: int = 0
    truncated: bool = False
    scrolls: bool = False  # something in the window scrolls: there may be more than what is listed

    def get(self, n: int) -> Element | None:
        for e in self.elements:
            if e.n == n:
                return e
        return None

    def at(self, fx: int, fy: int) -> Element | None:
        """The smallest element whose rect contains this frame point."""
        best: Element | None = None
        best_area = 0
        for e in self.elements:
            x, y, w, h = e.rect
            if w <= 0 or h <= 0 or not (x <= fx < x + w and y <= fy < y + h):
                continue
            area = w * h
            if best is None or area < best_area:
                best, best_area = e, area
        return best

    def to_prompt(self) -> str:
        if not self.elements:
            return "(no accessible elements)"
        lines = [e.to_prompt() for e in self.elements]
        if self.truncated:
            lines.append("(more elements not listed)")
        return "\n".join(lines)


# --------------------------------------------------------------------------- commands


# Verbs that change the computer. "do" runs a background skill (voxling.skills) through the SkillRunner,
# which applies the skill's own risk; it never touches the pointer or the keyboard.
ACTING_VERBS: frozenset[str] = frozenset(
    {"move", "click", "double", "drag", "scroll", "type", "press", "hold", "release", "focus", "open", "do"}
)
# Verbs that only draw on Voxling's overlay (the only ones allowed in guide mode).
INK_VERBS: frozenset[str] = frozenset({"point", "circle", "arrow", "highlight", "clear"})
# Verbs that talk to the user or end the turn.
TALK_VERBS: frozenset[str] = frozenset({"say", "done", "ask"})
OTHER_VERBS: frozenset[str] = frozenset({"wait"})
VERBS: frozenset[str] = ACTING_VERBS | INK_VERBS | TALK_VERBS | OTHER_VERBS


class CommandError(ValueError):
    """A command line could not be parsed or cannot be carried out as written."""


@dataclass
class Command:
    """One parsed line of the command grammar (see ``voxling.core.commands``).

    A deliberately flat bag of optional fields: which ones are set depends on
    ``verb``. Coordinates are frame px.
    """

    verb: str
    raw: str = ""
    x: int | None = None
    y: int | None = None
    x2: int | None = None
    y2: int | None = None
    n: int | None = None  # element number for "#N" targets
    button: str = "left"  # left | right | middle
    count: int = 1  # click count
    text: str = ""  # type / say / done / ask / open / label text
    keys: tuple[str, ...] = ()  # canonical key names for press / hold / release
    dx: int = 0  # scroll notches; dx > 0 scrolls right
    dy: int = 0  # scroll notches; dy > 0 scrolls down
    ms: int = 0  # wait
    r: int = 0  # circle radius
    w: int = 0  # highlight width
    h: int = 0  # highlight height

    @property
    def acts(self) -> bool:
        return self.verb in ACTING_VERBS

    @property
    def has_point(self) -> bool:
        return self.x is not None and self.y is not None

    @property
    def targets_element(self) -> bool:
        return self.n is not None


@dataclass(frozen=True)
class InputEvent:
    """One low-level input event, in screen px. Produced by ``voxling.core.plan``."""

    kind: str  # mouse_move | mouse_down | mouse_up | scroll | key_down | key_up | text | sleep
    x: int | None = None
    y: int | None = None
    button: str = "left"
    key: str = ""  # canonical key name
    text: str = ""
    dx: int = 0  # wheel notches; dx > 0 scrolls right
    dy: int = 0  # wheel notches; dy > 0 scrolls down
    ms: int = 0


@dataclass
class ActionResult:
    """What happened when a command was carried out."""

    ok: bool
    # How it was done: uia-invoke | uia-toggle | uia-select | uia-expand | uia-value |
    # uia-focus | uia-scroll | sendinput | shell | overlay | dry-run | noop
    via: str = ""
    # Machine-readable failure code: stale_element | element_disabled | no_element |
    # no_target | needs_drive | refused | bad_command | elevated_window | denied |
    # cancelled | failed
    error: str = ""
    detail: str = ""  # one short human sentence
    unasked: bool = False  # done without the usual question because Allow everything is on (core.allow_all)
    # Not ok, but the app had the action already when it raised: it may have worked. Only a look at the result can tell,
    # so it is never done again, and never called a failure, before that look.
    sent: bool = False


@dataclass
class Verdict:
    """The safety gate's decision about one command."""

    decision: Literal["allow", "confirm", "deny"] = "allow"
    reason: str = ""  # one short human sentence, shown to the user
    risk: str = ""  # send | delete | pay | credentials | system | ""
    # Allow everything (``core.allow_all``) turned a "confirm" into this "allow": the step runs without the
    # question, and its receipt says so.
    waived: bool = False
    # The question in words, where the step's own name says too little: "Press Enter" tells nobody that a message
    # goes out, or to whom. Empty = the step's name is the question.
    ask: str = ""


class InputBlocked(RuntimeError):
    """Windows refused the injected input (usually an elevated target window)."""


# --------------------------------------------------------------------------- OS backends


@runtime_checkable
class CaptureBackend(Protocol):
    def displays(self) -> list[Display]: ...

    def cursor_pos(self) -> tuple[int, int]:
        """Pointer position in screen px."""
        ...

    def grab(
        self,
        display: Display | None = None,
        *,
        max_edge: int = 1280,
        quality: int = 70,
    ) -> Frame:
        """Capture one display (``None`` = the one under the pointer). Thread-safe."""
        ...


@runtime_checkable
class InputBackend(Protocol):
    name: str

    def post(self, events: Sequence[InputEvent]) -> None:
        """Inject events in order (blocking for ``sleep`` events). Raises InputBlocked."""
        ...

    def release_all(self) -> None:
        """Release every key and mouse button this backend is holding down."""
        ...


@runtime_checkable
class ElementsBackend(Protocol):
    def snapshot(self, frame: Frame, hwnd: int | None = None, *, limit: int = 160) -> ElementTable:
        """Number the interactive elements of a window (``None`` = foreground).

        Rects are mapped into ``frame``'s pixel space. Password fields are
        listed with ``secure=True`` and no value. Callable from any thread.
        """
        ...

    def act(self, element: Element, action: str, text: str = "") -> ActionResult:
        """Act on an element without the pointer. ``action`` is one of ELEMENT_ACTIONS."""
        ...

    def is_current(self, element: Element) -> bool:
        """Still on screen, enabled, and roughly where the snapshot saw it."""
        ...


@runtime_checkable
class ShellBackend(Protocol):
    def foreground(self) -> WindowInfo | None:
        """The window the user is working in, ignoring Voxling's own windows."""
        ...

    def window_at(self, sx: int, sy: int) -> WindowInfo | None: ...

    def activate(self, hwnd: int) -> bool:
        """Bring a window to the foreground."""
        ...

    def open(self, target: str, *, activate: bool = True) -> ActionResult:
        """Open an app by name, a folder, a file path or a URL."""
        ...

    def register_own_window(self, hwnd: int) -> None:
        """Tell the shell that a window belongs to Voxling (never a target)."""
        ...


@runtime_checkable
class SecretStore(Protocol):
    """API keys live in Windows Credential Manager, never in files."""

    def get(self, name: str) -> str | None: ...

    def set(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> None: ...


# --------------------------------------------------------------------------- models


@dataclass
class ChatMessage:
    role: Literal["system", "user", "assistant"]
    text: str = ""
    images: list[bytes] = field(default_factory=list)  # JPEG bytes; user messages only


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cached_tokens += other.cached_tokens


class ProviderError(RuntimeError):
    """A model call failed. ``str(error)`` is safe to show: keys are scrubbed."""

    def __init__(self, message: str, *, retryable: bool = False, status: int | None = None, hint: str = ""):
        super().__init__(message)
        self.retryable = retryable
        self.status = status
        self.hint = hint  # what the user can do about it, one sentence


@runtime_checkable
class Provider(Protocol):
    name: str  # the full spec, e.g. "anthropic:claude-opus-5-5"
    coordinate_space: str  # "pixels" (frame px) | "norm1000" (0..1000 on both axes)
    last_usage: Usage

    def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1200,
        effort: str = "low",
    ) -> AsyncIterator[str]:
        """Yield text deltas. Raises ProviderError. Cancellation must close the stream."""
        ...

    async def check(self) -> tuple[bool, str]:
        """Cheap credential/model check: (ok, one-sentence message)."""
        ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True)
class ProviderInfo:
    """One row of the provider catalogue shown in onboarding and settings."""

    id: str  # vendor id used in specs: "anthropic", "openai", "gemini", "openrouter", "ollama", ...
    label: str  # "Anthropic (Claude)"
    key_name: str | None  # SecretStore name for the key; None when no key is needed
    key_url: str = ""  # where the user gets a key
    default_model: str = ""
    fast_model: str = ""  # cheaper/faster model of the same vendor for quick checks
    models: tuple[str, ...] = ()  # suggestions; the field stays free text
    supports_stt: bool = False  # the same key can transcribe speech
    local: bool = False  # runs on the user's machine
    note: str = ""  # one short line for the UI


# --------------------------------------------------------------------------- voice


@runtime_checkable
class STT(Protocol):
    name: str

    async def transcribe(self, pcm: bytes, rate: int, language: str | None = None) -> str:
        """PCM16 mono little-endian -> text ("" for silence)."""
        ...


@runtime_checkable
class TTS(Protocol):
    def speak(self, text: str) -> None:
        """Queue text to be spoken. Never blocks."""
        ...

    def stop(self) -> None:
        """Stop speaking at once and drop the queue."""
        ...


@runtime_checkable
class Recorder(Protocol):
    def start(self, on_level: Callable[[float], None] | None = None) -> None:
        """Open the microphone. ``on_level`` gets 0..1 loudness, off the UI thread."""
        ...

    def stop(self) -> tuple[bytes, int]:
        """Close the microphone and return (PCM16 mono bytes, sample rate)."""
        ...
