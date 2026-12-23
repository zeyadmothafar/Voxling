"""Words, or a cough? What a sound at the microphone is, before anything is done about it.

In a conversation every sound used to count as the user speaking: a cough, a laugh, a door or a cup put
down stopped Voxling's voice and threw the rest of its answer away, and the service, which hears the same
microphone, cut the answer it was still making. ``SpeechJudge`` stands between the microphone (after the
echo canceller and the echo guard) and everything that listens to it: the service, the speech detector and
the voice. While a sound is being judged, silence goes on in its place. Judged to be speech, everything held
back goes out at once, from just before the sound began, so no first word is lost. Judged not to be, it is
dropped: the service never hears it, so it can neither cut an answer nor open a turn.

How it decides. Silero VAD (``echo.SileroVad``, already part of Voxling) scores each 32 ms of the sound. Its
score alone rises for a voiced cough, a laugh or a sneeze too. What it keeps in its memory (128 numbers) tells
them apart far better: ``models/speech_judge.json`` holds one weight for each, fitted on spoken commands in five
languages and on coughs, sneezes, laughs, throat clearing, knocks, doors, cups and typing, over Voxling's voice in
simulated rooms (docs/fix-log.md, 2026-12-23). Each window that sounds like words adds to ``evidence``,
each that doesn't takes some away; at ``SURE`` it is speech.

How sure it has to be depends on what is at stake:

* ``strict`` (Voxling is speaking, or works on a request): only speech goes on. A sound that may be the user asks
  for the voice to wait (``Heard.pause``) until it is judged.
* otherwise (Voxling is quiet and waits for the user) nobody may go unheard: speech goes on sooner, and a sound it
  can't tell goes on after ``WAIT_MS`` as it always did. Only what clearly isn't speech is dropped.

All times are counted in audio, not on a clock. Used from one thread (the conversation's loop).
"""
from __future__ import annotations

import json
import logging
import math
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .echo import RATE, SileroVad
from .mic import _np

log = logging.getLogger("voxling.voice.judge")

WEIGHTS_PATH = Path(__file__).with_name("models") / "speech_judge.json"
CHUNK = RATE * 40 // 1000 * 2  # bytes of 40 ms, the microphone's chunk
CHUNK_MS = 40
WINDOW_MS = SileroVad.WINDOW * 1000 // RATE

_QUIET, _JUDGING, _PASSING = "quiet", "judging", "passing"


@dataclass(frozen=True)
class Heard:
    """What one piece of microphone audio turned out to be."""

    out: bytes  # what goes on to the service: the audio, silence in its place, or with it all that was held back
    speech: bool = False  # judged just now: the user is speaking
    other: bool = False  # judged just now: that was something else, and it is dropped
    held_back: bool = False  # ``out`` is silence in place of a sound (or the room behind Voxling's voice)
    pause: bool = False  # it may be the user: Voxling's voice waits until it is judged


