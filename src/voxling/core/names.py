"""Is this the same name? A name that was said, held against a name that is written, across spellings and scripts.

30 Dec 2026: the user asked by voice, in Arabic, for a meeting with two people who were both in their people list,
and was asked for both addresses. The list had the names in Latin letters and the request came in Arabic letters; the
rule then took a name only when its words were written the same, so "سارة" was merely "like" Sara and was asked about.

A word of a name is held against a word of another, and gets a grade (``grade``):

* ``EXACT``: written the same, after ``fold``: capital letters, accents, Arabic vowel marks, the forms of alef and
  hamza, ة and ه, ى and ي, the tatweel;
* ``VARIANT``: two spellings of one name. Either the table of common names says so (``name_table``: "Ahmed", "Ahmad",
  "Ahmet", "أحمد"), or the two differ only in ways that make no other name (``latin_key``: a doubled letter, a last h,
  "ph" for "f", "ou" or "oo" for "u", "ee" for "i", a last "y" for "i"), or one has the Arabic article and the other
  has not ("السيد" and "سيد");
* ``SOUND``: one is in Arabic letters, the other in Latin, and the Latin one is a way to write the sound of the
  Arabic one (``sounds``). Arabic writes its consonants and long vowels and leaves the short vowels out, so the rule
  is built from the Arabic word: every consonant as it is written in Latin letters, a short vowel allowed between two
  of them, and a long vowel that must be there and be the right one. "سارة" is Sara, Sarah and Sera; it is not Sora
  (another vowel), Sari (another ending) or Samar;
* ``NEAR``: alike and not the same ("Mohamed" and "Mahmoud", "Sam" and "Sami"). Someone to offer, never someone to take;
* ``NONE``.

Where the table knows both words and has them as different names, they are never the same, whatever the rules say:
that is what keeps Omar (عمر) apart from Amr (عمرو) and Amer (عامر), which a rule alone cannot.

A whole name is then held against a whole name (``fit``): ``FULL`` (every word, in any order), ``PART`` (what was said
begins the name: a first name), or ``OFFER`` (it fits only loosely: a later word of the name, more words than the name
has, or a word that is only near). Who is taken from a list is decided by ``core.people.match``.

Pure Python: no Qt, no Windows, no file, nothing logged. The Mac app uses the same module.
"""
from __future__ import annotations

import functools
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from .name_table import TABLE

EXACT, VARIANT, SOUND, NEAR, NONE = 4, 3, 2, 1, 0
TAKE = SOUND  # a word that is at least this is the same name
FULL, PART, OFFER = "full", "part", "near"
RANK = {"": 0, OFFER: 1, PART: 2, FULL: 3}

# --------------------------------------------------------------------------- one way to write a word

_SAME = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ئ": "ي", "ؤ": "و", "ة": "ه", "ـ": None,
                       "ک": "ك", "ی": "ي", "ے": "ي", "ہ": "ه", "ھ": "ه", "ۀ": "ه",  # the Persian and Urdu forms
                       "ø": "o", "ł": "l", "đ": "d", "ı": "i", "æ": "ae", "œ": "oe", "ð": "d", "þ": "th"})
_NO_GAP = dict.fromkeys(map(ord, "'’‘`´ʼʻʿʾʹ′"), None)  # an apostrophe inside a name is no letter and no gap: "Sa'd"


def fold(text: Any) -> str:
    """A name to compare: small letters, no accents and no Arabic vowel marks, one spelling of the Arabic letters,
    and only letters and digits (anything else is a space; an apostrophe is nothing)."""
    t = unicodedata.normalize("NFKD", str(text or "")).casefold()
    t = "".join(c for c in t if not unicodedata.combining(c) and unicodedata.category(c) != "Cf")
    t = t.translate(_NO_GAP).translate(_SAME)
    return " ".join("".join(c if c.isalnum() else " " for c in t).split())


def words(text: Any) -> tuple[str, ...]:
    return tuple(fold(text).split())


