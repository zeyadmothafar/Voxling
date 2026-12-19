"""Undo the last job: "Undo that" (typed, spoken, or the receipt's Undo button).

After each job that changed something, ``JOURNAL`` keeps how to put back its reversible changes (the
``SkillResult.undo`` calls the skills recorded, ``voxling.skills.undo``), newest change first, and the changes
that cannot be undone. A job that changed nothing (a question, a read) leaves the journal as it was.

An undo runs those calls as ``do`` lines through the normal executor and ``SkillRunner`` (``Brain.run(...,
undo=True)``): the same safety checks, confirmations and modes as any other step, and its own run in History.
Steps that worked leave the journal; when one fails, the rest stay and the next "Undo that" can try again.

Only the last job can be undone, and only once. The journal lives in memory (it holds window handles and
paths of copies, which never go to the history); Office snapshots wait in Voxling's data folder until a newer
job replaces them.
"""
from __future__ import annotations

import json
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from ..core.text import N_
from .receipt import CHANGED, JobLedger

NOTHING_TO_UNDO = N_("There is nothing Voxling can undo from the last job.")  # tr: the answer to "Undo that" when no job changed anything
ALREADY_UNDONE = N_("The last job was already undone.")  # tr: the answer to "Undo that" said twice
CANNOT_UNDO_ANY = N_("None of what the last job changed can be undone.")  # tr: the answer to "Undo that" when every change is permanent (a sent message, typed text)
UNDONE = N_("Put back what the last job changed.")  # tr: the summary of a finished undo

# "Undo that" in the languages Voxling speaks. A request counts only when, tidied up (case, accents, punctuation,
# "please" and "Voxling" or its old name "Vayke" removed), it is one of these whole; "undo the formatting in Word" goes to the model.
PHRASES: dict[str, tuple[str, ...]] = {
    "en": ("undo", "undo that", "undo it", "undo this", "undo the last thing", "undo the last job",
           "undo the last step", "undo what you did", "undo what you just did", "undo your last change",
           "take that back", "take it back", "revert that", "revert it", "reverse that", "put it back",
           "put that back", "put it back the way it was", "change it back"),
    "ar": ("تراجع", "تراجع عن ذلك", "تراجع عن هذا", "تراجع عن هذا الشيء", "تراجع عن اخر شيء",
           "تراجع عن اخر خطوه", "تراجع عن ما فعلته", "تراجع عما فعلته", "الغ ذلك", "الغ هذا", "الغ اخر شيء",
           "الغي ذلك", "الغاء", "الغاء ذلك", "الغاء اخر شيء", "ارجعه كما كان", "رجعه زي ما كان", "رجعها زي ما كانت",
           "رجع اللي عملته", "ارجع ما فعلته"),
    "es": ("deshacer", "deshaz", "deshaz eso", "deshazlo", "deshacer eso", "deshacer lo ultimo",
           "deshaz lo ultimo", "deshaz lo que hiciste", "deshacer el ultimo cambio", "revierte eso", "revertir",
           "dejalo como estaba", "vuelve a dejarlo como estaba"),
    "fr": ("annuler", "annule", "annule ca", "annuler ca", "annule cela", "annuler cela", "annule le",
           "annule la derniere action", "annuler la derniere action", "annule ce que tu as fait", "defais ca",
           "defaire", "remets le comme avant", "remets comme avant", "retablis comme avant"),
    "nl": ("ongedaan maken", "maak dat ongedaan", "maak het ongedaan", "maak dit ongedaan",
           "maak de laatste stap ongedaan", "maak ongedaan wat je deed", "maak ongedaan wat je net deed",
           "draai dat terug", "draai het terug", "terugdraaien", "zet het terug", "zet het terug zoals het was",
           "herstel dat"),
}
# Words around the phrase that do not change it.
_POLITE = ("please", "pls", "plz", "voxling", "hey voxling", "ok voxling", "vayke", "hey vayke", "ok vayke",
           "can you", "could you", "now", "again",
           "من فضلك", "لو سمحت", "رجاء", "رجاءا", "فوكسلينغ", "يا فوكسلينغ", "فايك", "يا فايك",
           "por favor", "porfa", "puedes", "ahora",
           "s il te plait", "s il vous plait", "stp", "svp", "peux tu", "maintenant",
           "alsjeblieft", "alstublieft", "aub", "kun je", "nu")