class SpeechJudge:
    """Holds each sound back until it is known to be the user speaking (see the module's text)."""

    # When a sound begins: this far above the room's level (the 10th percentile of the last two seconds), and never
    # quieter than what ``stream.SpeechDetector`` calls speech.
    LOUD_DB = 8.0
    LOUD_FLOOR_DB = -50.0
    LEAD = 5  # chunks (200 ms) before the first loud one that belong to the sound: an "s" or an "h" is soft
    END_MS = 240  # this long without a loud chunk, the sound is over ("stop it" has shorter gaps)
    KEEP_MS = 2000  # the most that is kept of a sound still being judged

    SCORE = 0.3  # Silero's score from which a window can count as speech (a soft voice scores low)
    MAYBE = 0.5  # ... and from which Voxling's voice waits for the judgement
    STEP = 2.5  # the most one window can say, for or against
    DOUBT = 0.5  # how much a window that doesn't sound like words counts against it
    FADED_DB = 20.0  # a window this much quieter than the sound's loudest is its echo in the room: says nothing
    SURE = 5.0  # evidence that it is the user, while Voxling speaks or works
    SURE_WAITING = 2.0  # ... and while it waits for them
    CLOSE = 2.0  # a sound that came this close was perhaps the user: they will say it again, and then
    AGAIN_MS = 4000  # for this long half of ``SURE`` is enough
    AGAIN_WINDOWS = 3  # ... with this many windows like a voice: coughs come in twos and threes as well, and the next
    # one passed on a single window (23 Dec 2026). None of 144 soft words said twice needed fewer.

    WAIT_MS = 400  # while Voxling waits for the user, a sound that can't be told goes on after this
    LONG_MS = 2500  # ... and any sound that lasts this long
    NOISE = 1.0  # evidence below which it clearly isn't speech: every word at a normal voice has more

    HANG_MS = 1200  # after speech, the pauses between the user's words: what comes next goes on unjudged

    WAIT_ON_MS = 240  # the voice waits until this long after the last window that may have been speech
    WAIT_MOST_MS = 1600  # and this long in all for one spell of sounds: a long laugh doesn't keep it silent
    SPELL_MS = 2000  # a spell is over after this much quiet

    def __init__(self, vad: Any = None, weights: Any = None, bias: float = 0.0) -> None:
        np = _np()
        self._vad = vad if vad is not None else SileroVad()
        if weights is None:
            data = json.loads(WEIGHTS_PATH.read_text(encoding="utf-8"))
            weights, bias = data["weights"], data["bias"]
        self._w = np.asarray(weights, dtype="float32")
        self._b = float(bias)
        self.failed = False
        self.counts = {"speech": 0, "other": 0}  # sounds judged in this conversation, for the log
        self.reset()

    @property
    def active(self) -> bool:
        """It is judging. False once it failed: everything goes on unjudged from then on."""
        return not self.failed

    @property
    def speaking(self) -> bool:
        """The user is speaking, as judged (the pauses between their words included)."""
        return self._state == _PASSING and self._sure

    @property
    def sounding(self) -> bool:
        """What was judged to be speech is still being heard."""
        return self._state == _PASSING and self._quiet_ms == 0

    def forget(self) -> None:
        """It was not the user after all (no words came): the next sound is judged from its start, at the usual bar."""
        self._to_quiet()
        self._lead.clear()  # that went on already
        self._again_until = -1
        self._waited = 0

    def reset(self) -> None:
        """Forget the sound under way and the room's level (the microphone was muted)."""
        self._levels: deque[float] = deque(maxlen=2000 // CHUNK_MS)
        self._lead: deque[bytes] = deque(maxlen=self.LEAD)
        self._t = 0  # ms of audio heard
        self._again_until = -1
        self._voice = False
        self._spell_quiet = 0
        self._waited = 0
        self._rest = _np().zeros(0, dtype="float32")
        self._to_quiet()

    def _to_quiet(self) -> None:
        self._state = _QUIET
        self._sure = False
        self._kept: deque[bytes] = deque()
        self._quiet_ms = 0
        self._sound_ms = 0
        self._peak = -90.0
        self._scored = 0  # windows of this sound that may be speech (MAYBE)
        self._since_scored = math.inf  # ms since the last of them
        self.evidence = 0.0
        self._best = 0.0  # the most evidence this sound had

    def feed(self, pcm: bytes, *, voice: bool = False, strict: bool = False) -> Heard:
        """The next piece of the microphone's audio. ``voice``: Voxling is speaking (or its voice waits);
        ``strict``: it works on something. Never raises: if judging fails, the audio goes on as it is."""
        if self.failed:
            return Heard(pcm)
        before = tuple(self._kept)
        try:
            if voice and not self._voice and self._state == _PASSING:
                # Voxling begins to speak: whoever goes on speaking over it is judged like anyone who starts to.
                self._to_quiet()
                self._lead.clear()  # that went on already
            self._voice = voice
            out: list[bytes] = []
            speech = held_back = False
            others = self.counts["other"]
            for i in range(0, len(pcm), CHUNK):
                chunk = pcm[i : i + CHUNK]
                piece, said = self._chunk(chunk, voice or strict)
                held_back = piece is None
                out.append(bytes(len(chunk)) if piece is None else piece)
                speech = speech or said
            return Heard(out[0] if len(out) == 1 else b"".join(out), speech, self.counts["other"] > others, held_back,
                         voice and not speech and self._pause())
        except Exception:  # noqa: BLE001 - a conversation that hears everything is better than one that hears nothing
            self.failed = True
            log.warning("telling speech from other sounds failed; every sound counts as speech from now on", exc_info=True)
            self._kept.clear()
            return Heard(b"".join(before) + pcm)

    # ---- one 40 ms chunk

    def _chunk(self, pcm: bytes, strict: bool) -> tuple[bytes | None, bool]:
        """(what goes on: None for silence in its place, was it just judged to be speech)."""
        np = _np()
        self._t += CHUNK_MS
        x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype("float32") / 32768.0
        loud = self._loud(x)
        if not loud and not x.any():
            self._lead.clear()  # the echo guard's silence: what comes after it doesn't begin before it
        if self._state == _PASSING:
            self._lead.append(pcm)
            self._quiet_ms = 0 if loud else self._quiet_ms + CHUNK_MS
            if self._quiet_ms >= self.HANG_MS:
                self._to_quiet()
            return pcm, False
        if self._state == _QUIET:
            if not loud:
                if x.any():
                    self._lead.append(pcm)
                self._spell_quiet += CHUNK_MS
                if self._spell_quiet >= self.SPELL_MS:
                    self._waited = 0
                return (None if strict else pcm), False
            self._begin()
        self._spell_quiet = 0
        self._kept.append(pcm)
        while len(self._kept) * CHUNK_MS > self.KEEP_MS:
            self._kept.popleft()
        self._sound_ms += CHUNK_MS
        self._quiet_ms = 0 if loud else self._quiet_ms + CHUNK_MS
        self._score(x)
        if self._enough(strict):
            self._note("speech", self._sound_ms)
            return self._let_go(sure=True), True
        if self._quiet_ms >= self.END_MS:  # the sound is over
            if not strict and not self._clearly_not():
                return self._let_go(sure=False), False
            if self._best >= self.CLOSE:
                self._again_until = self._t + self.AGAIN_MS
            self.counts["other"] += 1
            self._note("not speech", self._sound_ms - self._quiet_ms)
            self._lead.extend(self._kept)
            self._to_quiet()
        elif not strict and (self._sound_ms >= self.LONG_MS
                             or (self._sound_ms >= self.WAIT_MS and not self._clearly_not())):
            return self._let_go(sure=False), False
        return None, False

    def _note(self, what: str, ms: int) -> None:
        """For the log, so that a wrong judgement in somebody's room can be understood: numbers only."""
        log.log(logging.INFO if self._voice else logging.DEBUG,
                "a sound%s judged after %d ms: %s (evidence %.1f, %d windows like a voice)",
                " over Voxling's voice" if self._voice else "", ms, what, self._best, self._scored)

    def _loud(self, x: Any) -> bool:
        np = _np()
        power = float(np.dot(x, x)) / max(1, len(x))
        if power < 1e-11:
            return False  # digital silence: the echo guard's, or a muted microphone's; not the room's level
        db = 10.0 * math.log10(power)
        self._levels.append(db)
        room = float(np.percentile(np.fromiter(self._levels, dtype="float64"), 10)) if len(self._levels) >= 5 else -90.0
        return db > max(self.LOUD_FLOOR_DB, min(room, -20.0 - self.LOUD_DB) + self.LOUD_DB)

    def _begin(self) -> None:
        """A sound begins: judge it from a little before."""
        np = _np()
        self._to_quiet()
        self._state = _JUDGING
        self._vad.reset()
        self._rest = np.zeros(0, dtype="float32")
        self._kept.extend(self._lead)
        # Silero always hears as much before a sound, silence where the echo guard let nothing through: its memory
        # is another one when a sound begins out of nothing, and the weights don't fit that one.
        lead = b"".join(self._lead).rjust(self.LEAD * CHUNK, b"\0")
        self._lead.clear()
        self._score(np.frombuffer(lead, dtype="<i2").astype("float32") / 32768.0)

    def _score(self, x: Any) -> None:
        np = _np()
        buf = np.concatenate((self._rest, x)) if len(self._rest) else x
        n = len(buf) // SileroVad.WINDOW
        self._rest = buf[n * SileroVad.WINDOW :]
        for i in range(n):
            win = buf[i * SileroVad.WINDOW : (i + 1) * SileroVad.WINDOW]
            db = 10.0 * math.log10(float(np.dot(win, win)) / len(win) + 1e-12)
            score = self._vad(win)
            self._window(score, db, float(self._w @ self._vad.memory) + self._b)

    def _window(self, score: float, db: float, words: float) -> None:
        """One 32 ms window: Silero's score, its loudness, and how much it sounds like words (log odds)."""
        self._peak = max(self._peak - 1.0, db)
        self._since_scored += WINDOW_MS
        if db < self.LOUD_FLOOR_DB - 10.0 or db < self._peak - self.FADED_DB:
            self.evidence *= 0.8
            return
        words = max(-self.STEP, min(self.STEP, words))
        if score >= self.MAYBE:
            self._scored += 1
            self._since_scored = 0
        if score >= self.SCORE:
            self.evidence += max(0.0, words)
        if words < 0:
            self.evidence = max(0.0, self.evidence + words * self.DOUBT)
        self._best = max(self._best, self.evidence)

    # ---- deciding

    def _enough(self, strict: bool) -> bool:
        if not strict:
            return self.evidence >= self.SURE_WAITING
        if self._t < self._again_until and self.evidence >= self.SURE / 2 and self._scored >= self.AGAIN_WINDOWS:
            return True
        return self.evidence >= self.SURE

    def _clearly_not(self) -> bool:
        return self._best < self.NOISE

    def _let_go(self, *, sure: bool) -> bytes:
        """The sound goes on, with everything of it that was held back."""
        out = b"".join(self._kept)
        self._to_quiet()
        self._state, self._sure = _PASSING, sure
        self._waited = 0
        self._again_until = -1
        if sure:
            self.counts["speech"] += 1
        return out

    def _pause(self) -> bool:
        """Voxling's voice waits: the sound being judged may be the user."""
        if self._state != _JUDGING or self._since_scored > self.WAIT_ON_MS or self._waited >= self.WAIT_MOST_MS:
            return False
        self._waited += CHUNK_MS
        return True


def make_judge() -> SpeechJudge | None:
    """A judge for a conversation, or None (logged) when its files can't be read: then every sound counts as before."""
    try:
        return SpeechJudge()
    except Exception as exc:  # noqa: BLE001
        log.warning("telling speech from other sounds is not available (%s: %s)", type(exc).__name__, exc)
        return None
