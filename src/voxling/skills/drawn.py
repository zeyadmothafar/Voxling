"""Is a picture what the user asked for: how many shapes, in which colours, clear of each other.

27 Dec 2026: "draw three circles in different colors". Whether the picture fits was left to a yes or no of the decision
model, which saw one line ("3 circles") and nothing of the colours or the places. What a request counts and colours is
plain to read, so it is compared here, by rules: before anything is drawn (``draw.picture`` sends a picture that does not
fit back to the model, once) and at the end of the request (``end_state``: what does not fit is missing).

Only pictures made of plain shapes are judged. In "a car with two circles for wheels" the car object brings its wheels,
and nobody can count those by name. What the words leave open is left open."""
from __future__ import annotations

import colorsys
import math
import re
from dataclasses import dataclass, field
from typing import Any

from . import counted

RGB = tuple[int, int, int]

# kind -> (one of them, many of them, exactly two of them in Arabic), folded, in the five interface languages
_KINDS = {
    "circle": (r"circle|circulo|cercle|cirkel|rondje|(?:ال)?داير[هة]", r"circles|circulos|cercles|cirkels|rondjes|(?:ال)?دواير|دايرات",
               r"دايرتين|دايرتان"),
    "square": (r"square|cuadrado|carre|vierkant(?:je)?|(?:ال)?مربع", r"squares|cuadrados|carres|vierkant(?:en|jes)|(?:ال)?مربعات",
               r"مربعين|مربعان"),
    "rectangle": (r"rectangle|rectangulo|rechthoek|(?:ال)?مستطيل", r"rectangles|rectangulos|rechthoeken|(?:ال)?مستطيلات",
                  r"مستطيلين|مستطيلان"),
    "triangle": (r"triangle|triangulo|driehoek|(?:ال)?مثلث", r"triangles|triangulos|driehoeken|(?:ال)?مثلثات", r"مثلثين|مثلثان"),
    "star": (r"star|estrella|etoile|ster|(?:ال)?نجمه", r"stars|estrellas|etoiles|sterren|(?:ال)?نجوم|نجمات", r"نجمتين|نجمتان"),
}
_MADE_AS = {  # the shapes of ``draw.picture`` that can be one of a kind
    "circle": frozenset({"circle", "ellipse", "arc"}), "square": frozenset({"rect", "rounded_rect", "polygon"}),
    "rectangle": frozenset({"rect", "rounded_rect", "polygon"}), "triangle": frozenset({"polygon"}),
    "star": frozenset({"star", "polygon"}),
}
_COLOURS = {
    "red": r"red|roj[oa]s?|rouges?|rode?|rood|(?:ال)?(?:احمر|حمرا[ء]?)",
    "orange": r"oranges?|naranjas?|oranje|(?:ال)?برتقالي\w*",
    "yellow": r"yellow|amarill[oa]s?|jaunes?|geel|gele|(?:ال)?(?:اصفر|صفرا[ء]?)",
    "green": r"green|verdes?|verte?s?|groene?|(?:ال)?(?:اخضر|خضرا[ء]?)",
    "blue": r"blue|azul(?:es)?|bleue?s?|blauwe?|(?:ال)?(?:ازرق|زرقا[ء]?)",
    "purple": r"purple|violet|morad[oa]s?|violettes?|paarse?|(?:ال)?(?:بنفسجي\w*|موف)",
    "pink": r"pink|roze|rosad[oa]s?|(?:ال)?(?:وردي\w*|زهري\w*)",
    "black": r"black|negr[oa]s?|noire?s?|zwarte?|(?:ال)?(?:اسود|سودا[ء]?)",
    "brown": r"brown|marron(?:es)?|bruine?|(?:ال)?بني\w*",
    "gray": r"gr[ae]y|gris(?:es)?|grise?s?|grijze?|grijs|(?:ال)?(?:رمادي\w*)",
}
_COLOUR = {name: re.compile(rf"(?<!\w)و?(?:{words})(?!\w)") for name, words in _COLOURS.items()}
_SHADE = r"colou?rs?|colores|couleurs?|kleur(?:en|tje)?"
_OTHER = r"different|differing|distinct|various|separate|diferentes?|distint[oa]s?|differentes?|diverses|verschillende|andere|eigen|own"
_DIFFERENT = re.compile(
    rf"(?<!\w)(?:(?:{_OTHER}) (?:\w+ )?(?:{_SHADE})|(?:{_SHADE}|color) (?:{_OTHER})|multi ?colou?red|"
    r"[بو]?(?:ال)?الوان (?:\w+ )?(?:مختلف\w*|متنوع\w*|متعدد\w*)|لون (?:مختلف|شكل|غير)|بلون (?:مختلف|شكل|غير))(?!\w)")
