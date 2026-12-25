"""The text of an open email's body, read as a page shows it: line by line, with its headings and lists.

``win.uia`` reads a field as one string. For a web page's rich text box that string joins the paragraphs, and Chromium
gives a right-to-left line that holds numbers back with its parts in another order (22 Dec 2026: "5,910 نقطة" came
back beside the wrong words). Pasting such a string back broke an email. The parts the page itself draws (headings,
paragraphs, list points, links, pieces of text) each say their own words in the right order, so the body is read from
them here. ``sides`` says on which side of the box each line sits, from where the lines are drawn.

Everything goes through the UI Automation thread of the ``UIAElements`` that found the element. Reading changes
nothing, except that ``sides`` scrolls a long body to see all of it, and back to its start."""
from __future__ import annotations

import logging
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from voxling.core.mail_html import tail_marked
from voxling.core.mail_markup import BLANK, BULLET, HEADING, NUMBER, PARA, Block, flat

from .uia import UIAElements

log = logging.getLogger("voxling.uia")

_TEXT, _LINK, _LIST, _ITEM, _IMAGE = 50020, 50005, 50008, 50007, 50006
_TABLE, _TYPE, _BELOW = 50036, 30003, 4  # a table; the ControlType property; TreeScope_Descendants
_NAME, _ROLE, _ARIA = 30005, 30101, 30102  # the Name, AriaRole and AriaProperties properties
# AutomationId, ClassName and LocalizedControlType. Chrome gives a part's HTML id and class as the first two (measured
# on 24 Dec 2026), which is how a signature and a quoted message are told from the text of an email; a <blockquote>
# is a group like any other but for the third, which the browser writes in its own language.
_ID, _CLASS, _LOCAL = 30011, 30012, 30004
_SEPARATOR = 50038
_WHOLE = 7  # TreeScope: the element, its children and everything under them
_START, _END = 0, 1  # TextPatternRangeEndpoint
_PARAGRAPH = 4  # TextUnit
MAX_NODES = 4000  # of one body
MAX_LINES = 400
SCROLLS = 12  # steps to bring lines out of view into it
SCROLL_WAIT_S = 0.15  # the page moving
# A list point's bullet, or its number: "1. " in a left-to-right list, ". 1" in a right-to-left one (Chrome and Edge).
_MARKER = re.compile(r"^\s*(?:[•◦▪■○●‣⁃·\-–*]|[\w٠-٩۰-۹]{1,6}\s*[.)]|[.)]\s*[\w٠-٩۰-۹]{1,6})\s*$")
MARKER_MAX = 8  # characters of a marker the page draws in another form
_WEIGHT = 40007  # the font weight of a piece of text (a text attribute)
_LEVEL = re.compile(r"\blevel=(\d+)")


def _run(uia: UIAElements, element: Any, work: Any, seconds: float) -> Any:
    ref = getattr(element, "ref", None)
    if ref is None or getattr(ref, "secure", False) or not hasattr(ref, "el"):
        return None
    try:
        return uia._submit(lambda ctx: work(ctx, ref.el), seconds)
    except Exception as exc:  # noqa: BLE001 - the page changed or closed meanwhile: "cannot read"
        log.info("reading a body's lines failed: %s", type(exc).__name__)
        return None


@dataclass
class Read:
    """A body as it was read. ``runs``: for each line, its pieces ``(words, link address, bold)`` (only when read with
    ``rich``). ``breaks``: why headings or list points came in more than one line, counted: "br" (a line break inside
    one), "block" (a block inside one), with "h:" before it for a heading."""
    lines: list[Block]
    runs: list[list[tuple[str, str, bool]]] = field(default_factory=list)
    breaks: dict[str, int] = field(default_factory=dict)
    # What the body holds that its lines do not tell, counted: "picture", "table", "rule" (a line across), "quote"
    # (a quoted message or an indented quotation). A body made again from ``lines`` would be without them.
    other: dict[str, int] = field(default_factory=dict)
    tail: int | None = None  # the line the signature or the quoted message starts at, where the page marks it


def lines(uia: UIAElements, element: Any) -> list[Block] | None:
    """The body's lines (``mail_markup.Block`` with plain words), or None when they cannot be read."""
    got = read(uia, element)
    return None if got is None else got.lines


def read(uia: UIAElements, element: Any, rich: bool = False) -> Read | None:
    """The body's lines and how they were read; with ``rich`` also each line's links and bold words (slower: two more
    questions to the page for every piece of text). None when it cannot be read."""
    return _run(uia, element, lambda ctx, box: _read(ctx, box, rich), 12.0 if rich else 6.0)


