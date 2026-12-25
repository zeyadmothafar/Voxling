"""The user's own people list: a name, other names for the same person, and one email address each.

"Invite Sara" takes Sara's address from this list, so nobody has to spell it and nothing is guessed. The list is the user's:
they add, change and remove people in Settings > People, or paste several lines at once ("Name <address>" or
"name, address"). It is kept on this PC only, in a file of its own in Voxling's data folder (``people.json``, with its copy
beside it: ``core.safe_file``), where no skill reads or writes (``skills.base.is_voxling_data``).

It is never sent to a model as a whole. A model passes the names the user said; ``find`` looks them up here, on this PC.

How a name that was said is held against a name in the list (``fits``):

* ``full``: the same words ("sara ahmed" and "Sara Ahmed"; capital letters, accents and the spellings of Arabic letters
  make no difference);
* ``part``: every word that was said is a whole word of the name ("Sara" and "Sara Ahmed"). Never a part of a word: "Ann"
  is not in "Joann";
* ``near``: the words are alike and not the same ("Mohamed" and "Mohammed", "Sara" and "سارة"). Speech-to-text writes
  either, so a near name is only ever offered to the user, never taken.

``find`` gives everyone who fits, with how. Whoever calls it takes a person only when exactly one fits, in full or in part;
two who fit, or one who is only near, are asked about (``skills.guests``).

Pure Python, no Qt. Nothing here is logged: a name and an address are someone's.
"""
from __future__ import annotations

import logging
import re
import threading
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from . import safe_file
from .config import data_dir
from .text import N_, fmt

log = logging.getLogger(__name__)

FILE_NAME = "people.json"
VERSION = 1
MAX_PEOPLE = 1000
MAX_NAME = 80
MAX_ALSO = 6  # other names for one person: a nickname, the Arabic and the Latin spelling
MAX_ADDRESS = 254
MAX_PASTE = 200_000  # characters of pasted lines that are read

FULL, PART, NEAR = "full", "part", "near"
RANK = {"": 0, NEAR: 1, PART: 2, FULL: 3}

NOT_READABLE = N_("Your people list can't be opened right now because another program is using the file. Nothing was "
                  "changed. Try again in a moment.")
NO_NAME = N_("Give a name.")  # tr: under the name field of a person in Settings > People, when it is empty
NO_ADDRESS = N_("That is not an email address.")  # tr: under the address field of a person in Settings > People
TOO_MANY = N_("The people list is full.")

_lock = threading.RLock()

# One address, written out. What stands around an address in a line of text ("<", ",", a quote) is no part of it.
_ADDRESS = re.compile(r"[^@\s<>,;:\"()\[\]\\]+@[^@\s<>,;:\"()\[\]\\]+\.[^@\s<>,;:\"()\[\]\\.]{2,}")


class PeopleError(ValueError):
    """A person (or the file) that cannot be kept, with a plain reason for the user."""


@dataclass(frozen=True)
class Person:
    name: str
    address: str
    also: tuple[str, ...] = ()  # other names for the same person
    id: str = ""

    def names(self) -> tuple[str, ...]:
        return (self.name, *self.also)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "also": list(self.also), "address": self.address}


def is_address(text: Any) -> bool:
    """One email address, and nothing else."""
    value = str(text or "")
    if value.startswith("***@"):
        return False  # what the history of jobs keeps of a guest's address (``guest_card.MASK``): nobody's address
    return len(value) <= MAX_ADDRESS and _ADDRESS.fullmatch(value) is not None and ".." not in value


def same_address(a: Any, b: Any) -> bool:
    """Capital letters make no other mailbox."""
    return str(a or "").strip().casefold() == str(b or "").strip().casefold()


# --------------------------------------------------------------------------- names


_ARABIC_SAME = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ئ": "ي", "ؤ": "و", "ة": "ه", "ـ": None})


def fold(text: Any) -> str:
    """A name to compare: small letters, no accents and no Arabic vowel marks, one spelling of the Arabic letters, and
    only letters and digits (anything else is a space)."""
    t = unicodedata.normalize("NFKD", str(text or "")).casefold()
    t = "".join(c for c in t if not unicodedata.combining(c)).translate(_ARABIC_SAME)
    return " ".join("".join(c if c.isalnum() else " " for c in t).split())


