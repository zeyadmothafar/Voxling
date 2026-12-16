"""Instant commands: requests that need no model.

``match_instant`` turns a short spoken or typed request ("scroll down",
"next tab", "open notepad", "type hello") into ordinary command lines, or
returns ``None`` so the model handles it. It is strict on purpose: the whole
utterance has to be the command. Anything longer or ambiguous ("open the
settings and turn on dark mode", "type a reply to Anna") is left to the model.

The lines go through the safety gate and the current mode like lines a model
wrote. Pointer commands are written bare (``click``, ``scroll 0 3``), so they
act where the pointer is.

All wording lives in a ``Language`` table; add a language by adding a table
to ``LANGUAGES``.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable

from .commands import MAX_TEXT, quote
from .keys import parse_combo
from .types import CommandError

REPEAT_WINDOW_S = 15.0  # "again" repeats a scroll made at most this long ago
DEFAULT_NOTCHES = 3
MAX_NOTCHES = 50
MAX_OPEN_CHARS = 60
MAX_OPEN_WORDS = 4
MAX_OPEN_QUOTED_CHARS = 260
# Keys that share a name with common on-screen buttons. "press mute" most
# likely means the button in the meeting window, so only "press the mute key"
# is instant; the bare phrase goes to the model, which can see the screen.
BUTTON_LIKE_KEYS = frozenset({"mute", "pause", "home", "end", "insert", "apps", "mediastop", "playpause",
                              "nexttrack", "prevtrack"})
# Commands a pointing word must not reach: "lock it" or "lock this" is about something on the
# screen (a cell, a file), never a request to lock the PC. The model, which sees the screen, decides.
NAMED_ONLY = frozenset({"press win+l"})


@dataclass
class InstantState:
    """Remembers the last scroll so "again" and "a little more" can repeat it.

    ``match_instant`` records the scrolls it produces; the task loop may call
    ``note_scroll`` for scrolls a model made too.
    """

    clock: Callable[[], float] = time.monotonic
    _scroll: tuple[int, int] | None = field(default=None, init=False, repr=False)
    _at: float = field(default=0.0, init=False, repr=False)

    def note_scroll(self, dx: int, dy: int) -> None:
        """Remember a scroll (wheel notches) as having just happened."""
        if dx or dy:
            self._scroll, self._at = (dx, dy), self.clock()

    def recent_scroll(self) -> tuple[int, int] | None:
        """The last scroll, if it happened within ``REPEAT_WINDOW_S`` seconds."""
        if self._scroll is None or not 0 <= self.clock() - self._at <= REPEAT_WINDOW_S:
            return None
        return self._scroll

    def forget(self) -> None:
        self._scroll = None


@dataclass(frozen=True)
class Language:
    """Everything language-specific about instant commands."""

    polite_prefixes: tuple[str, ...]  # dropped from the start, repeatedly
    polite_suffixes: tuple[str, ...]  # dropped from the end
    fillers: frozenset[str]  # words ignored when looking up a fixed phrase
    commands: dict[str, tuple[str, ...]]  # one command line -> the phrases that mean it
    scroll_verb: str
    directions: dict[str, tuple[int, int]]  # word -> unit (dx, dy)
    amounts: dict[str, int]  # "a lot" -> notches
    count_units: tuple[str, ...]  # "scroll down 5 times"
    numbers: dict[str, int]  # "three" -> 3
    repeats: dict[str, float]  # "again" -> 1.0, "a little more" -> 0.5
    press_verbs: tuple[str, ...]
    key_joiners: tuple[str, ...]  # "control plus t", "control and t"
    key_noise_prefix: tuple[str, ...]  # "press the escape key"
    key_noise_suffix: tuple[str, ...]
    type_verbs: tuple[str, ...]
    type_task: re.Pattern[str]  # unquoted text that reads like a task, not like text to type
    open_verbs: tuple[str, ...]
    open_prefixes: tuple[str, ...]  # "open the ...", "open my ..."
    open_suffixes: tuple[str, ...]  # "... folder", "... app"
    open_stop_words: frozenset[str]  # a name holding one of these is a task or points at the screen
    open_generic: frozenset[str]  # "open the file": which file is on screen, not a name
    # Fillers that point at something on the screen ("it", "this"): a NAMED_ONLY command never drops them.
    pointing_words: frozenset[str] = frozenset()


ENGLISH = Language(
    polite_prefixes=("please", "can you", "could you", "would you", "will you", "kindly",
                     "hey vayke", "ok vayke", "okay vayke", "vayke"),
    polite_suffixes=("please", "for me", "thanks", "thank you", "now"),
    fillers=frozenset({"the", "a", "an", "my", "this", "that", "it", "here", "there", "current"}),
    commands={
        "press pagedown": ("page down",),
        "press pageup": ("page up",),
        "press ctrl+home": ("scroll to top", "scroll up to top", "go to top", "scroll all way up",
                            "scroll all way to top"),
        "press ctrl+end": ("scroll to bottom", "scroll down to bottom", "go to bottom", "scroll to end",
                           "scroll all way down", "scroll all way to bottom"),
        "press ctrl+tab": ("next tab", "go to next tab", "switch to next tab"),
        "press ctrl+shift+tab": ("previous tab", "prev tab", "go to previous tab", "switch to previous tab"),
        "press ctrl+t": ("new tab", "open new tab"),
        "press ctrl+w": ("close tab",),
        "press ctrl+shift+t": ("reopen closed tab", "reopen tab", "reopen last tab", "restore tab",
                               "restore closed tab", "undo close tab"),
        "press ctrl+plus": ("zoom in",),
        "press ctrl+-": ("zoom out",),
        "press ctrl+0": ("reset zoom", "zoom reset", "actual size", "normal zoom"),
        "press ctrl+c": ("copy",),
        "press ctrl+v": ("paste",),
        "press ctrl+x": ("cut",),
        "press ctrl+z": ("undo",),
        "press ctrl+y": ("redo",),
        "press ctrl+a": ("select all", "select everything"),
        "press ctrl+s": ("save", "save file", "save document"),
        "press ctrl+f": ("find", "find on page", "find in page"),
        "press f5": ("refresh", "reload", "refresh page", "reload page"),
        "press alt+left": ("go back", "back"),
        "press alt+right": ("go forward", "forward"),
        "press ctrl+n": ("new window", "open new window"),
        "press alt+f4": ("close window",),
        "press win+down": ("minimize", "minimise", "minimize window", "minimise window"),
        "press win+up": ("maximize", "maximise", "maximize window", "maximise window"),
        "press win+d": ("show desktop", "go to desktop"),
        "press alt+tab": ("switch window", "switch windows", "next window"),
        "press win+printscreen": ("take screenshot", "screenshot", "take screen shot", "capture screen"),
        "press win+l": ("lock computer", "lock pc", "lock screen", "lock"),
        "press win": ("open start menu", "start menu"),
        "click": ("click", "left click"),
        "double": ("double click", "doubleclick"),
        "click right": ("right click", "rightclick"),
        "click middle": ("middle click",),
        "click x3": ("triple click",),
    },
    scroll_verb="scroll",
    directions={"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)},
    amounts={"a bit": 1, "a little": 1, "a little bit": 1, "a tiny bit": 1, "slightly": 1,
             "a lot": 10, "much": 10},
    count_units=("times", "time", "notches", "notch", "lines", "line", "steps", "step", "clicks", "click"),
    numbers={"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
             "nine": 9, "ten": 10},
    repeats={
        "again": 1.0, "once more": 1.0, "one more time": 1.0, "do it again": 1.0, "do that again": 1.0,
        "repeat": 1.0, "repeat that": 1.0, "more": 1.0, "scroll more": 1.0, "scroll again": 1.0,
        "keep going": 1.0, "keep scrolling": 1.0,
        "a little more": 0.5, "a bit more": 0.5, "little more": 0.5, "a little bit more": 0.5,
        "just a little more": 0.5, "slightly more": 0.5, "a tad more": 0.5,
    },
    press_verbs=("press", "hit", "tap"),
    key_joiners=("plus", "and"),
    key_noise_prefix=("the",),
    key_noise_suffix=("key", "keys"),
    type_verbs=("type",),
    type_task=re.compile(
        r"^(?:a|an|the|my|your|his|her|our|their|some|this|that|these|those|it|in|into|out|up|"
        r"something|anything)\b"
        r"|\b(?:then|into)\b"
        r"|\band\s+(?:then\s+)?(?:press|hit|click|send|submit|enter|type|open|close|save|search|go|tab)\b"
        r"|\b(?:in|on|to|at|inside)\s+(?:the|this|that|my)\b",
        re.I,
    ),
    open_verbs=("open", "launch"),
    open_prefixes=("up", "the", "my"),
    open_suffixes=("app", "application", "program", "folder", "directory"),
    open_stop_words=frozenset({
        "and", "then", "in", "into", "on", "onto", "to", "with", "for", "from", "at", "about", "after",
        "before", "until", "so", "that", "which", "if", "or",
        "a", "an", "some", "new", "another", "any",
        "it", "this", "these", "those", "link", "result", "results", "first", "second", "third", "last",
        "next", "previous", "one", "here", "there", "attachment", "item", "button", "selected", "same",
        "email", "message", "menu", "tab",
    }),
    open_generic=frozenset({"file", "folder", "window", "page", "app", "application", "program", "document",
                            "pdf", "image", "photo", "picture", "video", "spreadsheet", "presentation"}),
    pointing_words=frozenset({"it", "this", "that", "here", "there"}),
)

LANGUAGES: dict[str, Language] = {"en": ENGLISH}

_QUOTE_PAIRS = {'"': '"', "'": "'", "\u201c": "\u201d", "\u2018": "\u2019", "\u00ab": "\u00bb"}
_OPEN_WORDS = re.compile(r"[\w .'&+#\-]+")
_END_PUNCTUATION = " \t.!?\u2026,;"


def _alternation(words) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


_INDEX: dict[str, dict[str, str]] = {}


def _phrase_index(language: str) -> dict[str, str]:
    """Fixed phrase -> command line, built once per language."""
    index = _INDEX.get(language)
    if index is None:
        commands = LANGUAGES[language].commands
        index = _INDEX[language] = {phrase: line for line, phrases in commands.items() for phrase in phrases}
    return index


def _strip_polite_prefix(text: str, lang: Language) -> str:
    pattern = re.compile(rf"^(?:{_alternation(lang.polite_prefixes)})\b[\s,]*", re.I)
    previous = None
    while previous != text:
        previous, text = text, pattern.sub("", text, count=1)
    return text


def _strip_polite_suffix(text: str, lang: Language) -> str:
    pattern = re.compile(rf"[\s,]+(?:{_alternation(lang.polite_suffixes)})$", re.I)
    previous = None
    while previous != text:
        previous, text = text, pattern.sub("", text.rstrip(_END_PUNCTUATION), count=1)
    return text


def _after_verb(text: str, verbs: tuple[str, ...]) -> str | None:
    """The rest of ``text`` after one of ``verbs`` and a space, or None."""
    m = re.match(rf"(?:{_alternation(verbs)})\s+(.+)$", text, re.I | re.S)
    return m.group(1).strip() if m else None


def _unquote(text: str) -> str | None:
    """The inside of a fully quoted string, or None."""
    if len(text) >= 2 and _QUOTE_PAIRS.get(text[0]) == text[-1]:
        inner = text[1:-1]
        if text[0] not in inner and text[-1] not in inner:
            return inner
    return None


def _match_type(body: str, lang: Language) -> list[str] | None:
    rest = _after_verb(body, lang.type_verbs)
    if rest is None:
        return None
    text = _unquote(rest)
    if text is None:
        # Speech-to-text ends a sentence with a full stop the user did not say.
        text = rest[:-1] if rest.endswith(".") and not rest.endswith("..") else rest
        if lang.type_task.search(text):
            return None  # "type a reply to Anna" is a task
    if not text.strip() or len(text) > MAX_TEXT or any(ord(c) < 32 for c in text):
        return None
    return ["type " + quote(text)]


def _number(word: str, lang: Language) -> int | None:
    if word.isdigit() and len(word) <= 3:
        return int(word)
    return lang.numbers.get(word)


def _match_scroll(low: str, lang: Language, state: InstantState | None) -> list[str] | None:
    directions, amounts = _alternation(lang.directions), _alternation(lang.amounts)
    numbers, units = _alternation(lang.numbers), _alternation(lang.count_units)
    verb = re.escape(lang.scroll_verb)
    m = re.fullmatch(
        rf"{verb} (?P<dir>{directions})"
        rf"(?: (?:by )?(?P<n>\d{{1,3}}|{numbers})(?: (?:{units}))?| (?P<amount>{amounts}))?",
        low,
    ) or re.fullmatch(rf"{verb} (?P<amount>{amounts}) (?P<dir>{directions})", low)
    if not m:
        return None
    groups = m.groupdict()
    notches = DEFAULT_NOTCHES
    if groups.get("n"):
        notches = _number(groups["n"], lang) or 0
    elif groups.get("amount"):
        notches = lang.amounts[groups["amount"]]
    if not 1 <= notches <= MAX_NOTCHES:
        return None
    ux, uy = lang.directions[groups["dir"]]
    return _scroll_line(ux * notches, uy * notches, state)


def _scroll_line(dx: int, dy: int, state: InstantState | None) -> list[str]:
    if state is not None:
        state.note_scroll(dx, dy)
    return [f"scroll {dx} {dy}"]


def _match_press(low: str, lang: Language) -> list[str] | None:
    rest = _after_verb(low, lang.press_verbs)
    if rest is None:
        return None
    words = rest.split()
    if words and words[0] in lang.key_noise_prefix:
        words = words[1:]
    said_key = bool(words) and words[-1] in lang.key_noise_suffix
    if said_key:
        words = words[:-1]
    if not words or len(words) > 7:
        return None
    # "control plus shift plus t" -> "control+shift+t"; a final "plus" is the key itself.
    parts: list[str] = []
    for i, word in enumerate(words):
        if word in lang.key_joiners and 0 < i < len(words) - 1:
            parts.append("+")
        else:
            parts.append(word)
    combo = re.sub(r"\s*\+\s*", "+", " ".join(parts))
    try:
        keys = parse_combo(combo)
    except CommandError:
        return None
    if len(keys) == 1 and keys[0] in BUTTON_LIKE_KEYS and not said_key:
        return None
    return ["press " + "+".join("plus" if k == "+" else k for k in keys)]


def _match_open(body: str, lang: Language) -> list[str] | None:
    name = _after_verb(body, lang.open_verbs)
    if name is None:
        return None
    exact = _unquote(name)
    if exact is not None:  # a quoted name is taken as written
        exact = exact.strip()
        ok = exact and len(exact) <= MAX_OPEN_QUOTED_CHARS and not any(ord(c) < 32 for c in exact)
        return ["open " + quote(exact)] if ok else None
    name = re.sub(rf"^(?:(?:{_alternation(lang.open_prefixes)})\s+)+", "", name, flags=re.I)
    name = re.sub(rf"\s+(?:{_alternation(lang.open_suffixes)})$", "", name, flags=re.I).strip()
    words = name.lower().split()
    if not words or len(name) > MAX_OPEN_CHARS or len(words) > MAX_OPEN_WORDS:
        return None
    if len(words) > 1 and not _OPEN_WORDS.fullmatch(name):
        return None  # only a single token may be a path or URL
    if any(ord(c) < 32 or c in "\"'" for c in name):
        return None
    if any(w.strip(".,") in lang.open_stop_words for w in words) or name.lower() in lang.open_generic:
        return None
    return ["open " + quote(name)]


def _half(value: int) -> int:
    """Half of a scroll amount, at least one notch, same direction."""
    if value == 0:
        return 0
    return (abs(value) + 1) // 2 * (1 if value > 0 else -1)


def _match_repeat(low: str, lang: Language, state: InstantState | None) -> list[str] | None:
    factor = lang.repeats.get(low)
    last = state.recent_scroll() if state is not None else None
    if factor is None or last is None:
        return None
    dx, dy = last if factor >= 1 else (_half(last[0]), _half(last[1]))
    return _scroll_line(dx, dy, state)


def match_instant(text: str, state: InstantState | None = None, *, language: str = "en") -> list[str] | None:
    """Command lines for a request that needs no model, else ``None``.

    ``state`` lets "again", "more" and "a little more" repeat (or halve) the
    last scroll within 15 seconds; without it those phrases return ``None``.
    """
    lang = LANGUAGES.get(language)
    if lang is None or not isinstance(text, str):
        return None
    raw = text.strip().replace("\u2019", "'")
    if not raw or "\n" in raw or len(raw) > MAX_TEXT + 64:
        return None
    body = _strip_polite_prefix(raw, lang)
    typed = _match_type(body, lang)
    if typed is not None or _after_verb(body, lang.type_verbs) is not None:
        return typed
    body = _strip_polite_suffix(body, lang).rstrip(_END_PUNCTUATION)
    low = " ".join(body.lower().split())
    if not low:
        return None
    words = low.replace("-", " ").split()
    key = " ".join(w for w in words if w not in lang.fillers)
    line = _phrase_index(language).get(key)
    if line is not None and line in NAMED_ONLY and lang.pointing_words & set(words):
        return None
    if line is not None:
        return [line]
    return (
        _match_scroll(low, lang, state)
        or _match_press(low, lang)
        or _match_open(body, lang)
        or _match_repeat(low, lang, state)
    )