def _lines(ctx: Any, box: Any) -> list[Block]:
    return _read(ctx, box).lines


def _whole(ctx: Any, box: Any) -> Any:
    """``box`` with every part under it and what the reader asks of each, fetched from the page in one call. Asked one
    by one (a call to the browser for each kind, name and child of each part) a body of 37 lines took 1.1 s to read,
    and a paste is read back at least twice (measured in Chrome on 24 Dec 2026). None when the page does not give it."""
    try:
        want = ctx.auto.CreateCacheRequest()
        for prop in (_TYPE, _NAME, _ROLE, _ARIA, _ID, _CLASS, _LOCAL):
            want.AddProperty(prop)
        want.TreeScope = _WHOLE
        want.TreeFilter = ctx.auto.RawViewCondition
        got = box.BuildUpdatedCache(want)
        int(got.CachedControlType)
        return got
    except Exception:  # noqa: BLE001 - then part by part
        return None


def _read(ctx: Any, box: Any, rich: bool = False) -> Read:
    whole = _whole(ctx, box)
    if whole is not None:
        try:
            return _walk(ctx, whole, rich, True)
        except RuntimeError:
            raise
        except Exception as exc:  # noqa: BLE001 - then part by part
            log.info("a body could not be read in one call: %s", type(exc).__name__)
    return _walk(ctx, box, rich, False)


