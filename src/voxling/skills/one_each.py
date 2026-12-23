"""Each item its own: which items a request is about, which document holds which, and the calls that make the missing ones.

23 Dec 2026: six documents were asked for, one with all six summaries was made, and the job ended with "five are missing". The
code had known the number from the first second and had all six texts. Three questions are answered here, from the steps of a
job and never from what a model says:

* ``Items``: what the request is about: the articles a page listed, the pages read, the pages opened, in their order;
* ``holds_several``: does the text of one document hold several of the items (so it is not the document of any of them)?
* ``todo``: the calls that make exactly what is missing: ``office.word_many`` for texts that were written already,
  ``web.articles_to_docs`` for pages nobody summarised yet, ``web.open`` for tabs. No item twice.

Words and addresses only; nothing is read or made here.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import PureWindowsPath
from typing import Any, Callable, Iterable

from . import counted
from .chart_wishes import fold

PER_CALL = 10  # documents or pages in one call (``chains.MANY_MAX``)
SAME = 0.6  # of a headline's words: it is that headline
FROM_IT = 0.6  # of a summary's words are in the page: it was written from that page
CLEARLY = 0.1  # ... and in no other page nearly as many
ENOUGH = 40  # characters a document needs besides its title
NAME = "web.articles_to_docs"
# The skills whose results tell what the items are and which document holds which, and those that write a document.
TELL = frozenset({"web.links", "web.read", "web.open", NAME, "office.word_new", "office.word_many", "office.excel_to_word"})
WRITES = frozenset({"office.word_new", "office.word_append", "office.word_many", NAME})
# What a step does with documents that are there: it puts them in an email or changes them; or it only reads or opens them.
_HANDLES = frozenset({"web.mail_with_files", "web.mail_draft", "web.mail_attach", "web.email", "office.outlook_draft", "office.word_rewrite",
                      "office.word_replace", "office.word_append", "office.word_save"})
_READS = frozenset({"office.word_read", "office.word_open", "files.read", "files.find_and_read", "files.open"})
_WORD_FILE = re.compile(r"\.(?:docx?|docm|dotx?|rtf|odt)$", re.I)
# Mail and calendar pages are where work is done, never an article to summarise.
_APPS = re.compile(r"^(?:mail|calendar|contacts)\.google\.com|^outlook\.(?:live|office|office365)\.com|^mail\.yahoo\.com")
_SMALL = frozenset("that this with from have will your they their about after into over what when more than been were says said also which would could "
                   "para como sobre este esta pour dans avec plus cette sont voor deze zijn naar heeft على الى التي الذي هذا هذه".split())


def key(url: Any) -> str:
    """One page's address, without what changes from click to click."""
    s = re.sub(r"^https?://(?:www\.)?", "", str(url or "").strip().casefold()).split("#")[0]
    s = re.sub(r"(?<=[?&])(?:utm_\w+|at_\w+|guc\w+|soc_\w+|src|ref|cmpid|smid|ncid)=[^&]*&?", "", s)
    return s.rstrip("/?&")


def words(text: Any) -> frozenset[str]:
    return _words(str(text or ""))


@lru_cache(maxsize=256)
def _words(text: str) -> frozenset[str]:
    return frozenset(w for w in fold(text).split() if (len(w) > 3 or w.isdigit() and len(w) > 1 or re.match(r"[\u0600-\u06ff]{3}", w))
                     and w not in _SMALL)


def like(a: Any, b: Any) -> bool:
    """Two headlines of one story: "Raskin launches probe" and "Raskin launches probe of Trump allies"."""
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return bool(str(a or "").strip()) and fold(a) == fold(b)
    both = len(wa & wb)
    return both >= min(2, len(wa), len(wb)) and both / min(len(wa), len(wb)) >= SAME


@dataclass
class Item:
    url: str = ""
    headline: str = ""
    title: str = ""
    text: str = ""
    why: str = ""  # it could not be read

    @property
    def name(self) -> str:
        return self.headline or self.title or self.url