def is_arabic(word: str) -> bool:
    return any("\u0600" <= c <= "\u06ff" for c in word)


def latin_key(word: str) -> str:
    """A Latin word without the differences that make no other name: "Sarah" and "Sara", "Phillip" and "Philip",
    "Nour", "Noor" and "Nur", "Kareem" and "Karim", "Fady" and "Fadi", "Abdel Rahman" and "Abdul Rahman". Vowels are
    otherwise kept as they are: "Lena", "Lina" and "Lana" are three names."""
    w = re.sub(r"^abd(?:el|ul|al|ol|oul|[aeou]{1,2}(?=([rnsztd])\1))", "abdal", word)
    w = re.sub(r"(?<=..)(?:[aeu]l|[aeu]d(?=d))d(?:in|een|ine|ien)$", "aldin", w)  # Noureddine, Nour Eldin, Nooruddin
    w = w.replace("ph", "f").replace("ck", "k").replace("q", "k")
    w = re.sub(r"c(?=[eiy])", "s", w)
    w = re.sub(r"c(?!h)", "k", w)
    w = re.sub(r"([^aeiou])\1+", r"\1", w)
    w = w.replace("ou", "u").replace("oo", "u").replace("ee", "i").replace("aa", "a")
    w = re.sub(r"(?<=[aeiou])h$", "", w)
    w = re.sub(r"ie$", "i", w)
    return re.sub(r"(?<=[^aeiou])y$", "i", w)


# --------------------------------------------------------------------------- the table of common names


def _load() -> tuple[dict[str, frozenset[str]], dict[str, frozenset[str]], dict[str, frozenset[str]]]:
    latin: dict[str, set[str]] = {}
    by_key: dict[str, set[str]] = {}
    arabic: dict[str, set[str]] = {}
    for line in TABLE.splitlines():
        key, equals, rest = line.partition("=")
        if not equals:
            continue
        in_latin, _bar, in_arabic = rest.partition("|")
        for spelling in in_latin.split():
            word = fold(spelling)
            latin.setdefault(word, set()).add(key.strip())
            by_key.setdefault(latin_key(word), set()).add(key.strip())
        for spelling in in_arabic.split():
            arabic.setdefault(fold(spelling), set()).add(key.strip())

    def frozen(d: dict[str, set[str]]) -> dict[str, frozenset[str]]:
        return {k: frozenset(v) for k, v in d.items()}

    return frozen(latin), frozen(by_key), frozen(arabic)


_LATIN, _BY_KEY, _ARABIC = _load()
_NO_NAME: frozenset[str] = frozenset()


@functools.lru_cache(maxsize=4096)
def known(word: str) -> frozenset[str]:
    """The names of the table that a folded word is a spelling of; none for a word it does not have."""
    if is_arabic(word):
        return _ARABIC.get(word, _NO_NAME)
    got = _LATIN.get(word)
    if got is None and len(word) >= 4:
        got = _BY_KEY.get(latin_key(word))
    return got or _NO_NAME


def is_given_name(word: Any) -> bool:
    """Is this word, as it stands, a common given name (``name_table``)? "وليد" is; "وأحمد" is "and Ahmed"."""
    return bool(known(fold(word)))


# --------------------------------------------------------------------------- the sound of an Arabic word, in Latin letters

_SHORT = "(?:ou|[aeiou])?"  # a short vowel, which Arabic does not write ("ou" is how French writes a short u)
_CONSONANT = {
    "ب": "[bp]", "پ": "p", "ت": "th?", "ث": "(?:th|t|s)", "ج": "(?:dj|j|g)", "چ": "(?:tch|ch)", "ح": "h",
    "خ": "(?:kh|ch|k|x|j)", "د": "d", "ذ": "(?:dh|th|z|d)", "ر": "r", "ز": "z", "ژ": "(?:zh|j)", "س": "[sc]",
    "ش": "(?:sch|sh|ch|sj)", "ص": "[sc]", "ض": "(?:dh|d)", "ط": "t", "ظ": "(?:dh|th|z|d)", "غ": "(?:gh|g)",
    "ف": "(?:ph|f|v)", "ڤ": "v", "ق": "(?:ck|q|k|g|c)", "ك": "(?:ck|k|c|q)", "گ": "g", "ل": "l", "م": "m", "ن": "n",
    "ه": "h",
}


