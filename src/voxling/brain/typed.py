"""Typing that sticks, and steps that do not go round in a circle (for the screen worker).

Two things went wrong on 24 Dec 2026 that no model noticed by itself. An address was typed into a guests box four times:
the box showed it each time, the page never made a guest of it (such a box wants Enter or a pick from its suggestions),
and the look after typing only said "the window changed". And the same three steps (select all, delete, type) came back
turn after turn.

* ``Typing`` remembers what a job typed into which box and what the page did with it. The same text does not go into
  the same box again while it is still there or once the page has made something of it, and never a third time.
* ``offered`` picks the one suggestion that *is* the typed text (the address itself, or the one contact that has it),
  so the worker can take it at once. Anything less sure is left to the model, with the suggestions named.
* ``Repeats`` knows the steps so far by what they were done to and what the window showed. A run of steps that was
  done twice in a row on the same screen is not started a third time.

Nothing here logs or keeps a text longer than the job: the worker drops both with the job.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Hashable, Iterable, Sequence

from ..core import consent

MOST = 2  # times the same text may be typed into the same box in one job
CYCLE = 6  # the longest run of steps looked at for "the same again"
_ADDRESS = re.compile(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+")

IN_ALREADY = "that text is in already ({how}). Do not type it again; go on with the rest of the job."
STILL_THERE = ("the box still holds that text from the last time, and the page has not taken it. Typing it again "
               "changes nothing: press Enter, or pick it from the suggestions if there are any, and then look.")
TWICE = ("that text was typed into this box twice already and the page did not take it either time. Do it another way "
         "(a suggestion, a button beside the box, another box), or finish with success false and say that the box does "
         "not take the text.")
AGAIN = ("the same steps were done twice in a row on a screen that looked the same, and they did not get the job "
         "further, so they are not done a third time. Do something else, or finish with success false and say what "
         "is in the way.")


def fold(text: Any) -> str:
    return consent.fold(str(text or ""))


@dataclass
class Typed:
    times: int = 0
    state: str = ""  # what the look after the last time found: "chip", "holds", "open", "empty", "unread"
    how: str = ""  # the same in words for the model


class Typing:
    """What this job has typed into which box, and what the page did with it."""

    def __init__(self) -> None:
        self._seen: dict[tuple[Hashable, str], Typed] = {}

    def why_not(self, box: Hashable, text: str, holds: str | None) -> str:
        """Why this text should not be typed into this box now ("" = go ahead). ``holds`` is what the box holds at
        this moment (None when it cannot be read)."""
        want = fold(text)
        rec = self._seen.get((box, want))
        if rec is None or not want:
            return ""
        if rec.state == "chip":  # the page made something of it and emptied the box
            return IN_ALREADY.format(how=rec.how or "the page took it")
        if holds is not None and want in fold(holds):
            return IN_ALREADY.format(how=rec.how or "the box holds it") if rec.state == "holds" else STILL_THERE
        if rec.times >= MOST:
            return TWICE
        return ""  # seen to fail, and the box is empty or holds something else: once more

    def note(self, box: Hashable, text: str, state: str, how: str = "") -> Typed:
        rec = self._seen.setdefault((box, fold(text)), Typed())
        rec.times += 1
        rec.state, rec.how = state, how
        return rec

    def times(self, box: Hashable, text: str) -> int:
        rec = self._seen.get((box, fold(text)))
        return rec.times if rec is not None else 0


def offered(text: str, names: Sequence[str]) -> int | None:
    """Which of the suggestions that came up *is* the text just typed: the same words, or, for an e-mail address, the
    one suggestion that holds it (a contact's line: "Sam Lee sam@example.com"). None when there is no such one, or
    more than one: a search box's "budget" is not its suggestion "budget 2025.xlsx"."""
    want = fold(text)
    if not want:
        return None
    same = [i for i, n in enumerate(names) if fold(n) == want]
    if len(same) == 1:
        return same[0]
    if same or not _ADDRESS.fullmatch(text.strip()):
        return None
    holds = [i for i, n in enumerate(names) if want in {fold(w).strip("<>()[],;") for w in str(n).split()}]
    return holds[0] if len(holds) == 1 else None


class Repeats:
    """The steps of a job as (what, on what, with what text, what the window showed). The same run of steps twice in a
    row is how a job goes round in a circle; ``third`` says when a step would start it once more."""

    def __init__(self) -> None:
        self._done: list[Hashable] = []

    def second(self, sig: Hashable) -> bool:
        """Would this be the very same step as the last one, on a screen that looks the same?"""
        return bool(self._done) and self._done[-1] == sig

    def third(self, sig: Hashable) -> bool:
        """Would this step begin a third round of a run of steps that was just done twice?"""
        done = self._done
        for k in range(1, CYCLE + 1):
            if len(done) >= 2 * k and done[-k:] == done[-2 * k:-k] and done[-k] == sig:
                return True
        return False

    def did(self, sig: Hashable) -> None:
        self._done.append(sig)
        del self._done[:-6 * CYCLE]


def came_up(before: Iterable[Any], after: Iterable[Any], key: Any, roles: frozenset[str]) -> list[Any]:
    """The lines of a list that came up with a step: there now, not before, and of a kind one picks."""
    was = {key(e) for e in before}
    return [e for e in after if e.role in roles and e.name and e.enabled and key(e) not in was]
