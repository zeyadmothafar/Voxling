"""The HTML of an email body that is already open, changed piece by piece.

What a browser puts on the clipboard for a selected body is read into a small tree (``read``). Then it can be turned
right to left (``turn``), translated (``pieces``: each line's text with its bold and links as numbered marks, put back
where it was) and written again (``write``), with its headings, lists, links, pictures and tables as they were.
``split_tail`` parts the text from what follows it and must stay as it is: the signature, and the message a reply
quotes. ``blocks`` gives the same blocks as ``mail_markup``, to compare with what the page shows afterwards.

Nothing here runs scripts, loads anything or touches Windows."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser
from typing import Iterator, Union

from .mail_markup import BLANK, BULLET, HEADING, NUMBER, PARA, Block, flat

VOID = frozenset({"br", "img", "hr", "wbr", "col", "input", "area", "source"})
DROPPED = frozenset({"script", "style", "title", "template", "noscript", "iframe", "object", "embed", "form"})
GONE = frozenset({"meta", "link", "base", "input"})  # empty ones, left out
BLOCKS = frozenset({"address", "article", "aside", "blockquote", "center", "dd", "div", "dl", "dt", "figure", "footer",
                    "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre", "section",
                    "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul"})
_TURNED = BLOCKS - {"tbody", "thead", "tfoot", "tr", "hr"}
# What a browser writes on every copied block without anyone having asked for it.
_NOISE = re.compile(r"^(?:font-variant.*|orphans|widows|-webkit-.*|caret-color|text-decoration-(?:thickness|style|color)|"
                    r"font-size-adjust|font-kerning|font-optical-sizing|font-(?:feature|variation)-settings|font-stretch|"
                    r"direction|unicode-bidi)$")
_NORMAL = {"letter-spacing": "normal", "text-indent": "0px", "text-transform": "none", "word-spacing": "0px",
           "white-space": "normal", "text-align": "start", "font-style": "normal", "font-weight": "400",
           "float": "none", "display": "inline !important"}
_SAFE_LINK = re.compile(r"^(?:https?:|mailto:|tel:|cid:|data:image/|#|//)", re.I)


@dataclass
class Node:
    tag: str = ""  # "" for the whole body
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[Union["Node", str]] = field(default_factory=list)

    def walk(self) -> Iterator["Node"]:
        for c in self.children:
            if isinstance(c, Node):
                yield c
                yield from c.walk()

    def text(self) -> str:
        return "".join("\n" if isinstance(c, Node) and c.tag == "br" else c.text() if isinstance(c, Node) else c
                       for c in self.children)


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node()
        self.open = [self.root]
        self.skipping = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.skipping or tag in GONE or tag in ("html", "body", "head"):
            return
        if tag in DROPPED:
            self.skipping = tag
            return
        node = Node(tag, _attributes(tag, attrs))
        self.open[-1].children.append(node)
        if tag not in VOID:
            self.open.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self.skipping:
            if tag == self.skipping:
                self.skipping = ""
            return
        for i in range(len(self.open) - 1, 0, -1):
            if self.open[i].tag == tag:
                del self.open[i:]
                return

    def handle_data(self, data: str) -> None:
        if not self.skipping and data:
            self.open[-1].children.append(data)


def _attributes(tag: str, attrs: list[tuple[str, str | None]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, value in attrs:
        value = str(value or "")
        if name.startswith("on") or name in ("srcset", "contenteditable", "tabindex"):
            continue
        if name in ("href", "src") and not _SAFE_LINK.match(value.strip()):
            continue
        if name == "style":
            value = _style(value)
            if not value:
                continue
        out[name] = value
    return out


def _style(value: str) -> str:
    keep = []
    for part in value.split(";"):
        name, colon, what = part.partition(":")
        name, what = name.strip().lower(), what.strip()
        if colon and what and not _NOISE.match(name) and _NORMAL.get(name) != what.lower() \
                and not (name.startswith("text-decoration") and what == "initial"):
            keep.append(f"{name}: {what}")
    return "; ".join(keep)


def fragment(clipboard_html: str) -> str:
    """The copied part of the Windows "HTML Format" text."""
    text = str(clipboard_html or "").split("\0", 1)[0]
    m = re.search(r"<!--\s*StartFragment\s*-->(.*)<!--\s*EndFragment\s*-->", text, re.S)
    return m[1] if m else text[max(0, text.find("<")):]


def read(html: str) -> Node:
    reader = _Reader()
    reader.feed(html)
    reader.close()
    return reader.root


def write(node: Node | list) -> str:
    out = []
    for c in node.children if isinstance(node, Node) else node:
        if isinstance(c, str):
            out.append(escape(c, quote=False).replace("\u00a0", "&nbsp;"))
            continue
        attrs = "".join(f' {name}="{escape(value)}"' for name, value in c.attrs.items())
        out.append(f"<{c.tag}{attrs}>" + ("" if c.tag in VOID else f"{write(c)}</{c.tag}>"))
    return "".join(out)


# --------------------------------------------------------------------------- the signature and a quoted message

_TAIL_CLASS = re.compile(r"\b(?:gmail_signature|gmail_signature_prefix|gmail_quote|gmail_quote_container|gmail_attr|"
                         r"gmail_extra|moz-signature|moz-cite-prefix)\b")
_TAIL_ID = re.compile(r"^(?:x_)*(?:signature|appendonsend|divrplyfwdmsg|ms-outlook-mobile-signature)$", re.I)


_QUOTE_CLASS = re.compile(r"\b(?:gmail_quote|gmail_quote_container|gmail_attr|gmail_extra|moz-cite-prefix)\b")
_QUOTE_ID = re.compile(r"^(?:x_)*(?:appendonsend|divrplyfwdmsg)$", re.I)


def _starts_tail(node: Node) -> bool:
    return bool(_TAIL_CLASS.search(node.attrs.get("class", "")) or _TAIL_ID.match(node.attrs.get("id", ""))
                or node.attrs.get("data-smartmail") == "gmail_signature"
                or (node.tag == "blockquote" and node.attrs.get("type") == "cite"))


def tail_marked(css_class: str, ident: str) -> str:
    """What a part of a mail page is by the class and id its page gives it, for a reader that sees the page and not
    its HTML (``win.uia_text``): "quote" (a quoted message), "signature", or "" (text of the email). The same marks
    as ``split_tail`` cuts at."""
    if _QUOTE_CLASS.search(css_class or "") or _QUOTE_ID.match(ident or ""):
        return "quote"
    return "signature" if _TAIL_CLASS.search(css_class or "") or _TAIL_ID.match(ident or "") else ""


def split_tail(root: Node) -> tuple[Node, Node]:
    """``(the text, what follows it)``: from the signature or the quoted message on, with the "-- " line and the empty
    lines right before it."""
    head, tail = Node(root.tag, dict(root.attrs)), Node(root.tag, dict(root.attrs))
    for i, c in enumerate(root.children):
        if isinstance(c, str):
            continue
        if _starts_tail(c):
            cut = i
        elif any(_starts_tail(n) for n in c.walk()):
            inner_head, inner_tail = split_tail(c)
            head.children = root.children[:i] + ([inner_head] if inner_head.children else [])
            tail.children = [inner_tail] + root.children[i + 1:]
            return head, tail
        else:
            continue
        while cut and _empty(root.children[cut - 1]):
            cut -= 1
        head.children, tail.children = root.children[:cut], root.children[cut:]
        return head, tail
    head.children = list(root.children)
    return head, tail


def _empty(c: Node | str) -> bool:
    if isinstance(c, str):
        return c.strip() in ("", "--")
    return c.text().strip() in ("", "--") and not any(n.tag in ("img", "table", "hr") for n in [c, *c.walk()])


# --------------------------------------------------------------------------- lines and blocks


def _inline(c: Node | str) -> bool:
    return isinstance(c, str) or (c.tag not in BLOCKS and not any(n.tag in BLOCKS for n in c.walk()))


def _runs(node: Node) -> Iterator[tuple[Node, int, int]]:
    """``(parent, from, to)`` of each run of children that makes one line of text, in reading order. A ``<br>`` ends
    a line and belongs to none."""
    start = None
    for i, c in enumerate(node.children):
        if _inline(c) and not (isinstance(c, Node) and c.tag == "br"):
            start = i if start is None else start
            continue
        if start is not None:
            yield node, start, i
            start = None
        if isinstance(c, Node) and c.tag != "br":
            yield from _runs(c)
    if start is not None:
        yield node, start, len(node.children)


def blocks(root: Node) -> list[Block]:
    """The body's lines as the page shows them: headings, list points, paragraphs and blank lines, plain words."""
    out: list[Block] = []
    points = [0]  # list points so far: each line says which one it is part of (``Block.item``)

    def line(words: str, kind: str, level: int, number: int, item: int) -> None:
        if flat(words):
            out.append(Block(kind, " ".join(words.split()), level, number, item))

    def visit(node: Node, kind: str, level: int, depth: int, number: int, item: int = 0) -> None:
        words: list[str] = []

        def end(broken: bool) -> None:
            text = "".join(words)
            words.clear()
            for part in text.split("\n"):  # a <br> inside bold or a link ends a line too
                line(part, kind, level, number, item)
            if not flat(text) and (broken or "\u00a0" in text):
                out.append(Block(BLANK))

        for c in node.children:
            if isinstance(c, str):
                words.append(c)
            elif c.tag == "br":
                end(True)
            elif _inline(c):
                words.append(c.text())
            else:
                end(False)
                if c.tag in ("ul", "ol"):
                    count = 0
                    for item in c.children:
                        if isinstance(item, Node) and item.tag == "li":
                            count += 1
                            points[0] += 1
                            visit(item, BULLET if c.tag == "ul" else NUMBER, depth, depth + 1, count, points[0])
                        elif isinstance(item, Node):  # a list right inside a list
                            visit(Node("", {}, [item]), kind, level, depth + 1, 0)
                elif re.fullmatch(r"h[1-6]", c.tag):
                    visit(c, HEADING, min(3, int(c.tag[1])), depth, 0)
                else:
                    visit(c, kind, level, depth, number, item)
        end(False)

    visit(root, PARA, 0, 0, 0)
    return out


