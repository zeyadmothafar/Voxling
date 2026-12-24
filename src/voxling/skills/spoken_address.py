"""An email address as it was said, written: "sam at example dot com" is sam@example.com.

24 Dec 2026: the user said "add a new participant" and spoke the address. Speech-to-text writes such an address in words
("name at example dot com"), with spaces ("name @ example . com") or one letter at a time, in any of the app's languages.

``written`` gives the address, or "" when the words do not make one: then the caller asks the user once to spell or type it
(``ASK``). Nothing is guessed:

* an address that is written already ("sam@example.com") is taken as it stands, and alone: the words around it are never
  written into it ("to sam@example.com" was tosam@example.com until the review of 24 Dec 2026). With other words around
  it than "to", "add", "and" and the like, it is not read: "";
* the words for the signs are replaced ("at", "dot", "underscore", "dash", "plus" and their Spanish, French, Dutch and
  Arabic names), and what is left is written together, in small letters. A name with a word in it that is said to ask for
  a guest ("to", "add", "invite", "please", "with", "guest", "participant" and the like), or with "and" at its start, and
  more of the name after that word, is not read ("to sam at ...": sam or tosam? "please add bob at ..." was
  pleaseaddbob until the review of 24 Dec 2026);
* single digits said one after the other at the end of the name are digits ("sam two three" is sam23), in the language the
  signs were said in: "ms dos at example dot com" is msdos, "eme ese dos arroba ..." ends in 2. A digit between the
  words of a name ("sam two lee": sam2lee or samtwolee?) and any other number ("twenty three": 23 or 203?) is not read: "";
* after its first dot a domain has one word for each part: "example dot com and kim at example dot com" is not one;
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
# A digit's name, by the language it is one in: "dos" is 2 for someone who says "arroba", and letters for one who says "at".
_DIGITS: dict[str, dict[str, str]] = {}
for _lang, _names in (("en", "zero one two three four five six seven eight nine"),
                      ("es", "cero uno dos tres cuatro cinco seis siete ocho nueve"),
                      ("fr", "zero un deux trois quatre cinq six sept huit neuf"),
                      ("nl", "nul een twee drie vier vijf zes zeven acht negen"),
                      ("ar", "صفر واحد اثنين ثلاثه اربعه خمسه سته سبعه ثمانيه تسعه")):
    for _n, _word in enumerate(_names.split()):
        _DIGITS.setdefault(_word, {})[_lang] = str(_n)
_DIGITS["اثنان"] = {"ar": "2"}
# The language the signs were said in ("at" is said in Dutch too). Arabic letters are no part of an address, so an Arabic
# digit is always one.
_SIGN_LANGS = {
    "en": frozenset("at sign|at symbol|at|under score|underscore|dash|hyphen|minus|dot|period|point".split("|")),
    "es": frozenset("arroba|guion bajo|barra baja|guion medio|guion|punto".split("|")),
    "fr": frozenset("a commercial|arobase|arrobase|tiret bas|tiret du 8|tiret du huit|sous-tiret|sous tiret|trait d'union|"
                    "trait d union|tiret du 6|tiret du six|tiret|point".split("|")),
    "nl": frozenset("at|apenstaartje|laag streepje|liggend streepje|onderstrepingsteken|streepje|koppelteken|punt".split("|")),
}
# Said beside an address that is written already, and no part of it.
_AROUND = frozenset(
    "to for add invite email e-mail mail address is its it's the guest participant attendee and also please with a an new "
    "named called para y el la correo invitar invita anadir anade agregar agrega es direccion pour et le ajouter ajoute "
    "inviter adresse est aan voor en de het toevoegen voeg uitnodigen nodig adres الي ل و اضف ادع البريد ايميل عنوان هو".split())
# Said to ask for a guest, before the name: with more of the name after it, it can't be told whether it is part of it.
_LEAD = frozenset("to for add invite email e-mail mail send tell please with also guest participant attendee named called "
                  "address is its it's para invita invitar anade anadir agrega agregar correo es direccion pour ajoute ajouter "
                  "inviter adresse est aan voor voeg toevoegen nodig uitnodigen adres الي اضف ادع البريد ايميل عنوان هو".split())
# "and": inside a name it is part of it ("sandy and co"); at its start it joins the name to what was said before.
_JOIN = frozenset("and y et en و".split())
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
    whole, rest = _tokens(raw)
    if whole:  # written already: taken alone, or not at all
        return whole[0] if len(whole) == 1 and all(normalize(t) in _AROUND for t in rest) else ""
    words = _FILLER.sub(" ", normalize(raw).replace(",", " "))
    words = _ARABIC_WORDS.sub(lambda m: f" {_ARABIC[m[0]]} ", words)
    said = {m[0] for m in _AT_WORD.finditer(words)} | {m[0] for _sign, pattern in _SIGN_WORDS for m in pattern.finditer(words)}
    langs = {lang for lang, names in _SIGN_LANGS.items() if said & names} or {"en"}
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
    name, parts = _name(_signs(name).split(), langs), _signs(domain).replace(".", " . ").split()
    if name is None:
        return ""
    if "." not in parts and len(parts) >= 2 and parts[-1] == "com" and "".join(parts[:-1]) in _PROVIDERS:
        parts[-1:] = [".", "com"]  # "gmail com"
    if "." not in parts:
        return ""
    after = parts[parts.index("."):]  # ".", a word, ".", a word: nothing else follows a dot
    if len(after) % 2 or any((p == ".") != (i % 2 == 0) for i, p in enumerate(after)):
        return ""
    out = f"{name}@{''.join(parts)}"
    return out if _SPOKEN.fullmatch(out) and ".." not in out else ""


def _signs(words: str) -> str:
    for sign, pattern in _SIGN_WORDS:
        words = pattern.sub(f" {sign} ", words)
    return words


def _tokens(raw: str) -> tuple[list[str], list[str]]:
    """(the addresses that stand written in the text, each a word of its own; its other words)."""
    words = [t.strip(_EDGES) for t in raw.split()]
    return [t for t in words if _WRITTEN.fullmatch(t)], [t for t in words if t and not _WRITTEN.fullmatch(t)]


def _name(parts: list[str], langs: set[str]) -> str | None:
    """The name written together. Digits said one by one at its end are digits, in the language the signs were said in
    (``langs``). None when it can be written in more than one way: it ends in a longer number, a digit stands between
    its words, or it begins with a word that is said before a name."""

    def digit(word: str) -> str | None:
        names = _DIGITS.get(word) or {}
        return next((d for lang, d in names.items() if lang in langs or lang == "ar"), None)

    end = len(parts)
    while end and (digit(parts[end - 1]) is not None or _NUMBER.match(parts[end - 1])):
        end -= 1
    tail = parts[end:]
    if any(_NUMBER.match(p) for p in tail):
        return None
    if end == 0:
        return "".join(parts)  # a name that is only such a word is letters ("uno at ...")
    if any(digit(p) is not None for p in parts[:end]):
        return None  # "sam two lee": sam2lee or samtwolee?
    head = parts[:end]
    if any(len(p) > 1 for p in head):  # a name spelled letter by letter is only letters ("y a n at ...")
        for i, word in enumerate(head[:-1]):
            beside_a_sign = head[i + 1] in "._-+" or (i and head[i - 1] in "._-+")
            if (word in _LEAD or (i == 0 and word in _JOIN)) and not beside_a_sign:
                return None  # "to sam at ...": sam or tosam? "please add bob at ...": bob or pleaseaddbob?
    return "".join(parts[:end]) + "".join(digit(p) or "" for p in tail)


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
        whole, rest = _tokens(text)
        if not got and len(whole) > 1 and all(normalize(t) in _AROUND for t in rest):
            some = whole  # written one after the other, with nothing between them but "and"
        else:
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