class Items:
    """The items of one request, from its steps' results (``note``), in the order the page or the job had them."""

    def __init__(self) -> None:
        self.links: list[Item] = []
        self.pages: list[Item] = []
        self.opened: list[Item] = []
        self.fronts: set[str] = set()  # the pages the links came from: no items of their own

    def note(self, name: str, data: Any) -> None:
        if not isinstance(data, dict):
            return
        if name in ("web.links", NAME):
            known = {key(x.url): x for x in [*self.pages, *self.links]}  # what was read of them stays known
            for x in (data.get("links") or []) if data.get("kind") != "all" else []:  # "all": menus and adverts too
                if isinstance(x, dict) and x.get("url"):
                    item = known.setdefault(key(x["url"]), Item(str(x["url"])))
                    item.headline = str(x.get("text") or "") or item.headline
                    self.links += [] if any(item is y for y in self.links) else [item]
            self.pages = [x for x in self.pages if not any(x is y for y in self.links)]
            self.fronts |= {key(data["page_url"])} if data.get("page_url") else set()
        if name in ("web.read", NAME):
            inner = data.get("step_data") if isinstance(data.get("step_data"), dict) else {}  # it stopped at web.read
            for p in data.get("pages") or inner.get("pages") or []:
                if isinstance(p, dict) and (p.get("url") or p.get("text")):
                    self._page(p)
            for p in data.get("not_read") or [] if isinstance(data.get("not_read"), list) else []:
                known = next((x for x in self.links if isinstance(p, dict) and x.headline == p.get("headline")), None)
                if known is not None:
                    known.why = str(p.get("why") or "")
        if name == "web.open":
            urls = [*(data.get("urls") or []), *([data["url"]] if isinstance(data.get("url"), str) else [])]
            have = {key(x.url) for x in self.opened}
            self.opened += [Item(str(u)) for u in dict.fromkeys(urls) if isinstance(u, str) and key(u) not in have and not _APPS.match(key(u))]

    def _page(self, p: dict) -> None:
        new = Item(str(p.get("url") or ""), str(p.get("headline") or ""), str(p.get("title") or ""), str(p.get("text") or ""),
                   str(p.get("why") or ""))
        link = next((x for x in self.links if key(x.url) == key(new.url)), None) or next(
            (x for x in self.links if new.name and like(x.headline, new.headline or new.title)), None)
        old = next((x for x in self.pages if key(x.url) == key(new.url) and new.url), None)
        for known in (link, old):
            if known is not None:
                known.title, known.text = new.title or known.title, new.text or known.text
                known.why = "" if known.text else new.why or known.why
        if link is None and old is None and key(new.url) not in self.fronts:
            self.pages.append(new)

    def of(self, n: int = 0) -> list[Item]:
        """The ``n`` items the request is about (0: all that are known), in the order of the page. The ones that were read come
        first: a listed one nobody read may be a video, or a page skipped for the next one."""
        pool = [*self.links, *self.pages, *([] if self.links else [x for x in self.opened if not any(
            key(x.url) == key(y.url) for y in self.pages)])]
        pool = [x for x in pool if not x.url or key(x.url) not in self.fronts and not self._lists(x, pool)]
        if not n:
            return pool
        inner = [x for x in pool if "/" in key(x.url)]
        pool = inner if len(pool) > n and len(inner) >= n else pool  # a site's own front page is where they were found
        take = [x for x in pool if x.text][:n]
        take += [x for x in pool if not x.text][: n - len(take)]
        return [x for x in pool if any(x is t for t in take)]

    @staticmethod
    def _lists(page: Item, pool: list[Item]) -> bool:
        """A page whose text has the headlines of several others: where they were found, no item itself."""
        mine = words(page.text)
        names = [words(x.headline or x.title) for x in pool if x is not page]
        return bool(mine) and sum(1 for w in names if len(w) > 2 and w <= mine) > 1


# --------------------------------------------------------------------------- the text of one document


