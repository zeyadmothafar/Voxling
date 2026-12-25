"""Instant commands: requests that need no model.

``match_instant`` turns a short spoken or typed request ("scroll down",
"next tab", "open notepad", "type hello", "افتح كروم", "ferme l'onglet") into
ordinary command lines, or returns ``None`` so the model handles it. It is
strict on purpose: the whole utterance has to be the command. Anything longer
or ambiguous ("open the settings and turn on dark mode", "type a reply to
Anna", "افتح الملف ولخصه") is left to the model.

Every language is tried at once, whatever the interface language, because
people mix languages. The wording lives in ``instant_phrases``: one
``Language`` table per language. Text is normalised before matching (case,
accents, Arabic letter forms, diacritics, tatweel, Arabic-Indic digits).

Choosing among languages never makes a request instant that one language
would leave to the model: when a language recognises the verb but refuses
the rest ("open the file", "type a reply"), only a fixed phrase another
language knows exactly can still be instant. Two languages that read the
same words as two different commands leave it to the model too.

The lines go through the safety gate and the current mode like lines a model
wrote. Pointer commands are written bare (``click``, ``scroll 0 3``), so they
act where the pointer is. ``describe_instant`` gives the step text the user
sees, marked for translation.
"""
from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Callable, Iterable

from .commands import MAX_TEXT, quote
from .instant_phrases import (ARABIC, DUTCH, ENGLISH, FRENCH, LANGUAGES, MAXIMIZE, MINIMIZE, RESTORE, SPANISH, Language,
                              TypeTask)
from .keys import display_combo, parse_combo
from .text import N_, clip, fmt
from .types import CommandError

__all__ = [
    "ARABIC", "DUTCH", "ENGLISH", "FRENCH", "LANGUAGES", "SPANISH", "Language", "TypeTask", "InstantState",
    "match_instant", "describe_instant", "normalise", "LINE_REPEATS", "REPEAT_WINDOW_S",
]

REPEAT_WINDOW_S = 15.0  # "again" repeats a scroll made at most this long ago
DEFAULT_NOTCHES = 3
MAX_NOTCHES = 50
MAX_OPEN_CHARS = 60
MAX_OPEN_WORDS = 4
MAX_OPEN_QUOTED_CHARS = 260
VOLUME_PRESSES = 5  # one volume key press is 2%: "volume up" means a step you can hear
# Lines a fixed phrase sends more than once in a row (run as one step).
LINE_REPEATS = {"press volumeup": VOLUME_PRESSES, "press volumedown": VOLUME_PRESSES}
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


# --------------------------------------------------------------------------- normalising

_CHAR_MAP: dict[str, str] = {
    "ة": "ه",  # taa marbuta -> haa
    "ى": "ي",  # alef maqsura -> yaa
    "ٱ": "ا",  # alef wasla -> alef
    "ی": "ي", "ک": "ك",  # Persian yaa and kaf
    "ـ": "",  # tatweel
    "،": ",", "؛": ";", "؟": "?", "۔": ".",  # Arabic punctuation
    "’": "'", "‘": "'", "ʼ": "'", "´": "'",
    "‌": "", "‍": "", "‎": "", "‏": "", "؜": "", "﻿": "", "⁦": "",
    "⁧": "", "⁨": "", "⁩": "",
}
for _i in range(10):
    _CHAR_MAP[chr(0x0660 + _i)] = str(_i)  # Arabic-Indic digits
    _CHAR_MAP[chr(0x06F0 + _i)] = str(_i)  # Eastern Arabic-Indic (Persian, Urdu) digits


def _norm_char(c: str) -> str:
    hit = _CHAR_MAP.get(c)
    if hit is not None:
        return hit
    if c.isspace():
        return " "
    out = []
    # NFKD splits hamza and madda off alef, waw and yaa (أ إ آ ؤ ئ), and accents off Latin letters.
    for d in unicodedata.normalize("NFKD", c.casefold()):
        if unicodedata.category(d) == "Mn":  # diacritics, harakat, superscript alef
            continue
        out.append(_CHAR_MAP.get(d, d))
    return "".join(out)


