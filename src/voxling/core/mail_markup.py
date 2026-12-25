"""An email body as text a model can write, and as the blocks it is made of.

A body is plain text in which light Markdown gives structure:

* ``# ``, ``## `` or ``### `` at the start of a line: a heading;
* ``- `` (also ``* `` or ``• ``): a bullet point, indented by two spaces or more for a point under a point;
* ``1. ``, ``2. `` ... from 1, at least two of them: a numbered list. A lone "22. " stays text, and so do numbered
  lines with paragraphs between them: their numbers are kept as they were written;
* ``**words**``: bold; ``[words](https://...)``: a link;
* an empty line: a blank line. Every other line is a paragraph of its own.

Anything else stays as written. ``parse`` reads it into blocks; ``to_html`` and ``to_text`` write the two forms that go
into an email, ``to_markdown`` writes blocks back as a body; ``compare`` says how the blocks an email shows match the
ones that were meant to be there. No Windows, no browser, no model here."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from html import escape
from typing import Iterable, Sequence

HEADING, PARA, BULLET, NUMBER, BLANK = "h", "p", "ul", "ol", "blank"
LISTS = (BULLET, NUMBER)


@dataclass(frozen=True)
class Block:
    """One line of a body. ``text`` holds ``**bold**`` and ``[links](...)`` when it was written, plain words when it
    was read from a page."""
    kind: str
    text: str = ""
    level: int = 0  # a heading's size (1 to 3), a list point's depth (0 = the outer list)
    number: int = 0  # a numbered point's number
    # Which list point of the page the line is part of, counted through the body (0: the page did not tell). A point
    # with a line break in it is read as two lines with the same ``item``; two points never share one. It says where a
    # line was read, not what it says, so two lines with the same words are equal whatever their ``item``.
    item: int = field(default=0, compare=False)


@dataclass(frozen=True)
class Drawn(Block):
    """A line read from a page, with the HTML of what stands in it (its links and bold words): ``to_html`` writes that
    instead of reading ``text`` as light Markdown."""
    html: str = ""


_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(\S.*?)(?:\s+#+)?\s*$")
_BULLET = re.compile(r"^(\s*)[-*•·▪◦‣]\s+(\S.*)$")
_NUMBER = re.compile(r"^(\s*)(\d{1,3})[.)]\s+(\S.*)$")
_RULE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
_ESCAPED = re.compile(r"\\([\\*#\[\]\-•.)])")
_INLINE = re.compile(r"\*\*(?=\S)(?P<bold>.+?)(?<=\S)\*\*"
                     r"|\[(?P<words>[^\[\]\n]{1,300})\]\((?P<href>(?:https?://|mailto:)[^\s()]*(?:\([^\s()]*\)[^\s()]*)*)\)")
# Marks a page may put in text that a reader cannot see (zero width, direction marks, soft hyphens).
INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")


def _lines(text: str) -> list[str]:
    return str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")


def parse(text: str) -> list[Block]:
    """The blocks of a body, in order. Blank lines at its two ends are left out."""
    out: list[Block] = []
    for raw in _lines(text):
        line = raw.rstrip()
        if not line.strip() or _RULE.match(line):
            out.append(Block(BLANK))
            continue
        m = _HEADING.match(line)
        if m:
            out.append(Block(HEADING, m[2].strip(), min(3, len(m[1]))))
            continue
        m = _BULLET.match(line)
        if m:
            out.append(Block(BULLET, m[2].strip(), _depth(m[1], out)))
            continue
        m = _NUMBER.match(line)
        if m:
            out.append(Block(NUMBER, m[3].strip(), _depth(m[1], out), int(m[2])))
            continue
        if line[0] in " \t" and out and out[-1].kind in LISTS:  # the rest of a point, on a line of its own
            last = out[-1]
            out[-1] = Block(last.kind, f"{last.text} {line.strip()}", last.level, last.number)
            continue
        out.append(Block(PARA, line.strip()))
    out = _real_numbers(_joined_lists(out))
    while out and out[0].kind == BLANK:
        out.pop(0)
    while out and out[-1].kind == BLANK:
        out.pop()
    return out


def _depth(indent: str, before: list[Block]) -> int:
    """How deep a point sits: at most one deeper than the point before it."""
    wide = len(indent.expandtabs(4))
    deepest = before[-1].level + 1 if before and before[-1].kind in LISTS else 0
    return min(3, deepest, wide // 2)


def _joined_lists(blocks: list[Block]) -> list[Block]:
    """Without the blank lines between two points of the same list."""
    out: list[Block] = []
    for i, b in enumerate(blocks):
        if b.kind == BLANK and out and out[-1].kind in LISTS:
            after = next((n for n in blocks[i + 1:] if n.kind != BLANK), None)
            last = out[-1]
            if after is not None and after.kind == last.kind and (
                    after.kind == BULLET or after.level != last.level or after.number == last.number + 1):
                continue
        out.append(b)
    return out


def _real_numbers(blocks: list[Block]) -> list[Block]:
    """Numbered lines that are no list (one alone, or a count that does not start at 1) as the text they were: a
    page numbers a list from 1 by itself, and would show another number than the one written."""
    out = list(blocks)
    i = 0
    while i < len(out):
        if out[i].kind != NUMBER:
            i += 1
            continue
        end = i
        while end < len(out) and out[end].kind in LISTS:
            end += 1
        depth = out[i].level
        run = [k for k in range(i, end) if out[k].kind == NUMBER and out[k].level == depth]
        if len(run) < 2 or [out[k].number for k in run] != list(range(1, len(run) + 1)):
            for k in run:
                out[k] = Block(PARA, f"{out[k].number}. {out[k].text}")
        i = end
    return out


def _pieces(text: str) -> list[tuple[str, str, str]]:
    """``(kind, words, address)`` of a line's parts: kind is "", "bold" or "link"."""
    out: list[tuple[str, str, str]] = []
    at = 0
    for m in _INLINE.finditer(text):
        if m.start() and text[m.start() - 1] == "\\":
            continue
        if m.start() > at:
            out.append(("", text[at:m.start()], ""))
        out.append(("bold", m["bold"], "") if m["bold"] is not None else ("link", m["words"], m["href"]))
        at = m.end()
    if at < len(text):
        out.append(("", text[at:], ""))
    return out


