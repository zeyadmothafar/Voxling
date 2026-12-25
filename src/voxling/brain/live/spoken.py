"""Which words of Voxling's answer have been heard: the orb's caption shows each word as it is spoken.

No service says when a word is spoken. What is known:

- how far the speaker has got (``SpeakerStream.voice_position``): seconds of voice heard, and queued. It stands still
  while the voice pauses, and what a flush drops was never heard;
- the sound itself: where it is silent, and so where a sentence can end;
- the words, in small pieces. Measured on ``gemini-4-live`` (23 Dec 2026, 16 answers, 5 languages): about one piece a
  second, a second ahead of the voice, and a piece begins within a second of the place the sound had reached when the
  piece came. A service that sends the words long before their sound (OpenAI, the voices on this PC) tells less: only
  "not before this".

``place`` puts the words on the sound with all three: every word lasts about as long as its letters take at Voxling's
pace, a sentence ends in a pause, no pause falls inside a phrase, and a piece starts near the place it came at.
Against the words' real times in ten English answers (Windows' own recogniser, held to the text) a word shows 0.11 s
off in the middle case, 77 in 100 within 0.2 s, 92 in 100 within 0.3 s and none more than about 0.5 s.

``SpokenWords`` keeps the lines, decides which words may be shown (``allow``: a "done" nobody has checked and an answer
in the wrong language stay hidden, as before), and calls ``show`` when another word has been heard. It never shows a
word that was not spoken, except when a line has no voice at all.
"""
from __future__ import annotations

import contextlib
import functools
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger("voxling.live")

RATE = 24_000  # the voice as it comes from the service: mono PCM16
HOP_S = 0.01  # how finely the sound is measured
HOP = int(RATE * HOP_S)
FRAME_S = 0.04  # the grid the words are placed on
LOUD = 0.09  # voice is louder than this share of its usual loudness
PAUSE_S = 0.08  # a silence no longer than this belongs to the word (the "p" of "stop")
AHEAD_S = 6.0  # how far ahead of the voice words are placed
AHEAD_WORDS = 28
KEEP_WORDS = 3  # words already shown that are placed again with the next ones, so that a slip is made good
REDO_S = 0.35  # the words are placed again when this much new sound has come

# The costs of ``place``, tuned on 6 English answers of gemini-4-live and checked on 4 others (see the docstring).
PACE_S = 0.058  # seconds a letter takes, until this voice's own pace is known
PACE_PRIOR = 60.0  # ... which counts as much as this many letters heard
JOIN = 0.5  # letters the join between two words is worth
SPREAD = 0.4  # how far a word's length may be off, as a share of it
INSIDE = 2.5  # a pause inside a phrase
NO_PAUSE = 3.0  # no pause after a sentence (a quarter of it after a comma)
ANCHOR_S = 0.7  # how far a piece's first word lies from the place the sound had reached (one standard deviation)
ANCHOR_AT = -0.05  # ... and its mean, to begin with
ANCHOR_RATE = 0.1  # ... which drifts slowly through an answer: learnt at this rate

LEAD_S = 0.08  # a word may show this much before its sound: better a touch early than late
DRY_S = 0.4  # the voice has ended (not a gap between two pieces of sound) after this long with nothing queued
OPEN_WORD_S = 0.5  # a word whose end has not come ("presen") waits this long past its time
NO_VOICE_S = 3.0  # words with no sound at all for this long are shown as text

_STOPS = ".!?\u061f\u3002\u2026\uff01\uff1f"
_COMMAS = ",;:\u060c\u061b\u3001\uff0c"
_CLOSERS = "\"'\u201d\u2019\u00bb)]"
_CJK = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_TOKEN = re.compile(rf"[{_CJK}][{re.escape(_STOPS + _COMMAS + _CLOSERS)}]*|[^\s{_CJK}]+")
_GLUED = re.compile(r"(?<=[a-z0-9)][.!?])(?=[A-Z])")  # "email.Creating": two sentences without a space
_LEAK = re.compile(r"[,{]\s*\"?name\"?\s*:\s*\"?[\w.]+\"?\s*}?")  # ",name:files.open}": a call that leaked out
_LEAK_START = re.compile(r"\{|,\"?name\b")
_ARABIC = re.compile("[\u0600-\u06ff\u0750-\u077f]")
_CJK_CHAR = re.compile(f"[{_CJK}]")