_ARABIC_MARKS = re.compile("[ؐ-ًؚ-ٰٟۖ-ۭـ]")


def _tidy(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    text = _ARABIC_MARKS.sub("", text)
    text = text.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"}))
    text = "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)
                   or "؀" <= ch <= "ۿ")
    text = re.sub(r"[^\w\s]", " ", text.replace("’", "'").replace("'", " "))
    words = " ".join(text.split())
    changed = True
    while changed and words:
        changed = False
        for word in sorted(_POLITE, key=len, reverse=True):
            w = _tidy_plain(word)
            if words == w:
                return ""
            if words.startswith(w + " "):
                words, changed = words[len(w) + 1:], True
            elif words.endswith(" " + w):
                words, changed = words[: -len(w) - 1], True
    return words


def _tidy_plain(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = text.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه"}))
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())


_ALL: frozenset[str] = frozenset(_tidy_plain(p) for phrases in PHRASES.values() for p in phrases)


def is_undo_request(text: str) -> bool:
    """Is ``text`` "Undo that" (in any language Voxling speaks), and nothing more?"""
    if not text or len(text) > 80:
        return False
    return _tidy(text) in _ALL


@dataclass
class UndoStep:
    skill: str
    args: dict[str, Any]
    what: str  # the change it reverses, in plain English


@dataclass
class JobUndo:
    """How to put back one job: ``steps`` newest change first; ``cannot``: its changes no step reverses."""

    receipt_id: str
    steps: list[UndoStep]
    cannot: list[str]
    at: float = field(default_factory=time.time)
    undone: bool = False
    started: bool = False  # an undo of it has begun

    def lines(self) -> list[str]:
        """The undo as ``do`` lines, in the order they run."""
        return [f"do {s.skill} {json.dumps(s.args, ensure_ascii=False)}" for s in self.steps]


class Journal:
    """The last job that changed something, and how to undo it. Thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.last: JobUndo | None = None

    def record(self, ledger: JobLedger) -> None:
        """Keep how to undo the job ``ledger`` recorded. A job that changed nothing leaves the last one."""
        steps: list[UndoStep] = []
        cannot: list[str] = []
        changed = False
        for e in reversed(ledger.entries):  # newest change first
            if not (e.changes and e.status == CHANGED):
                continue
            changed = True
            if e.undo:
                for s in e.undo:
                    if isinstance(s, dict) and isinstance(s.get("skill"), str) and isinstance(s.get("args"), dict):
                        steps.append(UndoStep(s["skill"], dict(s["args"]), e.what))
            else:
                cannot.append(e.what)
        if not changed:
            return
        with self._lock:
            old = self.last
            if old is not None and old.receipt_id == ledger.id and (old.undone or old.started):
                return  # being or already undone: a late update of the same job must not bring it back
            self.last = JobUndo(ledger.id, steps, cannot)
            new = self.last
        _delete(_snapshots(old) - _snapshots(new))

    def take(self) -> JobUndo | None:
        """The job to undo now (marked as started, so a late update of it cannot replace it)."""
        with self._lock:
            if self.last is not None:
                self.last.started = True
            return self.last

    def finished(self, job: JobUndo, done: int) -> None:
        """``done`` of ``job``'s steps worked (they ran in order): drop them; all of them: it is undone."""
        with self._lock:
            if self.last is not job:
                return
            before = _snapshots(job)
            job.steps = job.steps[max(0, done):]
            if not job.steps:
                job.undone = True
            after = _snapshots(job)
        _delete(before - after)

    def clear(self) -> None:
        with self._lock:
            old, self.last = self.last, None
        _delete(_snapshots(old))


def _snapshots(job: JobUndo | None) -> set[str]:
    if job is None:
        return set()
    return {str(s.args.get("snapshot")) for s in job.steps if s.args.get("snapshot")}


def _delete(paths: set[str]) -> None:
    """Office snapshots no undo needs any more."""
    import os

    for path in paths:
        try:
            os.remove(path)
        except OSError:
            pass


JOURNAL = Journal()