def _unescaped(text: str) -> str:
    return _ESCAPED.sub(r"\1", text)


def inline_html(text: str) -> str:
    out = []
    for kind, words, href in _pieces(text):
        if kind == "bold":
            out.append(f"<b>{inline_html(words)}</b>")
        elif kind == "link":
            out.append(f'<a href="{escape(href)}">{escape(_unescaped(words))}</a>')
        else:
            out.append(escape(_unescaped(words), quote=False))
    return "".join(out)


def plain(text: str, *, links: bool = False) -> str:
    """A line's words without marks; with ``links``, a link's address after its words."""
    out = []
    for kind, words, href in _pieces(text):
        if kind == "bold":
            out.append(plain(words, links=links))
        elif kind == "link":
            words = _unescaped(words)
            out.append(f"{words} ({href})" if links and href.removeprefix("mailto:") != words else words)
        else:
            out.append(_unescaped(words))
    return "".join(out)


def structured(blocks: Iterable[Block]) -> bool:
    """The body holds more than lines of plain text."""
    return any(b.kind in (HEADING, *LISTS) or any(kind for kind, _w, _h in _pieces(b.text)) for b in blocks)


def _tight(blocks: Sequence[Block]) -> list[Block]:
    """Without the blank line beside a heading or a list, which stand apart by themselves in an email."""
    out = []
    for i, b in enumerate(blocks):
        if b.kind == BLANK:
            near = [blocks[k].kind for k in (i - 1, i + 1) if 0 <= k < len(blocks)]
            if any(kind in (HEADING, *LISTS) for kind in near):
                continue
        out.append(b)
    return out