Position = Callable[[], "tuple[float, float]"]
Show = Callable[[int, str, int, bool], None]


def letters(word: str) -> float:
    """How long a word takes to say, in Latin letters."""
    n = JOIN  # the join to the next word
    for ch in word:
        if ch.isdigit():
            n += 3.5  # "2027" is said as eighteen letters
        elif _CJK_CHAR.match(ch):
            n += 3.0
        elif _ARABIC.match(ch):
            n += 1.35 if ch.isalpha() else 0.0  # short vowels are said and not written
        elif ch.isalpha():
            n += 1.0
        elif ch in "%$\u20ac\u00a3&@+=":
            n += 5.0
    return n


def _stop_of(word: str) -> int:
    """2: the word ends a sentence, 1: a comma or colon follows, 0: neither."""
    end = word.rstrip(_CLOSERS)
    return 2 if end[-1:] and end[-1] in _STOPS else 1 if end[-1:] and end[-1] in _COMMAS else 0


@dataclass
class Word:
    text: str
    start: int  # in the line's raw text
    end: int
    open: bool = False  # nothing after it has come: it may go on ("presen" + "tation")
    hidden: bool = False  # spoken or not, it is not shown: a leaked call, a sentence said twice
    waits: bool = False  # it may be the start of a sentence said twice: the next words tell
    at: float | None = None  # where in the voice it starts


@dataclass
class Line:
    n: int
    raw: str = ""
    pieces: list[tuple[int, float]] = field(default_factory=list)  # (offset in raw, where the sound had got to)
    words: list[Word] = field(default_factory=list)
    allowed: int = 0  # raw text up to here may be shown
    ended: bool = False  # no more words will come
    closing: bool = False  # ... and no more sound for them either: from the next tick on (a flush may still follow)
    complete: bool = False
    voice: bool = False  # sound has come for it
    floor: float | None = None  # its sound starts here at the earliest
    began: float = 0.0  # clock: its first words
    shown: int = 0  # how many of its words are on the screen
    told: tuple[Any, ...] = ()  # what ``show`` was last given

    def text(self, count: int) -> str:
        """The first ``count`` words, without the hidden ones, as one line of text."""
        out = before = ""
        for w in self.words[:count]:
            if w.hidden:
                continue
            together = not before or (_CJK_CHAR.match(before) and _CJK_CHAR.match(w.text))  # no spaces in Chinese
            out += w.text if together else " " + w.text
            before = w.text
        return out

    @property
    def done(self) -> bool:
        return self.ended and self.shown >= len(self.words)


def split_words(raw: str, *, ended: bool = False) -> list[Word]:
    """The words of a line, tidied as the whole-sentence captions are (``session._tidy_caption``): glued sentences
    apart, no leaked tool call, a sentence said twice in a row once."""
    leaks = [m.span() for m in _LEAK.finditer(raw)]
    words: list[Word] = []
    for m in _TOKEN.finditer(raw):
        at = m.start()
        for part in _GLUED.split(m.group()):
            words.append(Word(part, at, at + len(part)))
            at += len(part)
    out: list[Word] = []
    for w in words:
        for a, b in leaks:
            if a < w.end and b > w.start:  # keep what stands before the call
                keep = raw[w.start:a] if a > w.start else ""
                w.text, w.end = keep, w.start + len(keep)
        if w.text:
            out.append(w)
    if out and not ended and out[-1].end == len(raw):
        out[-1].open = not (_stop_of(out[-1].text) and not re.search(r"\d[.,:]$", out[-1].text))
        begun = _LEAK_START.search(out[-1].text)
        if begun:
            out[-1].waits = True
    # A sentence said twice in a row is shown once.
    before: list[str] = []
    now: list[int] = []
    for i, w in enumerate(out):
        now.append(i)
        if _stop_of(w.text) == 2:
            said = [out[k].text.casefold() for k in now]
            if said == before:
                for k in now:
                    out[k].hidden = True
            before, now = said, []
    if now and before and not ended:
        said = [out[k].text.casefold() for k in now]
        if said[:-1] == before[:len(said) - 1] and len(said) <= len(before) and before[len(said) - 1].startswith(said[-1]):
            for k in now:
                out[k].waits = True
    return out


# --------------------------------------------------------------------------- the words on the sound