class _View:
    """``raw`` normalised to ``norm``, with the raw index of every normalised character."""

    __slots__ = ("raw", "norm", "src")

    def __init__(self, raw: str) -> None:
        out: list[str] = []
        src: list[int] = []
        for i, c in enumerate(raw):
            for d in _norm_char(c):
                if d == " " and (not out or out[-1] == " "):
                    continue  # one space between words
                out.append(d)
                src.append(i)
        while out and out[-1] == " ":
            out.pop()
            src.pop()
        self.raw, self.norm, self.src = raw, "".join(out), src

    def raw_span(self, start: int, end: int) -> str:
        """The raw text behind ``norm[start:end]``."""
        if end <= start:
            return ""
        return self.raw[self.src[start]:self.src[end - 1] + 1]

    def raw_from(self, start: int) -> str:
        return self.raw[self.src[start]:] if start < len(self.src) else ""


def normalise(text: str) -> str:
    """Lower case, no accents or diacritics, one Arabic letter form, ASCII digits, single spaces."""
    return _View(text.strip()).norm


# --------------------------------------------------------------------------- compiled tables


def _alternation(words: Iterable[str]) -> str:
    return "|".join(re.escape(w) for w in sorted(set(words), key=len, reverse=True) if w)


def _word_alternation(words: Iterable[str]) -> str:
    """Words that end at a word boundary, except elided ones ("l'") that run into the next word."""
    parts = []
    for w in sorted(set(words), key=len, reverse=True):
        if w:
            parts.append(re.escape(w) + ("" if w.endswith("'") else r"(?!\w)"))
    return "|".join(parts) or r"(?!x)x"


