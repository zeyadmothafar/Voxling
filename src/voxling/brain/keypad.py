"""A sum on a calculator's keys, without a model to name each key.

"Work out 58 times 12" is six presses that the words and the window's own keys settle: a decision model took 1.1 s for each
and the screen model 5 s for the rest (27 Dec 2026: 22.5 s for one sum). Only where nothing is left to judge: the job is one
sum of two numbers and says nothing else, every key is in the window exactly once, and the display shows 0. Anything else is
the models' as before. The presses go the way of any step (the safety gate, a look before and after each), and the end check
judges the result; ``shown`` first finds the right number in the window."""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Iterable, Sequence

from ..core import consent
from ..core.types import Element

# How a sum is said, in the languages Voxling speaks (folded, ``consent.fold``).
_SAID = {
    "+": r"\+|plus|added to|mas|زايد|زائد",
    "-": r"[-−–]|minus|menos|moins|min|ناقص",
    "*": r"[*x×·]|times|multiplied by|(?:multiplicado )?por|(?:multiplie par|fois)|(?:vermenigvuldigd met|keer|maal)|ضرب|في",
    "/": r"[/÷]|divided by|(?:dividido )?entre|dividido por|divise par|gedeeld door|على|تقسيم|مقسوم على",
}
_NUMBER = r"(?<![\w.,])(\d{1,12}(?:[.,]\d{1,8})?)"
_SUMS = {op: re.compile(rf"{_NUMBER}\s*(?:{said})\s*{_NUMBER}(?![\w]|[.,]\d)") for op, said in _SAID.items()}
# What else such a job may say. One other word ("not", "then", "percent", "memory") and it is not only a sum.
_AROUND = frozenset(consent.fold(
    "a an the in on with using use my open calculator calc app window windows and work out calculate compute do find get give "
    "tell show me what whats is s how much please result answer of for to it equals equal "
    "abre abrir la el en calculadora y calcula calcular cuanto es cual dame dime muestra resultado de favor "
    "ouvre ouvrir calculatrice et calcule calculer combien font fait ca donne moi montre resultat le dans "
    "het rekenmachine en bereken reken uit hoeveel geef mij uitkomst van "
    "افتح الحاسبة الالة الآلة و واحسب احسب كم يساوي اعطني النتيجة ناتج حاصل").split())
# The keys: Windows' own Calculator says which is which by its ids, whatever language it shows; others by their names.
_WORDS = "zero one two three four five six seven eight nine".split()
_KEYS = {str(i): (f"num{i}button", {str(i), w}) for i, w in enumerate(_WORDS)}
_KEYS.update({
    "+": ("plusbutton", {"+", "plus", "add"}),
    "-": ("minusbutton", {"-", "−", "–", "minus", "subtract"}),
    "*": ("multiplybutton", {"*", "x", "×", "multiply", "multiply by", "times"}),
    "/": ("dividebutton", {"/", "÷", "divide", "divide by"}),
    ".": ("decimalseparatorbutton", {".", ",", "point", "decimal", "decimal separator", "decimal point"}),
    "=": ("equalbutton", {"=", "equals", "equal"}),
})
_SHOWN = re.compile(r"(?P<minus>[-−]\s?|\bminus )?(?P<number>\d[\d.,'’\u00a0\u202f]*)")
_TEXTS = frozenset({"text", "field", "document"})
Sum = tuple[str, str, str]  # the first number, what is done, the second


def _plain(text: object) -> str:
    """Folded, with the digits of any script as 0 to 9."""
    return "".join(str(unicodedata.digit(c)) if c.isdigit() and unicodedata.digit(c, None) is not None else c
                   for c in consent.fold(text))


def the_sum(job: str) -> Sum | None:
    """The one sum of two numbers that is all this job asks for, or None."""
    text = _plain(job)
    found = [(op, m) for op, sum_ in _SUMS.items() for m in sum_.finditer(text)]
    if len(found) != 1:  # none, more than one, or a word that can mean two things
        return None
    op, m = found[0]
    left = text[:m.start()] + " " + text[m.end():]
    if re.search(r"[^\w\s.,:;?!'\"=]", left) or not set(re.findall(r"\w+", left)) <= _AROUND:
        return None
    numbers = []
    for n in m.groups():
        if re.search(r"[.,]\d{3}$", n):
            return None  # 1,234: a thousand and more, or one and a bit?
        numbers.append(n.replace(",", "."))
    return numbers[0], op, numbers[1]


def result(what: Sum) -> Decimal | None:
    a, op, b = what
    x, y = Decimal(a), Decimal(b)
    try:
        return {"+": lambda: x + y, "-": lambda: x - y, "*": lambda: x * y, "/": lambda: x / y}[op]()
    except (InvalidOperation, ArithmeticError):
        return None


def _key(sign: str, elements: Iterable[Element]) -> Element | None:
    own_id, names = _KEYS[sign]
    keys = [e for e in elements if e.role == "button" and e.enabled and not e.secure and "invoke" in e.actions]
    for same in ([e for e in keys if e.automation_id.lower() == own_id], [e for e in keys if _plain(e.name) in names]):
        if same:
            return same[0] if len(same) == 1 else None
    return None


def has_keys(elements: Sequence[Element]) -> bool:
    return all(_key(sign, elements) is not None for sign in "0123456789=")


def _cleared(elements: Iterable[Element]) -> bool:
    """Does the display show 0, and no other text a number (a sum somebody has begun)?"""
    numbers = [n for e in elements if e.role in _TEXTS for n in re.findall(r"\d[\d.,]*", _plain(f"{e.name} {e.value or ''}"))]
    return bool(numbers) and all(n == "0" for n in numbers)


def presses(what: Sum, elements: Sequence[Element]) -> list[Element]:
    """The keys to press for it, in order; [] when the window has not all of them, or is in the middle of something."""
    if result(what) is None or not _cleared(elements):
        return []
    keys = [_key(sign, elements) for sign in "".join(what) + "="]
    return [] if None in keys else keys  # type: ignore[return-value]


def _values(text: str) -> Iterable[Decimal]:
    for m in _SHOWN.finditer(_plain(text)):
        n = re.sub(r"['’\s]", "", m["number"]).rstrip(".,")
        readings = {n} if n.isdigit() else set()
        if re.fullmatch(r"\d{1,3}(?:([.,])\d{3})(?:\1\d{3})*", n):
            readings.add(re.sub(r"[.,]", "", n))  # 1,234,567
        whole, _, part = n.replace(",", ".").rpartition(".")
        if whole and part and (whole.isdigit() or re.fullmatch(r"\d{1,3}(?:\.\d{3})+", whole)):
            readings.add(whole.replace(".", "") + "." + part)
        for r in readings:
            yield -Decimal(r) if m["minus"] else Decimal(r)


def shown(what: Sum, before: Iterable[Element], now: Iterable[Element]) -> str:
    """The text that came into the window and holds the right result ("Display is 696"), or ""."""
    right, old = result(what), {(e.role, e.name, str(e.value or "")) for e in before}
    if right is None:
        return ""
    near = max(Decimal(1), abs(right)) * Decimal("1e-7") if right != right.to_integral_value() else Decimal(0)
    for e in now:
        if e.role in _TEXTS and not e.secure and (e.role, e.name, str(e.value or "")) not in old:
            text = str(e.value or "") or e.name
            if any(abs(v - right) <= near for v in _values(text)):
                return " ".join(text.split())[:80]
    return ""