def _walk(ctx: Any, box: Any, rich: bool, cached: bool) -> Read:
    """The lines under ``box``. ``cached``: ``box`` came from ``_whole`` and says everything without asking the page."""
    walker = None if cached else ctx.auto.RawViewWalker
    out: list[Block] = []
    runs: list[list[tuple[str, str, bool]]] = []
    breaks: Counter = Counter()
    words: list[tuple[str, str, bool]] = []
    causes: list[str] = []  # of the lines ended inside the heading or list point being read
    other: Counter = Counter()
    tail: list[int] = []  # the line the signature or the quoted message starts at
    seen = 0
    points = 0  # list points so far
    pattern = None
    if rich:
        try:
            pattern = ctx.pattern(box, "Text")
        except Exception:  # noqa: BLE001 - then bold is not told
            pattern = None

    def end(kind: str, level: int, number: int, broken: bool = False, item: int = 0) -> bool:
        text = "".join(w for w, _href, _bold in words)
        pieces = list(words)
        words.clear()
        if flat(text):
            out.append(Block(kind, " ".join(text.split()), level, number, item))
            runs.append(pieces)
            return True
        if broken or "\u00a0" in text:
            out.append(Block(BLANK))
            runs.append([])
        return False

    def children(node: Any) -> Any:
        if cached:
            kids = node.GetCachedChildren()
            for i in range(int(kids.Length) if kids else 0):
                yield kids.GetElement(i)
            return
        child = walker.GetFirstChildElement(node)
        while child:
            yield child
            child = walker.GetNextSiblingElement(child)

    def first_of(node: Any) -> Any:
        return next(iter(children(node)), None)

    def kind_of(node: Any) -> int:
        return int(node.CachedControlType if cached else node.CurrentControlType)

    def name_of(node: Any) -> str:
        return str((node.CachedName if cached else node.CurrentName) or "")

    def role_of(node: Any) -> str:
        return str((node.CachedAriaRole if cached else node.CurrentAriaRole) or "").lower()

    def aria_of(node: Any) -> str:
        return str((node.CachedAriaProperties if cached else node.CurrentAriaProperties) or "")

    def marked(node: Any) -> str:
        """"quote", "signature" or "": what the page marks this part as (``mail_html.tail_marked``)."""
        try:
            if cached:
                ident, name, local = node.CachedAutomationId, node.CachedClassName, node.CachedLocalizedControlType
            else:
                ident, name, local = node.CurrentAutomationId, node.CurrentClassName, node.CurrentLocalizedControlType
        except Exception:  # noqa: BLE001 - a page that does not tell: text like any other
            return ""
        found = tail_marked(str(name or ""), str(ident or ""))
        return found or ("quotation" if str(local or "").strip().lower() == "blockquote" else "")

    def marker(item: Any) -> str:
        """The bullet or number the page draws before a list point; it is no part of the text. The page marks it as
        not editable. A right-to-left list tells its numbers the other way round (". 1")."""
        first = first_of(item)
        if not first or kind_of(first) != _TEXT:
            return ""
        name = name_of(first)
        if not name.strip() or "readonly=true" not in aria_of(first):
            return ""
        return name if _MARKER.match(name) or len(name.strip()) <= MARKER_MAX else ""

    def heavy(leaf: Any) -> bool:
        if pattern is None:
            return False
        try:
            return int(pattern.RangeFromChild(leaf).GetAttributeValue(_WEIGHT) or 0) >= 600
        except Exception:  # noqa: BLE001 - mixed, or the page does not tell
            return False

    def address(link: Any) -> str:
        try:
            value = ctx.pattern(link, "Value")
            return str(value.CurrentValue or "") if value is not None else ""
        except Exception:  # noqa: BLE001
            return ""

    def parts(before: int, kind: str, level: int, lead: str = "") -> None:
        """Count a heading or list point that came as more than one line, by why."""
        extra = sum(1 for b in out[before:] if b.kind == kind and b.level == level) - 1
        if extra > 0:
            breaks[lead + (causes[0] if causes else "block")] += extra
        causes.clear()

    def visit(node: Any, kind: str, level: int, number: int, depth: int, skip: int = 0, href: str = "",
              bold: bool = False, point: int = 0) -> None:
        nonlocal seen, points
        for i, child in enumerate(children(node)):
            if i < skip:
                continue
            seen += 1
            if seen > MAX_NODES:
                raise RuntimeError("too many parts")
            what = kind_of(child)
            role = role_of(child)
            if what == _IMAGE:
                other["picture"] += 1
                continue
            if what != _TEXT and what != _LINK:
                mark = marked(child)
                if mark:
                    end(kind, level, number, False, point)
                    if mark != "quotation" and not tail:
                        tail.append(len(out))
                    if mark != "signature":
                        other["quote"] += 1
                if what == _TABLE or role in ("grid", "table"):
                    other["table"] += 1
                elif what == _SEPARATOR or role == "separator":
                    other["rule"] += 1
            if role == "heading":
                end(kind, level, number, False, point)
                found = _LEVEL.search(aria_of(child))
                size = min(3, int(found[1])) if found else 2
                before = len(out)
                causes.clear()
                visit(child, HEADING, size, 0, depth)
                end(HEADING, size, 0)
                parts(before, HEADING, size, "h:")
            elif what == _TEXT and first_of(child) is not None:
                # Words the page marks up (<strong>, <em>, <code>): a text with no name of its own, its words inside it.
                visit(child, kind, level, number, depth, 0, href, bold or role == "strong", point)
            elif what == _TEXT:
                strong = bold or (rich and kind != HEADING and heavy(child))
                for k, part in enumerate(name_of(child).split("\n")):
                    if k and end(kind, level, number, True, point):
                        causes.append("br")
                    words.append((part, href, strong))
            elif what == _LINK:
                visit(child, kind, level, number, depth, 0, address(child) if rich else "", bold, point)
            elif what == _LIST:
                end(kind, level, number, False, point)
                count = 0
                for item in children(child):
                    if kind_of(item) == _ITEM:
                        count += 1
                        points += 1
                        mine = points
                        drawn = marker(item)
                        shape = NUMBER if any(ch.isalnum() for ch in drawn) else BULLET
                        before = len(out)
                        causes.clear()
                        visit(item, shape, depth, count, depth + 1, 1 if drawn else 0, point=mine)
                        end(shape, depth, count, False, mine)
                        parts(before, shape, depth)
                    else:
                        visit(item, kind, level, number, depth + 1, point=point)
            else:
                if end(kind, level, number, False, point):
                    causes.append("block")
                visit(child, kind, level, number, depth, point=point)
                end(kind, level, number, False, point)

    visit(box, PARA, 0, 0, 0)
    end(PARA, 0, 0)
    return Read(out, runs if rich else [], dict(breaks), dict(other), tail[0] if tail else None)


def select(uia: UIAElements, element: Any, what: str = "all") -> bool:
    """Select the body's text, or put the caret at its "start" or "end" (no keyboard, no pointer)."""
    def work(ctx: Any, box: Any) -> bool:
        text = ctx.pattern(box, "Text")
        if text is None:
            return False
        try:
            box.SetFocus()
        except (ctx.COMError, OSError):
            pass
        span = text.DocumentRange
        if what == "start":
            span.MoveEndpointByRange(_END, span, _START)
        elif what == "end":
            span.MoveEndpointByRange(_START, span, _END)
        span.Select()
        return True

    return bool(_run(uia, element, work, 3.0))