class _Lang:
    """A ``Language`` with every entry normalised and canonical, and its patterns built."""

    def __init__(self, code: str, lang: Language) -> None:
        self.code, self.src = code, lang
        self.forms: dict[str, str] = {}
        for canonical, variants in lang.verb_forms.items():
            c = normalise(canonical)
            self.forms[c] = c
            for v in variants:
                self.forms[normalise(v)] = c
        self.prefixes = tuple(sorted((normalise(p) for p in lang.attached_prefixes), key=len, reverse=True))

        self.fillers = frozenset(self.word(w) for w in map(normalise, lang.fillers))
        self.pointing = frozenset(self.word(w) for w in map(normalise, lang.pointing_words))
        self.particles = frozenset(self.word(w) for w in map(normalise, lang.verb_particles))

        self.index: dict[str, str] = {}
        for line, phrases in lang.commands.items():
            for phrase in phrases:
                key = self.key(phrase)
                if not key:
                    raise ValueError(f"{code}: {phrase!r} is only filler words")
                if self.index.setdefault(key, line) != line:
                    raise ValueError(f"{code}: {phrase!r} means both {self.index[key]!r} and {line!r}")

        self.directions = {self.text(k): v for k, v in lang.directions.items()}
        self.amounts = {self.text(k): v for k, v in lang.amounts.items()}
        self.numbers = {self.text(k): v for k, v in lang.numbers.items()}
        self.dir_verbs = {self.text(k): v for k, v in lang.scroll_dir_verbs.items()}
        self.bare = frozenset(self.text(k) for k in lang.scroll_bare)
        self.repeats = {self.text(k): v for k, v in lang.repeats.items()}
        verbs = _alternation(self.text(v) for v in lang.scroll_verbs)
        dirs, amounts = _alternation(self.directions), _alternation(self.amounts)
        nums = r"\d{1,3}" + ("|" + _alternation(self.numbers) if self.numbers else "")
        units = _alternation(self.text(u) for u in lang.count_units)
        by = _alternation(self.text(b) for b in lang.scroll_by)
        by_part = f"(?:(?:{by}) )?" if by else ""
        unit_part = f"(?: (?:{units}))?" if units else ""
        tail = rf"(?: {by_part}(?P<n>{nums}){unit_part}| (?P<amount>{amounts}))?"
        self.scroll_a = re.compile(rf"(?:{verbs}) (?P<dir>{dirs}){tail}")
        self.scroll_b = re.compile(rf"(?:{verbs}) (?P<amount>{amounts}) (?P<dir>{dirs})")
        self.scroll_c = None
        if self.dir_verbs:
            dverbs = _alternation(self.dir_verbs)
            self.scroll_c = re.compile(rf"(?P<dv>{dverbs})(?: (?P<dir>{dirs}))?{tail}")

        self.press_verbs = self.verb_list(lang.press_verbs)
        self.type_verbs = self.verb_list(lang.type_verbs)
        self.open_verbs = self.verb_list(lang.open_verbs)
        self.open_verbs_last = frozenset(normalise(v) for v in lang.open_verbs_last)
        self.open_prefixes = self.verb_list(lang.open_prefixes)
        self.open_suffixes = self.verb_list(lang.open_suffixes)
        self.open_stop = frozenset(self.word(w) for w in map(normalise, lang.open_stop_words))
        self.open_generic = frozenset(self.text(w) for w in lang.open_generic)
        self.app_names = {self.text(k): v for k, v in lang.app_names.items()}
        self.native = re.compile(f"[{lang.native_letters}]") if lang.native_letters else None

        self.key_joiners = frozenset(self.text(w) for w in lang.key_joiners)
        self.key_noise_prefix = frozenset(self.text(w) for w in lang.key_noise_prefix)
        self.key_noise_suffix = frozenset(self.text(w) for w in lang.key_noise_suffix)
        self.key_words_before = frozenset(self.text(w) for w in lang.key_words_before)
        self.key_names = {self.text(k): v for k, v in lang.key_names.items()}
        self.key_name_re = (re.compile(rf"(?<!\S)(?:{_alternation(self.key_names)})(?!\S)")
                            if self.key_names else None)
        self.type_task = _type_task_pattern(lang.type_task)

    # -- words

    def word(self, w: str) -> str:
        """One normalised word in the form the tables use."""
        hit = self.forms.get(w)
        if hit is not None:
            return hit
        for p in self.prefixes:
            if w.startswith(p) and len(w) - len(p) >= 2:
                rest = w[len(p):]
                return self.forms.get(rest, rest)
        return w

    def cut(self, w: str) -> int:
        """How many leading characters of ``w`` are an elided article ("l'") that is not part of a name."""
        if w in self.forms:
            return 0
        for p in self.prefixes:
            if p.endswith("'") and w.startswith(p) and len(w) - len(p) >= 2:
                return len(p)
        return 0

    def words(self, text: str, *, split_hyphens: bool = False) -> list[str]:
        t = normalise(text)
        if split_hyphens:
            t = t.replace("-", " ")
        return [self.word(w) for w in t.split()]

    def text(self, phrase: str) -> str:
        return " ".join(self.words(phrase))

    def key(self, phrase: str) -> str:
        """A fixed-phrase lookup key: canonical words without fillers, hyphens read as spaces."""
        return " ".join(w for w in self.words(phrase, split_hyphens=True) if w not in self.fillers)

    def verb_list(self, verbs: Iterable[str]) -> tuple[tuple[str, ...], ...]:
        """Verbs (possibly several words each) as canonical word tuples, longest first."""
        out = {tuple(self.words(v)) for v in verbs}
        return tuple(sorted((v for v in out if v), key=len, reverse=True))


def _type_task_pattern(t: TypeTask) -> re.Pattern[str]:
    def alt(words: Iterable[str]) -> str:
        return _word_alternation(normalise(w) for w in words)

    art = _alternation(normalise(a) for a in t.attached_article)
    verbs = alt(t.and_verbs)
    then = rf"(?:(?:{alt(t.then_words)})\s+)?" if t.then_words else ""
    parts = [rf"^(?:{alt(t.first)})"]
    if art:
        parts.append(rf"^(?:{art})\w")
    if t.anywhere:
        parts.append(rf"(?<!\w)(?:{alt(t.anywhere)})")
    if t.and_words:
        parts.append(rf"(?<!\w)(?:{alt(t.and_words)})\s+{then}(?:{verbs})")
    if t.attached_and:
        parts.append(rf"(?<!\w)(?:{_alternation(normalise(a) for a in t.attached_and)}){then}(?:{verbs})")
    dets = [rf"(?:{alt(t.dets)})"] if t.dets else []
    if art:
        dets.append(rf"(?:{art})\w")
    if t.preps and dets:
        parts.append(rf"(?<!\w)(?:{alt(t.preps)})\s+(?:{'|'.join(dets)})")
    return re.compile("|".join(parts))


_COMPILED: dict[str, _Lang] = {}


