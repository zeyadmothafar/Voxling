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
    def __init__(self, kind, name="", role="description", props="", children=(), weight=400, href=""):
        self.CurrentControlType, self.CurrentName, self.CurrentAriaRole = kind, name, role
        self.CurrentAriaProperties, self.children, self.weight, self.href = props, list(children), weight, href
        self.parent = None
        for c in self.children:
            c.parent = self


class Kept:
    """A part as one cache request gives it: it says everything itself, and nothing more is asked of the page."""

    def __init__(self, part):
        self.CachedControlType, self.CachedName = part.CurrentControlType, part.CurrentName
        self.CachedAriaRole, self.CachedAriaProperties = part.CurrentAriaRole, part.CurrentAriaProperties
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
    assert want.TreeScope == 7 and want.TreeFilter == "raw view" and sorted(want.asked) == [30003, 30005, 30101, 30102]


def test_a_page_that_does_not_give_the_whole_body_is_read_part_by_part(monkeypatch):
    def refuse(part, want):
        raise OSError("not supported")

    monkeypatch.setattr(Ctx, "auto", SimpleNamespace(RawViewWalker=Walker(), RawViewCondition="raw view",
                                                     CreateCacheRequest=Request))
    monkeypatch.setattr(Part, "BuildUpdatedCache", refuse, raising=False)
    assert kinds(read(Part(LIST, children=[item(marker("1. "), text("one"))]))) == [("ol", "one")]
