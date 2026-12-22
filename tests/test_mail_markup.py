"""An email body as light Markdown, as HTML and as the lines a page shows (``core.mail_markup``, ``core.mail_html``):
nothing of its structure may be lost on the way in, and nothing of an open email's on the way back."""
from __future__ import annotations

import pytest

from voxling.core import mail_html as H
from voxling.core import mail_markup as M
from voxling.core.mail_markup import Block
from voxling.win.uia_text import side_of

BODY = """## ملخص المقالات

مقدمة مع **كلمة مهمة** و[رابط](https://example.com/a?b=1&c=2).

- ارتفع S&P 500 بنسبة 1.2% يوم 22 ديسمبر
- نقطة ثانية
  - نقطة تحتها

1. الأول

2. الثاني

مع التحية
سامي"""


def kinds(blocks):
    return [b.kind for b in blocks]


def test_a_body_keeps_its_headings_lists_bold_links_and_blank_lines():
    blocks = M.parse(BODY)
    assert kinds(blocks) == ["h", "blank", "p", "blank", "ul", "ul", "ul", "blank", "ol", "ol", "blank", "p", "p"]
    assert [b.level for b in blocks if b.kind == "ul"] == [0, 0, 1]
    html = M.to_html(blocks, True)
    assert html.startswith('<h2 dir="rtl" style="text-align:right">ملخص المقالات</h2><div dir="rtl"')
    assert "<b>كلمة مهمة</b>" in html and '<a href="https://example.com/a?b=1&amp;c=2">رابط</a>' in html
    assert html.count("<ul") == 2 and html.count("<ol") == 1 and html.count("<li") == 5
    assert "S&amp;P 500" in html and "**" not in html and "##" not in html
    assert all('dir="rtl"' in tag for tag in html.split("<") if tag.startswith(("div", "h2", "ul", "ol", "li")))
    text = M.to_text(blocks)
    assert "كلمة مهمة ورابط (https://example.com/a?b=1&c=2)." in text and "  - نقطة تحتها" in text and "1. الأول" in text
    assert M.compare(H.blocks(H.read(html)), blocks) == "ok"


def test_plain_text_stays_as_it_was_written():
    for line in ("#1 in sales", "5 * 3 * 2 = 30", "-- ", "snake_case_name", "a - b", "22. December was cold",
                 "2 ** 3", "[note] see below", "1.5 million"):
        block, = M.parse(line) or [None]
        assert block.kind == "p" and M.plain(block.text) == line.strip(), line
    assert not M.structured(M.parse("Hi Sam,\n\nAttached is the deck.\n\nBest,\nDana"))
    assert M.structured(M.parse("Hi **Sam**")) and M.structured(M.parse("- one"))


def test_numbered_paragraphs_keep_the_numbers_they_were_written_with():
    # "1. Title, a paragraph, 2. Title, a paragraph": as lists of one, a page would number each of them 1.
    blocks = M.parse("1. أسواق\nنص أول\n\n2. طاقة\nنص ثان")
    assert [b.text for b in blocks if b.kind == "p"] == ["1. أسواق", "نص أول", "2. طاقة", "نص ثان"]
    assert kinds(M.parse("1. a\n2. b\n3. c")) == ["ol"] * 3
    assert kinds(M.parse("3. a\n4. b")) == ["p", "p"], "a page would show 1 and 2"


def test_a_body_read_back_can_be_given_back():
    blocks = M.parse(BODY)
    assert M.parse(M.to_markdown(blocks)) == blocks
    odd = [Block("p", "# not a heading"), Block("p", "- not a point"), Block("h", "Title", 2), Block("p", "text")]
    assert [(b.kind, M.plain(b.text)) for b in M.parse(M.to_markdown(odd)) if b.kind != "blank"] == [
        (b.kind, b.text) for b in odd]


def test_the_comparison_sees_structure_not_only_words():
    want = M.parse("## Title\n\nOne.\n\nTwo.\n\n- a\n- b")
    page = H.blocks(H.read(M.to_html(want, False)))
    old = [Block("p", "Old text")]
    sig = [Block("p", "--"), Block("p", "Sam Lee")]
    assert M.compare(page, want, old) == "ok"
    assert M.compare(page + sig, want, old, sig) == "ok" and M.compare(page + sig, want, old) == "leftover"
    assert M.compare([Block("p", "TitleOne.Two.ab")], want, old) == "layout", "the flattened body of 22 Dec"
    assert M.compare([b if b.kind != "h" else Block("p", b.text) for b in page], want, old) == "layout"
    assert M.compare([b for b in page if b.kind != "blank"], want, old) == "layout", "its blank lines are gone"
    assert M.compare(old, want, old) == "unchanged" and M.compare(page + page, want, old) == "duplicate"
    assert M.compare(page[:-1], want, old) == "other" and M.compare([], want, old) == "other"


# --------------------------------------------------------------------------- an email that is open