def to_html(blocks: Sequence[Block], rtl: bool, *, word: bool = False) -> str:
    """The body as HTML: each block says its own direction, so it holds in any mail page and any mail program. With
    ``word``, for Outlook on this PC (Word draws its emails): paragraphs without the space Word puts around them."""
    way = ' dir="rtl" style="text-align:right"' if rtl else ' dir="ltr"'
    para, line, empty = ("div", way, "<br>") if not word else (
        "p", f' dir="{"rtl" if rtl else "ltr"}" style="{"text-align:right;" if rtl else ""}margin:0"', "&nbsp;")
    out: list[str] = []
    open_lists: list[str] = []  # the lists still open, outermost first

    def inner(b: Block) -> str:
        return b.html if isinstance(b, Drawn) and b.html else inline_html(b.text)

    def close(keep: int) -> None:
        while len(open_lists) > keep:
            out.append(f"</li></{open_lists.pop()}>")

    for b in _tight(blocks):
        if b.kind in LISTS:
            depth = min(b.level, len(open_lists))
            if len(open_lists) > depth:
                close(depth + 1)
                if open_lists[depth] != b.kind:
                    close(depth)
                else:
                    out.append("</li>")
            if len(open_lists) == depth:
                out.append(f"<{b.kind}{way}>")
                open_lists.append(b.kind)
            out.append(f'<li dir="{"rtl" if rtl else "ltr"}">{inner(b)}')
            continue
        close(0)
        if b.kind == HEADING:
            out.append(f"<h{max(1, b.level)}{way}>{inner(b)}</h{max(1, b.level)}>")
        else:
            out.append(f"<{para}{line}>{inner(b) or empty}</{para}>")
    close(0)
    return "".join(out)


def to_text(blocks: Sequence[Block]) -> str:
    """The body as plain text, for a field that takes no HTML."""
    out = []
    for b in blocks:
        words = plain(b.text, links=True)
        lead = "  " * b.level + ("- " if b.kind == BULLET else f"{b.number}. ") if b.kind in LISTS else ""
        out.append(lead + words)
    return "\n".join(out)


def to_markdown(blocks: Sequence[Block]) -> str:
    """Blocks as a body again (``parse`` of it gives them back). Their text is taken as it is."""
    out: list[str] = []
    for i, b in enumerate(blocks):
        if b.kind == HEADING:
            out.append("#" * max(1, min(3, b.level)) + " " + b.text)
        elif b.kind in LISTS:
            out.append("  " * b.level + ("- " if b.kind == BULLET else f"{b.number}. ") + b.text)
        elif b.kind == BLANK:
            out.append("")
        else:
            out.append(_kept(b.text))
        if b.kind in (HEADING, *LISTS) and i + 1 < len(blocks) and blocks[i + 1].kind not in (BLANK, b.kind, *LISTS):
            out.append("")
    return "\n".join(out)


def _kept(line: str) -> str:
    """A paragraph that only looks like a heading, a point or a rule, marked so that it stays a paragraph."""
    if _HEADING.match(line) or _BULLET.match(line) or _RULE.match(line):
        return "\\" + line.lstrip()
    return line


# --------------------------------------------------------------------------- comparing


def flat(text: object) -> str:
    """Text to compare with: no white space and no invisible marks."""
    return "".join(INVISIBLE.sub("", unicodedata.normalize("NFC", str(text or ""))).split())


OK, LAYOUT, UNCHANGED, DUPLICATE, LEFTOVER, OTHER = "ok", "layout", "unchanged", "duplicate", "leftover", "other"


def _shape(blocks: Iterable[Block], *, written: bool) -> list[tuple[str, str]]:
    out = [(b.kind, flat(plain(b.text) if written else b.text)) for b in blocks if b.kind != BLANK]
    return [(kind, words) for kind, words in out if words]


def _items(blocks: Iterable[Block]) -> list[int]:
    """``Block.item`` of the lines ``_shape`` keeps, in the same order."""
    return [b.item for b in blocks if b.kind != BLANK and flat(b.text)]