def _compiled(code: str) -> _Lang:
    lang = _COMPILED.get(code)
    if lang is None or lang.src is not LANGUAGES[code]:
        lang = _COMPILED[code] = _Lang(code, LANGUAGES[code])
    return lang


@dataclass(frozen=True)
class _Affixes:
    prefix: re.Pattern[str]
    suffix: re.Pattern[str]


_AFFIXES: dict[tuple[str, ...], _Affixes] = {}


def _affixes(codes: tuple[str, ...]) -> _Affixes:
    """Polite words of every language in play: "por favor, next tab" is still "next tab"."""
    hit = _AFFIXES.get(codes)
    if hit is None:
        pre = {normalise(p) for c in codes for p in LANGUAGES[c].polite_prefixes}
        suf = {normalise(p) for c in codes for p in LANGUAGES[c].polite_suffixes}
        hit = _AFFIXES[codes] = _Affixes(
            re.compile(rf"(?:{_alternation(pre)})\b[\s,]*"),
            re.compile(rf"[\s,]+(?:{_alternation(suf)})$"),
        )
    return hit


# --------------------------------------------------------------------------- matching

_QUOTE_PAIRS = {'"': '"', "'": "'", "“": "”", "‘": "’", "«": "»"}
_OPEN_WORDS = re.compile(r"[\w .'&+#\-]+")
_END_PUNCTUATION = " \t.!?…,;"
_START_PUNCTUATION = " ¿¡"  # Spanish ¿ ¡

# With the background skills turned off (Settings), the keys Windows itself has for it.
WITHOUT_SKILLS = {MINIMIZE: "press win+down", MAXIMIZE: "press win+up", RESTORE: "press win+down"}

# How sure a hit is: a whole fixed phrase beats a verb with a free rest.
_FIXED, _GRAMMAR, _OPEN = 3, 2, 1


@dataclass(frozen=True)
class _Hit:
    lines: tuple[str, ...]
    rank: int
    score: int = 0
    scroll: tuple[int, int] | None = None


class _Refused:
    """A language recognised the verb but the rest is a task: nothing may be instant."""


_REFUSED = _Refused()


@dataclass(frozen=True)
class _Tok:
    text: str  # normalised
    start: int
    end: int


def _tokens(norm: str, start: int, end: int) -> list[_Tok]:
    return [_Tok(m.group(), m.start(), m.end()) for m in re.finditer(r"\S+", norm[:end]) if m.start() >= start]


def _after_verb(words: list[str], verbs: tuple[tuple[str, ...], ...], particles: frozenset[str]) -> int | None:
    """The index of the first word after one of ``verbs`` (and any "لي"), if something follows."""
    for verb in verbs:
        n = len(verb)
        if tuple(words[:n]) == verb:
            while n < len(words) and words[n] in particles:
                n += 1  # "اكتب لي" with nothing after is not "type 'لي'"
            return n if n < len(words) else None
    return None


def _unquote(text: str) -> str | None:
    """The inside of a fully quoted string, or None."""
    if len(text) >= 2 and _QUOTE_PAIRS.get(text[0]) == text[-1]:
        inner = text[1:-1]
        if text[0] not in inner and text[-1] not in inner:
            return inner.strip() if text[0] == "«" else inner  # « bonjour »
    return None


def _is_task(text: str, lang: _Lang) -> bool:
    norm = normalise(text)
    return bool(lang.type_task.search(norm) or (lang.code != "en" and _compiled("en").type_task.search(norm)))


def _match_type(view: _View, toks: list[_Tok], words: list[str], lang: _Lang) -> _Hit | _Refused | None:
    i = _after_verb(words, lang.type_verbs, lang.particles)
    if i is None:
        return None
    rest = view.raw_from(toks[i].start).strip()
    text = _unquote(rest)
    if text is None:
        # Speech-to-text ends a sentence with a full stop the user did not say.
        text = rest[:-1] if rest.endswith(".") and not rest.endswith("..") else rest
        if _is_task(text, lang):
            return _REFUSED  # "type a reply to Anna" is a task
    if not text.strip() or len(text) > MAX_TEXT or any(ord(c) < 32 for c in text):
        return _REFUSED
    return _Hit(("type " + quote(text),), _GRAMMAR)


