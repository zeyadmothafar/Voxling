"""The set of charts a request describes, and which of them are not there.

22 Dec 2026: "a pie comparing assets and debts, and two bar charts, one for each" was made in ten seconds, and the
pie was judged by the words about the bar charts ("one for each": a chart per series), so finished work was called
not confirmed. A request describes a set: one chart that holds both, and two that hold one each. It is read here as a
whole (``wishes``), in English, Arabic, Spanish, French and Dutch, and compared once, with the charts that are there
at the end (``missing``).

Words only, no Excel and no model: the caller reads the charts back (``office.charts_there``). What the words leave
open (no number, a shape nobody named) is never called missing.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, replace
from typing import Any, Iterable

ONE, BOTH, ANY = "one series", "several series", ""  # what each chart of a wish holds
MANY = 0  # "a chart for each": as many as there are series, at least two

_NUMBERS = {
    "a": 1, "an": 1, "one": 1, "another": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "un": 1, "una": 1, "uno": 1, "otro": 1, "otra": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6,
    "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5,
    "een": 1, "nog": 1, "twee": 2, "drie": 3, "vier": 4, "vijf": 5, "zes": 6,
    "واحد": 1, "واحده": 1, "اثنين": 2, "اثنان": 2, "ثلاث": 3, "ثلاثه": 3, "تلات": 3, "اربع": 4, "اربعه": 4, "خمس": 5,
    "خمسه": 5, "ست": 6, "سته": 6,
}
# A word that names a chart, whole (after ``fold``). Dutch writes the kind into the word: staafdiagram.
_NOUN = re.compile(
    r"(?:charts?|graphs?|plots?|diagrams?|graficos?|graficas?|diagramas?|graphiques?|graphes?|diagrammes?|"
    r"(?:\w*)(?:diagram(?:men)?|grafiek(?:en|je|jes)?)|(?:ال)?(?:مخطط(?:ين|ات)?|شارت(?:ين|ات|س)?|جراف(?:ين|ات)?|"
    r"رسم(?:ين|تين|ه)?|رسوم(?:ات)?))")
_GRAPHIC = re.compile(r"(?:ال)?بياني(?:ه|ين|ات|تين)?")  # "رسم بياني": a chart, not a drawing
_KINDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("doughnut", re.compile(r"doughnuts?|donuts?|anillo|dona|anneau|beignet|ring\w*|حلقي\w*|دونات")),
    ("pie", re.compile(r"pies?|circular(?:es)?|pastel(?:es)?|tartas?|tortas?|sectores|circulaires?|camemberts?|secteurs|"
                       r"cirkel\w*|taart\w*|(?:ال)?دائري\w*|(?:ال)?دايري\w*|باي|فطيره")),
    ("column", re.compile(r"columns?|columnas?|colonnes?|kolom\w*|(?:ال)?عمودي\w*|(?:ال)?اعمده")),
    ("bar", re.compile(r"bars?|barras?|barres?|batons?|histogrammes?|histograms?|staaf\w*|staven|(?:ال)?شريطي\w*|"
                       r"(?:ال)?بار(?:ات|ز)?|(?:ال)?اشرطه")),
    ("line", re.compile(r"lines?|lineas?|lineal(?:es)?|lineaires?|courbes?|lignes?|lijn\w*|(?:ال)?خطي\w*|(?:ال)?خطوط")),
    ("area", re.compile(r"areas?|aires?|vlak\w*|(?:ال)?مساحي\w*")),
    ("scatter", re.compile(r"scatter|dispersion|nuages?|spreiding\w*|(?:ال)?مبعثر\w*|(?:ال)?انتشار\w*")),
)
# These name a chart with no word for "chart" beside them ("a pie comparing both", "un camembert").
_ALONE = re.compile(r"pies|doughnuts?|donuts?|camemberts?|histogrammes?|histograms?")
_PART_OF = re.compile(r"(?:for|per|of|each|para|por|de|pour|par|voor|van|لكل|ل\w+)\b")
# "don't make a pie chart", "not a pie", "sin gráfico circular": a chart the user does not want.
_UNWANTED = re.compile(r"\b(?:not|don t|dont|no|never|without|rather than|instead of|sin|en vez de|en lugar de|pas|sans|"
                       r"au lieu d\w*|niet|geen|zonder|in plaats van|مش|مو|بدون|بلا|بدل|لا|ليس)(?! only| solo| seulement| alleen)(?: \w+){0,3}$")
_LINKS = frozenset("de del en a au aux of van type style avec with met met des du d ب بـ من نوع".split())
# Before a chart: it is one that is there ("the two charts", "those graphs"), not one to make.
_REFERS = frozenset("the these those that this my your both all its their el la los las ese esa esos esas este esta estos "
                    "estas mi mis ambos ambas le les ce ces cet cette mes ton tes de het die dat deze beide mijn هذا هذه "
                    "هذي هاي هاد هدول هذول تلك".split())
_TOTAL = re.compile(r"(?:in total|total|altogether|all together|in all|overall|en total|en todo|au total|en tout|in totaal|"
                    r"totaal|في المجموع|بالمجموع|المجموع|اجمالا|بالاجمالي|ككل|كلها)(?!\w)")
_TOTAL_BEFORE = re.compile(r"(?:total of|so|that (?:makes|is|s)|there (?:are|will be)|en total|total de|au total|dus|totaal|"
                           r"يعني|المجموع|بالمجموع)(?: \w+){0,2}$")
_TIMES = (r"(?:months?|years?|weeks?|days?|quarters?|hours?|mes(?:es)?|ano|anos|semanas?|dias?|trimestres?|mois|annees?|ans?|"
          r"semaines?|jours?|maand(?:en)?|jaar|jaren|weken|dag(?:en)?|kwartaal|شهر|شهور|اشهر|سنه|سنوات|يوم|ايام|اسبوع|ربع)")
_EACH = re.compile(
    rf"(?:for|of|per|pour|par|para|por|voor|van)? ?(?:each|every|per|cada|chacune?|chaque|elke?|ieder(?:e|een)?)(?! ?{_TIMES}\b)\b|"
    rf"(?:^| )(?:ل|من )?(?:كل(?! {_TIMES}\b)|لكل(?! {_TIMES}\b))(?: (?:واحد|واحده|وحده|منهما|منهم|منها)\w*)?\b")
_OWN = re.compile(
    r"\bseparately\b|\bseparate (?!them|it|the|those|these)\w+|\bseparate$|\bindividual(?:ly)?\b|\b(?:its|their) own\b|\bon its own\b|"
    r"\balone\b|\bby itself\b|\bpor separado\b|\bseparad[oa]s?\b|\bseparement\b|\bseparee?s?\b|\ba part\b|\bafzonderlijke?\b|"
    r"\baparte\b|\bapart in\b|(?:^| )(?:منفصل\w*|لوحد\w*|لحال\w*|علي حده|كل واحد\w* لحال\w*)\b")
_TOGETHER = re.compile(
    r"\bcompar\w*|\bversus\b|\bvs\b|\bagainst\b|\bboth\b|\bthe two\b|\btogether\b|\bcombin\w*|\b(?:in|on) (?:one|the same|a single)\b|"
    r"\bambos\b|\bambas\b|\blos dos\b|\blas dos\b|\bjunt[oa]s\b|\bles deux\b|\bensemble\b|\bdes deux\b|\bbeide\b|\ballebei\b|"
    r"\bsamen\b|\bvergelijk\w*|(?:^| )(?:[يتنب]?قارن\w*|ل?مقارنه|بالمقارنه|بين|الاثنين|الاتنين|كلاهما|كليهما|سوا|معا|مع بعض)\b")
# "one for income and one for costs", "uno para... y otro para...", "واحد للدخل وواحد للمصاريف"
_FOR = r"(?:for|of|with|showing|about|on|para|de|con|sobre|pour|avec|sur|voor|van|met)"
_ONE = r"(?:one|a|another|the other|uno?|una|otr[oa]|une?|l un|l autre|lautre|un autre|une autre|een|de ander[e]?|nog een)"
_PAIRS = re.compile(rf"\b{_ONE} (?:\w+ ){{0,2}}?{_FOR} (?P<a>\w+(?: \w+){{0,3}}?),? (?:and|y|et|en|و)?,? ?{_ONE} "
                    rf"(?:\w+ ){{0,2}}?{_FOR} (?P<b>\w+(?: \w+){{0,2}})")
_PAIRS_AR = re.compile(r"(?:^| )(?:واحد|واحده) (?:ل(?P<a>\w+)|عن (?P<a2>\w+)).{0,12}? و ?(?:واحد|واحده|التاني|الثاني|الاخر) "
                       r"(?:ل(?P<b>\w+)|عن (?P<b2>\w+))")
_PAIR_SHORT = re.compile(rf"^{_FOR} (?P<a>\w+(?: \w+){{0,3}}?) ?,? (?:and|y|et|en) {_ONE} {_FOR} (?P<b>\w+(?: \w+){{0,2}})")
_NAMED = re.compile(rf"^(?:only )?{_FOR} (?:the |my |our |el |la |los |las |le |les |l |de |het )?(?P<a>\w+(?: \w+)?)")
_ENDS_NAME = re.compile(r" (?:and|y|et|en|then|per|each|by|in|on|to|with|so|separately|for|al|at|as|only)\b.*$")
_FILL = frozenset("the my our each both them it two all of el la los las le les de het l".split())


def fold(text: Any) -> str:
    """Lower case, no accents, one form of each Arabic letter, words and commas only."""
    text = unicodedata.normalize("NFKD", str(text or "").casefold().replace("\u2019", "'"))
    text = "".join(c for c in text if not unicodedata.combining(c)).replace("\u0640", "")
    text = text.translate(str.maketrans("أإآٱىةؤئ٠١٢٣٤٥٦٧٨٩", "اااايهوي0123456789"))
    text = re.sub(r"[.;:!?؟؛\n]+", " , ", text.replace("،", ","))
    text = " ".join(re.sub(r"[^\w,]+", " ", text).replace(",", " , ").split())
    return re.sub(r"(?<!\w)و(?=(?:ال)?(?:رسم|رسوم|مخطط|شارت|جراف|واحد|التاني|الثاني|الاخر))", "و ", text)  # "and a chart"


@dataclass(frozen=True)
class Wish:
    """``n`` charts of one kind ("" any) that each hold ``holds``; ``names``: the series named for them."""

    n: int = 1
    kind: str = ""
    holds: str = ANY
    names: tuple[str, ...] = ()

    @property
    def least(self) -> int:
        return self.n if self.n != MANY else max(2, len(self.names))


@dataclass(frozen=True)
class Wishes:
    charts: tuple[Wish, ...] = ()
    total: int = 0  # "three charts in total"
    each: bool = field(default=False)  # one of them is "a chart for each": its number is the data's

    def __bool__(self) -> bool:
        return bool(self.charts)

    @property
    def count(self) -> int:
        return max(self.total, sum(w.least for w in self.charts))

    @property
    def may_mix(self) -> bool:
        """A chart of several series can be one of those asked for."""
        return any(w.holds != ONE for w in self.charts)

    @property
    def singles(self) -> bool:
        return any(w.holds == ONE for w in self.charts)


def _kind(word: str) -> str:
    return next((k for k, p in _KINDS if p.fullmatch(word)), "")


def _is_noun(words: list[str], i: int) -> bool:
    word = words[i]
    if not _NOUN.fullmatch(word):
        return False
    if re.fullmatch(r"(?:ال)?رس(?:م|وم)\w*", word):  # a drawing, unless it is "بياني" or a kind of chart
        return any(_GRAPHIC.fullmatch(w) or _kind(w) for w in words[i + 1:i + 3])
    return True


@dataclass
class _Mention:
    start: int  # its number or first word
    end: int  # after its last word
    n: int | None
    kind: str
    refers: bool
    plural: bool


def _mentions(words: list[str]) -> list[_Mention]:
    found: list[_Mention] = []
    i, floor = 0, 0
    while i < len(words):
        noun = _is_noun(words, i)
        # "one pie, one bar and one line" are charts; "one line for each" are the lines in a chart
        alone = not noun and (_ALONE.fullmatch(words[i]) or (_kind(words[i]) and i and words[i - 1] in _NUMBERS
                                                             and not _noun_near(words, i)
                                                             and not _PART_OF.match(" ".join(words[i + 1:i + 3]))))
        if not noun and not alone:
            i += 1
            continue
        kind, start, end = _kind(words[i]) or _kind_in(words[i]), i, i + 1
        if noun and not kind:  # the kind before it ("two stacked bar charts")...
            for j in range(i - 1, max(floor, i - 4) - 1, -1):
                if words[j] == "," or words[j] in ("and", "y", "et", "en", "و"):
                    break
                if _kind(words[j]):
                    kind, start = _kind(words[j]), j
                    break
        if noun:  # ... or after it ("grafico de barras", "رسم بياني دائري")
            j = i + 1
            while j < min(len(words), i + 4) and (words[j] in _LINKS or _GRAPHIC.fullmatch(words[j])
                                                  or re.fullmatch(r"ب(?:ال)?(?:اعمده|بارات|خطوط)", words[j])):
                if _GRAPHIC.fullmatch(words[j]):
                    end = j + 1
                if words[j].startswith("ب") and _kind(re.sub(r"^ب(?:ال)?", "", words[j])):
                    kind, end = kind or _kind(re.sub(r"^ب(?:ال)?", "", words[j])), j + 1
                j += 1
            if j < len(words) and _kind(words[j]) and (j == i + 1 or words[j - 1] != ","):
                kind, end = kind or _kind(words[j]), j + 1
        n: int | None = None
        refers = False
        for j in range(start - 1, max(floor, start - 5) - 1, -1):
            word = words[j]
            if word == "," or _is_noun(words, j):
                break
            bare = re.sub(r"^و(?=\w{3})", "", word)
            if word.isdigit() and int(word) <= 20 or bare in _NUMBERS:
                n, start = int(word) if word.isdigit() else _NUMBERS[bare], j
                refers = j > 0 and words[j - 1] in _REFERS
                break
            if word in _REFERS:
                refers = True
                break
            if word in ("and", "y", "et", "و"):
                break
        arabic_two = bool(re.fullmatch(r"\w+(?:ين|تين)", words[i])) and bool(re.search(r"[\u0600-\u06ff]", words[i]))
        if arabic_two and n is None:
            n = 2
        plural = bool(re.fullmatch(r"\w+(?:s|men|en)|\w*(?:ات|رسوم)\w*", words[i])) and not arabic_two
        found.append(_Mention(start, end, n, kind, refers or words[i].startswith("ال"), plural))
        i = floor = end
    return found


def _noun_near(words: list[str], i: int) -> bool:
    return any(_is_noun(words, j) for j in range(i + 1, min(len(words), i + 3)))


def _kind_in(word: str) -> str:
    """The kind inside a Dutch compound: "staafdiagrammen"."""
    m = re.fullmatch(r"(\w+?)(?:diagram(?:men)?|grafiek(?:en|je|jes)?)", word)
    return _kind(m.group(1)) if m else ""


def _name(text: str) -> str:
    text = _ENDS_NAME.sub("", " " + str(text or "").strip()).strip()
    text = re.sub(r"^(?:لل|ل|ال)(?=[\u0600-\u06ff]{3})", "", text)
    words = [w for w in text.split() if w not in _FILL and w != ","]
    return " ".join(words[:3])


def wishes(request: Any) -> Wishes:
    """The charts a request asks to be made; empty for none, or when it only speaks of charts that are there."""
    words = fold(request).split()
    if not any(_NOUN.fullmatch(w) or _kind(w) for w in words):
        return Wishes()
    found = _mentions(words)
    out: list[Wish] = []
    total, each_any = 0, False
    for k, m in enumerate(found):
        stop = found[k + 1].start if k + 1 < len(found) else len(words)
        tail = re.sub(r"(?: ,| (?:and|then|y|luego|et|puis|en|dan|و))+$", "", " ".join(words[m.end:stop]).strip(" ,"))
        head = " ".join(words[max(0, m.start - 4):m.start])
        before = " ".join(words[max(0, m.start - 1):m.end])
        if m.refers or _UNWANTED.search(head.rsplit(",", 1)[-1].strip()):
            continue
        if out and m.n and (_TOTAL.match(tail) or _TOTAL_BEFORE.search(head)) and not m.kind \
                and m.n >= sum(w.least for w in out):
            total = m.n
            continue
        if m.n is None and not m.plural and not m.kind:
            continue  # "chart" as a verb, "the chart's title", "in chart 1"
        if m.n is None and out and not m.plural and not re.search(r"[\u0600-\u06ff]", words[m.end - 1]):
            continue
        first = " ".join(tail.replace(",", " ").split()[:4])
        short = _PAIR_SHORT.search(tail) if m.n == 1 else None  # "a chart for debts and one for assets"
        pair = short or _PAIRS.search(tail) or _PAIRS_AR.search(tail)
        names: tuple[str, ...] = ()
        if pair:
            g = pair.groupdict()
            names = tuple(x for x in (_name(g.get("a") or g.get("a2") or ""), _name(g.get("b") or g.get("b2") or "")) if x)
        lead = " ".join(words[max(0, m.start - 3):m.start])  # "voor elk een staafdiagram"
        each = bool(_EACH.match(first) or re.search(rf"(?:{_EACH.pattern})$", lead) or (_OWN.search(tail) or _OWN.search(before)) and _EACH.search(tail))
        own = bool(_OWN.search(tail) or _OWN.search(before) or re.search(r"\bseparate\b|\bapart[e]?\b", before))
        together = bool(_TOGETHER.search(tail))
        n = 2 if short else m.n if m.n is not None else (1 if not m.plural else MANY)
        if each:
            holds, n = ONE, (n if n > 1 else 2 if re.search(r"\b(?:two|both|dos|deux|beide|twee)\b", tail) else MANY)
        elif pair or own or (n != 1 and together and re.search(r"\bboth\b", first)):
            holds = ONE
        elif together and n == 1:
            holds = BOTH
        else:
            holds = ANY
        if n == MANY and holds != ONE and not pair:
            n = 1 if not m.plural else 2
        if not names and n == 1 and holds != BOTH:
            one = _NAMED.match(tail)
            if one and not re.search(rf"^{_FOR} \w+(?: \w+){{0,2}} (?:and|y|et|en|و\w*)\b", tail):
                names = tuple(x for x in (_name(one.group("a")),) if x)
        each_any |= n == MANY
        out.append(Wish(n, m.kind, holds, names))
    # "a chart for debts and a chart for assets": each of them holds its own
    named = [w for w in out if w.n == 1 and w.holds != BOTH and w.names]
    if len({w.names for w in named}) >= 2:
        out = [replace(w, holds=ONE) if w in named else w for w in out]
    if out and total and total < sum(w.least for w in out):
        total = 0
    return Wishes(tuple(out), total, each_any)


# --------------------------------------------------------------------------- compared with what is there


_SAY = {"bar": "bar chart", "column": "column chart", "pie": "pie chart", "line": "line chart", "area": "area chart",
        "doughnut": "doughnut chart", "scatter": "scatter chart", "": "chart"}


def _series(chart: dict) -> list[str]:
    return [str(s.get("name") if isinstance(s, dict) else s) for s in chart.get("series") or []]


def _is(chart: dict, kind: str) -> bool:
    have = str(chart.get("type") or "").removeprefix("stacked_")
    if not kind or not have:
        return True
    return have == kind or {have, kind} == {"bar", "column"}  # people call both "bar chart"


def _stems(text: str) -> set[str]:
    return {re.sub(r"(?:es|s|ies|y)$", "", re.sub(r"^ال", "", w)) for w in fold(text).split() if len(w) > 2}


def same_name(a: str, b: str) -> bool:
    """Two names of one series: "Debts" and "Debt ($M)"."""
    return bool(_stems(a)) and (_stems(a) <= _stems(b) or _stems(b) <= _stems(a))


def _about(chart: dict, name: str) -> bool:
    return bool(_stems(name) & _stems(" ".join(_series(chart))))


def missing(wanted: Wishes, charts: Iterable[dict]) -> list[str]:
    """What the request describes and the charts there now are not, in a few words each; [] when all of it is there.

    ``charts``: {"type", "series": [names or {"name"}], "chart"}, read back from the sheet."""
    left = [c for c in charts if isinstance(c, dict)]
    known = {n for c in left for n in _series(c)}
    out: list[str] = []
    order = sorted(wanted.charts, key=lambda w: (w.holds != ONE, w.holds != BOTH, not w.kind))
    for w in order:
        fits = [c for c in left if _is(c, w.kind)]
        if w.holds == ONE:
            fits = [c for c in fits if len(_series(c)) <= 1]
            seen: set[tuple[str, ...]] = set()
            fits = [c for c in fits if not (tuple(_series(c)) in seen or seen.add(tuple(_series(c))))]
        elif w.holds == BOTH:  # a pie of two totals compares them with one series
            fits = [c for c in fits if len(_series(c)) >= 2 or str(c.get("type")) in ("pie", "doughnut")]
        label = _SAY.get(w.kind, "chart")
        gone = []
        for name in w.names:  # only a name that is really a series of this data can be told to be missing
            called = next((k for k in sorted(known) if _stems(name) & _stems(k)), "")
            if called and not any(_about(c, name) for c in fits):
                gone.append(f"a {label} of {called}" + (" alone" if w.holds == ONE else ""))
        fits.sort(key=lambda c: not any(_about(c, n) for n in w.names))
        take = fits[:w.least]
        left = [c for c in left if not any(c is t for t in take)]
        short = w.least - len(take)
        if gone:
            out += gone[:max(1, short)]
            short -= len(gone)
        if short > 0:
            what = {ONE: " with one series each" if w.least > 1 else " with one series", BOTH: " that compares both"}.get(
                w.holds, "")
            have = f" ({len(take)} of {w.least} there)" if w.least > 1 else ""
            out.append(f"{short} {label}{'s' if short > 1 else ''}{what}{have}")
    if not out and wanted.total and len([c for c in charts if isinstance(c, dict)]) < wanted.total:
        n = wanted.total - len([c for c in charts if isinstance(c, dict)])
        out.append(f"{n} of the {wanted.total} charts")
    return out


def to_add(wanted: Wishes, charts: Iterable[dict]) -> list[dict]:
    """``office.excel_chart`` calls for the charts that are missing, as far as the charts there say which data they need; []
    when that is not certain (the data's own names are known only from a chart that shows them)."""
    charts = [c for c in charts if isinstance(c, dict)]
    known = list(dict.fromkeys(n for c in charts for n in _series(c) if n))
    if not charts or not known or any(w.n == MANY for w in wanted.charts):
        return []
    place = {k: charts[-1][k] for k in ("workbook", "sheet") if charts[-1].get(k)}
    out: list[dict] = []
    for _ in range(12):
        now = [*charts, *({"type": a["type"], "series": a["series"]} for a in out)]
        gone = missing(wanted, now)
        if not gone:
            return out
        tries = [{"type": w.kind or str(charts[-1].get("type") or "column"), "series": names} for w in wanted.charts
                 for names in ([[n] for n in known] if w.holds == ONE else [known] if len(known) > 1 else [])]
        better = next((t for t in tries if t not in [{k: a[k] for k in t} for a in out]
                       and _less(missing(wanted, [*now, t]), gone)), None)
        if better is None:
            return []
        out.append({**place, **better})
    return []


def _less(now: list[str], before: list[str]) -> bool:
    def left(rows: list[str]) -> int:
        return sum(int(m[1]) if (m := re.match(r"(\d+) ", row)) else 1 for row in rows)

    return left(now) < left(before)


def line(chart: dict) -> str:
    """"a pie chart of Income and Costs": one chart, for the end state."""
    label = _SAY.get(str(chart.get("type") or "").removeprefix("stacked_"), "chart")
    names = [n for n in _series(chart) if n]
    return f"a {label}" + (f" of {', '.join(names[:-1])} and {names[-1]}" if len(names) > 1 else f" of {names[0]}"
                           if names else "")
