"""An email body read from the page's own parts (``win.uia_text``), on a tree shaped as Chrome's was measured to be
(24 Dec 2026, a local compose page in Chrome, out of sight): a list point is a list item whose first child is the
marker the page draws ("• ", "1. ", and ". 1" in a right-to-left list), ``<strong>``, ``<em>`` and ``<code>`` are
texts with no name of their own and their words inside, a line break is a text named "\\n", a link tells its address
as its value.

Every test runs twice: with a page that gives the whole body in one call (a cache request: what Chrome, Edge and Brave
do), and with one that must be asked part by part."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from voxling.win import uia_text

TEXT, LINK, LIST, ITEM, GROUP = 50020, 50005, 50008, 50007, 50026


class Part:
    def __init__(self, kind, name="", role="description", props="", children=(), weight=400, href="", css="", ident="",
                 local=""):
        self.CurrentControlType, self.CurrentName, self.CurrentAriaRole = kind, name, role
        self.CurrentAriaProperties, self.children, self.weight, self.href = props, list(children), weight, href
        # The HTML class and id of the part, and what the browser calls its kind in its own language.
        self.CurrentClassName, self.CurrentAutomationId, self.CurrentLocalizedControlType = css, ident, local
        self.parent = None
        for c in self.children:
            c.parent = self


class Kept:
    """A part as one cache request gives it: it says everything itself, and nothing more is asked of the page."""

    def __init__(self, part):
        self.CachedControlType, self.CachedName = part.CurrentControlType, part.CurrentName
        self.CachedAriaRole, self.CachedAriaProperties = part.CurrentAriaRole, part.CurrentAriaProperties
        self.CachedClassName, self.CachedAutomationId = part.CurrentClassName, part.CurrentAutomationId
        self.CachedLocalizedControlType = part.CurrentLocalizedControlType
        self.weight, self.href, self.kids = part.weight, part.href, [Kept(c) for c in part.children]

    def GetCachedChildren(self):  # noqa: N802 - UI Automation's own names
        return SimpleNamespace(Length=len(self.kids), GetElement=lambda i: self.kids[i]) if self.kids else None


class Request:
    def __init__(self):
        self.asked, self.TreeScope, self.TreeFilter = [], 0, None

    def AddProperty(self, prop):  # noqa: N802
        self.asked.append(prop)


ASKED: list[Request] = []


def whole(part, want):
    ASKED.append(want)
    return Kept(part)


class Walker:
    def GetFirstChildElement(self, node):  # noqa: N802 - UI Automation's own names
        return node.children[0] if node.children else None

    def GetNextSiblingElement(self, node):  # noqa: N802
        siblings = node.parent.children
        at = siblings.index(node) + 1
        return siblings[at] if at < len(siblings) else None


class Ctx:
    auto = SimpleNamespace(RawViewWalker=Walker())

    def pattern(self, element, name):
        if name == "Text":
            return SimpleNamespace(RangeFromChild=lambda leaf: SimpleNamespace(GetAttributeValue=lambda _id: leaf.weight))
        return SimpleNamespace(CurrentValue=element.href) if element.href else None


@pytest.fixture(autouse=True, params=["in one call", "part by part"])
def page(request, monkeypatch):
    ASKED.clear()
    if request.param == "in one call":
        monkeypatch.setattr(Ctx, "auto", SimpleNamespace(RawViewWalker=None, RawViewCondition="raw view",
                                                         CreateCacheRequest=Request))
        monkeypatch.setattr(Part, "BuildUpdatedCache", whole, raising=False)
    return request.param


def text(words, **more):
    return Part(TEXT, words, **more)


def marker(drawn):
    return Part(TEXT, drawn, props="readonly=true;expanded=false")


def item(*children):
    return Part(ITEM, role="listitem", children=children)


def read(*children, rich=False):
    return uia_text._read(Ctx(), Part(GROUP, children=children), rich)


def kinds(got):
    return [(b.kind, b.text) for b in got.lines]


def test_the_number_of_a_right_to_left_list_point_is_no_part_of_its_text():
    """23 Dec 2026: Chrome and Edge tell it as ". 1"; it was read as text, and a right Arabic body was undone."""
    got = read(Part(LIST, children=[item(marker(". 1"), text("أول")), item(marker(". 2"), text("ثان 3"))]),
               Part(LIST, children=[item(marker("1. "), text("one")), item(marker("• "), text("dot"))]))
    assert kinds(got) == [("ol", "أول"), ("ol", "ثان 3"), ("ol", "one"), ("ul", "dot")]
    assert [b.number for b in got.lines] == [1, 2, 1, 2]


def test_a_marker_is_only_what_the_page_draws_itself():
    got = read(Part(LIST, children=[item(text("1. typed by the user")), item(marker("٣. "), text("ثالث"))]))
    assert kinds(got) == [("ul", "1. typed by the user"), ("ol", "ثالث")]


def test_words_the_page_marks_up_are_not_lost():
    """``<strong>``, ``<em>`` and ``<code>``: a text with no name, its words in a text inside it."""
    got = read(Part(LIST, children=[item(marker("• "), text("with "), Part(TEXT, role="strong", children=[text("strong")]),
                                         text(" and "), Part(TEXT, role="emphasis", children=[text("em")]), text(" x"))]),
               Part(TEXT, "A heading", role="heading", props="level=2", children=[text("A heading")]))
    assert kinds(got) == [("ul", "with strong and em x"), ("h", "A heading")]


def test_a_list_point_with_a_line_break_is_counted_as_such():
    got = read(Part(LIST, children=[item(marker("• "), text("soft"), text("\n"), text("break")),
                                    item(marker("• "), text("two"), Part(GROUP, role="group", children=[text("parts")])),
                                    item(marker("• "), text("whole"), text("\n"))]))
    assert kinds(got) == [("ul", "soft"), ("ul", "break"), ("ul", "two"), ("ul", "parts"), ("ul", "whole")]
    assert got.breaks == {"br": 1, "block": 1}


def test_links_and_bold_words_are_told_when_asked_for():
    link = Part(LINK, "the plan", role="link", href="https://example.com/x", children=[text("the plan")])
    got = read(Part(GROUP, role="group", children=[text("Read "), link, text(" and "), text("reply", weight=700),
                                                   text(".")]), rich=True)
    assert kinds(got) == [("p", "Read the plan and reply.")]
    assert got.runs == [[("Read ", "", False), ("the plan", "https://example.com/x", False), (" and ", "", False),
                         ("reply", "", True), (".", "", False)]]
    assert read(text("plain")).runs == [], "not asked for: no more questions to the page"


def test_a_body_is_asked_for_in_one_call(page):
    """24 Dec 2026, Chrome: 1.1 s to read 37 lines part by part, 0.01 s in one call; a paste is read back at least twice."""
    got = read(Part(LIST, children=[item(marker("• "), text("one")), item(marker("• "), text("two"))]))
    assert kinds(got) == [("ul", "one"), ("ul", "two")]
    if page == "part by part":
        return
    want, = ASKED
    assert want.TreeScope == 7 and want.TreeFilter == "raw view"
    assert sorted(want.asked) == [30003, 30004, 30005, 30011, 30012, 30101, 30102]


def test_a_page_that_does_not_give_the_whole_body_is_read_part_by_part(monkeypatch):
    def refuse(part, want):
        raise OSError("not supported")

    monkeypatch.setattr(Ctx, "auto", SimpleNamespace(RawViewWalker=Walker(), RawViewCondition="raw view",
                                                     CreateCacheRequest=Request))
    monkeypatch.setattr(Part, "BuildUpdatedCache", refuse, raising=False)
    assert kinds(read(Part(LIST, children=[item(marker("1. "), text("one"))]))) == [("ol", "one")]


# --------------------------------------------------------------------------- what the lines do not tell


IMAGE, TABLE, ROW, SEPARATOR = 50006, 50036, 50029, 50038


def group(*children, **more):
    return Part(GROUP, role="group", children=children, **more)


def test_each_line_says_which_list_point_of_the_page_it_is_part_of():
    """A point with a line break is two lines of one point; two points are never one (24 Dec 2026: thirty points the
    page showed as thirty-six lines could not be told from thirty-six points)."""
    got = read(Part(LIST, children=[item(marker("• "), text("soft"), text("\n"), text("break")),
                                    item(marker("• "), text("next"))]),
               Part(LIST, children=[item(marker("• "), text("a list of its own"))]), group(text("no point")))
    assert [(b.text, b.item) for b in got.lines] == [("soft", 1), ("break", 1), ("next", 2), ("a list of its own", 3),
                                                     ("no point", 0)]
    inner = Part(LIST, children=[item(marker("◦ "), text("inside"))])
    got = read(Part(LIST, children=[item(marker("• "), text("outer"), inner, text("more of outer"))]))
    assert [(b.text, b.level, b.item) for b in got.lines] == [("outer", 0, 1), ("inside", 1, 2), ("more of outer", 0, 1)]


def test_pictures_tables_and_lines_across_are_counted():
    """As Chrome gave them on 24 Dec 2026: an image (50006, "img"), a table (50036, "grid") with its rows and cells, a
    line across (50038, "separator"). Their words are read as before; that they are there is told beside the lines."""
    cells = Part(ROW, role="row", children=[Part(ROW, "cell a", role="gridcell", children=[text("cell a")]),
                                            Part(ROW, "cell b", role="gridcell", children=[text("cell b")])])
    got = read(group(text("See "), Part(IMAGE, "pic", role="img"), text(" here")), group(Part(IMAGE, "", role="img")),
               Part(TABLE, role="grid", children=[cells]), Part(SEPARATOR, role="separator"), group(text("after")))
    assert kinds(got) == [("p", "See here"), ("p", "cell a"), ("p", "cell b"), ("p", "after")]
    assert got.other == {"picture": 2, "table": 1, "rule": 1} and got.tail is None
    assert read(group(text("only text"))).other == {}


def test_the_signature_and_a_quoted_message_are_found_by_what_the_page_calls_them():
    """Chrome gives a part's HTML class and id (24 Dec 2026): Gmail's "-- " line, its signature and its quoted
    message have classes of their own, Outlook's have ids. A <blockquote> is a group but for its localized name."""
    got = read(group(text("Hello")), group(text("\n")), group(text("--"), css="gmail_signature_prefix"),
               group(text("Sam Lee"), css="gmail_signature"), group(text("On Monday someone wrote:"), css="gmail_attr"),
               group(text("Quoted line"), css="gmail_quote", local="blockquote"))
    assert kinds(got)[-4:] == [("p", "--"), ("p", "Sam Lee"), ("p", "On Monday someone wrote:"), ("p", "Quoted line")]
    assert got.lines[got.tail].text == "--" and got.other == {"quote": 2}
    outlook = read(group(text("Hello")), group(text("Regards, Sam"), ident="Signature"))
    assert outlook.lines[outlook.tail].text == "Regards, Sam" and outlook.other == {}
    plain = read(group(text("Hello")), group(text("as someone said"), local="blockquote"))
    assert plain.tail is None and plain.other == {"quote": 1}, "an indented quotation is no signature, and is counted"
    assert read(group(text("Hello")), group(text("-- ")), group(text("Sam"))).tail is None, "not marked by the page"