def _article_at(word: str, i: int) -> bool:
    """The article inside a name that is written as one word ("نورالدين", "عبدالرحمن"): an alef and a lam with at
    least two letters before them and three after."""
    return word[i:i + 2] == "ال" and i >= 2 and len(word) - (i + 2) >= 3


@functools.lru_cache(maxsize=4096)
def _sound(word: str) -> re.Pattern[str] | None:
    """The Latin spellings a folded Arabic word can have, as a pattern; None for a word with a letter no rule knows."""
    out: list[str] = []
    last = len(word) - 1
    for i, c in enumerate(word):
        nxt = word[i + 1] if i < last else ""
        short = "" if i == last or nxt == "ا" or (nxt == "ه" and i + 1 == last) else _SHORT
        if c == "ء":
            continue  # a hamza on the line: written with an apostrophe or not at all
        if c == "ا":
            if i == 0:  # it carries a vowel of its own, or only the long vowel after it ("إيمان", "أوليفيا")
                out.append("(?:aa|ou|[aeiou])" + ("?" if nxt and nxt in "وي" else ""))
            elif _article_at(word, i):
                out.append("(?:ou|[aeiou])?")  # "Abdel", "Abdul", "Abdal"
            else:
                out.append("(?:ah|aa|a|e)" if i == last else "(?:aa|a|e)")
        elif c == "ع":
            out.append("(?:aa|ou|[aeiou])" + ("?" if nxt and nxt in "اوي" else "") if i == 0 else "[aeiou]?")
        elif c == "و":
            if i == 0:
                out.append("(?:ou|w|v)" + short)
            else:
                out.append("(?:ou|oo|ow|o|u|w)" if i == last else "(?:(?:w|ou)[aeiou]|ou|oo|ow|au|aw|o|u|w)")
        elif c == "ي":
            if i == 0:
                out.append("(?:y|j|i)" + short)
            else:
                out.append("(?:ie|ee|ey|ay|ah|i|y|e|a)" if i == last else "(?:y[aeiou]|ee|ei|ie|ai|ay|ey|iy|i|e|y)")
        elif c == "ه" and i == last and i:
            out.append("(?:ah|eh|at|et|a|e|h)")  # a ta marbuta, or an h
        elif c in _CONSONANT:
            piece = _CONSONANT[c]
            if c == "ل" and i and _article_at(word, i - 1):
                piece = "l?"  # "Abdurrahman", "Noureddine": the article's l takes the sound of the letter after it
            elif i and word[i - 1] == c:
                piece = f"(?:{piece})?"  # written twice in Arabic, once or twice in Latin
            out.append(piece + short)
        else:
            return None
    return re.compile("".join(out))


def _squash(word: str) -> str:
    """A doubled consonant is one: Arabic writes "Mohammed" and "Hassan" with one."""
    return re.sub(r"([^aeiou])\1+", r"\1", word)


@functools.lru_cache(maxsize=8192)
def sounds(arabic: str, latin: str) -> bool:
    """Is the Latin word a way to write the Arabic one? Both folded. Also with the last e that French adds and does
    not say ("Yassine", "Marouane")."""
    rule = _sound(arabic)
    if rule is None or not latin.isascii() or not latin.isalpha():
        return False
    word = _squash(latin)
    if rule.fullmatch(word):
        return True
    return len(word) >= 5 and word.endswith("e") and word[-2] not in "aeiou" and rule.fullmatch(word[:-1]) is not None