@dataclass
class Section:
    """A part of a document that is about one thing."""

    title: str
    paragraphs: list[dict[str, str]] = field(default_factory=list)
    item: int | None = None

    @property
    def text(self) -> str:
        return " ".join(p["text"] for p in self.paragraphs)


def _paragraphs(spec: Any) -> list[tuple[str, str]]:
    """(style, text) of each line of a document as a call gives it, in any shape ``office.word_new`` takes."""
    from .office import _normalize_word_text

    spec = _normalize_word_text(dict(spec), has_title=True, has_path=False) if isinstance(spec, dict) else {}
    out: list[tuple[str, str]] = []
    for p in spec.get("paragraphs") or [] if isinstance(spec.get("paragraphs"), list) else []:
        style, text = (str(p.get("style") or ""), p.get("text")) if isinstance(p, dict) else ("", p)
        out += [(style, line.strip()) for line in str(text or "").splitlines() if line.strip()]
    for line in str(spec.get("text") or spec.get("content") or "").splitlines():
        mark = re.match(r"\s*(#{1,4})\s+(.+)", line)
        if line.strip():
            out.append((f"Heading {len(mark[1])}", mark[2].strip()) if mark else ("", line.strip()))
    return out


def _headline_of(text: str, items: list[Item]) -> int | None:
    """The item whose headline this line is (or starts with)."""
    line, best, where = words(text[:240]), 0.0, None
    for i, item in enumerate(items):
        for name in (item.headline, item.title):
            mine = words(name)
            share = len(mine & line) / len(mine) if len(mine) > 2 else float(bool(mine) and mine <= line)
            if share >= SAME and share > best and (len(mine & line) > 2 or len(mine) < 3):
                best, where = share, i
    return where


def _written_from(text: str, items: list[Item]) -> int | None:
    """The item whose page this text was written from: most of its words are there, and in no other page as many."""
    mine = words(text)
    if len(mine) < 8:
        return None
    shares = sorted(((len(mine & words(x.text)) / len(mine), -i) for i, x in enumerate(items) if x.text), reverse=True)
    if not shares or shares[0][0] < FROM_IT or (len(shares) > 1 and shares[0][0] - shares[1][0] < CLEARLY):
        return None
    return -shares[0][1]


def _alone(text: str, items: list[Item]) -> int | None:
    """The item whose page has the words of this text that no other page has: names and numbers, which a summary in another
    language keeps."""
    pages = [words(f"{x.text} {x.headline} {x.title}") for x in items]
    often = Counter(w for page in pages for w in page)
    mine = {w for w in words(text) if often[w] == 1}
    hits = sorted(((len(mine & page), -i) for i, page in enumerate(pages)), reverse=True)
    if len(hits) < 2 or hits[0][0] < 2 or hits[0][0] < 2 * hits[1][0]:
        return None
    return -hits[0][1]


def _addressed(text: str, items: list[Item]) -> int | None:
    found = {i for i, x in enumerate(items) if x.url and len(key(x.url)) > 8 and key(x.url) in text.casefold()}
    return found.pop() if len(found) == 1 else None


def _about(section: Section, items: list[Item]) -> int | None:
    for found in (_headline_of(section.title, items) if section.title else None, _addressed(section.text, items),
                  _written_from(section.text, items)):
        if found is not None:
            return found
    return _alone(f"{section.title} {section.text}", items)


_NUMBERED = re.compile(r"^\s*(?:\d{1,2}|[\u0660-\u0669]{1,2})\s*[.):\-]\s*")