_TOUCH = re.compile(  # they may, or are to, lie on each other
    r"(?<!\w)(?:overlap\w*|over each other|on top of|inside|within|concentric|nested|intersect\w*|interlock\w*|interlaced|touch\w*|"
    r"venn|olympi\w*|audi|target|bull ?s ?eye|rainbow|snowman|chain|stack\w*|around|"
    r"superpuest\w*|solapad\w*|dentro|encima|entrelazad\w*|concentric\w*|diana|muneco|"
    r"superpos\w*|chevauch\w*|dans l|l un dans|entrelace\w*|imbrique\w*|cible|bonhomme|"
    r"overlapp\w*|in elkaar|over elkaar|op elkaar|binnen|sneeuwpop|"
    r"متداخل\w*|فوق بعض\w*|جوا|داخل|متقاطع\w*|متشابك\w*|اولمب\w*|رجل ثلج)(?!\w)")
_NOT = re.compile(r"(?<!\w)(?:no|not|never|without|except|don t|sin|sans|pas|geen|niet|zonder|بدون|مش|غير|مو|ولا)(?!\w)")


@dataclass
class Wish:
    """What the words say about a picture; empty where they leave it open."""

    counts: dict[str, int] = field(default_factory=dict)
    colours: list[str] = field(default_factory=list)
    different: bool = False
    apart: bool = True

    def __bool__(self) -> bool:
        return bool(self.counts)


def wish(request: Any) -> Wish:
    """``request``, the user's own words, as a wish. Empty when they count no plain shapes."""
    words = counted._words(request)
    out = Wish()
    for kind, (one, many, two) in _KINDS.items():
        for m in re.finditer(rf"(?<!\w)({counted.NUMBER}) (?:(?!(?:and|y|et|en|or|with|con|avec|met)(?!\w))\w+ ){{0,3}}?(?:{many}|{one})(?!\w)",
                             words):
            out.counts[kind] = counted._n(m.group(1))  # the last number said counts
        if kind not in out.counts and re.search(rf"(?<!\w)و?(?:{two})(?!\w)", words):
            out.counts[kind] = 2
    out.counts = {k: n for k, n in out.counts.items() if 1 < n <= counted.MOST}
    if not out.counts:
        return out
    out.different = bool(_DIFFERENT.search(words))
    out.apart = not _TOUCH.search(words)
    if not _NOT.search(words):
        out.colours = [name for name, found in _COLOUR.items() if found.search(words)]
    return out


def _names(rgb: RGB) -> set[str]:
    """The colour words that fit ``rgb``; near a border both do."""
    h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))
    h *= 360
    out: set[str] = set()
    if v < 0.28:
        out.add("black")
    if s < 0.2 and 0.2 < v < 0.95:
        out.add("gray")
    if s < 0.12 and v >= 0.88:
        out.add("white")
    if s >= 0.15 and v >= 0.2:
        for name, a, b in (("red", 0, 18), ("orange", 12, 48), ("yellow", 40, 72), ("green", 65, 178), ("blue", 165, 262),
                           ("purple", 245, 325), ("pink", 290, 360), ("red", 338, 360)):
            if a <= h <= b:
                out.add(name)
        if h <= 48 and v <= 0.82:
            out.add("brown")
        if (h <= 20 or h >= 290) and (s < 0.65 and v > 0.7):
            out.add("pink")
    return out


@dataclass
class _Item:
    kind: str  # the shape's type
    box: tuple[float, float, float, float]  # in pixels
    colour: RGB
    inks: list[RGB]


def _far(a: RGB, b: RGB) -> int:
    return max(abs(x - y) for x, y in zip(a, b))