def place(sizes: list[float], stops: list[int], hints: list["tuple[float, float] | None"], loud: Any, *, pace: float,
          first: float | None, whole: bool = False) -> list[float | None]:
    """Where each word starts, in seconds from the start of ``loud`` (True for each ``FRAME_S`` with voice in it).

    ``sizes``: ``letters`` of each word. ``stops``: ``_stop_of`` each word. ``hints``: (where it should start, how sure:
    the standard deviation; negative: only "not before"). ``first``: the first word is known to start there.
    ``whole``: the sound ends with the last word. None: the sound of that word has not come yet."""
    import numpy as np

    n, frames = len(sizes), len(loud)
    if not n or not frames:
        return [None] * n
    voice = np.concatenate(([0.0], np.cumsum(loud))) * FRAME_S  # voice before each frame
    grid = np.arange(frames)
    times = grid * FRAME_S
    # How much voice there has been since the last pause ended, at each frame.
    since = np.empty(frames)
    run = 1e9
    for i in range(frames):
        since[i] = run
        run = run + FRAME_S if loud[i] else 0.0
    quiet_start = np.where(loud, 0.0, 6.0)  # a word does not start in silence

    def hint_cost(i: int) -> Any:
        hint = hints[i]
        if hint is None:
            return 0.0
        at, sd = hint
        off = (times - at) / abs(sd)
        return np.minimum(off, 0.0) ** 2 if sd < 0 else np.minimum(off ** 2, 9.0)

    # rows: the frame a word starts at; columns: the frame the next one starts at
    gap = times[None, :] - times[:, None]
    spoken = voice[None, :-1] - voice[:-1, None]
    silent = np.maximum(gap - spoken, 0.0)
    ahead = gap > 0.0
    paused = silent > FRAME_S / 2
    late = np.where(paused & (since[None, :] < gap), np.minimum(since[None, :] / 0.08, 3.0), 0.0)
    inside = np.where(paused, INSIDE + 4.0 * silent, 0.0) + late
    after_comma = np.where(paused, late, NO_PAUSE / 4)
    after_stop = np.where(paused, late, NO_PAUSE)
    best = np.full(frames, np.inf)
    if first is not None:
        best[min(frames - 1, max(0, int(round(first / FRAME_S))))] = 0.0
    else:
        best = voice[:-1] * 25.0 + quiet_start + hint_cost(0)  # voice left out before the first word
    back = np.zeros((n, frames), dtype=np.int32)
    ends: list[Any] = []  # what it costs when the sound ends within word i, per start frame
    rest = voice[-1] - voice[:-1]
    tail = frames * FRAME_S - times - rest  # silence after a word that starts there
    closing = np.where((tail > 0.2) & (not loud[-1]), 1.0, 0.0)  # the sound that has come ends in a pause
    for i in range(n):
        size = sizes[i] * pace
        spread = SPREAD * size + 0.05
        over = np.maximum(rest - size, 0.0) if i < n - 1 or whole else np.maximum(rest - size, 0.0) * 0.12
        short = np.maximum(size - rest, 0.0) if whole and i == n - 1 else 0.0
        early = closing * (0.0 if stops[i] or i == n - 1 else INSIDE + 4.0 * tail)
        ends.append(best + ((over + short) / spread) ** 2 + early + (6.0 if whole and i < n - 1 else 0.0))
        if i == n - 1:
            break
        move = ((spoken - size) / spread) ** 2 + (after_stop if stops[i] == 2 else after_comma if stops[i] else inside)
        total = np.where(ahead, best[:, None] + move, np.inf)
        back[i + 1] = np.argmin(total, axis=0)
        best = total[back[i + 1], grid] + quiet_start + hint_cost(i + 1)
    costs = [float(np.min(e)) for e in ends]
    last = min(range(n), key=lambda i: costs[i])
    out: list[float | None] = [None] * n
    if costs[last] == float("inf"):
        return out
    at = int(np.argmin(ends[last]))
    for i in range(last, -1, -1):
        out[i] = float(times[at])
        at = int(back[i][at])
    return out


# --------------------------------------------------------------------------- the lines


def _careful(method: Callable[..., Any]) -> Callable[..., Any]:
    """A caption must never cost the conversation its voice or its checks: when this fails, the orb goes back to whole
    sentences for the rest of the conversation."""

    @functools.wraps(method)
    def run(self: "SpokenWords", *args: Any, **kw: Any) -> Any:
        if self._position is None:
            return None
        try:
            return method(self, *args, **kw)
        except Exception:
            log.exception("the caption that follows the voice failed; whole sentences from here on")
            self._position = None
            self.lines = [Line(self.lines[-1].n + 1)]
            with contextlib.suppress(Exception):
                self._show(-1, "", 0, True)
            return None

    return run


