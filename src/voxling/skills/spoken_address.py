"""An email address as it was said, written: "sam at example dot com" is sam@example.com.

24 Dec 2026: the user said "add a new participant" and spoke the address. Speech-to-text writes such an address in words
("name at yahoo dot com"), with spaces ("name @ yahoo . com") or one letter at a time, in any of the app's languages.

``written`` gives the address, or "" when the words do not make one: then the caller asks the user once to spell or type it
(``ASK``). Nothing is guessed:

* the words for the signs are replaced ("at", "dot", "underscore", "dash", "plus" and their Spanish, French, Dutch and
  Arabic names), and what is left is written together, in small letters;
* single digits said one after the other at the end of the name are digits ("sam two three" is sam23). Any other number
  ("twenty three": 23 or 203?) is not read: "";
* a well-known provider said without its "dot" ("at gmail com") gets it, and the Arabic spellings of those providers are
  read. No other domain is completed or corrected: a wrong letter stays, and the result names the address so the user can.

Pure Python. Nothing is logged: an address is someone's.
"""
from __future__ import annotations

import re
from typing import Any

from voxling.core.text import N_

from .when import normalize

ASK = N_("Voxling did not catch that email address. Please spell it, or type it.")
NOT_CAUGHT = N_("Voxling could not tell the email address from those words.")

# As ``events`` has taken a written address so far.
_WRITTEN = re.compile(r"[^@\s<>,;:\"()\[\]\\]+@[^@\s<>,;:\"()\[\]\\]+\.[^@\s<>,;:\"()\[\]\\]+")
# What comes of spoken words: plain letters and digits only.
_SPOKEN = re.compile(r"[a-z0-9](?:[a-z0-9._+-]{0,62}[a-z0-9_+-])?@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}")

_AT = ("at sign", "at symbol", "a commercial", "علامه ات", "at", "arroba", "arobase", "arrobase", "apenstaartje", "ات")
_SIGNS = (
    ("_", ("under score", "guion bajo", "barra baja", "tiret bas", "tiret du 8", "tiret du huit", "sous-tiret", "sous tiret",
           "laag streepje", "liggend streepje", "onderstrepingsteken", "شرطه سفليه", "اندر سكور", "underscore", "اندرسكور")),
    ("-", ("guion medio", "trait d'union", "trait d union", "tiret du 6", "tiret du six", "dash", "hyphen", "minus", "guion",
           "tiret", "streepje", "koppelteken", "شرطه", "داش")),
    (".", ("dot", "period", "point", "punto", "punt", "نقطه", "دوت")),
    ("+", ("plus",)),
)
# Said around an address, and no part of it.
_FILLER = re.compile(r"\b(?:all (?:in )?(?:lower ?case|small letters|one word)|(?:in )?lower ?case|no spaces?|without spaces?|"
                     r"todo junto|en minusculas?|sin espacios|tout attache|en minuscules?|sans espaces?|aan elkaar|"
                     r"kleine letters|zonder spaties)\b")
_DIGITS = {w: str(n) for words in (
    "zero one two three four five six seven eight nine", "cero uno dos tres cuatro cinco seis siete ocho nueve",
    "zero un deux trois quatre cinq six sept huit neuf", "nul een twee drie vier vijf zes zeven acht negen",
    "صفر واحد اثنين ثلاثه اربعه خمسه سته سبعه ثمانيه تسعه") for n, w in enumerate(words.split())}
_DIGITS["اثنان"] = "2"
# A number of more than one digit can be written in more than one way.
_NUMBER = re.compile(
    r"^(?:ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|"
    r"seventy|eighty|ninety|hundred|thousand|double|triple|"
    r"diez|once|doce|trece|catorce|quince|veinte|veinti\w+|treinta|cuarenta|cincuenta|sesenta|setenta|ochenta|noventa|cien|"
    r"ciento|mil|dix|onze|douze|treize|quatorze|quinze|seize|vingt|trente|quarante|cinquante|soixante|cent|mille|"
    r"tien|elf|twaalf|dertien|veertien|vijftien|zestien|zeventien|achttien|negentien|twintig|dertig|veertig|vijftig|zestig|"
    r"zeventig|tachtig|negentig|honderd|duizend|عشره|عشرين|ثلاثين|اربعين|خمسين|ستين|سبعين|ثمانين|تسعين|مئه|ميه|الف)$")