def sections(spec: Any, items: list[Item]) -> tuple[list[Section], bool]:
    """(a document's parts, one per thing it is about; whether its own headings make them)."""
    paras = _paragraphs(spec)
    at: list[int] = []
    for level in ("title", "heading 1", "heading 2", "heading 3", "heading 4", "subtitle"):
        at = [i for i, (style, _t) in enumerate(paras) if " ".join(style.casefold().split()) == level]
        if len(at) > 1:
            break
    if len(at) < 2:  # no headings: numbered lines, or lines that are the items' headlines
        at = [i for i, (style, t) in enumerate(paras) if len(t) <= 200 and i + 1 < len(paras)
              and (_NUMBERED.match(t) or style.casefold() == "list number")]
        named = [i for i, (_s, t) in enumerate(paras) if len(t) <= 200 and _headline_of(t, items) is not None]
        if len({_headline_of(paras[i][1], items) for i in named}) > 1:
            at = named
    out: list[Section] = []
    if len(at) > 1:
        for i, start in enumerate(at):
            stop = at[i + 1] if i + 1 < len(at) else len(paras)
            title = _NUMBERED.sub("", paras[start][1]).strip(" *_:")
            out.append(Section(title, [{"style": s or "Normal", "text": t} for s, t in paras[start + 1:stop]]))
        for part in out:
            part.item = _about(part, items)
        return out, True
    for style, text in paras:  # one paragraph after another, each about an item
        found = _addressed(text, items)
        found = found if found is not None else _written_from(text, items)
        if found is None:
            found = _headline_of(text, items)
        if out and (found is None or found == out[-1].item):
            out[-1].paragraphs.append({"style": style or "Normal", "text": text})
        elif found is not None:
            out.append(Section("", [{"style": style or "Normal", "text": text}], found))
    return out, False


SURE, PERHAPS = "sure", "perhaps"


def holds_several(spec: Any, items: list[Item], n: int, request: str = "") -> tuple[str, int]:
    """(SURE, PERHAPS or "": does this one document hold several of the ``n`` things that each get their own?, how many)."""
    parts, headed = sections(spec, items)
    about = {p.item for p in parts if p.item is not None}
    title = str(spec.get("title") or "") if isinstance(spec, dict) else ""
    if title and (one := _headline_of(title, items)) is not None and not {
            _headline_of(p.title, items) for p in parts if p.title} - {None, one}:
        return "", 1  # it is called after one of them, and no part of it after another
    if len(about) > 1:
        return SURE, len(about)
    if about or not headed:
        return "", len(about)
    asked, own = words(request), words(title)
    named = [p for p in parts if words(p.title) and words(p.title) <= asked and not words(p.title) <= own]
    if len(named) > 1 and len(parts) <= max(n, len(named)):
        return SURE, len(named)  # "one for each of Anna, Ben and Carla", and a heading for each of them
    if len(parts) == n and n > 2 and sum(1 for x in items if x.text) > 1 and counted.names_several(title, n):
        return SURE, n  # "Summary of the top news", with a part for each page (in another language: no words to compare)
    return (PERHAPS, n) if len(parts) == n and n > 2 else ("", 0)


# --------------------------------------------------------------------------- what the steps made


@dataclass
class Made:
    path: str
    title: str = ""
    spec: dict[str, Any] | None = None
    item: int | None = None
    several: bool = False  # it holds several of the items: the document of none of them


def _step_docs(name: str, args: dict, data: dict) -> list[Made]:
    rows = [d for d in data.get("documents") or [] if isinstance(d, dict)]
    if name in ("office.word_many", NAME):
        specs = [d for d in args.get("documents") or [] if isinstance(d, dict)]
        rows = rows or [{"path": p} for p in data.get("paths") or [] if isinstance(p, str)]
        out = []
        for i, d in enumerate(rows):
            title = str(d.get("title") or PureWindowsPath(str(d.get("path") or "")).stem)
            spec = next((s for s in specs if fold(s.get("title")) == fold(title)), specs[i] if len(specs) == len(rows) else None)
            out.append(Made(str(d.get("path") or d.get("document") or ""), title, spec))
        return out
    if name == "office.word_new":
        where = str(data.get("path") or data.get("document") or "")
        return [Made(where, str(args.get("title") or PureWindowsPath(where).stem), args)] if where else []
    if name == "office.excel_to_word" or name.startswith("files."):  # ... or a Word file made any other way
        where = [str(p) for p in (data.get("path"), *(data.get("paths") or [])) if isinstance(p, str)]
        where = where if name.startswith("files.") else where[:1] or [str(data.get("document") or "")]
        return [Made(p, str(args.get("title") or PureWindowsPath(p).stem)) for p in where if p and (
            name == "office.excel_to_word" or p.casefold().endswith((".docx", ".doc")))]
    return []