def _number(word: str, lang: _Lang) -> int | None:
    if word.isdigit() and len(word) <= 3:
        return int(word)
    return lang.numbers.get(word)


def _match_scroll(text: str, lang: _Lang) -> _Hit | None:
    m = lang.scroll_a.fullmatch(text) or lang.scroll_b.fullmatch(text)
    unit = None
    if m is not None:
        unit = lang.directions[m.group("dir")]
    elif lang.scroll_c is not None:
        m = lang.scroll_c.fullmatch(text)
        if m is None:
            return None
        unit = lang.dir_verbs[m.group("dv")]
        said = m.group("dir")
        if said is not None and lang.directions[said] != unit:
            return None  # "go down up"
        if said is None and not m.group("n") and not m.group("amount") and m.group("dv") not in lang.bare:
            return None
    if m is None or unit is None:
        return None
    groups = m.groupdict()
    notches = DEFAULT_NOTCHES
    if groups.get("n"):
        notches = _number(groups["n"], lang) or 0
    elif groups.get("amount"):
        notches = lang.amounts[groups["amount"]]
    if not 1 <= notches <= MAX_NOTCHES:
        return None
    dx, dy = unit[0] * notches, unit[1] * notches
    return _Hit((f"scroll {dx} {dy}",), _GRAMMAR, scroll=(dx, dy))


def _match_press(words: list[str], lang: _Lang) -> _Hit | _Refused | None:
    i = _after_verb(words, lang.press_verbs, lang.particles)
    if i is None:
        return None
    rest = words[i:]
    said_key = False
    while rest and (rest[0] in lang.key_noise_prefix or rest[0] in lang.key_words_before):
        said_key = said_key or rest[0] in lang.key_words_before
        rest = rest[1:]
    if rest and rest[-1] in lang.key_noise_suffix:
        said_key, rest = True, rest[:-1]
    if not rest or len(rest) > 7:
        return _REFUSED
    text = " ".join(rest)
    if lang.key_name_re is not None:
        text = lang.key_name_re.sub(lambda m: lang.key_names[m.group()], text)
    rest = text.split()
    # "control plus shift plus t" -> "control+shift+t"; a final "plus" is the key itself.
    parts = ["+" if w in lang.key_joiners and 0 < j < len(rest) - 1 else w for j, w in enumerate(rest)]
    combo = re.sub(r"\s*\+\s*", "+", " ".join(parts))
    try:
        keys = parse_combo(combo)
    except CommandError:
        return _REFUSED
    if len(keys) == 1 and keys[0] in BUTTON_LIKE_KEYS and not said_key:
        return _REFUSED
    return _Hit(("press " + "+".join("plus" if k == "+" else k for k in keys),), _GRAMMAR)


def _strip_words(words: list[str], start: int, end: int, affixes: tuple[tuple[str, ...], ...], *,
                 front: bool, repeat: bool) -> tuple[int, int]:
    """Drop ``affixes`` from the front or back of ``words[start:end]``, always leaving one word."""
    changed = True
    while changed:
        changed = False
        for a in affixes:
            n = len(a)
            if end - start <= n:
                continue
            if front and tuple(words[start:start + n]) == a:
                start, changed = start + n, True
                break
            if not front and tuple(words[end - n:end]) == a:
                end, changed = end - n, True
                break
        if not repeat:
            break
    return start, end