def _other_vowels(a: str, b: str) -> bool:
    """Do two Latin words differ only in which vowel stands where ("Muhamed", "Mohamed")? The same length, the same
    consonants in the same places, and the same last letter: a letter more makes another name ("Adel", "Adele"), and
    so does another ending ("Magdy", "Magda")."""
    a, b = latin_key(a), latin_key(b)
    return len(a) == len(b) and a[-1] == b[-1] and all(x == y or (x in "aeiou" and y in "aeiou") for x, y in zip(a, b))


@functools.lru_cache(maxsize=4096)
def _may_spell(latin: str) -> frozenset[str]:
    """The names of the table that a Latin spelling it does not list can be: those whose Arabic writing it sounds
    like, and of which the table has a spelling that differs from it only in its vowels. Only for a word of five
    letters or more: a short one says too little."""
    if len(latin) < 5:
        return _NO_NAME
    may = {key for arabic, keys in _ARABIC.items() if sounds(arabic, latin) for key in keys}
    return frozenset(key for key in may
                     if any(key in keys and _other_vowels(latin, listed) for listed, keys in _LATIN.items()))


# --------------------------------------------------------------------------- alike, and not the same

_ARABIC_LATIN = {"ب": "b", "پ": "b", "ت": "t", "ث": "t", "ج": "j", "ح": "h", "خ": "k", "د": "d", "ذ": "d", "ر": "r",
                 "ز": "z", "س": "s", "ش": "s", "ص": "s", "ض": "d", "ط": "t", "ظ": "z", "غ": "j", "ف": "f", "ڤ": "f",
                 "ق": "k", "ك": "k", "گ": "j", "ل": "l", "م": "m", "ن": "n", "ه": "h"}
_LATIN_PAIRS = (("ph", "f"), ("kh", "k"), ("gh", "j"), ("sh", "s"), ("th", "t"), ("dh", "d"), ("ck", "k"))
_LATIN_SAME = str.maketrans({"c": "k", "q": "k", "g": "j", "v": "f", "p": "b", "x": "ks"})


def bones(word: str) -> str:
    """A word by its consonants, in Latin letters."""
    if is_arabic(word):
        out = "".join(_ARABIC_LATIN.get(c, "") for c in word)
    else:
        out = word
        for pair, one in _LATIN_PAIRS:
            out = out.replace(pair, one)
        out = "".join(c for c in out.translate(_LATIN_SAME) if c not in "aeiouyw" and c.isalpha())
    out = re.sub(r"(.)\1+", r"\1", out)
    return out[:-1] if len(out) > 2 and out.endswith("h") else out


def distance(a: str, b: str, most: int = 2) -> int:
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
    skeleton = bones(a)
    if not skeleton or skeleton != bones(b):
        return False
    if is_arabic(a) != is_arabic(b):
        return len(skeleton) >= 2
    return a[0] == b[0] and distance(a, b) <= (2 if len(skeleton) >= 2 else 1)


# --------------------------------------------------------------------------- one word against another


def _grade(a: str, b: str) -> int:
    if a == b:
        return EXACT
    mine, theirs = known(a), known(b)
    across = is_arabic(a) != is_arabic(b)
    if across:
        arabic, latin = (a, b) if is_arabic(a) else (b, a)
    if mine and theirs:
        if mine & theirs:
            return VARIANT
        # Two names the table has apart: never the same, however the rules read them. Offered when they look it.
        return NEAR if (sounds(arabic, latin) if across else False) or alike(a, b) else NONE
    if across:
        return SOUND if sounds(arabic, latin) else NEAR if alike(a, b) else NONE
    if not is_arabic(a):
        if min(len(a), len(b)) >= 4 and latin_key(a) == latin_key(b):
            return VARIANT
        if mine or theirs:  # a spelling the table does not list, of a name it has: "Muhamed" for Mohamed
            may = _may_spell(b if mine else a)
            if len(may) == 1 and may <= (mine or theirs):
                return VARIANT
    return NEAR if alike(a, b) else NONE


