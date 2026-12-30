"""Which of the browser's open tabs a job may look at (``web.read``, ``web.open``, ``web.search``).

The user's browser holds their own tabs beside the ones Voxling opens. UI Automation shows a tab's address only while
the tab is in front, so looking for a page used to bring every tab to the front, one after another, and reading "the
tabs" gave the text of all of them to the model (27 Dec 2026). So:

* ``web.open`` and ``web.search`` note the tabs they added (``note``): each tab's own mark in the window it opened in
  (UI Automation's runtime id, which stays the same while the tab is open), and the pages' addresses.
* ``web.read`` visits those only (``Reach``). Without marks, a tab is one of the job's only when it was not there
  before and its name looks like the page; its address is checked either way before anything is read.
* The user's own tabs are gone through only when their words are about them (``asked``): "summarise my open tabs".
  "This page" is the tab in front, which needs no switching.

The notes are kept in the conversation's memory (``SkillContext.opened_tabs``), never on disk and never in the log.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable
from urllib.parse import unquote, urlsplit

from .chart_wishes import fold

Mark = tuple[int, tuple[int, ...]]  # (window, the tab's runtime id)

PAGES, RESULTS, LISTED = "pages", "results", "listed"  # opened by web.open; a search's page; the user's, gone through
EARLIER_S = 30 * 60  # tabs an earlier request of the conversation opened are still "the tabs" this long
# Addresses that only send the browser on: the tab then shows the publisher's page, at another site's address.
FORWARDERS = re.compile(r"(?:^|\.)(?:news\.google\.com|t\.co|bit\.ly|lnkd\.in|tinyurl\.com|ow\.ly|buff\.ly|"
                        r"feedproxy\.google\.com|apple\.news|flip\.it|dlvr\.it)$", re.I)
LISTED_KEY = ("web.read", "listed")  # the user's tabs that were gone through because they asked

ALL, JOB, FRONT, NONE = "all", "job", "front", "none"

# --------------------------------------------------------------------------- what the user's words are about

_TABS = r"(?:tabs?|pestanas?|onglets?|tabblad(?:en)?|tabs|(?:ال)?(?:تبويبات|تابات)|علامات (?:ال)?تبويب)"
_THINGS = (rf"(?:{_TABS}|(?:web ?)?pages?|web ?sites?|sites?|articles?|stories|paginas?|sitios?|articulos?|noticias?|artikel(?:en|s)?|"
           r"(?:ال)?(?:صفحات|مواقع|مقالات))")
_BROWSER = r"(?:browser|chrome|edge|brave|firefox|opera|vivaldi|other|current|existing|own)"
# The user's own tabs, whatever this job opened: "my tabs", "all the open tabs", "the pages I have open".
_MINE = re.compile("|".join((
    rf"\bmy (?:(?:{_BROWSER}|open|currently|\d+) ){{0,3}}tabs\b",
    rf"\b(?:all|every one) (?:of )?(?:the |my |these |those )?(?:{_BROWSER} )?open tabs\b",
    rf"\bthe other (?:open )?tabs\b",
    rf"\b{_THINGS} (?:that |which )?i (?:already |currently )?(?:have|had|ve|left)(?: got)?(?: \w+)? open\b",
    r"\btabs (?:that |which )?i (?:already |currently )?(?:have|had|ve got|left)\b",
    r"\bwhat (?:do )?i have open in (?:my |the )?(?:browser|chrome|edge|brave|firefox)\b",
    r"\bmis (?:otras )?pestanas\b", r"\btodas las pestanas abiertas\b",
    r"\b(?:pestanas|paginas|articulos|sitios|noticias) que (?:ya )?tengo\b",
    r"\bmes (?:autres )?onglets\b", r"\btous les onglets ouverts\b",
    r"\b(?:onglets|pages|articles|sites) que j (?:ai|avais)\b",
    r"\bmijn (?:\w+ )?(?:tabbladen|tabs)\b", r"\balle (?:open|openstaande|geopende) (?:tabbladen|tabs)\b",
    r"\b(?:tabbladen|tabs|pagina s|paginas|artikelen|sites) (?:samen )?die (?:ik|bij mij)\b",
    r"(?<!\w)(?:كل|جميع) (?:التبويبات|التابات|علامات التبويب)(?: المفتوحه)?(?!\w)", r"(?<!\w)(?:تبويباتي|تاباتي)(?!\w)",
    r"(?<!\w)(?:التبويبات|التابات|الصفحات|المواقع|المقالات|علامات التبويب) (?:المفتوحه )?(?:(?:اللي|التي|"
    r"الي) )?(?:انا )?(?:فاتح\w*|فتحت\w*|افتح\w*|عندي)",
)))
# Open tabs with nobody named: this job's own when it opened some, else the user's.
_OPEN = re.compile("|".join((
    r"\b(?:the|these|those|each|every|any|current|currently|which|what|how many) (?:of the )?(?:\d+ |currently |current )?open tabs?\b",
    r"\b(?:read|summari[sz]e|list|show|check|compare|name|describe|go through|look (?:at|through)) (?:\w+ )?(?:the |"
    r"these |those |all |open ){1,3}tabs\b",
    r"\b(?:which|what|how many) tabs (?:are|do)\b",
    r"\b(?:tabs|pages|articles|stories|sites|websites) (?:(?:that|which) are )?(?:currently |already |now )?open "
    r"(?:right now|now|at the moment|(?:in|on) (?:my |the )?(?:browser|chrome|edge|brave|firefox|screen|pc))\b",
    r"\btabs (?:that|which) are (?:currently |already |now )?open\b", r"\b(?:these|those) tabs\b",
    r"\b(?:the|these|those) (?:\w+ )?open (?:web ?)?(?:pages|articles|stories|sites|websites)\b",
    r"\b(?:las|estas|esas|que|cuales|cuantas) (?:\w+ )?pestanas (?:\w+ )?abiertas\b", r"\b(?:estas|esas) pestanas\b",
    r"\b(?:paginas|noticias) abiertas\b",
    r"\b(?:articulos|sitios) abiertos\b", r"\bque pestanas\b",
    r"\b(?:les|ces|quels) (?:\w+ )?onglets (?:\w+ )?ouverts\b", r"\bces onglets\b",
    r"\b(?:pages|articles|sites) ouvert(?:e)?s\b", r"\bquels onglets\b",
    r"\b(?:de|deze|die|welke|hoeveel) (?:open|openstaande|geopende) (?:tabbladen|tabs|pagina s|artikelen|sites)\b",
    r"\b(?:deze|welke) (?:tabbladen|tabs)\b",
    r"\btabbladen (?:die )?(?:open ?staan|open zijn)\b",
    r"(?<!\w)(?:التبويبات|التابات|الصفحات|المواقع|المقالات|علامات التبويب) المفتوحه(?!\w)",
    r"(?<!\w)(?:هذه|هاي|هذي|هال|دي) ?(?:التبويبات|التابات|تبويبات|تابات)(?!\w)",
)))
# The tab in front: "this page", "the article on my screen".
_FRONT = re.compile("|".join((
    r"\bthis (?:\w+ )?(?:page|web ?page|article|story|site|web ?site|tab|post|thread|blog|recipe)\b",
    r"\b(?:current|open) (?:web ?)?(?:page|tab|article|site)\b",
    r"\b(?:page|article|story|site|web ?site|tab|post) (?:that )?(?:i m|i am|i have|i ve|in front|on (?:my|the) screen|(?:that s|is) open)\b",
    r"\bwhat i m (?:reading|looking at)\b",
    r"\b(?:esta (?:pagina|noticia|web|pestana)|este (?:articulo|sitio))\b", r"\b(?:pagina|pestana) (?:actual|abierta)\b",
    r"\b(?:cette page|cet (?:article|onglet)|ce site)\b", r"\b(?:page|onglet) (?:actuel(?:le)?|ouverte?)\b",
    r"\b(?:deze (?:web ?)?(?:pagina|site)|dit (?:artikel|tabblad|bericht))\b", r"\bhuidige (?:pagina|tabblad|tab)\b",
    r"(?<!\w)(?:هذه|هاي|هذي|هال|هذا|دي|ده) ?(?:ال)?(?:صفحه|مقال|مقاله|موقع|تبويب|تاب|خبر)(?!\w)",
    r"(?<!\w)(?:الصفحه|المقال|المقاله|الموقع|التاب) (?:دي|ده|هذا|هذه|الحاليه?|المفتوحه?)(?!\w)",
)))
# "Don't touch my other tabs", "leave my tabs alone", "close my open tabs, then ...": about them, and not to read them.
_NOT_THEM = re.compile(
    r"(?:^|(?<=[ ,]))(?:don t|do not|dont|never|without|not|no|leave|keep|except|ignore|besides|close|closing|sin|cierra|cerrar|deja|ignora|"
    r"sans|ferme[rz]?|laisse[rz]?|ignore[rz]?|pas|zonder|niet|sluit|laat|negeer|لا|بدون|من غير|ما|اترك|اقفل|سكر|اغلق|"
    r"تجاهل)(?: [^\s,]+){0,4} ?$")


def _says(pattern: re.Pattern[str], words: str) -> bool:
    return any(not _NOT_THEM.search(words[:m.start()]) for m in pattern.finditer(words))


def asked(request: str) -> str:
    """What the user's own words say about open tabs: "mine", "open" (some, nobody's named), "front", or ""."""
    words = fold(request)
    return next((name for name, pattern in (("mine", _MINE), ("open", _OPEN), ("front", _FRONT)) if _says(pattern, words)), "")


# --------------------------------------------------------------------------- the tabs Voxling opened


def note(entry: dict[str, Any], *, request: str, kind: str, urls: Iterable[str], names_before: list[str] | None,
         marks: Iterable[Mark] | None, when: float) -> None:
    """Keep in ``entry`` (one of the conversation's memory) which tabs these ``urls`` were opened in. ``marks``: None
    when the new tabs could not be told from the others."""
    entry.update(tab_kind=kind, tab_request=request, tab_when=when, tab_names_before=names_before,
                 tab_urls=list(dict.fromkeys([*entry.get("tab_urls", ()), *urls])),
                 tab_marks=frozenset([*entry.get("tab_marks", ()), *(marks or ())]))


def new_marks(before: Iterable[Mark] | None, now: Iterable[Mark] | None, want: int) -> frozenset[Mark] | None:
    """The tabs that came since ``before``; None when unknown, or when more came than were opened (a browser that
    restores its earlier tabs as it starts): then which are ours can't be told this way."""
    if before is None or now is None:
        return None
    new = frozenset(now) - frozenset(before)
    return new if len(new) <= want else None


def same_page(a: str, b: str) -> bool:
    def key(u: str) -> str:
        p = urlsplit(u)
        return f"{_host(u)}{p.path.rstrip('/') or '/'}?{p.query}"
    return bool(a and b) and key(a) == key(b)


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _same_request(earlier: str, now: str) -> bool:
    """Is ``now`` that request, or that request with more said for it (``DraftTracker.goes_on``)?"""
    return earlier == now or bool(earlier) and now.startswith(earlier + " ")


def _looks_like(name: str, url: str, headline: str) -> bool:
    """Does a tab's name look like this page: its address while it loads, its headline, or the words of its address?"""
    low = fold(name)
    if not low:
        return False
    if _host(url) in name.casefold():
        return True
    have = {w for w in low.split() if len(w) > 2}
    last = re.sub(r"\.\w{2,5}$", "", unquote(urlsplit(url).path.rstrip("/").rpartition("/")[2]))
    for text in (headline, re.sub(r"[-_+]", " ", last)):
        want = {w for w in fold(text).split() if len(w) > 2 and not w.isdigit()}
        if len(want) >= 2 and len(want & have) >= max(2, len(want) / 2):
            return True
    return False


@dataclass
class Reach:
    """The tabs one ``web.read`` may visit."""

    how: str  # ALL, JOB, FRONT or NONE
    entries: list[dict[str, Any]] = field(default_factory=list)  # with JOB: the notes of the tabs meant
    headlines: dict[str, str] = field(default_factory=dict)  # address -> the headline it was listed with
    present: frozenset[Mark] = frozenset()  # every tab open now (``look``)

    def look(self, marks: Iterable[Mark | None]) -> None:
        self.present = frozenset(m for m in marks if m)

    def _by_mark(self, entry: dict[str, Any]) -> bool:
        return bool(entry["tab_marks"] & self.present)

    def visits(self, mark: Mark | None, name: str) -> bool:
        """May this tab be brought to the front to see its address?"""
        if self.how == ALL:
            return True
        for e in self.entries:
            if self._by_mark(e):
                if mark in e["tab_marks"]:
                    return True
            elif e["tab_kind"] != LISTED and e["tab_names_before"] is not None and name not in e["tab_names_before"] \
                    and any(_looks_like(name, u, self.headlines.get(u, "")) for u in e["tab_urls"]):
                return True
        return False

    def ours(self, mark: Mark | None, url: str) -> bool:
        """Is a visited tab, which shows ``url`` now, one of the job's? A tab known by its mark may show another page of
        the same site (a redirect); any other only one of the pages opened."""
        for e in self.entries:
            if any(same_page(url, u) for u in e["tab_urls"]) and (mark in e["tab_marks"] or not self._by_mark(e)):
                return True
            if mark is not None and mark in e["tab_marks"] and (
                    _host(url) in {_host(u) for u in e["tab_urls"]}
                    or any(FORWARDERS.search((urlsplit(u).hostname or "").lower()) for u in e["tab_urls"])):
                return True  # the same site, or a link that only sends the browser on to its publisher
        return False

    @property
    def pages(self) -> int:
        """How many pages those tabs were opened for."""
        return len({u for e in self.entries for u in e["tab_urls"]})


def _entries(memory: Any, now: float) -> list[dict[str, Any]]:
    found = [e for e in memory.values() if isinstance(e, dict) and e.get("tab_urls")] if isinstance(memory, dict) else []
    return sorted((e for e in found if now - e["tab_when"] <= EARLIER_S), key=lambda e: e["tab_when"])


def reach(memory: Any, request: str, now: float) -> Reach:
    """The tabs "the open tabs" means for this request: the ones it opened; the user's own only when they ask for them;
    the tab in front for "this page"; else the ones the latest request before it opened."""
    about = asked(request)
    if about == "mine":
        return Reach(ALL)
    opened = [e for e in _entries(memory, now) if e["tab_kind"] != LISTED]
    mine = [e for e in opened if _same_request(e["tab_request"], request)]
    if mine:  # a search's own page only when nothing else was opened: the pages are what the job reads
        return Reach(JOB, [e for e in mine if e["tab_kind"] == PAGES] or mine[-1:])
    if about:
        return Reach(ALL if about == "open" else FRONT)
    earlier = [e for e in opened if e["tab_kind"] == PAGES]
    return Reach(JOB, [e for e in earlier if e["tab_request"] == earlier[-1]["tab_request"]]) if earlier else Reach(NONE)


def reach_for(memory: Any, request: str, now: float, urls: Iterable[str], headlines: dict[str, str]) -> Reach:
    """The tabs that may show these addresses: the ones this conversation opened them in, and the user's that were gone
    through before because they asked. All of them only when this request is about the user's open tabs."""
    wanted, entries, found = list(urls), [], set()
    for e in _entries(memory, now):
        hit = [u for u in e["tab_urls"] if any(same_page(u, w) for w in wanted)]
        if not hit:
            continue
        if e["tab_kind"] == LISTED:
            e = {**e, "tab_urls": hit, "tab_marks": frozenset(e["tab_pairs"][u] for u in hit if e["tab_pairs"].get(u))}
        entries.append(e)
        found.update(w for w in wanted if any(same_page(w, u) for u in hit))
    if len(found) < len(set(wanted)) and asked(request) in ("mine", "open"):
        return Reach(ALL)
    return Reach(JOB, entries, dict(headlines))


def note_listed(memory: Any, request: str, now: float, tabs: Iterable[tuple[str, Mark | None]]) -> None:
    """The user's tabs were gone through because they asked: "read the second one" may go back to it."""
    if isinstance(memory, dict):
        pairs = dict(tabs)
        entry: dict[str, Any] = {"tab_pairs": pairs}
        note(entry, request=request, kind=LISTED, urls=pairs, names_before=None, marks=[m for m in pairs.values() if m], when=now)
        memory[LISTED_KEY] = entry