def _match_open(view: _View, toks: list[_Tok], words: list[str], lang: _Lang) -> _Hit | _Refused | None:
    i = _after_verb(words, lang.open_verbs, lang.particles)
    end = len(toks)
    if i is None:
        if len(toks) > 1 and toks[-1].text in lang.open_verbs_last:
            i, end = 0, len(toks) - 1  # "kladblok openen"
        else:
            return None
    first, last = toks[i], toks[end - 1]
    name = view.raw_span(first.start, last.end).strip()
    exact = _unquote(name)
    if exact is not None:  # a quoted name is taken as written
        exact = exact.strip()
        ok = exact and len(exact) <= MAX_OPEN_QUOTED_CHARS and not any(ord(c) < 32 for c in exact)
        return _Hit(("open " + quote(exact),), _OPEN, 2) if ok else _REFUSED
    alias = lang.app_names.get(" ".join(words[i:end]))
    s, e = _strip_words(words, i, end, lang.open_prefixes, front=True, repeat=True)
    s, e = _strip_words(words, s, e, lang.open_suffixes, front=False, repeat=False)
    known = alias or lang.app_names.get(" ".join(words[s:e]))
    consumed = (i + len(toks) - end) + (s - i) + (end - e)
    if known:
        return _Hit(("open " + quote(known),), _OPEN, 10 + consumed)
    start = toks[s].start + lang.cut(toks[s].text)
    name = view.raw_span(start, toks[e - 1].end).strip()
    name_words = words[s:e]
    if not name_words or len(name) > MAX_OPEN_CHARS or len(name_words) > MAX_OPEN_WORDS:
        return _REFUSED
    if lang.native is not None and lang.native.search(name) and len(name_words) > lang.src.open_native_words:
        return _REFUSED
    if len(name_words) > 1 and not _OPEN_WORDS.fullmatch(name):
        return _REFUSED  # only a single token may be a path or URL
    if any(ord(c) < 32 or c in "\"'" for c in name):
        return _REFUSED
    stop = lang.open_stop if lang.code == "en" else lang.open_stop | _compiled("en").open_stop
    if any(w.strip(".,") in stop for w in name_words) or " ".join(name_words) in lang.open_generic:
        return _REFUSED
    return _Hit(("open " + quote(name),), _OPEN, 1 + consumed)


def _match_language(view: _View, typed: tuple[int, int], body: tuple[int, int], lang: _Lang,
                    state: InstantState | None) -> _Hit | _Refused | None:
    toks = _tokens(view.norm, *typed)
    words = [lang.word(t.text) for t in toks]
    hit = _match_type(view, toks, words, lang)
    if hit is not None:
        return hit
    toks = _tokens(view.norm, *body)
    if not toks:
        return None
    words = [lang.word(t.text) for t in toks]
    key_words = [w for t in toks for w in lang.words(t.text, split_hyphens=True)]
    line = lang.index.get(" ".join(w for w in key_words if w not in lang.fillers))
    if line is not None:
        if line in NAMED_ONLY and lang.pointing & set(key_words):
            return _REFUSED
        return _Hit((line,) * LINE_REPEATS.get(line, 1), _FIXED)
    text = " ".join(words)
    refused = False
    for found in (_match_scroll(text, lang), _match_press(words, lang), _match_open(view, toks, words, lang)):
        if isinstance(found, _Hit):
            return found
        refused = refused or found is _REFUSED
    factor = lang.repeats.get(text)
    last = state.recent_scroll() if state is not None else None
    if factor is not None and last is not None:
        dx, dy = last if factor >= 1 else (_half(last[0]), _half(last[1]))
        return _Hit((f"scroll {dx} {dy}",), _FIXED, scroll=(dx, dy))
    return _REFUSED if refused else None


def _half(value: int) -> int:
    """Half of a scroll amount, at least one notch, same direction."""
    if value == 0:
        return 0
    return (abs(value) + 1) // 2 * (1 if value > 0 else -1)


def _choose(hits: list[_Hit], refused: bool) -> _Hit | None:
    """The best hit, or None when the languages disagree or one of them refused the request."""
    fixed = [h for h in hits if h.rank == _FIXED]
    if fixed:
        return fixed[0] if len({h.lines for h in fixed}) == 1 else None
    if refused or not hits:
        return None
    best = max((h.rank, h.score) for h in hits)
    top = [h for h in hits if (h.rank, h.score) == best]
    return top[0] if len({h.lines for h in top}) == 1 else None