def words(text: Any) -> tuple[str, ...]:
    return tuple(fold(text).split())


def _is_arabic(word: str) -> bool:
    return any("\u0600" <= c <= "\u06ff" for c in word)


# A word by its consonants, in Latin letters, so that two spellings of one name and its Arabic writing come out the same.
_ARABIC_LATIN = {"ب": "b", "پ": "b", "ت": "t", "ث": "t", "ج": "j", "ح": "h", "خ": "k", "د": "d", "ذ": "d", "ر": "r", "ز": "z",
                 "س": "s", "ش": "s", "ص": "s", "ض": "d", "ط": "t", "ظ": "z", "غ": "j", "ف": "f", "ڤ": "f", "ق": "k", "ك": "k",
                 "گ": "j", "ل": "l", "م": "m", "ن": "n", "ه": "h"}
_LATIN_PAIRS = (("ph", "f"), ("kh", "k"), ("gh", "j"), ("sh", "s"), ("th", "t"), ("dh", "d"), ("ck", "k"))
_LATIN_SAME = str.maketrans({"c": "k", "q": "k", "g": "j", "v": "f", "p": "b", "x": "ks"})


def _bones(word: str) -> str:
    if _is_arabic(word):
        out = "".join(_ARABIC_LATIN.get(c, "") for c in word)
    else:
        out = word
        for pair, one in _LATIN_PAIRS:
            out = out.replace(pair, one)
        out = "".join(c for c in out.translate(_LATIN_SAME) if c not in "aeiouyw" and c.isalpha())
    out = re.sub(r"(.)\1+", r"\1", out)
    return out[:-1] if len(out) > 2 and out.endswith("h") else out


def _distance(a: str, b: str, most: int = 2) -> int:
    """How many letters to change, add or take out to make ``a`` of ``b``; more than ``most`` is told as ``most + 1``."""
    if abs(len(a) - len(b)) > most:
        return most + 1
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        new = [i]
        for j, y in enumerate(b, 1):
            new.append(min(row[j] + 1, new[j - 1] + 1, row[j - 1] + (x != y)))
        row = new
    return min(row[-1], most + 1)


def alike(a: str, b: str) -> bool:
    """Two words that are not the same and may be one name: the same consonants, and in one script also the same first
    letter and at most two letters apart (one letter, when one consonant is all they share: "Ann" and "Anne")."""
    if a == b or min(len(a), len(b)) < 3:
        return False
    bones = _bones(a)
    if not bones or bones != _bones(b):
        return False
    if _is_arabic(a) != _is_arabic(b):
        return len(bones) >= 2
    return a[0] == b[0] and _distance(a, b) <= (2 if len(bones) >= 2 else 1)


def _pair(said: tuple[str, ...], name: tuple[str, ...], near: bool) -> bool:
    """Is every word that was said a word of the name, each of the name's words used once?"""
    left = list(name)
    for word in said:
        hit = next((w for w in left if w == word), None)
        if hit is None and near:
            hit = next((w for w in left if alike(word, w)), None)
        if hit is None:
            return False
        left.remove(hit)
    return True


def fits(said: Any, name: Any) -> str:
    """How a name that was said fits a name that is written: "full", "part", "near" or "".

    "Part" is a part that begins the name: "Sara" for "Sara Omar". Words that fit only further on ("Omar" for "Sara
    Omar", "Ali" for "Mohammed Ali") are "near": someone to offer, never someone to take, since they are as likely
    another person's first name."""
    a, b = words(said), words(name)
    if not a or not b:
        return ""
    if a == b or sorted(a) == sorted(b):
        return FULL
    if _pair(a, b, False):
        return PART if b[0] in a else NEAR
    return NEAR if _pair(a, b, True) else ""


def may_be(word: str, of_a_name: str) -> bool:
    """Could a word of a line that was spoken be this word of a name, as a transcript may write it: the same word, one
    letter apart in the same script ("Sarah" for "Sara"), or the same consonants in the other script ("سارة")? Looser
    than ``alike``, and only for a question that is asked again when it is true: never to take anyone by."""
    a, b = fold(word), fold(of_a_name)
    if not a or not b:
        return False
    if a == b:
        return True
    if _is_arabic(a) != _is_arabic(b):
        return bool(_bones(a)) and _bones(a) == _bones(b) and min(len(a), len(b)) >= 3
    return min(len(a), len(b)) >= 4 and a[0] == b[0] and _distance(a, b, 1) <= 1


