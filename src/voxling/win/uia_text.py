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
from typing import Any

from voxling.core.mail_markup import BLANK, BULLET, HEADING, NUMBER, PARA, Block, flat

from .uia import UIAElements

log = logging.getLogger("voxling.uia")

_TEXT, _LINK, _LIST, _ITEM, _IMAGE = 50020, 50005, 50008, 50007, 50006
_TABLE, _TYPE, _BELOW = 50036, 30003, 4  # a table; the ControlType property; TreeScope_Descendants
_START, _END = 0, 1  # TextPatternRangeEndpoint
_PARAGRAPH = 4  # TextUnit
MAX_NODES = 4000  # of one body
MAX_LINES = 400
SCROLLS = 12  # steps to bring lines out of view into it
SCROLL_WAIT_S = 0.15  # the page moving
_MARKER = re.compile(r"^\s*(?:[•◦▪■○●‣⁃·\-]|[\w٠-٩]{1,6}[.)])\s*$")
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


def lines(uia: UIAElements, element: Any) -> list[Block] | None:
    """The body's lines (``mail_markup.Block`` with plain words), or None when they cannot be read."""
    return _run(uia, element, _lines, 6.0)


def _lines(ctx: Any, box: Any) -> list[Block]:
    walker = ctx.auto.RawViewWalker
    out: list[Block] = []
    words: list[str] = []
    seen = 0

    def end(kind: str, level: int, number: int, broken: bool = False) -> None:
        text = "".join(words)
        words.clear()
        if flat(text):
            out.append(Block(kind, " ".join(text.split()), level, number))
        elif broken or "\u00a0" in text:
            out.append(Block(BLANK))

    def children(node: Any) -> Any:
        child = walker.GetFirstChildElement(node)
        while child:
            yield child
            child = walker.GetNextSiblingElement(child)

    def marker(item: Any) -> str:
        """The bullet or number the page draws before a list point; it is no part of the text."""
        first = walker.GetFirstChildElement(item)
        name = str(first.CurrentName or "") if first and int(first.CurrentControlType) == _TEXT else ""
        return name if _MARKER.match(name) and "readonly=true" in str(first.CurrentAriaProperties or "") else ""

    def visit(node: Any, kind: str, level: int, number: int, depth: int, skip: int = 0) -> None:
        nonlocal seen
        for i, child in enumerate(children(node)):
            if i < skip:
                continue
            seen += 1
            if seen > MAX_NODES:
                raise RuntimeError("too many parts")
            what = int(child.CurrentControlType)
            role = str(child.CurrentAriaRole or "").lower()
            if role == "heading":
                end(kind, level, number)
                found = _LEVEL.search(str(child.CurrentAriaProperties or ""))
                visit(child, HEADING, min(3, int(found[1])) if found else 2, 0, depth)
                end(HEADING, min(3, int(found[1])) if found else 2, 0)
            elif what == _TEXT:
                for k, part in enumerate(str(child.CurrentName or "").split("\n")):
                    if k:
                        end(kind, level, number, True)
                    words.append(part)
            elif what == _LINK:
                visit(child, kind, level, number, depth)
            elif what == _LIST:
                end(kind, level, number)
                count = 0
                for item in children(child):
                    if int(item.CurrentControlType) == _ITEM:
                        count += 1
                        drawn = marker(item)
                        point = NUMBER if any(ch.isalnum() for ch in drawn) else BULLET
                        visit(item, point, depth, count, depth + 1, 1 if drawn else 0)
                        end(point, depth, count)
                    else:
                        visit(item, kind, level, number, depth + 1)
            elif what != _IMAGE:
                end(kind, level, number)
                visit(child, kind, level, number, depth)
                end(kind, level, number)

    visit(box, PARA, 0, 0, 0)
    end(PARA, 0, 0)
    return out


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