# --------------------------------------------------------------------------- direction


def turn(root: Node, rtl: bool) -> None:
    """Every block of ``root`` runs right to left (or left to right); lines that sit straight in the body get a
    block of their own. A centred or justified line stays that way."""
    way = "rtl" if rtl else "ltr"

    def visit(node: Node) -> None:
        for c in node.children:
            if isinstance(c, Node):
                if c.attrs.get("align", "").lower() in ("left", "right"):
                    del c.attrs["align"]
                if "style" in c.attrs:
                    style = "; ".join(p for p in c.attrs["style"].split("; ")
                                      if not re.match(r"text-align:\s*(?:left|right|start|end|-webkit-auto)\b", p))
                    if style:
                        c.attrs["style"] = style
                    else:
                        del c.attrs["style"]
                if c.tag in _TURNED:
                    c.attrs["dir"] = way
                else:
                    c.attrs.pop("dir", None)
                visit(c)

    visit(root)
    fresh: list[Node | str] = []
    run: list[Node | str] = []

    def close() -> None:
        if any(not isinstance(c, str) or c.strip() for c in run):
            fresh.append(Node("div", {"dir": way}, list(run)))
        run.clear()

    for c in root.children:
        if isinstance(c, Node) and c.tag == "br":
            run.append(c)
            if len(run) > 1:
                run.pop()  # the line's own end: its block ends it now
            close()
        elif _inline(c):
            run.append(c)
        else:
            close()
            fresh.append(c)
    close()
    root.children = fresh