def _items(args: dict[str, Any]) -> tuple[list[_Item], RGB]:
    """The shapes of a call to ``draw.picture`` that can be seen, as they come out on the canvas, and its background."""
    from . import draw

    args = draw.normalize({k: v for k, v in args.items() if not str(k).startswith("_")})
    traced = draw.trace(args)
    shapes = args.get("shapes") or []
    out: list[_Item] = []
    for i, shape in enumerate(shapes):
        parts = [p for p in traced.parts if p.group == i]
        points = [xy for p in parts for xy in ((p.box[:2], p.box[2:]) if p.box is not None else p.points)]
        inks = [c for p in parts for c in (p.fill, p.line) if c is not None and _far(c, traced.background) > 16]
        if not points or not inks or not isinstance(shape, dict):
            continue
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        out.append(_Item(str(shape.get("type")), (min(xs), min(ys), max(xs), max(ys)), inks[0], inks))
    return out, traced.background


def _overlap(a: _Item, b: _Item) -> bool:
    (ax1, ay1, ax2, ay2), (bx1, by1, bx2, by2) = a.box, b.box
    if {a.kind, b.kind} <= {"circle", "ellipse"}:
        wide, tall = (ax2 - ax1 + bx2 - bx1) / 2, (ay2 - ay1 + by2 - by1) / 2
        return wide > 0 and tall > 0 and math.hypot((ax1 + ax2 - bx1 - bx2) / 2 / wide, (ay1 + ay2 - by1 - by2) / 2 / tall) < 0.97
    shared = max(0.0, min(ax2, bx2) - max(ax1, bx1)) * max(0.0, min(ay2, by2) - max(ay1, by1))
    smaller = min((ax2 - ax1) * (ay2 - ay1), (bx2 - bx1) * (by2 - by1))
    return smaller > 0 and shared > 0.03 * smaller


def problems(args: Any, asked: Wish) -> list[str]:
    """What of the wish the picture of this call (its arguments) does not keep, in short lines; empty: it fits, or it is
    not a picture these rules can judge."""
    from . import draw

    if not asked or not isinstance(args, dict):
        return []
    items, background = _items(args)
    if not items or any(x.kind not in draw.TYPES for x in items):
        return []
    out: list[str] = []
    for kind, n in asked.counts.items():
        mine = [x for x in items if x.kind in _MADE_AS[kind]]
        if len(mine) < n:
            out.append(f"{n} {kind}s were asked for and the picture has {len(mine)}")
            continue
        if asked.different:
            apart: list[RGB] = []
            for x in mine:
                if all(_far(x.colour, c) > 40 for c in apart):
                    apart.append(x.colour)
            if len(apart) < n:
                out.append(f"the {n} {kind}s are to have different colours and only {len(apart)} differ{'s' if len(apart) == 1 else ''}")
        if asked.apart and len(mine) == n:
            on = next(((i, j) for i in range(n) for j in range(i + 1, n) if _overlap(mine[i], mine[j])), None)
            if on:
                out.append(f"{kind} {on[0] + 1} and {kind} {on[1] + 1} lie on top of each other, which was not asked for")
    seen = set().union(_names(background), *(_names(c) for x in items for c in x.inks))
    out += [f"nothing in it is {c}" for c in asked.colours if c not in seen]
    return out


def shown(args: Any) -> str:
    """The picture of this call in words, with colours: "3 circles (red, blue, green), clear of each other". "" when it is
    not made of plain shapes only."""
    from . import draw

    try:
        items, _background = _items(args if isinstance(args, dict) else {})
    except Exception:  # noqa: BLE001 - words only
        return ""
    if not items or len(items) > 24 or any(x.kind not in draw.TYPES for x in items):
        return ""
    kinds: dict[str, list[_Item]] = {}
    for x in items:
        kinds.setdefault(x.kind, []).append(x)
    said = [f"{len(xs)} {k.replace('_', ' ')}{'s' if len(xs) != 1 else ''} ({', '.join(_name(x.colour) for x in xs[:8])})"
            for k, xs in kinds.items()]
    clear = len(items) > 1 and not any(_overlap(a, b) for i, a in enumerate(items) for b in items[i + 1:])
    return ", ".join(said) + (", clear of each other" if clear else "")


def _name(rgb: RGB) -> str:
    fits = _names(rgb)
    return next((n for n in ("white", "black", "gray", "red", "green", "blue", "yellow", "orange", "purple", "pink", "brown")
                 if n in fits), "#{:02X}{:02X}{:02X}".format(*rgb))