def match_instant(text: str, state: InstantState | None = None, *, language: str | None = None) -> list[str] | None:
    """Command lines for a request that needs no model, else ``None``.

    Every language in ``LANGUAGES`` is tried, unless ``language`` names one.
    ``state`` lets "again", "more" and "a little more" repeat (or halve) the
    last scroll within 15 seconds; without it those phrases return ``None``.
    """
    if not isinstance(text, str):
        return None
    if language is None:
        codes = tuple(LANGUAGES)
    elif language in LANGUAGES:
        codes = (language,)
    else:
        return None
    raw = text.strip().replace("’", "'")
    if not raw or "\n" in raw or len(raw) > MAX_TEXT + 64:
        return None
    view = _View(raw)
    norm = view.norm
    affixes = _affixes(codes)
    start, end = 0, len(norm)
    while start < end and norm[start] in _START_PUNCTUATION:
        start += 1
    while start < end:
        m = affixes.prefix.match(norm, start, end)
        if m is None or m.end() == start:
            break
        start = m.end()
    typed = (start, end)
    while True:
        while end > start and norm[end - 1] in _END_PUNCTUATION:
            end -= 1
        m = affixes.suffix.search(norm, start, end)
        if m is None:
            break
        end = m.start()
    if end <= start:
        return None
    hits: list[_Hit] = []
    refused = False
    for code in codes:
        found = _match_language(view, typed, (start, end), _compiled(code), state)
        if isinstance(found, _Hit):
            hits.append(found)
        refused = refused or found is _REFUSED
    hit = _choose(hits, refused)
    if hit is None:
        return None
    if hit.scroll is not None and state is not None:
        state.note_scroll(*hit.scroll)
    return list(hit.lines)


# --------------------------------------------------------------------------- what the user sees

# Step text for the lines a fixed phrase produces: what the user asked for, in their language.
_LINE_TEXT: dict[str, str] = {
    "press pagedown": N_("Page down"),
    "press pageup": N_("Page up"),
    "press ctrl+home": N_("Go to the top"),
    "press ctrl+end": N_("Go to the bottom"),
    "press ctrl+tab": N_("Next tab"),
    "press ctrl+shift+tab": N_("Previous tab"),
    "press ctrl+t": N_("New tab"),
    "press ctrl+w": N_("Close the tab"),
    "press ctrl+shift+t": N_("Reopen the closed tab"),
    "press ctrl+plus": N_("Zoom in"),
    "press ctrl+-": N_("Zoom out"),
    "press ctrl+0": N_("Reset the zoom"),
    "press ctrl+c": N_("Copy"),
    "press ctrl+v": N_("Paste"),
    "press ctrl+x": N_("Cut"),
    "press ctrl+z": N_("Undo"),
    "press ctrl+y": N_("Redo"),
    "press ctrl+a": N_("Select all"),
    "press ctrl+s": N_("Save"),
    "press ctrl+f": N_("Find on the page"),
    "press f5": N_("Refresh the page"),
    "press alt+left": N_("Go back"),
    "press alt+right": N_("Go forward"),
    "press ctrl+n": N_("New window"),
    "press alt+f4": N_("Close the window"),
    MINIMIZE: N_("Minimize the window"),
    MAXIMIZE: N_("Maximize the window"),
    RESTORE: N_("Restore the window"),
    "press win+d": N_("Show the desktop"),
    "press alt+tab": N_("Switch windows"),
    "press win+printscreen": N_("Take a screenshot"),
    "press win+l": N_("Lock the computer"),
    "press win": N_("Open the Start menu"),
    "press volumeup": N_("Turn the volume up"),
    "press volumedown": N_("Turn the volume down"),
    "press mute": N_("Mute or unmute the sound"),
    "click": N_("Click"),
    "double": N_("Double-click"),
    "click right": N_("Right-click"),
    "click middle": N_("Middle-click"),
    "click x3": N_("Triple-click"),
}


def describe_instant(line: str) -> str | None:
    """The step text for an instant ``line``, marked for translation; None for a line it does not know."""
    known = _LINE_TEXT.get(line)
    if known is not None:
        return known
    from .commands import parse_line

    try:
        cmd = parse_line(line)
    except CommandError:
        return None
    if cmd.verb == "scroll" and not (cmd.dx and cmd.dy):
        if cmd.dy:
            return N_("Scroll down") if cmd.dy > 0 else N_("Scroll up")
        if cmd.dx:
            return N_("Scroll right") if cmd.dx > 0 else N_("Scroll left")
    if cmd.verb == "type" and cmd.n is None:
        return fmt('Type "{text}"', text=clip(cmd.text, 40))  # tr: {text} is what is typed, as written
    if cmd.verb == "open":
        return fmt('Open "{name}"', name=clip(cmd.text, 40))  # tr: {name} is an app, folder or address
    if cmd.verb == "press":
        return fmt("Press {keys}", keys=display_combo(cmd.keys))  # tr: {keys} is a key or shortcut, e.g. Ctrl+S
    return None