class SpokenWords:
    """The lines Voxling says, and how many of their words have been heard. Runs on the session's loop.

    ``show(line, text, count, final)``: the first ``count`` characters of ``text`` have been spoken; the rest may be
    laid out but not shown. ``final``: nothing more is coming on this line. Line -1, final: this went wrong, and the
    captions are whole sentences again.
    ``position``: ``SpeakerStream.voice_position``. None (a speaker that can't tell): nothing is ever shown here, and
    the captions are whole sentences as they come."""

    def __init__(self, position: Position | None, show: Show, clock: Callable[[], float]) -> None:
        self._position = position  # (``LiveSession.start`` sets it)
        self._show = show
        self._clock = clock
        self.has_voice = True  # False: a practice conversation, which says nothing aloud: its words are only text
        self.lines: list[Line] = [Line(0)]
        self.end = 0.0  # where the queued voice ends
        self.heard = 0.0
        self._loud: list[float] = []  # loudness per ``HOP_S``, from ``_from`` on
        self._from = 0.0
        self._part = b""  # sound that does not fill a ``HOP`` yet
        self._usual = 1500.0  # the voice's usual loudness
        self._offset = ANCHOR_AT  # where pieces start, from the place the sound had reached when they came
        self._pace = PACE_S
        self._pace_seen = [0.0, 0.0]  # seconds of voice and letters it is learnt from
        self._placed_to = -1.0  # the words were last placed on the sound up to here
        self._stale = False  # words came or changed since
        self._dry_since: float | None = None

    @property
    def follows(self) -> bool:
        """The speaker says how far it has got, so words can follow the voice."""
        return self._position is not None

    def follow(self, position: Position | None) -> None:
        self._position = position if callable(position) else None

    # -- what the session tells it

    def play(self, speaker: Any, pcm: bytes) -> None:
        """Queue voice on the speaker, and remember where in the voice it lies."""
        self._look()
        speaker.play(pcm)
        self._queued(pcm)

    @_careful
    def _look(self) -> None:
        self._sync()

    @_careful
    def _queued(self, pcm: bytes) -> None:
        before = self.end
        self.end = self._position()[1]  # type: ignore[misc]
        took = self.end - before
        if took <= 0.0:
            return  # the queue is full: this voice will not be heard
        for line in self.lines:
            line.voice = True
        self._dry_since = None
        self._add(pcm if took > len(pcm) / 2 / RATE - 0.02 else pcm[: int(took * RATE) * 2])

    @_careful
    def say(self, piece: str, held_s: float = 0.0) -> None:
        """More words of the current line. ``held_s``: voice that waits to be let go, after what is queued."""
        if not piece or not (self.lines[-1].raw or piece.strip()):
            return
        self._sync()
        line = self.lines[-1]
        if not line.raw:
            line.began = self._clock()
        line.voice |= held_s > 0.0
        line.pieces.append((len(line.raw), self.end + max(0.0, held_s)))
        line.raw += piece
        self._split(line)

    @_careful
    def allow(self, whole_sentences: bool = False) -> None:
        """The words so far may be shown. ``whole_sentences``: only up to the last finished sentence."""
        for line in self.lines[:-1]:
            line.allowed = len(line.raw)
        line = self.lines[-1]
        upto = len(line.raw)
        if whole_sentences:
            upto = max((w.end for w in line.words if not w.waits and _stop_of(w.text) == 2), default=0)
        line.allowed = max(line.allowed, upto)

    @property
    def held_back(self) -> bool:
        """There are words that may not be shown (yet)."""
        return any(line.allowed < len(line.raw) for line in self.lines)

    @_careful
    def end_sentences(self) -> None:
        """A step begins: the finished sentences are a line of their own, and what follows them starts the next one."""
        line = self.lines[-1]
        last = max((i for i, w in enumerate(line.words) if _stop_of(w.text) == 2), default=-1)
        if last < 0:
            return
        cut = line.words[last].end
        rest = Line(line.n + 1, raw=line.raw[cut:], began=line.began, voice=line.voice,
                    allowed=max(0, line.allowed - cut))
        rest.pieces = [(off - cut, at) for off, at in line.pieces if off >= cut]
        line.raw, line.allowed, line.ended = line.raw[:cut], min(line.allowed, cut), True
        self._split(line)
        self._split(rest)
        self.lines.append(rest)

    @_careful
    def finish(self, cut: bool = False) -> None:
        """The line is over. ``cut``: the voice was stopped, or what is left must not be shown: only the words whose
        sound is on its way still come."""
        self._sync()
        line = self.lines[-1]
        if cut and self._stale:
            self._place()
        if line.raw:
            line.ended = True
            self._split(line)
            if cut:
                self._cut(line, self.end)
            self._next(line.n + 1)
        else:
            line.voice, line.floor = False, self.end
        for old in self.lines[:-1]:
            old.closing = True
        if cut:
            self.tick()

    @_careful
    def cut_off(self, keep: Any) -> str | None:
        """The service cut the answer, but the voice goes on (it was a cough), and the rest will be said later on the
        same line. Keep the voice up to the end of the last word there is both sound and text for: ``keep`` drops what
        the speaker has queued after that place. Returns the text up to there, or None when this can't be told."""
        if not callable(keep):
            return None
        self._sync()
        line = self.lines[-1]
        if line.ended:
            return ""
        self._place()
        words, last, cut = line.words, line.shown - 1, self.heard
        for i in range(max(0, line.shown - 1), len(words)):
            w = words[i]
            if w.at is None or w.waits:
                break
            following = words[i + 1].at if i + 1 < len(words) else None
            size = letters(w.text) * self._pace
            over = w.at + size if following is None else min(following, w.at + size + PAUSE_S)
            if over > self.end + 0.3 * size:
                break
            last, cut = i, max(self.heard, min(over, self.end))
        if cut > self.heard:
            cut = max(self.heard, self._quietest(cut))
        keep(cut)
        self.end = max(self.heard, self._position()[1])  # type: ignore[misc]
        del self._loud[max(0, int((self.end - self._from) / HOP_S)):]
        self._part = b""
        line.raw = line.raw[: words[last].end] + " " if last >= 0 else ""  # (the space: that word is whole)
        line.allowed = min(line.allowed, len(line.raw))
        line.pieces = [(off, at) for off, at in line.pieces if off < len(line.raw)]
        self._split(line)
        return " ".join(line.raw.split())

    def _quietest(self, at: float, around: float = 0.12) -> float:
        """The quietest place near this one: between two words, as a rule."""
        a = max(0, int((at - around - self._from) / HOP_S))
        near = self._loud[a: int((at + around - self._from) / HOP_S) + 1]
        if len(near) < 5:
            return at
        smooth = [sum(near[max(0, i - 2): i + 3]) / len(near[max(0, i - 2): i + 3]) for i in range(len(near))]
        return self._from + (a + min(range(len(near)), key=smooth.__getitem__) + 0.5) * HOP_S

    @_careful
    def tick(self) -> None:
        """Show the words heard since the last call (the session calls this 20 times a second)."""
        self._sync()
        for line in self.lines:
            if line.closing and not line.complete:
                line.complete = self._stale = True
        upto = min(self.end, self.heard + AHEAD_S)
        if self._stale or (upto - self._placed_to >= REDO_S and self._placed_to < self.heard + AHEAD_S / 2):
            self._place()
        now = self._clock()
        if self.heard < self.end - 0.02:
            self._dry_since = None
        elif self._dry_since is None:
            self._dry_since = now
        dry_s = now - self._dry_since if self._dry_since is not None else 0.0
        for line in self.lines:
            self._count(line, now, dry_s)
            self._tell(line)
            if not line.done:
                break  # the next line starts after this one
        while len(self.lines) > 1 and self.lines[0].done and (self.lines[1].floor is not None or self.lines[1].shown):
            del self.lines[0]
        self._forget()

    # -- inside

    def _next(self, n: int) -> None:
        self.lines.append(Line(n, floor=self.end))
        self._stale = True

    def _sync(self) -> None:
        """How far the speaker has got. When it has less queued than it was given, the rest was dropped (a flush):
        those words will not be heard."""
        heard, end = self._position()  # type: ignore[misc]
        self.heard = max(self.heard, min(heard, end))
        if end < self.end - 0.005:
            if self._stale:
                self._place()
            for line in self.lines:
                if line.raw and line.voice:
                    line.ended = line.closing = True
                    self._cut(line, end)
            left = max(0, int((end - self._from) / HOP_S))
            del self._loud[left:]
            self._part = b""
            self.end = end
            if self.lines[-1].ended:
                self._next(self.lines[-1].n + 1)
            else:
                self.lines[-1].floor = end
        self.end = end

    def _cut(self, line: Line, to: float) -> None:
        """Leave out the words that will not be heard: those that start at the very end of the voice, or after it."""
        keep = line.shown
        while keep < len(line.words):
            w = line.words[keep]
            if w.at is None or w.at > to - 0.1 or w.end > line.allowed or w.waits:
                break
            keep += 1
        del line.words[keep:]
        if keep:
            line.raw = line.raw[: line.words[-1].end]
            line.words[-1].open = False
        self._stale = True

    def _split(self, line: Line) -> None:
        old = line.words
        line.words = split_words(line.raw, ended=line.ended)
        for i, w in enumerate(line.words[: len(old)]):
            w.at = old[i].at
            if i < line.shown:  # what is on the screen stays there as it is
                w.hidden, w.waits = old[i].hidden, False
        line.shown = min(line.shown, len(line.words))
        self._stale = True

    def _add(self, pcm: bytes) -> None:
        """Measure how loud new sound is."""
        import numpy as np

        data = self._part + pcm
        size = HOP * 2
        self._from = self.end - len(data) / 2 / RATE - len(self._loud) * HOP_S  # (a resampler keeps a few samples)
        whole = len(data) // size * size
        self._part = data[whole:]
        if not whole:
            return
        x = np.frombuffer(data[:whole], dtype="<i2").astype("float32").reshape(-1, HOP)
        rms = np.sqrt((x * x).mean(axis=1))
        self._loud.extend(rms.tolist())
        voiced = rms[rms > 200.0]
        if len(voiced):
            self._usual += (float(np.percentile(voiced, 80)) - self._usual) * min(1.0, 0.02 * len(voiced))

    def _voice_in(self, start: float, stop: float) -> Any:
        """True for each frame of this stretch with voice in it; a silence inside a word counts as voice."""
        import numpy as np

        per = int(round(FRAME_S / HOP_S))
        a = max(0, int(round((start - self._from) / HOP_S)))
        b = max(a, int(round((stop - self._from) / HOP_S)))
        fine = np.array(self._loud[a:b], dtype="float32")
        n = len(fine) // per
        if not n:
            return np.zeros(0, dtype=bool)
        loud = np.sqrt((fine[: n * per].reshape(n, per) ** 2).mean(axis=1)) > max(35.0, LOUD * self._usual)
        short = int(PAUSE_S / FRAME_S + 1e-6)
        i = 0
        while i < n:
            if loud[i]:
                i += 1
                continue
            j = i
            while j < n and not loud[j]:
                j += 1
            if 0 < i and j < n and j - i <= short:
                loud[i:j] = True
            i = j
        return loud

    def _place(self) -> None:
        """Put the words that were not heard yet (and the last few that were) on the sound that has come."""
        self._stale = False
        stop = self._placed_to = min(self.end, self.heard + AHEAD_S)
        words = [(line, i) for line in self.lines for i in range(len(line.words))]
        if not words or not self._loud:
            return
        shown = sum(line.shown for line in self.lines)
        begin = max(0, shown - KEEP_WORDS)
        while begin < shown and words[begin][0].words[words[begin][1]].at is None:
            begin += 1
        window = words[begin: begin + KEEP_WORDS + AHEAD_WORDS]
        if not window:
            return
        line, i = window[0]
        known = line.words[i].at if begin < shown else None
        if known is not None:
            start = known
        elif i == 0 and line.floor is not None:
            start = line.floor
        else:
            start = min(self.heard, line.pieces[0][1] - 2 * ANCHOR_S if line.pieces else self.heard)
        start = max(self._from, start)
        loud = self._voice_in(start, stop)
        if not len(loud):
            return
        whole = (stop >= self.end and begin + len(window) == len(words) and all(x.complete for x, _ in window))
        texts = [x.words[k].text for x, k in window]
        sizes = [letters(t) for t in texts]
        stops = [2 if x.ended and k == len(x.words) - 1 else _stop_of(x.words[k].text) for x, k in window]
        found = place(sizes, stops, self._hints(window, start), loud, pace=self._pace,
                      first=0.0 if known is not None else None, whole=whole)
        self._learn(sizes, found, loud)
        after = start
        for (x, k), t, size in zip(window, found, sizes):
            at = start + t if t is not None else max(after, stop)  # not before its sound comes
            x.words[k].at = at
            after = at + size * self._pace
        for x, k in words[begin + len(window):]:
            x.words[k].at = None

    def _hints(self, window: list[tuple[Line, int]], start: float) -> list["tuple[float, float] | None"]:
        """For the first word of each piece, where the sound had got to when the piece came. It is near there when the
        words come at the pace of the voice; when they come all at once, it is only not before."""
        out: list[tuple[float, float] | None] = [None] * len(window)
        for k, (line, i) in enumerate(window):
            p = self._piece_at(line, i)
            if p is None:
                if i == 0 and line.floor is not None:
                    out[k] = (line.floor - start, -0.05)
                continue
            off, at = line.pieces[p]
            near = p == 0
            if p:
                size = letters(line.raw[line.pieces[p - 1][0]: off]) * self._pace
                near = 0.35 * size <= at - line.pieces[p - 1][1] <= 2.5 * size + 0.8
            out[k] = (at - start + self._offset, ANCHOR_S if near else -ANCHOR_S / 2)
        return out

    @staticmethod
    def _piece_at(line: Line, i: int) -> int | None:
        """The piece that begins with this word (the last one, when several do)."""
        prev_end = line.words[i - 1].end if i else -1
        found = [p for p, (off, _) in enumerate(line.pieces) if prev_end <= off <= line.words[i].start]
        return found[-1] if found else None

    def _learn(self, sizes: list[float], found: list[float | None], loud: Any) -> None:
        """This voice's pace, from the words placed now."""
        placed = [i for i, t in enumerate(found) if t is not None]
        if len(placed) < 5:
            return
        a, b = placed[0], placed[-1]
        i, j = int(found[a] / FRAME_S), int(found[b] / FRAME_S)  # type: ignore[operator]
        self._pace_seen = [0.8 * self._pace_seen[0] + float(loud[i:j].sum()) * FRAME_S,
                           0.8 * self._pace_seen[1] + sum(sizes[a:b])]
        seconds, size = self._pace_seen
        self._pace = min(0.12, max(0.035, (PACE_PRIOR * PACE_S + seconds) / (PACE_PRIOR + size)))

    def _count(self, line: Line, now: float, dry_s: float) -> None:
        """How many words of a line are on the screen: never fewer than before."""
        words = line.words
        text_only = not line.voice and (not self.has_voice or now - line.began >= NO_VOICE_S)
        over = line.voice and line.ended and dry_s >= (DRY_S if line.complete else NO_VOICE_S)
        while line.shown < len(words):
            w = words[line.shown]
            if w.end > line.allowed or w.waits:
                break
            if text_only:
                if not line.ended and not any(_stop_of(x.text) == 2 and x.end <= line.allowed
                                              for x in words[line.shown:]):
                    break  # text without a voice: whole sentences, as they come
            elif not over:  # (when the voice has said all of it, nothing is left out)
                if w.at is None or w.at > self.heard + LEAD_S or (w.open and self.heard < w.at + OPEN_WORD_S):
                    break
                self._note_offset(line, w)
            line.shown += 1

    def _note_offset(self, line: Line, w: Word) -> None:
        """The first word of a piece is heard: how far from the place the piece came at do pieces start now?"""
        p = self._piece_at(line, line.shown)
        if p and w.at is not None and abs(w.at - line.pieces[p][1]) < 1.5:
            off = w.at - line.pieces[p][1]
            self._offset = min(0.4, max(-0.7, self._offset + ANCHOR_RATE * (off - self._offset)))

    def _tell(self, line: Line) -> None:
        if not line.shown and not line.told:
            return
        ready = line.shown
        while ready < len(line.words) and line.words[ready].end <= line.allowed and not line.words[ready].waits:
            ready += 1
        spoken = line.text(line.shown)
        new = (line.text(ready), len(spoken), line.done)
        if new != line.told and spoken:
            line.told = new
            self._show(line.n, *new)

    def _forget(self) -> None:
        """Drop the sound nobody needs any more."""
        keep = self.heard - 1.0
        line = self.lines[0]
        first = max(0, line.shown - KEEP_WORDS)
        if first < len(line.words):
            keep = min(keep, (line.words[first].at or 0.0) - FRAME_S)
        n = min(len(self._loud), int((keep - self._from) / HOP_S))
        if n > 200:
            del self._loud[:n]
            self._from += n * HOP_S