_PROVIDERS = frozenset("gmail googlemail yahoo hotmail outlook live icloud msn aol proton protonmail gmx yandex zoho".split())
_ARABIC = {"جيميل": "gmail", "جي ميل": "gmail", "ياهو": "yahoo", "هوتميل": "hotmail", "هوت ميل": "hotmail",
           "اوتلوك": "outlook", "اوت لوك": "outlook", "ايكلاود": "icloud", "اي كلاود": "icloud", "كوم": "com", "نت": "net",
           "اورغ": "org", "اورج": "org"}
_EDGES = " \t\r\n.,;:!?\"'`«»“”‘’()[]{}<>،؛؟"


def _phrase(words: tuple[str, ...]) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


_AT_WORD = re.compile(rf"(?<![\w@.])(?:{_phrase(_AT)})(?![\w@])")
_SIGN_WORDS = [(sign, re.compile(rf"(?<![\w@])(?:{_phrase(words)})(?![\w@])")) for sign, words in _SIGNS]
_ARABIC_WORDS = re.compile(rf"(?<!\w)(?:{_phrase(tuple(_ARABIC))})(?!\w)")


def written(text: Any) -> str:
    """The email address these words give, or "" when they do not surely give one."""
    raw = " ".join(str(text or "").split())
    inside = re.search(r"<([^<>]+)>", raw)  # "Sam Lee <sam@example.com>"
    raw = (inside[1] if inside else re.sub(r"^mailto:", "", raw, flags=re.I)).strip(_EDGES)
    if _WRITTEN.fullmatch(raw):
        return raw
    words = _FILLER.sub(" ", normalize(raw).replace(",", " "))
    words = _ARABIC_WORDS.sub(lambda m: f" {_ARABIC[m[0]]} ", words)
    if "@" not in words:
        ats = list(_AT_WORD.finditer(words))
        if not ats:
            return ""
        last = ats[-1]  # "look at me at gmail dot com": the name can hold the word, the last one is the sign
        if any("." in _signs(words[a.end():last.start()]) for a in ats[:-1]):
            return ""  # two addresses in one breath
        words = f"{words[:last.start()]} @ {words[last.end():]}"
    if words.count("@") != 1:
        return ""
    name, _, domain = words.partition("@")
    name, parts = _name(_signs(name).split()), _signs(domain).replace(".", " . ").split()
    if name is None:
        return ""
    if "." not in parts and len(parts) >= 2 and parts[-1] == "com" and "".join(parts[:-1]) in _PROVIDERS:
        parts[-1:] = [".", "com"]  # "gmail com"
    if "." not in parts or parts[-2:-1] != ["."]:
        return ""  # after its last dot a domain has one word, and nothing else follows
    out = f"{name}@{''.join(parts)}"
    return out if _SPOKEN.fullmatch(out) and ".." not in out else ""


def _signs(words: str) -> str:
    for sign, pattern in _SIGN_WORDS:
        words = pattern.sub(f" {sign} ", words)
    return words


def _name(parts: list[str]) -> str | None:
    """The name written together. Digits said one by one at its end are digits; None when it ends in a number that can be
    written in more than one way."""
    end = len(parts)
    while end and (parts[end - 1] in _DIGITS or _NUMBER.match(parts[end - 1])):
        end -= 1
    tail = parts[end:]
    if any(_NUMBER.match(p) for p in tail):
        return None
    if end == 0:
        return "".join(parts)  # a name that is only such a word is letters ("uno at ...")
    return "".join(parts[:end]) + "".join(_DIGITS[p] for p in tail)


def read_all(values: Any) -> tuple[list[str], list[str]]:
    """(the addresses, each once and in the order given; the entries that are not one). A string may hold several, with
    commas or "and" between them, when each of them is written."""
    found: list[str] = []
    unclear: list[str] = []
    for raw in values if isinstance(values, (list, tuple)) else [values] if values else []:
        text = " ".join(str(raw or "").split())
        if not text:
            continue
        got = written(text)
        some = [got] if got else [written(p) for p in re.split(r"\s*[,;]\s*|\s+(?:and|y|et|en|و)\s+", text) if p.strip()]
        if not some or not all(some):
            unclear.append(text)
            continue
        found += [a for a in some if a.casefold() not in {f.casefold() for f in found}]
    return found, unclear


def same(a: str, b: str) -> bool:
    """Two spellings of one address: capital letters make no other mailbox."""
    return str(a or "").strip().casefold() == str(b or "").strip().casefold()


__all__ = ["ASK", "NOT_CAUGHT", "read_all", "same", "written"]
