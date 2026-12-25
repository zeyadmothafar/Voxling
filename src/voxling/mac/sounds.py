"""A sound over the Mac conversation's voice: were there words in it? Only words end an answer.

The rules, and what the services do, are in ``brain.live.overheard`` (its word lists and notes are used here). The Mac
conversation has no tools and no jobs, so what is left is short: when ``voice.judge`` takes a sound for speech the voice
pauses, nothing is dropped, and one of three things follows.

* Words come: the rest of the answer is dropped and the conversation goes on with them.
* "Achoo!" comes, or nothing: the voice goes on from the same place, and the service's reply to the sound is not heard.
* The same, but the service had cut its answer: it is asked to finish it from the last words the user heard.
"""
from __future__ import annotations

import re

from ..brain.live.base import LiveEvent
from ..brain.live.overheard import (
    AFTER_S, GO_ON_S, LATE_S, REPLY_S, STILL_S, TOO_SOON_S, UNNOTICED_S, WORDS_S, go_on_note, may_become_a_sound, only_a_sound,
)

_OUTPUT = ("audio", "transcript_out")


class Sounds:
    """What ``LiveGuide`` does between a sound and the words in it. Runs on the conversation's loop."""

    def __init__(self, guide) -> None:
        self.guide = guide
        self.tells = False  # this service says when it hears somebody (``activity``)
        self.clear()

    def clear(self) -> None:
        self.waits = False  # the voice waits: nobody knows yet what was said
        self._began = self._loud_at = 0.0
        self._noticed = False  # the service heard the sound too
        self._ended_at: float | None = None  # ... and heard it end
        self._text = ""
        self._was_open = False  # Voxling's turn was still being made when the sound came
        self._cut = False  # ... and the service cut it
        self._heard = self._unheard = ""
        self._later: list[LiveEvent] = []  # what the service sent since: nobody knows yet to what
        self._drop_until = 0.0  # its reply to the sound is dropped
        self._dropping = False
        self._clean = False  # ... and over: what comes next goes on with the answer
        self._asked_at: float | None = None  # asked to finish the answer it cut
        self._late_until = 0.0  # the service may still notice a sound that is over here
        self._words_until = 0.0  # ... or still say what it heard in it

    # -------------------------------------------------------------- the microphone

    def begin(self, now: float) -> bool:
        """The judge took a sound for speech. False: there is no voice to pause."""
        if self.waits:
            self._loud_at = now
            return True
        g = self.guide
        voice = g.voice_queued()
        if not voice and not g.answering:
            return False
        if voice and not g.hold_voice():
            return False
        asked, self._asked_at = self._asked_at, None
        heard, unheard = self._heard, self._unheard
        self.clear()
        if asked is not None:  # another sneeze: what was to be finished still is
            self._cut, self._heard, self._unheard = True, heard, unheard
        self.waits, self._began, self._loud_at = True, now, now
        self._noticed = g.service_hears  # somebody was speaking already when the voice began
        self._was_open = g.answering and asked is None
        return True

    def still_sounding(self, now: float) -> None:
        if self.waits:
            self._loud_at = now

    # -------------------------------------------------------------- the service

    def event(self, ev: LiveEvent, now: float) -> list[LiveEvent] | None:
        """Every event passes here first. None: the conversation handles it as ever; else it handles these instead."""
        kind = ev.kind
        if kind in ("reconnecting", "closed", "error"):
            waited = self.waits
            self.clear()
            if waited:
                self.guide.resume_voice()
            return None
        if kind == "activity":
            self.tells = True
            if self.waits:
                self._noticed = self._noticed or bool(ev.active)
                self._ended_at = None if ev.active else now
            elif ev.active:
                self._again(now)
            return None
        if kind in ("usage", "ready"):
            return None
        if kind == "transcript_in" and not ev.text.strip() and not self._text.strip():
            return None  # the end of the line before the sound
        if self.waits or (kind == "interrupted" and self._again(now)):
            return self._while_waiting(ev, now)
        return self._after(ev, now)

    def _again(self, now: float) -> bool:
        """The service notices the sound after all, while the voice already goes on: the same sound once more."""
        g = self.guide
        if now >= self._late_until or not g.voice_queued() or not g.hold_voice():
            return False
        self.clear()
        self.waits = self._noticed = True
        self._began = self._loud_at = now
        self._was_open = g.answering
        return True

    def _while_waiting(self, ev: LiveEvent, now: float) -> list[LiveEvent] | None:
        kind = ev.kind
        if kind == "transcript_in":
            self._noticed = True
            self._text += ev.text
            line = " ".join(self._text.split())
            if not line:
                return []
            if only_a_sound(line, question=self.guide.asked_something(), over=True, language=self.guide.reply_code()):
                return self._only_a_sound(now) if ev.final else []
            if not ev.final and may_become_a_sound(line):
                return []
            cut, later, text = self._cut, self._later, self._text
            self.clear()
            if not cut:
                self.guide.stop_voice()
            # The answer the service cut is over now: what comes next is a new one.
            return [*([LiveEvent("interrupted")] if cut else []),
                    LiveEvent("transcript_in", text=text, final=ev.final), *later]
        if kind == "interrupted":
            self._noticed = True
            if self._was_open:
                self._was_open, self._cut = False, True
                self._heard, self._unheard = self.guide.keep_heard()
            else:
                self._later = []  # what had begun was cut short in turn, and nobody heard it
            return []
        if kind == "turn_complete" and self._was_open:
            self._was_open = False
            return None
        if kind in (*_OUTPUT, "turn_complete"):
            if self._was_open:
                return None  # more of the answer: it is queued, and waits with the rest
            self._later.append(ev)
            return []
        return None

    def _after(self, ev: LiveEvent, now: float) -> list[LiveEvent] | None:
        kind = ev.kind
        if kind == "transcript_in":
            return self._late_words(ev, now)
        if kind in _OUTPUT:
            if self._dropping or (now - self._asked_at < TOO_SOON_S and not self._clean if self._asked_at is not None
                                  else now < self._drop_until):
                self._dropping = True
                return []
            self._asked_at = None
            return None
        if kind in ("interrupted", "turn_complete") and (self._dropping or now < self._drop_until):
            self._dropping, self._clean, self._drop_until = False, True, 0.0
            return []
        return None

    def _late_words(self, ev: LiveEvent, now: float) -> list[LiveEvent] | None:
        """What the user said, after a sound was taken for no words. It may still be that sound, written down."""
        if now < self._words_until or self._text:
            self._text += ev.text
            line = " ".join(self._text.split())
            if only_a_sound(line, question=self.guide.asked_something(), over=True, language=self.guide.reply_code()):
                if ev.final:
                    self._text = ""
                return []
            if not ev.final and may_become_a_sound(line):
                return []
            ev = LiveEvent("transcript_in", text=self._text, final=ev.final)
            cut = self._asked_at is not None  # the answer it was asked to finish is over
            self.clear()
            if cut:
                return [LiveEvent("interrupted"), ev]
            self.guide.stop_voice()
            return [ev]
        self._drop_until, self._dropping, self._asked_at = 0.0, False, None  # the user goes on
        return None

    # -------------------------------------------------------------- deciding

    def tick(self, now: float) -> list[LiveEvent]:
        """Decide when no words come. Returns the events that waited and still count."""
        g = self.guide
        if self._asked_at is not None and not g.voice_queued() and now - self._asked_at >= GO_ON_S + REPLY_S:
            self._asked_at = None  # it does not go on: the line is over
            return [LiveEvent("turn_complete")]
        if not self.waits:
            return []
        g.hold_voice()  # a pause ends by itself after a while
        quiet, since = now - self._loud_at, now - self._began
        if self._noticed:
            over = quiet >= WORDS_S or (self._ended_at is not None and now - self._ended_at >= AFTER_S and quiet >= STILL_S)
        else:
            limit = UNNOTICED_S if self.tells else WORDS_S
            over = (since >= limit and quiet >= STILL_S) or since >= 2 * WORDS_S
        return self._only_a_sound(now) if over else []

    def _only_a_sound(self, now: float) -> list[LiveEvent]:
        """No words in it: go on as if it had not been there."""
        noticed, cut, later = self._noticed, self._cut, self._later
        heard, unheard, owed = self._heard, self._unheard, self._was_open
        self.clear()
        self.guide.forget_sound()
        self._words_until = now + LATE_S
        if not noticed:
            self._late_until = now + LATE_S
            if not cut:
                return later  # it answers something else: the question before the sound
        replied = [ev for ev in later if ev.kind in _OUTPUT]
        self._dropping = bool(replied) and later[-1].kind != "turn_complete"
        self._clean = bool(replied) and not self._dropping
        if cut:
            self._asked_at, self._heard, self._unheard = now, heard, unheard
            self.guide.ask(go_on_note(heard, self.guide.question, unheard))
        elif noticed and not replied and not owed:
            self._drop_until = now + REPLY_S  # "Bless you!" may still come
        return []


def asks(text: str) -> bool:
    """Voxling's last words ask something, so "mhm" is an answer."""
    return bool(re.search("[?\u061f\uff1f]", " ".join(text.split())[-160:]))