SIGNATURE = ('<div class="gmail_signature_prefix">-- </div><div dir="ltr" class="gmail_signature" '
             'data-smartmail="gmail_signature"><div dir="ltr">Sam Lee<div><a href="https://example.com">example.com</a>'
             '</div></div></div>')
OPEN = ('<div dir="ltr"><h2 style="orphans: 2; text-align: start">Trip plan</h2>Hi Dana,<br><br>Please read '
        '<a href="https://example.com/x?a=1&amp;b=2">the plan</a> and <b>reply by 5 PM</b>.<ul><li>Flight at 9:40</li>'
        '<li>Hotel</li></ul><div style="text-align: center; color: rgb(204, 0, 0)">Bring your passport</div>'
        '<table><tbody><tr><td>Day 1</td></tr></tbody></table><img src="https://example.com/p.png"></div><br>')


def test_an_open_email_is_turned_right_to_left_with_everything_in_it():
    head, tail = H.split_tail(H.read(OPEN + SIGNATURE))
    assert "Sam Lee" in H.write(tail) and "gmail_signature_prefix" in H.write(tail) and "Sam Lee" not in H.write(head)
    before = H.blocks(head)
    H.turn(head, True)
    html = H.write(head)
    assert H.blocks(head) == before
    for tag in ('<div dir="rtl">', '<h2 dir="rtl">', '<ul dir="rtl">', '<li dir="rtl">', '<td dir="rtl">'):
        assert tag in html, tag
    assert 'text-align: center; color: rgb(204, 0, 0)' in html, "a centred line stays centred, in its color"
    assert 'href="https://example.com/x?a=1&amp;b=2"' in html and "<img src=" in html and "orphans" not in html


def test_lines_that_sit_straight_in_the_body_get_a_direction_of_their_own():
    root = H.read("مرحبا<br>سطر <b>ثان</b><br><br>أخير")
    H.turn(root, True)
    assert H.write(root) == ('<div dir="rtl">مرحبا</div><div dir="rtl">سطر <b>ثان</b></div><div dir="rtl"><br></div>'
                             '<div dir="rtl">أخير</div>')


def test_a_line_is_translated_with_its_bold_and_links_in_place():
    root = H.read("<div>Please read <a href='https://example.com/x'>the plan</a> and <b>reply</b>.</div><div>12:40</div>"
                  "<div>https://example.com</div>")
    piece, = H.pieces(root)
    assert piece.source == "Please read <1>the plan</1> and <2>reply</2>."
    assert piece.made("اقرأ <1>الخطة</1>.") is None, "a mark is missing: the link would be lost"
    assert piece.made("<1>أ <2>ب</1></2>") is None and piece.made("  ") is None
    piece.put(piece.made("<2>الرد</2> بعد قراءة <1>الخطة</1>."))
    assert H.write(root).startswith('<div><b>الرد</b> بعد قراءة <a href="https://example.com/x">الخطة</a>.</div>')
    root = H.read("<div>Read <a href='https://example.com/x'>this</a> now</div>")
    for text in H.pieces(root)[0].texts():  # one by one: a link cannot be lost
        text.put({"Read ": "اقرأ", "this": "هذا", " now": "الآن"}[text.source])
    assert H.write(root) == '<div>اقرأ <a href="https://example.com/x">هذا</a> الآن</div>'


@pytest.mark.parametrize("html", [
    '<div>Text</div><br><div id="Signature"><p>Sam</p></div>',
    '<div>Text</div><div class="gmail_quote"><div class="gmail_attr">On Monday Dana wrote:</div>Old mail</div>',
    '<div dir="ltr">Text<br><div class="gmail_signature">Sam</div></div>'])
def test_a_signature_and_a_quoted_message_are_told_from_the_text(html):
    head, tail = H.split_tail(H.read(html))
    assert [b.text for b in H.blocks(head) if b.kind != "blank"] == ["Text"]
    assert H.blocks(tail) and "Text" not in tail.text()


def test_what_is_copied_from_a_page_brings_no_scripts():
    copied = ("Version:0.9\r\nStartHTML:0\r\n<html><body><!--StartFragment--><div onclick=\"x()\">Hi<script>x()</script>"
              "<a href=\"javascript:x()\">y</a></div><!--EndFragment--></body></html>")
    assert H.write(H.read(H.fragment(copied))) == "<div>Hi<a>y</a></div>"


def test_the_side_a_paragraph_sits_on():
    box = (0.0, 800.0)
    assert side_of(*box, [(500, 0, 300, 20)]) == "rtl" and side_of(*box, [(0, 0, 300, 20)]) == "ltr"
    assert side_of(*box, [(0, 0, 790, 20), (650, 20, 150, 20)]) == "rtl", "its last line tells"
    assert side_of(*box, [(600, 0, 40, 20), (640, 0, 160, 20)]) == "rtl", "a number is a piece of its own"
    assert side_of(*box, [(300, 0, 200, 20)]) == "" and side_of(*box, []) == "", "a centred line tells nothing"
    assert side_of(*box, [(0, 0, 100, 20), (700, 20, 100, 20)]) == "mixed"