# --------------------------------------------------------------------------- translating

_MARK = re.compile(r"<(/?)(\d{1,3})(/?)>")


@dataclass
class Piece:
    """One line's text to translate: ``count`` children of ``parent`` from ``start`` on. ``source`` marks its bold,
    links and so on as ``<1>words</1>``. Put the translations in from the last piece to the first: a line can come
    back in more or fewer parts, which moves the ones after it."""
    parent: Node
    start: int
    count: int
    source: str
    shells: list[Node]

    def made(self, translated: str) -> list[Node | str] | None:
        """The translated line; None when its marks came back wrong or it is empty."""
        made = _rebuilt(translated, self.shells)
        return made if made and flat("".join(c if isinstance(c, str) else c.text() for c in made)) else None

    def put(self, made: list[Node | str]) -> None:
        self.parent.children[self.start:self.start + self.count] = made

    def texts(self) -> list["Text"]:
        """The line's own strings, one by one: for a translation whose marks came back wrong."""
        out: list[Text] = []

        def visit(parent: Node, i: int) -> None:
            c = parent.children[i]
            if isinstance(c, str):
                if _has_words(c):
                    out.append(Text(parent, i, c))
            else:
                for k in range(len(c.children)):
                    visit(c, k)

        for i in range(self.start, self.start + self.count):
            visit(self.parent, i)
        return out