def all_selected(uia: UIAElements, element: Any) -> bool:
    """The selection covers the whole body (a list's first marker, which no page selects, may be missing)."""
    def work(ctx: Any, box: Any) -> bool:
        text = ctx.pattern(box, "Text")
        if text is None:
            return False
        whole = flat(text.DocumentRange.GetText(200000))
        spans = text.GetSelection()
        if not spans or not int(spans.Length):
            return False
        got = flat(spans.GetElement(0).GetText(200000))
        return bool(got) and whole.endswith(got) and len(whole) - len(got) <= 4

    return bool(_run(uia, element, work, 3.0))


def side_of(left: float, right: float, pieces: list[tuple[float, float, float, float]]) -> str:
    """The side of the box (from ``left`` to ``right``) that a paragraph's lines sit on, from the places
    ``(x, y, width, height)`` of its pieces: "rtl", "ltr", "mixed"; "" when they fill the box or are centred in it, and
    nothing can be told."""
    width = right - left
    rows: list[list[float]] = []  # [middle, height, from, to] of each line
    for x, y, w, h in pieces:
        for row in rows:
            if abs(row[0] - (y + h / 2)) < max(2.0, min(row[1], h) / 2):
                row[2], row[3] = min(row[2], x), max(row[3], x + w)
                break
        else:
            rows.append([y + h / 2, h, x, x + w])
    seen: set[str] = set()
    for _middle, _height, start, end in rows:
        before, after = start - left, right - end
        if width > 0 and end - start <= width * 0.85 and abs(before - after) > max(6.0, width * 0.02):
            seen.add("rtl" if after < before else "ltr")
    return seen.pop() if len(seen) == 1 else "mixed" if seen else ""


def sides(uia: UIAElements, element: Any) -> list[tuple[str, str]] | None:
    """``(words, side)`` of each paragraph (``side_of``); "" also for one that could not be seen, and for the cells of a
    table, whose place says nothing. The words come in the order Chromium gives them."""
    return _run(uia, element, _sides, 8.0)


def _sides(ctx: Any, box: Any) -> list[tuple[str, str]]:
    text = ctx.pattern(box, "Text")
    if text is None:
        return []
    whole = text.DocumentRange
    spot = whole.Clone()
    spot.MoveEndpointByRange(_END, spot, _START)
    spans: list[Any] = []
    for _ in range(MAX_LINES):
        span = spot.Clone()
        span.ExpandToEnclosingUnit(_PARAGRAPH)
        if span.CompareEndpoints(_START, whole, _END) >= 0:
            break
        if span.CompareEndpoints(_END, whole, _END) > 0:  # the last one runs on into what the page has under the body
            span.MoveEndpointByRange(_END, whole, _END)
        spans.append(span)
        if not spot.Move(_PARAGRAPH, 1):
            break

    def side(span: Any) -> str:
        r = box.CurrentBoundingRectangle
        got = list(span.GetBoundingRectangles() or ())
        # A line end is a rectangle one pixel wide, and so is a line that is out of view, at a place of its own.
        found = [tuple(got[i:i + 4]) for i in range(0, len(got) - 3, 4) if got[i + 2] > 2]
        return side_of(float(r.left), float(r.right), found) or ("-" if found else "")

    tables = box.FindAll(_BELOW, ctx.auto.CreatePropertyCondition(_TYPE, _TABLE))
    cells = [text.RangeFromChild(tables.GetElement(i)) for i in range(int(tables.Length) if tables else 0)]

    def in_table(span: Any) -> bool:
        return any(span.CompareEndpoints(_START, c, _START) >= 0 > span.CompareEndpoints(_START, c, _END) for c in cells)

    out = [[" ".join(str(s.GetText(400) or "").split()), "-" if in_table(s) else side(s)] for s in spans]
    moved = 0
    for i, span in enumerate(spans):  # lines out of view: bring them into it
        if out[i][1] or not flat(out[i][0]) or moved >= SCROLLS or not _scroll(ctx, span):
            continue
        moved += 1
        for k in range(i, len(spans)):
            out[k][1] = out[k][1] or side(spans[k])
    if moved:
        _scroll(ctx, spans[0])
    return [(words, where.strip("-")) for words, where in out if flat(words)]


def _scroll(ctx: Any, span: Any) -> bool:
    try:
        span.ScrollIntoView(True)
    except (ctx.COMError, OSError):  # a line the page cannot scroll to
        return False
    time.sleep(SCROLL_WAIT_S)
    return True
