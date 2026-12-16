"""Turns the live model's targets into real elements or points.

The live model has no element table and never writes coordinates. It names a
target in words, ``@"Save button"``, or with a ref it got from ``look`` or
``find``, ``@e7``. Before a line runs, each target is resolved against a fresh
observation:

1. the element table of the foreground window, scored by how well each
   element's name, value and role match the words, with a clear winner
   required;
2. when several elements fit about equally well, the decision model (if one
   is set up) is shown the frame and asked which of them it is, with "none of
   these" as an option; its pick is taken only when it is sure;
3. only when that leaves no confident match, the fast model is shown the
   frame and asked for the point (never a guess: "none" means not found).

The line is then rewritten into the ordinary grammar (``#N`` or frame
pixels) and handed to the executor. Refs are valid until the screen changes.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable

from ...core.types import Command, CommandError, Element, ElementTable, Frame, WindowInfo, frame_diff
from .base import close_stream

log = logging.getLogger("vayke.live.resolve")

STALE_DIFF = 2.5  # thumbnail mean-abs-diff above which "the screen changed" (as in loop.py)
CLEAR_MARGIN = 0.12  # the best match must beat the runner-up by this much
MIN_SCORE = 0.6
CHOICE_MAX = 6  # at most this many candidates go to the decision model
CHOICE_SURE = 0.6  # the decision model's pick is taken from this confidence up
CHOICE_TIMEOUT_S = 2.0
LOCATE_TIMEOUT_S = 4.5  # a point on a screen from 15 s ago is often already stale

# A target: @"words", @“words”, @'words', or a ref @e7 / @p2.
TARGET_RE = re.compile(
    r"@(?:\"((?:[^\"\\]|\\.)*)\"|“([^”]*)”|'([^']*)'|([ep]\d{1,4})\b)",
    re.I,
)
_REF_RE = re.compile(r"^[ep]\d{1,4}$", re.I)

# Words that say what kind of control it is, mapped to the roles they allow.
_ROLE_WORDS: dict[str, frozenset[str]] = {
    "button": frozenset({"button"}),
    "btn": frozenset({"button"}),
    "field": frozenset({"field", "combobox", "document"}),
    "box": frozenset({"field", "combobox", "document", "checkbox"}),
    "input": frozenset({"field", "combobox", "document"}),
    "textbox": frozenset({"field", "document"}),
    "textarea": frozenset({"field", "document"}),
    "editor": frozenset({"field", "document"}),
    "link": frozenset({"link"}),
    "tab": frozenset({"tab"}),
    "checkbox": frozenset({"checkbox"}),
    "tickbox": frozenset({"checkbox"}),
    "radio": frozenset({"radio"}),
    "dropdown": frozenset({"combobox", "button"}),
    "combo": frozenset({"combobox"}),
    "combobox": frozenset({"combobox"}),
    "menu": frozenset({"menu", "menuitem", "button"}),
    "option": frozenset({"menuitem", "radio", "row", "cell"}),
    "list": frozenset({"list", "tree"}),
    "row": frozenset({"row"}),
    "item": frozenset({"row", "menuitem", "cell", "link", "tree"}),
    "entry": frozenset({"row", "cell", "link"}),
    "result": frozenset({"link", "row", "cell"}),
    "results": frozenset({"list", "link", "row", "document"}),
    "icon": frozenset({"button", "image", "link"}),
    "image": frozenset({"image"}),
    "picture": frozenset({"image"}),
    "slider": frozenset({"slider"}),
    "label": frozenset({"text"}),
    "toolbar": frozenset({"toolbar"}),
    "window": frozenset({"window"}),
}
_STOP_WORDS = frozenset(
    "the a an on in at of to that this called named labelled labeled with for which says saying my your "
    "please one thing control element area".split()
)
_ORDINALS: dict[str, int] = {
    "first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
    "fifth": 5, "5th": 5, "sixth": 6, "6th": 6, "seventh": 7, "7th": 7, "eighth": 8, "8th": 8,
    "ninth": 9, "9th": 9, "tenth": 10, "10th": 10, "last": -1,
}


# --------------------------------------------------------------------------- data


@dataclass
class CallStats:
    """Where the time of one live tool call went (for the log; never any screen content)."""

    observe_s: float = 0.0
    observes: int = 0
    resolve_s: float = 0.0
    execute_s: float = 0.0
    settle_s: float = 0.0
    settles: int = 0
    model_s: float = 0.0  # the fast model: points for targets, check
    models: int = 0
    kind: str = ""  # why it failed, as a short code: not_found, bad_line, needs_drive, ...

    def breakdown(self) -> str:
        return (f"observe {self.observe_s:.2f} s x{self.observes}, resolve {self.resolve_s:.2f} s, "
                f"execute {self.execute_s:.2f} s, settle {self.settle_s:.2f} s x{self.settles}, "
                f"model {self.model_s:.2f} s x{self.models}")


# The stats of the tool call running in this task (asyncio copies it into tasks it starts).
CALL_STATS: ContextVar[CallStats | None] = ContextVar("vayke_live_call_stats", default=None)


@dataclass
class Observation:
    """One fresh look at the screen: what the executor and the resolver work from."""

    frame: Frame | None
    table: ElementTable | None
    window: WindowInfo | None
    t: float = 0.0


@dataclass
class Target:
    """A resolved target: an element of the current table, or a frame point."""

    description: str
    element: Element | None = None
    point: tuple[int, int] | None = None  # frame px
    via: str = "table"  # table | decision | model | ref

    @property
    def center(self) -> tuple[int, int]:
        if self.element is not None:
            return self.element.center
        assert self.point is not None
        return self.point


class NotFound(Exception):
    """A target could not be resolved. ``str(exc)`` is a plain sentence for the model."""


@dataclass
class Prepared:
    """A line rewritten into the grammar, ready for the executor."""

    commands: list[Command]
    label: str  # plain step text, never coordinates
    element: Element | None = None


# --------------------------------------------------------------------------- text matching


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = text.replace("’", "'")
    return text


def _tokens(text: str) -> list[str]:
    folded = _fold(re.sub(r"([a-z])([A-Z])", r"\1 \2", text or ""))
    return [t for t in re.split(r"[^\w']+", folded) if t]


def _split_id(automation_id: str) -> list[str]:
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", automation_id or "")
    return _tokens(spaced.replace("_", " "))


@dataclass
class Query:
    words: list[str] = field(default_factory=list)  # name words to match
    roles: frozenset[str] | None = None  # allowed roles, when the words named a kind of control
    ordinal: int = 0  # 1-based, -1 = last, 0 = none
    phrase: str = ""  # the name words joined, for exact and substring matches


def parse_query(description: str) -> Query:
    """Split a description into name words, a role hint and an ordinal."""
    q = Query()
    words = _tokens(description.replace("check box", "checkbox").replace("text box", "textbox")
                    .replace("drop down", "dropdown").replace("drop-down", "dropdown")
                    .replace("menu item", "menuitem").replace("search box", "search box"))
    roles: set[str] = set()
    for w in words:
        if w in _ORDINALS and not q.ordinal:
            q.ordinal = _ORDINALS[w]
            continue
        if w == "menuitem":
            roles |= {"menuitem"}
            continue
        if w in _ROLE_WORDS:
            roles |= _ROLE_WORDS[w]
            continue
        if w in _STOP_WORDS:
            continue
        q.words.append(w)
    q.roles = frozenset(roles) if roles else None
    q.phrase = " ".join(q.words)
    return q


def _word_match(a: str, b: str) -> bool:
    if a == b:
        return True
    if len(a) >= 4 and len(b) >= 4 and (a.startswith(b) or b.startswith(a)):
        return True  # "searching" / "search", "messages" / "message"
    return False


def score(element: Element, q: Query, frame: Frame | None) -> float:
    """How well an element matches a query, about 0..1.1."""
    value = "" if element.secure else (element.value or "")
    name_words = _tokens(element.name)
    words = name_words + _tokens(value) + _split_id(element.automation_id)
    role_ok = q.roles is None or element.role in q.roles
    if q.words:
        if not words:
            return 0.0
        hits = sum(1 for w in q.words if any(_word_match(w, x) for x in words))
        recall = hits / len(q.words)
        name_hits = sum(1 for x in name_words if any(_word_match(x, w) for w in q.words))
        precision = name_hits / len(name_words) if name_words else 0.0
        s = 0.75 * recall + 0.25 * precision
        name = " ".join(name_words)
        if name and name == q.phrase:
            s = 1.0
        elif q.phrase and len(q.phrase) >= 3 and q.phrase in name:
            s = max(s, 0.85)
        if recall == 0:
            return 0.0
    else:
        # Only a kind of control ("the second result"): every element of that kind qualifies.
        s = 1.0 if (q.roles is not None and role_ok) else 0.0
        if s == 0.0:
            return 0.0
    if q.roles is not None:
        s += 0.1 if role_ok else -0.25
    if not element.enabled:
        s -= 0.15
    if not _on_screen(element, frame):
        s -= 0.3
    return s


def _on_screen(element: Element, frame: Frame | None) -> bool:
    x, y, w, h = element.rect
    if w <= 0 or h <= 0:
        return False
    if frame is None:
        return True
    cx, cy = x + w // 2, y + h // 2
    return 0 <= cx < frame.width and 0 <= cy < frame.height


def _reading_order(e: Element) -> tuple[int, int]:
    x, y, w, h = e.rect
    return (y + h // 2) // 12, x  # elements within ~12 px vertically share a line


def rank_elements(description: str, table: ElementTable | None,
                  frame: Frame | None) -> tuple[Element | None, list[Element]]:
    """(the one element that clearly matches or None, the plausible candidates best first).

    The candidates are the elements that score close to the best when there is no clear winner
    (empty when there is one, or when nothing matches at all)."""
    if table is None or not table.elements:
        return None, []
    visible = [e for e in table.elements if e.enabled and _on_screen(e, frame)]
    # "To", "First name", "Last name" and "New tab" are real labels.
    # Preserve literal names before interpreting ordinals and role words.
    label = _fold(description).strip()
    exact = [e for e in visible if _fold(e.name).strip() == label and label]
    if not exact:
        stem, _, role = label.rpartition(" ")
        if role in _ROLE_WORDS and stem:
            exact = [e for e in visible if e.role in _ROLE_WORDS[role] and _fold(e.name).strip() == stem]
    if exact:
        return (exact[0], []) if len(exact) == 1 else (None, exact[:CHOICE_MAX])
    q = parse_query(description)
    if not q.words and q.roles is None:
        return None, []
    scored = [(score(e, q, frame), e) for e in visible]
    scored = [(s, e) for s, e in scored if s >= MIN_SCORE]
    if not scored:
        return None, []
    scored.sort(key=lambda p: p[0], reverse=True)
    best = scored[0][0]
    if q.ordinal:
        pool = [e for s, e in scored if s >= best - CLEAR_MARGIN]
        pool.sort(key=_reading_order)
        i = q.ordinal - 1 if q.ordinal > 0 else len(pool) - 1
        return (pool[i] if 0 <= i < len(pool) else None), []
    if len(scored) > 1 and scored[1][0] > best - CLEAR_MARGIN:
        # two things fit about equally well: not a clear winner
        near = [e for s, e in scored if s > best - CLEAR_MARGIN]
        return None, near[:CHOICE_MAX]
    return scored[0][1], []


def match_element(description: str, table: ElementTable | None, frame: Frame | None) -> Element | None:
    """The one element that clearly matches, or None (no match, or no clear winner)."""
    return rank_elements(description, table, frame)[0]


def _where(e: Element, frame: Frame | None) -> str:
    """Where an element is on the frame, in words and percent: "top right (81% across, 28% down)"."""
    if frame is None or frame.width <= 0 or frame.height <= 0:
        return ""
    cx, cy = e.center
    fx, fy = min(1.0, max(0.0, cx / frame.width)), min(1.0, max(0.0, cy / frame.height))
    row = ("top", "middle", "bottom")[min(2, int(fy * 3))]
    col = ("left", "centre", "right")[min(2, int(fx * 3))]
    words = "middle" if (row, col) == ("middle", "centre") else f"{row} {col}"
    return f"{words} ({round(fx * 100)}% across, {round(fy * 100)}% down)"


def option_text(e: Element, frame: Frame | None) -> str:
    """``button "Send" = "…", at the top right``: what one candidate is, for a choice question."""
    parts = [e.role or "control"]
    if e.name:
        parts.append('"' + " ".join(e.name.split())[:80] + '"')
    if e.value and not e.secure:
        parts.append('showing "' + " ".join(e.value.split())[:60] + '"')
    if e.secure:
        parts.append("(password field)")
    if not e.enabled:
        parts.append("(disabled)")
    where = _where(e, frame)
    return " ".join(parts) + (f", at the {where}" if where else "")


# --------------------------------------------------------------------------- refs


@dataclass
class _RefBook:
    frame: Frame | None = None
    hwnd: int = 0
    refs: dict[str, Target] = field(default_factory=dict)
    points: int = 0


class Refs:
    """``eN`` / ``pN`` refs handed to the model; valid until the screen changes."""

    def __init__(self) -> None:
        self._book = _RefBook()

    def clear(self) -> None:
        self._book = _RefBook()

    def _changed(self, obs: Observation) -> bool:
        b = self._book
        hwnd = obs.window.hwnd if obs.window is not None else 0
        if b.frame is None or obs.frame is None:
            return True
        if b.frame is obs.frame:
            return False
        return hwnd != b.hwnd or frame_diff(b.frame, obs.frame) > STALE_DIFF

    def _bind(self, obs: Observation) -> None:
        if self._changed(obs):
            self._book = _RefBook(frame=obs.frame, hwnd=obs.window.hwnd if obs.window is not None else 0)

    def name(self, target: Target, obs: Observation) -> str:
        """A ref for a target found in ``obs``."""
        self._bind(obs)
        b = self._book
        if target.element is not None:
            ref = f"e{target.element.n}"
        else:
            b.points += 1
            ref = f"p{b.points}"
        b.refs[ref] = target
        return ref

    def name_all(self, obs: Observation) -> None:
        """Start a fresh book for ``obs`` (``look``): every element gets ``e<n>``."""
        self._book = _RefBook(frame=obs.frame, hwnd=obs.window.hwnd if obs.window is not None else 0)
        if obs.table is not None:
            for e in obs.table.elements:
                self._book.refs[f"e{e.n}"] = Target(description=e.name or e.role, element=e, via="ref")

    def lookup(self, ref: str, obs: Observation) -> Target:
        """The target a ref names, mapped onto ``obs``. Raises NotFound."""
        ref = ref.lower()
        old = self._book.refs.get(ref)
        if old is None:
            raise NotFound(f"I do not know {ref}. Call look or find again.")
        if self._changed(obs):
            # The screen moved on (typing changed a field, a list refreshed). In the same window, a
            # control with the same kind, name and id that appears exactly once is still the one the
            # model meant: use it rather than send the model back to look again. Points never carry over.
            same_window = obs.window is not None and obs.window.hwnd == self._book.hwnd
            el = _unique_same(old.element, obs.table) if (same_window and old.element is not None) else None
            if el is None:
                self.clear()
                raise NotFound(f"The screen changed since then, so {ref} is out of date. Call look or find again.")
            # Other refs (especially pixel points) still belong to the old
            # frame. Revalidating one control must not refresh all of them.
            return Target(description=old.description, element=el, via="ref")
        if old.element is None:
            return Target(description=old.description, point=old.point, via="ref")
        el = _same_element(old.element, obs.table)
        if el is None:
            raise NotFound(f"{ref} is no longer on the screen. Call look or find again.")
        return Target(description=old.description, element=el, via="ref")


def _unique_same(old: Element, table: ElementTable | None) -> Element | None:
    """The one element in ``table`` with the same role, name and automation id as ``old``, or None
    (none, several, or nothing to tell them apart by)."""
    if table is None or not (old.name or old.automation_id):
        return None
    found = [e for e in table.elements
             if e.role == old.role and e.name == old.name and e.automation_id == old.automation_id]
    return found[0] if len(found) == 1 else None


def _same_element(old: Element, table: ElementTable | None) -> Element | None:
    if table is None:
        return None
    cur = table.get(old.n)
    if (cur is not None and cur.role == old.role and cur.name == old.name
            and cur.automation_id == old.automation_id):
        return cur
    return _unique_same(old, table)


# --------------------------------------------------------------------------- the resolver


class Resolver:
    """Resolves ``@"description"`` and ``@eN`` against an observation."""

    def __init__(
        self,
        *,
        make_provider: Callable[[str], Any],
        fast_spec: Callable[[str], str],
        settings: Any,
        decider: Callable[[], Any] | None = None,
    ) -> None:
        self.make_provider = make_provider
        self.fast_spec = fast_spec
        self.settings = settings
        self.decider = decider  # returns the decision model, or None
        self.refs = Refs()

    async def resolve(self, text: str, obs: Observation) -> Target:
        """One target. Raises ``NotFound`` with a plain sentence."""
        text = (text or "").strip()
        if not text:
            raise NotFound("The target is empty. Describe it in a few words.")
        if _REF_RE.match(text):
            return self.refs.lookup(text, obs)
        el, candidates = rank_elements(text, obs.table, obs.frame)
        if el is not None:
            return Target(description=text, element=el, via="table")
        # A verbose or translated label can miss the lexical threshold
        # completely. Ask the fast choice backend about a small set of
        # plausible controls before paying for a full coordinate prediction.
        weak = not candidates
        if weak and self.decider is not None and obs.table is not None:
            q = parse_query(text)
            possible = [(score(e, q, obs.frame), e) for e in obs.table.elements
                        if e.enabled and _on_screen(e, obs.frame) and (e.name or e.automation_id)
                        and e.role not in ("text", "window", "group")
                        and (not q.roles or e.role in q.roles)]
            possible.sort(key=lambda pair: pair[0], reverse=True)
            candidates = [e for s, e in possible if s > 0 or (q.roles and len(possible) <= CHOICE_MAX)][:CHOICE_MAX]
        if candidates:
            try:
                el = await asyncio.wait_for(self.choose(text, candidates, obs, weak=weak), CHOICE_TIMEOUT_S)
            except asyncio.TimeoutError:
                el = None
                log.info("target decision timed out, using visual lookup")
            if el is not None:
                return Target(description=text, element=el, via="decision")
        try:
            point = await asyncio.wait_for(self.locate(text, obs), LOCATE_TIMEOUT_S)
        except asyncio.TimeoutError:
            log.info("visual lookup timed out, discarding the old frame")
            raise NotFound("The page may have changed. Read its current controls with look and use a fresh ref.") from None
        if point is None:
            raise NotFound(f'I could not find "{_clip(text)}" on the screen.')
        return Target(description=text, point=point, via="model")

    async def choose(self, description: str, candidates: list[Element], obs: Observation,
                     *, weak: bool = False) -> Element | None:
        """Ask the decision model which candidate ``description`` means. None when there is no decision
        model, it is not sure, it says none of them, or it failed."""
        from ..decide import Question, ask_or_none

        frame = obs.frame
        backend = None
        if self.decider is not None:
            try:
                backend = self.decider()
            except Exception as exc:
                log.warning("the decision model is not usable (%s)", type(exc).__name__)
        if backend is None or frame is None or not frame.jpeg:
            return None
        by_key = {f"e{e.n}": e for e in candidates}
        options = {k: option_text(e, frame) for k, e in by_key.items()}
        options["other"] = "None of these, or it is not on the screen"
        q = Question("target", "choice", f'Which control on the screen is "{_clip(description, 120)}"?', options=options)
        started = time.perf_counter()
        try:
            answers = await ask_or_none(backend, frame.jpeg, "A screenshot of a Windows PC. The options are "
                                        "controls of the window in front.", [q])
        finally:
            stats = CALL_STATS.get()
            if stats is not None:
                stats.model_s += time.perf_counter() - started
                stats.models += 1
        a = (answers or {}).get("target")
        if a is None or a.refused or a.choice not in by_key or a.confidence < (0.85 if weak else CHOICE_SURE):
            log.info("decision model left the target open (%d candidates)", len(candidates))
            return None
        return by_key[a.choice]

    async def locate(self, description: str, obs: Observation) -> tuple[int, int] | None:
        """Ask the fast model where something is on ``obs.frame``. Frame px, or None."""
        from ...core.commands import to_frame_px
        from .prompt import locate_messages, parse_point

        frame = obs.frame
        if frame is None or not frame.jpeg:
            return None
        provider = None
        started = time.perf_counter()
        try:
            spec = self.fast_spec(self.settings.provider)
            provider = self.make_provider(spec)
            space = getattr(provider, "coordinate_space", "pixels")
            reply = ""
            stream = provider.stream(
                locate_messages(description, frame, space), max_tokens=60,
                effort="minimal" if spec.startswith("gemini:gemini-3.5-flash-lite") else "low"
            )
            try:
                async for delta in stream:
                    reply += delta
                    if len(reply) > 300:
                        break
            finally:
                await close_stream(stream)  # leaving early must still close the HTTP response
            pt = parse_point(reply)
            if pt is None:
                return None
            cmd = to_frame_px(Command("point", x=pt[0], y=pt[1]), space, frame.width, frame.height)
            if cmd.x is None or cmd.y is None or not frame.contains_frame_point(cmd.x, cmd.y):
                return None
            return int(cmd.x), int(cmd.y)
        except (CommandError, ValueError):
            return None
        except Exception:
            log.warning("locating a target failed", exc_info=True)
            return None
        finally:
            stats = CALL_STATS.get()
            if stats is not None:
                stats.model_s += time.perf_counter() - started
                stats.models += 1
            if provider is not None:
                try:
                    await provider.aclose()
                except Exception:
                    pass


def _clip(text: str, limit: int = 60) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[:limit].rstrip() + "…"


# --------------------------------------------------------------------------- line rewriting

_COORD_ERROR = 'Write the target as @"short description" or a ref such as @e7, never as coordinates.'
_ELEMENT_NUMBER = re.compile(r"(?<![\w@])#\d")
_FIRST_WORD = re.compile(r"\s*(?:[-*•]\s+|\d{1,3}[.)]\s+)?`?([A-Za-z]+)")


def _quoted_spans(line: str) -> list[tuple[int, int]]:
    spans, i = [], 0
    while i < len(line):
        if line[i] == '"' and (i == 0 or line[i - 1] != "@"):
            j = i + 1
            while j < len(line) and line[j] != '"':
                j += 2 if line[j] == "\\" else 1
            spans.append((i, j))
            i = j + 1
        else:
            i += 1
    return spans


def find_targets(line: str) -> list[tuple[int, int, str]]:
    """(start, end, text) of every ``@target`` outside quoted strings."""
    found = []
    for m in TARGET_RE.finditer(line):
        text = next(g for g in m.groups() if g is not None)
        found.append((m.start(), m.end(), text.replace('\\"', '"')))
    # a "@" inside a typed string ("type 'me@x.com'") is text, not a target
    strings = _quoted_spans(TARGET_RE.sub(lambda m: "\0" * (m.end() - m.start()), line))
    return [t for t in found if not any(a < t[0] < b for a, b in strings)]


def _naming(target: Target) -> Element:
    """An element that only names the target, for ``describe``."""
    el = target.element
    if el is not None and el.name:
        return el
    return Element(n=el.n if el is not None else 0, role=el.role if el is not None else "",
                   name=target.description, secure=bool(el is not None and el.secure))


async def prepare_line(line: str, obs: Observation, resolver: Resolver, *, ink_only: bool = False) -> Prepared:
    """Resolve a line's targets and rewrite it into commands. Raises NotFound or CommandError."""
    from ...core.commands import describe, parse_line
    from ...core.types import INK_VERBS

    raw = line.strip()
    if not raw:
        raise CommandError("The line is empty.")
    targets = find_targets(raw)
    bare = raw
    for start, end, _ in reversed(targets):
        bare = bare[:start] + bare[end:]
    if _ELEMENT_NUMBER.search(_strip_strings(bare)):
        raise CommandError(_COORD_ERROR)
    m = _FIRST_WORD.match(raw)
    word = m.group(1).lower() if m else ""

    resolved = [await resolver.resolve(text, obs) for _, _, text in targets]
    frame = obs.frame

    def at(t: Target) -> str:
        x, y = t.center
        return f"{x} {y}"

    # ---- verbs that only take points
    if word in ("drag", "arrow", "circle"):
        if word == "circle":
            if len(resolved) != 1:
                raise CommandError('circle needs one target: circle @"thing"')
            t = resolved[0]
            r = 40
            if t.element is not None:
                _, _, w, h = t.element.rect
                r = max(12, min(300, max(w, h) // 2 + 8))
            cmd = parse_line(f"circle {at(t)} {r}")
            return Prepared([cmd], f'Circle "{_clip(t.description, 40)}"', t.element)
        if len(resolved) == 1 and word == "arrow":
            x, y = resolved[0].center
            sx = max(0, x - 140) if x > 160 else x + 140
            sy = y + 90 if frame is None or y + 90 < frame.height else max(0, y - 90)
            cmd = parse_line(f"arrow {sx} {sy} {x} {y}")
            return Prepared([cmd], f'Draw an arrow to "{_clip(resolved[0].description, 40)}"', resolved[0].element)
        if len(resolved) != 2:
            raise CommandError(f'{word} needs two targets: {word} @"from" @"to"')
        a, b = resolved
        cmd = parse_line(f"{word} {at(a)} {at(b)}")
        if word == "drag":
            label = f'Drag "{_clip(a.description, 30)}" to "{_clip(b.description, 30)}"'
        else:
            label = f'Draw an arrow to "{_clip(b.description, 40)}"'
        return Prepared([cmd], label, b.element)

    if len(resolved) > 1:
        raise CommandError("Use one target per line.")
    if not resolved:
        cmd = parse_line(raw)
        if cmd.has_point or cmd.x2 is not None or cmd.n is not None:
            raise CommandError(_COORD_ERROR)
        if ink_only and cmd.verb not in INK_VERBS:
            raise CommandError("draw only takes point, circle, arrow, highlight and clear.")
        if cmd.verb in INK_VERBS and cmd.verb != "clear":
            raise CommandError(f'{cmd.verb} needs a target: {cmd.verb} @"thing"')
        return Prepared([cmd], describe(cmd, None), None)

    start, end, _ = targets[0]
    t = resolved[0]
    name_el = _naming(t)
    head, tail = raw[:start], raw[end:]
    commands: list[Command]
    if t.element is not None:
        cmd = parse_line(f"{head}#{t.element.n}{tail}")
        commands = [cmd]
    else:
        x, y = t.center
        if word == "highlight":
            fx, fy = max(0, x - 30), max(0, y - 20)
            commands = [parse_line(f"{head}{fx} {fy} 60 40{tail}")]
        elif word == "press":  # "press @thing" means click it
            commands = [parse_line(f"click {x} {y}")]
        elif word in ("type", "paste", "focus"):
            # No element to address: click the spot first, then type (or paste) at the focus.
            click = parse_line(f"click {x} {y}")
            if word == "focus":
                commands = [click]
            else:
                commands = [click, parse_line(f"{word}{tail}")]
        else:
            commands = [parse_line(f"{head}{x} {y}{tail}")]
    main = commands[-1] if word != "focus" else commands[0]
    if ink_only and any(c.verb not in INK_VERBS for c in commands):
        raise CommandError("draw only takes point, circle, arrow, highlight and clear.")
    label = describe(main, name_el)
    if main.verb == "type" and len(commands) == 2:
        verb = "Paste" if word == "paste" else "Type"
        label = f'{verb} "{_clip(main.text, 40)}" into "{_clip(t.description, 40)}"'
    if main.verb == "highlight":
        label = f'Highlight "{_clip(t.description, 40)}"'
    if main.verb == "point" and not main.text:
        label = f'Point at "{_clip(t.description, 40)}"'
    if word == "focus" and t.element is None:
        label = f'Focus "{_clip(t.description, 40)}"'
    return Prepared(commands, label, t.element)


def _strip_strings(text: str) -> str:
    out, last = [], 0
    for a, b in _quoted_spans(text):
        out.append(text[last:a])
        last = b + 1
    out.append(text[last:])
    return "".join(out)