def box_address(text: Any) -> str:
    """The one address a box holds that the user typed or pasted an address in, or "": the address alone, with a name
    before it ("Sara Ahmed <sara@example.com>"), after "mailto:", or said in words ("sara at example dot com"). The guest
    card and the skill both read a box with this, so a card that calls a box not ready is never passed by a spoken yes.
    Anything else is no address: two of them, or one with a space in it ("sara@exa mple.com" is not made whole)."""
    raw = " ".join(str(text or "").split())
    if not raw:
        return ""
    if "@" not in raw:
        from voxling.skills import spoken_address  # words only: no part of the skills' machinery is loaded with it

        got = spoken_address.written(raw)
        return got if got and is_address(got) else ""
    inside = re.fullmatch(r"[^<>@]*<\s*([^<>\s]+)\s*>", raw)  # a name, then the address between angle brackets
    one = inside[1] if inside else re.sub(r"^mailto:", "", raw, flags=re.I)
    one = one.strip(" \t.,;:!?\"'`«»“”‘’()[]{}<>،؛؟")
    return one if is_address(one) else ""


def find(said: Any, people: Iterable[Person]) -> list[tuple[Person, str]]:
    """Everyone in the list whom the name fits, with how (the best of their names), in the order of the list."""
    out = []
    for person in people:
        best = max((fits(said, name) for name in person.names()), key=RANK.__getitem__)
        if best:
            out.append((person, best))
    return out


# --------------------------------------------------------------------------- pasted lines


def parse_lines(text: Any) -> tuple[list[Person], list[str]]:
    """(the people in pasted lines, the lines that were not read). One person a line: ``Name <address>``, or the name and
    the address with a comma, a semicolon or a tab between them, or a space. Further names between commas are other names
    for that person ("Sara Ahmed, سارة أحمد, sara@example.com"). A line without a name, without an address or with two
    addresses is not read."""
    people: list[Person] = []
    unread: list[str] = []
    for raw in str(text or "")[:MAX_PASTE].splitlines():
        line = " ".join(raw.replace("\u200f", "").replace("\u200e", "").split())
        if not line or line.startswith("#"):
            continue
        person = _line(line)
        if person is None:
            unread.append(line[:120])
        else:
            people.append(person)
    return people, unread


def _line(line: str) -> Person | None:
    angle = re.fullmatch(r"([^<>@]*)<\s*([^<>\s]+)\s*>", line)
    if angle:
        names, addresses = [angle[1]], [angle[2]]
    else:
        parts = [p.strip() for p in re.split(r"[,;\t]", line)]
        if len(parts) == 1:  # "Sara Ahmed sara@example.com": the address is the word with the @
            bits = line.split(" ")
            parts = [" ".join(b for b in bits if "@" not in b), *[b for b in bits if "@" in b]]
        addresses = [p for p in parts if "@" in p]
        names = [p for p in parts if p and "@" not in p]
    names = [" ".join(n.strip(" \"'“”‘’").split()) for n in names]
    names = [n for n in names if n]
    address = re.sub(r"^mailto:", "", addresses[0].strip(" \"'"), flags=re.I) if len(addresses) == 1 else ""
    if not names or not is_address(address):
        return None
    try:
        return checked(Person(names[0], address, tuple(names[1:])))
    except PeopleError:
        return None


def checked(person: Person) -> Person:
    """The person as it is kept: tidy names, a real address. Raises ``PeopleError`` with a plain reason."""
    name = " ".join(str(person.name or "").split())[:MAX_NAME]
    address = "".join(str(person.address or "").split())
    if not words(name):
        raise PeopleError(NO_NAME)
    if not is_address(address):
        raise PeopleError(NO_ADDRESS)
    also: list[str] = []
    for other in person.also:
        other = " ".join(str(other or "").split())[:MAX_NAME]
        if words(other) and words(other) != words(name) and all(words(other) != words(o) for o in also):
            also.append(other)
    return Person(name, address, tuple(also[:MAX_ALSO]), str(person.id or "") or uuid.uuid4().hex[:12])