def made(steps: Iterable[Any], items: list[Item], n: int, request: str = "") -> list[Made]:
    """The documents the steps made, each with the item it is about."""
    out: dict[str, Made] = {}
    for s in steps:
        if not s.ok and not s.there:
            continue
        found = _step_docs(s.name, s.args, s.data)
        if s.name == NAME and found:  # it says which stories it could not read: the rest have theirs, in order
            out_ = {str(x.get("headline") or "") for x in s.data.get("not_read") or [] if isinstance(x, dict)}
            left = [i for i, x in enumerate(items) if x.headline not in out_]
            urls = [key(x.get("url")) for x in s.data.get("links") or [] if isinstance(x, dict)]
            left = [i for i in left if not urls or key(items[i].url) in urls]
            if len(left) == len(found):
                for doc, i in zip(found, left):
                    doc.item = i
        for doc in found:
            old = out.get(doc.path.casefold())
            if old is not None and doc.spec is None:
                continue
            out[doc.path.casefold()] = doc
    taken: set[int] = set()
    for doc in out.values():
        if doc.spec is not None and holds_several(doc.spec, items, n, request)[0] == SURE:
            doc.several = True
        elif doc.item is None:
            doc.item = _about(Section(doc.title, [{"text": t} for _s, t in _paragraphs(doc.spec)]), items)
        if doc.item is not None and not doc.several:
            taken.add(doc.item)
    for doc in out.values():  # nothing says which one it is (another language): they are made in order
        if doc.item is None and not doc.several:
            doc.item = next((i for i in range(len(items)) if i not in taken), None)
            taken |= {doc.item} if doc.item is not None else set()
    return list(out.values())


def used(steps: Iterable[Any], *, read: bool = False) -> set[str]:
    """The Word documents these steps attached to an email or changed, by file name (one step names a file, another its whole path).
    ``read``: also those they only read or opened."""
    out: set[str] = set()
    for s in steps:
        if not s.ok or s.name not in _HANDLES and not (read and s.name in _READS):
            continue
        d, mail = s.data, s.data.get("email") if isinstance(s.data.get("email"), dict) else {}
        found = [d.get(k) for k in ("path", "document")] if s.name.startswith(("office.word", "files.")) else []
        for rows in (d.get("documents"), d.get("paths"), d.get("attachments"), d.get("attached"), mail.get("attachments"), s.args.get("attachments")):
            found += [x.get("path") or x.get("document") if isinstance(x, dict) else x for x in rows] if isinstance(rows, list) else []
        names = {PureWindowsPath(str(x)).name.casefold() for x in found if x}
        # A document that was never saved has a name without an ending; "path" and "document" of one step are one.
        files = {n for n in names if _WORD_FILE.search(n)}
        out |= files or {n for n in names if "." not in n}
    return out


def adds_another(spec: dict, name: str, docs: list[Made], items: list[Item]) -> bool:
    """Does text for the end of the document ``name`` belong to another item than the one it is about?"""
    there = next((d for d in reversed(docs) if fold(PureWindowsPath(d.path).stem) == fold(PureWindowsPath(name).stem)), None)
    if there is None or there.item is None:
        return False
    parts = _paragraphs(spec)
    title = str(spec.get("title") or "") or next((t for style, t in parts if style.casefold().startswith(("title", "heading"))), "")
    about = _about(Section(title, [{"text": t} for _s, t in parts]), items)
    return about is not None and about != there.item


# --------------------------------------------------------------------------- the calls that make the rest