def _forms(word: str) -> tuple[tuple[str, bool], ...]:
    """A word as it stands, and an Arabic one also without its article ("السيد": "سيد")."""
    if word.startswith("ال") and len(word) >= 5:
        return (word, True), (word[2:], False)
    return ((word, True),)


@functools.lru_cache(maxsize=16384)
def grade(a: str, b: str) -> int:
    """How two folded words of names stand to each other: EXACT, VARIANT, SOUND, NEAR or NONE."""
    if not a or not b:
        return NONE
    best = NONE
    for x, whole_x in _forms(a):
        for y, whole_y in _forms(b):
            got = _grade(x, y)
            best = max(best, got if whole_x and whole_y else min(got, VARIANT))
    return best


def same(a: Any, b: Any) -> bool:
    """Are two single words the same name, well enough to take one for the other?"""
    return grade(fold(a), fold(b)) >= TAKE


# --------------------------------------------------------------------------- a whole name against a whole name

# Said before a name and no part of it, in the languages Voxling speaks. Left out only while another word remains.
_TITLES = frozenset(words(
    "mr mrs ms miss mister dr doctor prof professor eng sir madam sr sra srta senor senora mme mlle monsieur madame "
    "dhr mevr meneer mevrouw ing "
    "السيد السيدة الأستاذ الأستاذة أستاذ أستاذة الدكتور الدكتورة دكتور دكتورة المهندس المهندسة مهندس مهندسة "
    "الشيخ الحاج الحاجة حاج يا الأخ الأخت"))
_ABD = frozenset("abd abdel abdul abdal abdol abdoul abdur abdus abder abdes abdar abdun abden".split())
_ABU = frozenset(("abu", "abou", "abo"))
_ARTICLE = frozenset(("el", "al"))
_DIN = frozenset(("din", "deen", "dine", "dien"))
_ELDIN = frozenset("eldin aldin eddin eddine uddin eldeen aldeen eldine addin eldien".split())
_LINK = frozenset(words("bin ibn ben bint بن ابن بنت"))  # "Mohammed bin Salman" is Mohammed Salman
MAX_WORDS = 6  # of a name that is compared: nobody is called by more


def _joined(parts: tuple[str, ...], articles: bool) -> tuple[str, ...]:
    """A name whose words that belong together are one word, in both scripts alike: "Abdel Rahman" and "عبد الرحمن",
    "Nour El Din" and "نور الدين", "Abu Bakr" and "أبو بكر", "El Sayed" and "السيد" (``articles`` False: without it)."""
    out: list[str] = []
    i, n = 0, len(parts)
    while i < n:
        w = parts[i]
        nxt = parts[i + 1] if i + 1 < n else ""
        if nxt and w in ("عبد", "ابو"):
            out.append(w + nxt)
            i += 2
        elif nxt and w in _ABD:
            skip = 2 if nxt in _ARTICLE and i + 2 < n else 1
            out.append("abdel" + parts[i + skip])
            i += skip + 1
        elif nxt and w in _ABU:
            out.append(w + nxt)
            i += 2
        elif out and w == "الدين":
            out[-1] += w
            i += 1
        elif out and w in _ELDIN:
            out[-1] += "eldin"
            i += 1
        elif out and nxt in _DIN and w in ("el", "al", "ed", "ud", "ad"):
            out[-1] += "eldin"
            i += 2
        elif nxt and w in _ARTICLE:
            out.append((w if articles else "") + nxt)
            i += 2
        elif out and nxt and w in _LINK:
            i += 1
        else:
            out.append(w)
            i += 1
    return tuple(out)


def _untitled(parts: tuple[str, ...]) -> tuple[str, ...]:
    i = 0
    while i < len(parts) - 1 and parts[i] in _TITLES:
        i += 1
    return parts[i:]