# --------------------------------------------------------------------------- the file


def store_path() -> Path:
    return data_dir() / FILE_NAME


def _is_store(data: dict) -> bool:
    return isinstance(data.get("people", []), list)


def _empty_store(_damaged: bytes) -> dict:
    return {"version": VERSION, "people": []}


def _person(item: Any) -> Person | None:
    if not isinstance(item, dict):
        return None
    also = item.get("also")
    try:
        return checked(Person(str(item.get("name") or ""), str(item.get("address") or ""),
                              tuple(str(a) for a in also) if isinstance(also, list) else (), str(item.get("id") or "")))
    except PeopleError:
        return None


class PeopleStore:
    """The people list (``people.json`` in the data folder). Every call reads the file again, so Settings and a job that is
    running always agree."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path

    @property
    def path(self) -> Path:
        return self._path or store_path()

    def all(self) -> list[Person]:
        """The people, in the order they were added. While another program holds the file: the ones in its copy."""
        return self._load()

    def _load(self, *, to_change: bool = False) -> list[Person]:
        with _lock:
            got = safe_file.load(self.path, "people", valid=_is_store, rescue=_empty_store)
        if got.state == "locked" and to_change:
            raise PeopleError(NOT_READABLE)
        data = got.data or {}
        out, unread = [], []
        kept = data.get("unread") if isinstance(data.get("unread"), list) else []
        for item in [*data.get("people", []), *kept][:MAX_PEOPLE]:
            person = _person(item)
            if person is not None and not any(same_address(p.address, person.address) for p in out):
                out.append(person)
            elif person is None:
                unread.append(item)  # an entry this version can't read, whatever it is: it stays in the file, not shown
        if unread and to_change:
            log.info("people: %d entry(ies) of the list could not be read; they are kept in the file as they are", len(unread))
        self._unread = unread[:MAX_PEOPLE]
        return out

    def _save(self, people: list[Person]) -> None:
        with _lock:
            data: dict[str, Any] = {"version": VERSION, "people": [p.to_dict() for p in people]}
            if getattr(self, "_unread", None):
                # What the last read could not make a person of (an entry written by hand, or by a later version) is
                # written back as it was: until 24 Dec 2026 the next change of the list dropped it without a word.
                data["unread"] = list(self._unread)
            try:
                safe_file.save(self.path, data, valid=_is_store)
            except PermissionError:  # another program holds the file: it is as it was
                raise PeopleError(NOT_READABLE) from None

    def get(self, pid: str) -> Person | None:
        return next((p for p in self.all() if p.id == pid), None)

    def add(self, person: Person) -> Person:
        """Keep a person. One with the id of someone in the list takes their place. An address is in the list once."""
        person = checked(person)
        with _lock:
            people = self._load(to_change=True)
            if any(same_address(p.address, person.address) and p.id != person.id for p in people):
                raise PeopleError(fmt("{address} is in your people list already.", address=person.address))
            at = next((i for i, p in enumerate(people) if p.id == person.id), None)
            if at is None:
                if len(people) >= MAX_PEOPLE:
                    raise PeopleError(TOO_MANY)
                people.append(person)
            else:
                people[at] = person
            self._save(people)
        return person

    def add_many(self, new: Iterable[Person]) -> tuple[int, int]:
        """Keep several at once (pasted lines): (how many were added, how many were in the list already by their address
        and were left as they are)."""
        added = there = 0
        with _lock:
            people = self._load(to_change=True)
            for person in new:
                person = checked(Person(person.name, person.address, person.also))
                if any(same_address(p.address, person.address) for p in people):
                    there += 1
                elif len(people) < MAX_PEOPLE:
                    people.append(person)
                    added += 1
            if added:
                self._save(people)
        return added, there

    def remove(self, pid: str) -> bool:
        with _lock:
            people = self._load(to_change=True)
            left = [p for p in people if p.id != pid]
            if len(left) == len(people):
                return False
            self._save(left)
        return True


__all__ = ["FULL", "NEAR", "PART", "PeopleError", "PeopleStore", "Person", "alike", "box_address", "checked", "find", "fits",
           "fold", "is_address", "may_be", "parse_lines", "same_address", "store_path", "words"]