def _texts(steps: list[Any], items: list[Item], n: int, request: str) -> tuple[dict[int, dict], list[dict]]:
    """The texts already written for the items, in documents that were not made or that hold several: by item, or (no items
    known) in order."""
    by_item: dict[int, dict] = {}
    plain: list[dict] = []
    there = [d.spec for d in made(steps, items, n, request) if d.spec is not None and not d.several]
    for s in steps:
        if s.name not in ("office.word_new", "office.word_append", "office.word_many", NAME):
            continue
        specs = [d for d in s.args.get("documents") or [] if isinstance(d, dict)] if s.name in ("office.word_many", NAME) else [s.args]
        for spec in specs:
            if any(_paragraphs(spec) == _paragraphs(x) for x in there):
                continue  # held once, then made as the document of one
            parts, _headed = sections(spec, items)
            if holds_several(spec, items, n, request)[0] != SURE and not (len(parts) == n and s.data.get("one_each")):
                if not s.ok and spec.get("title") and len(Section("", [{"text": t} for _s, t in _paragraphs(spec)]).text) >= ENOUGH:
                    about = _about(Section(str(spec["title"]), [{"text": t} for _s, t in _paragraphs(spec)]), items)
                    if about is not None:  # one item's own document, that Word did not make
                        by_item[about] = {k: spec[k] for k in ("title", "paragraphs", "text") if spec.get(k)}
                continue
            free = [i for i in range(len(items)) if i not in {p.item for p in parts}]
            if len(parts) == len(items) and len(free) == sum(1 for p in parts if p.item is None):
                for p in parts:  # as many parts as items: the ones nothing names are the ones left, in order
                    if p.item is None:
                        p.item = free.pop(0)
            whole = [p for p in parts if len(p.text) >= ENOUGH]
            for p in whole:
                doc = {"title": (p.title or (items[p.item].name if p.item is not None else ""))[:200], "paragraphs": list(p.paragraphs)}
                if p.item is None:
                    continue
                url = items[p.item].url
                if url and not any(key(url) in q["text"].casefold() for q in p.paragraphs):
                    doc["paragraphs"].append({"style": "Normal", "text": url})
                by_item[p.item] = doc
            if not items and len(whole) == n:
                plain = [{"title": p.title[:200], "paragraphs": list(p.paragraphs)} for p in whole if p.title]
    return by_item, plain


def _folder(steps: list[Any], docs: list[Made]) -> str:
    """Where this job's documents go: beside the ones it made, else where its own calls put them. The user's words, which
    ``save_place`` knows, come first in any case."""
    for doc in docs:
        parent = str(PureWindowsPath(doc.path).parent)
        if parent not in (".", ""):
            return parent
    for s in reversed(steps):
        if str(s.args.get("folder") or "").strip():
            return str(s.args["folder"]).strip()
        if s.name == "office.word_new" and PureWindowsPath(str(s.args.get("path") or "")).suffix:
            parent = str(PureWindowsPath(str(s.args["path"])).parent)
            if parent != ".":
                return parent
    return ""


_LANGUAGES = {"ar": r"arabic|arabe|arabisch|بالعربي\w*", "en": r"english|ingles|anglais|engels|بالانجليزي\w*",
              "es": r"spanish|espanol|espagnol|spaans|بالاسباني\w*", "fr": r"french|frances|francais|frans|بالفرنسي\w*",
              "nl": r"dutch|holandes|neerlandes|neerlandais|nederlands|بالهولندي\w*"}
_COMMON = {"es": "el la los las de una un cada en y para haz pon toma abre resumen noticias", "fr": "le les des une un chaque dans et pour fais mets prends "
           "ouvre du sur", "nl": "de het een elk van en voor maak zet pak open op mijn", "en": "the of and each in a an for take open make my them on"}