@dataclass
class Text:
    parent: Node
    index: int
    source: str

    def put(self, translated: str) -> None:
        core = self.source.strip()
        lead = self.source[:len(self.source) - len(self.source.lstrip())]
        end = self.source[len(lead) + len(core):]
        self.parent.children[self.index] = lead + _MARK.sub("", translated).strip() + end


def _has_words(text: str) -> bool:
    text = re.sub(r"(?:https?://|www\.)\S+|[\w.+'-]+@[\w-]+(?:\.[\w-]+)+", " ", text)
    return any(ch.isalpha() for ch in text)


def pieces(root: Node) -> list[Piece]:
    """The lines with words to translate, in reading order. Addresses, numbers and pictures alone are left as they
    are."""
    out = []
    for parent, a, b in list(_runs(root)):
        shells: list[Node] = []

        def marked(c: Node | str) -> str:
            if isinstance(c, str):
                return re.sub(r"\s+", " ", c)
            shells.append(c)
            n = len(shells)
            if c.tag in VOID:
                return f"<{n}/>"
            return f"<{n}>" + "".join(marked(x) for x in c.children) + f"</{n}>"

        source = "".join(marked(c) for c in parent.children[a:b]).strip()
        if _has_words(_MARK.sub(" ", source)):
            out.append(Piece(parent, a, b - a, source, shells))
    return out


def _rebuilt(text: str, shells: list[Node]) -> list[Node | str] | None:
    """The translated line as nodes; None unless every mark is there once, closed where it was opened."""
    root = Node()
    stack = [(0, root)]
    used: list[int] = []
    at = 0
    for m in _MARK.finditer(text):
        if m.start() > at:
            stack[-1][1].children.append(text[at:m.start()])
        at = m.end()
        n = int(m[2])
        if not 1 <= n <= len(shells):
            return None
        shell = shells[n - 1]
        if m[1]:
            if stack[-1][0] != n:
                return None
            stack.pop()
            continue
        used.append(n)
        node = Node(shell.tag, dict(shell.attrs))
        stack[-1][1].children.append(node)
        if shell.tag not in VOID:
            stack.append((n, node))
    if at < len(text):
        stack[-1][1].children.append(text[at:])
    if len(stack) != 1 or sorted(used) != list(range(1, len(shells) + 1)):
        return None
    return root.children