def compare(now: Sequence[Block], want: Sequence[Block], before: Sequence[Block] = (),
            keep: Sequence[Block] = (), *, written: bool = True) -> str:
    """How a body reads after a change. ``now``: what the page shows; ``want``: the body as written; ``before``: what
    the page showed; ``keep``: what was to stay after the new body (a signature), as it was read. ``written`` False:
    ``want`` was read from a page too, so it holds plain words.

    "ok": every heading, paragraph and point, in order, once, and nothing else. "layout": every word once and in
    order, but the paragraphs, headings, lists or blank lines came out differently. "unchanged", "duplicate" (the new
    text more than once), "leftover" (the new text with other text), "other" (the new text is not all there)."""
    have, rest = _shape(now, written=False), _shape(keep, written=False)
    wanted = _shape(want, written=written)
    if have == wanted + rest:
        gaps = sum(b.kind == BLANK for b in _tight(want))
        return OK if not gaps or any(b.kind == BLANK for b in now) else LAYOUT
    if have and have == _shape(before, written=False):
        return UNCHANGED
    all_now, all_want = "".join(w for _k, w in have), "".join(w for _k, w in wanted)
    if not all_want or not all_now:
        return UNCHANGED if not all_now and not _shape(before, written=False) else OTHER
    if all_now == all_want + "".join(w for _k, w in rest):
        return LAYOUT
    times = all_now.count(all_want)
    return DUPLICATE if times > 1 else LEFTOVER if times else OTHER


def in_parts(now: Sequence[Block], want: Sequence[Block], keep: Sequence[Block] = (), *,
             written: bool = True) -> dict[str, int] | None:
    """When the page shows every block as written, in order and of its own kind, but some of them as more than one
    line (a line break inside a list point, a heading on two lines): how many headings ("h"), list points ("li") and
    paragraphs ("p") came in parts. None when the body is not there that way. (24 Dec 2026: 30 list points were read
    back as 36, every word in its place, and the email was called not confirmed.)

    The lines of one list point must be one point of the page (``Block.item``): thirty points that the page shows
    as thirty-six points are not the body as written, and neither are two points that it shows inside one. Where
    the page does not tell which point a line is part of, a point in parts is not proven."""
    have, items = _shape(now, written=False), _items(now)
    counted = {"h": 0, "li": 0, "p": 0}
    i = 0
    last_item = 0
    for kind, words in _shape(want, written=written) + _shape(keep, written=False):
        got, parts, start = "", 0, i
        while got != words and i < len(have) and have[i][0] == kind and words.startswith(got + have[i][1]):
            got += have[i][1]
            i += 1
            parts += 1
        if got != words:
            return None
        if kind in LISTS:
            mine = set(items[start:i])
            if parts > 1 and (len(mine) != 1 or 0 in mine):
                return None  # the page shows these lines as several points, or does not tell
            if len(mine) == 1 and 0 not in mine and mine == {last_item}:
                return None  # two points as written are one point of the page
            last_item = next(iter(mine)) if len(mine) == 1 else 0
        else:
            last_item = 0
        if parts > 1:
            counted["h" if kind == HEADING else "li" if kind in LISTS else "p"] += 1
    return counted if i == len(have) else None


def counts(blocks: Iterable[Block]) -> dict[str, int]:
    """How many headings, paragraphs and list points a body has."""
    kinds = [b.kind for b in blocks]
    return {"headings": kinds.count(HEADING), "paragraphs": kinds.count(PARA),
            "list_points": kinds.count(BULLET) + kinds.count(NUMBER)}


def said(blocks: Iterable[Block]) -> str:
    """``6 headings, 12 paragraphs and 9 list points``."""
    names = {"headings": "heading", "paragraphs": "paragraph", "list_points": "list point"}
    parts = [f"{n} {names[k]}{'' if n == 1 else 's'}" for k, n in counts(blocks).items() if n]
    return " and ".join([", ".join(parts[:-1]), parts[-1]] if len(parts) > 1 else parts) or "no text"