def language(request: str, docs: Iterable[Made] = ()) -> str:
    """The language the missing summaries are written in: the one asked for (the last one named), the one the others are in, the
    user's own."""
    folded = fold(request)
    named = {m.start(): code for code, names in _LANGUAGES.items()
             for m in re.finditer(rf"(?<!\w)(?:(?:in|en|into|to|al|au|het) (?:{names})|(?=بال)(?:{names}))(?!\w)", folded)}
    if named:
        return named[max(named)]
    written = " ".join(t for d in docs if d.spec for _s, t in _paragraphs(d.spec))
    for text in (written, folded):
        if len(re.findall(r"[\u0600-\u06ff]", text)) * 2 > len(re.findall(r"\w", text)) > 0:
            return "ar"
    seen = folded.split()
    score = {code: sum(seen.count(w) for w in common.split()) for code, common in _COMMON.items()}
    best = max(score, key=lambda c: score[c])
    return best if score[best] > 1 and sorted(score.values())[-2] < score[best] else ""


Call = tuple[str, dict[str, Any]]


def _cut(xs: list, size: int = PER_CALL) -> list[list]:
    return [xs[i:i + size] for i in range(0, len(xs), size)]


def documents_todo(steps: list[Any], n: int, request: str, exists: Callable[[str], bool]) -> list[Call]:
    """The calls that make the documents still missing of ``n``; [] when nothing here knows what goes in them."""
    known = known_items(steps)
    items = known.of(n)
    docs = [d for d in made(steps, items, n, request) if not re.match(r"^(?:[A-Za-z]:|\\\\)", d.path) or exists(d.path)]
    own = [d for d in docs if not d.several]
    need = n - len(own)
    if need <= 0:
        return []
    by_item, plain = _texts(steps, items, n, request)
    folder = _folder(steps, docs)
    where = {"folder": folder} if folder else {}
    if not items:
        have = {fold(d.title) for d in own}
        left = [d for d in plain if fold(d["title"]) not in have][:need]
        return [("office.word_many", {"documents": part, **where}) for part in _cut(left)]
    has = {d.item for d in own}
    gone = [i for i in range(len(items)) if i not in has][:need]
    calls: list[Call] = [("office.word_many", {"documents": part, **where}) for part in _cut([by_item[i] for i in gone if i in by_item])]
    # A summary is what that skill writes: pages the user wants translated or copied stay with the worker.
    pages = [items[i] for i in gone if i not in by_item and items[i].url.startswith("http")] if counted.summarised(request) else []
    for part in _cut(pages):
        code = language(request, own)
        calls.append((NAME, {"urls": [x.url for x in part], "titles": [x.name for x in part], "count": len(part), "open_tabs": False, **where,
                             **({"language": code} if code else {})}))
    return calls


def why_missing(steps: list[Any], items: list[Item], own: list[Made], short: int) -> list[str]:
    """Which ones are missing, each with its reason where one is known: the page that could not be read, or what Word said."""
    said = next((str(s.out.get("error") or "") for s in reversed(steps) if s.name in WRITES and not s.ok and not s.data.get("one_each")
                 and s.out.get("status") not in ("asking", "invalid")), "")
    if items:
        has = {d.item for d in own}
        gone = [x for i, x in enumerate(items) if i not in has][:short]
        few = [f"only {len(items)} were found"] if len(items) < len(own) + short and len(gone) < short else []
        return [x.name + (f" ({(x.why or said).rstrip('.')})" if x.why or said else "") for x in gone] + few
    last = next((s for s in reversed(steps) if s.name == NAME and s.data.get("missing")), None)
    rows = [x for x in (last.data.get("not_read") or [] if last is not None else []) if isinstance(x, dict)]
    return [str(x.get("headline") or "") + (f" ({x['why']})" if x.get("why") else "") for x in rows]


def tabs_todo(steps: list[Any], n: int, opened: Iterable[str]) -> list[Call]:
    """The items of ``n`` that no tab was opened for."""
    have = {key(u) for u in opened}
    left = [x.url for x in known_items(steps).of(n) if x.url.startswith("http") and key(x.url) not in have]
    return [("web.open", {"urls": left[: n - len(have)]})] if left and n > len(have) else []


def known_items(steps: Iterable[Any]) -> Items:
    out = Items()
    for s in steps:
        out.note(s.name, s.data)
    return out