@functools.lru_cache(maxsize=4096)
def readings(text: str) -> tuple[tuple[str, ...], ...]:
    """The ways the words of a name can be taken: as they stand, without a title before them, and with the words that
    belong together joined."""
    raw = tuple(fold(text).split())[:MAX_WORDS]
    out: list[tuple[str, ...]] = []
    for parts in (raw, _untitled(raw)):
        for one in (parts, _joined(parts, True), _joined(parts, False)):
            if one and one not in out:
                out.append(one)
    return tuple(out)


@dataclass(frozen=True)
class Fit:
    """How a name that was said fits a name that is written: the kind, and the grade of its weakest word."""

    kind: str  # FULL | PART | OFFER
    grade: int


def _assign(a: tuple[str, ...], b: tuple[str, ...], least: int, first: bool = False) -> int:
    """Every word of ``a`` on a word of ``b`` of its own, each at least ``least``: the grade of the weakest word in the
    best way to do it, 0 when there is none. ``first``: the first word of ``b`` has to be one of them."""
    best = 0

    def go(i: int, used: frozenset[int], low: int) -> None:
        nonlocal best
        if low <= best:
            return
        if i == len(a):
            if not first or 0 in used:
                best = low
            return
        for j, word in enumerate(b):
            if j not in used:
                got = grade(a[i], word)
                if got >= least:
                    go(i + 1, used | {j}, min(low, got))

    go(0, frozenset(), EXACT)
    return best


def _fit(said: tuple[str, ...], name: tuple[str, ...]) -> Fit | None:
    if not said or not name:
        return None
    if len(said) == len(name):
        got = _assign(said, name, TAKE)
        if got:
            return Fit(FULL, got)
    else:
        a, b = "".join(said), "".join(name)  # written as one word on one side: "Annmarie", "نورالدين"
        if min(len(a), len(b)) >= 6 and grade(a, b) >= TAKE:
            return Fit(FULL, grade(a, b))
    if len(said) < len(name):
        got = _assign(said, name, TAKE, first=True)
        if got:
            return Fit(PART, got)  # what was said begins the name: "Sara" for "Sara Omar"
        got = _assign(said, name, TAKE)
        if got:
            return Fit(OFFER, got)  # words that fit further on: as likely another person's first name
    elif len(said) > len(name):
        got = _assign(name, said, TAKE)
        if got:
            return Fit(OFFER, got)  # more was said than the name has: "Sara Ahmed" for a "Sara"
    if len(said) <= len(name) and _assign(said, name, NEAR):
        return Fit(OFFER, NEAR)
    return None


@functools.lru_cache(maxsize=8192)
def fit(said: str, name: str) -> Fit | None:
    """How a name that was said fits a name that is written, in the reading of both that fits best; None for no fit."""
    best: Fit | None = None
    for a in readings(said):
        for b in readings(name):
            got = _fit(a, b)
            if got is not None and (best is None or (RANK[got.kind], got.grade) > (RANK[best.kind], best.grade)):
                best = got
    return best


def stands_in(name: Any, text: Any) -> bool:
    """Does a name stand in a line of text, its words one after the other, however the line spells them? A word of
    the line may carry what Arabic writes onto the next word: "و" (and), "ل" (to), "ب" (with)."""
    wanted, line = words(name), words(text)
    if not wanted:
        return False

    def is_word(got: str, want: str) -> bool:
        return grade(got, want) >= TAKE or (len(got) > 3 and got[0] in "ولب" and grade(got[1:], want) >= TAKE)

    return any(all(is_word(g, w) for g, w in zip(line[at:at + len(wanted)], wanted))
               for at in range(len(line) - len(wanted) + 1))


__all__ = ["EXACT", "FULL", "Fit", "NEAR", "NONE", "OFFER", "PART", "RANK", "SOUND", "TAKE", "VARIANT", "alike", "bones",
           "distance", "fit", "fold", "grade", "is_arabic", "is_given_name", "known", "latin_key", "readings", "same",
           "sounds", "stands_in", "words"]
