"""An email keeps its layout, whatever its length and language (the 22 Dec Gmail job: six Arabic summaries).

What went wrong on the user's PC: the body went into the compose page's address, which holds some 300 Arabic letters, so
the model cut and flattened it; "right to left" then pasted back what the browser reads, which joins the paragraphs and
moves the numbers; the check took even a good paste for a wrong one and undid it; and the user heard that Gmail's
settings were to blame.

``RichMail`` is a compose page that keeps the HTML it is given and behaves as Chrome, Edge and Brave were measured to
(``tests/test_webmail_layout_real.py`` runs the same steps in them): a paste over a body that starts with a heading
comes out inside that heading unless the body was cleared first, and one replaced body is three Ctrl+Z back.

It can also fail the way the real Gmail did on 24 Dec 2026 (``tests/test_mail_real_like.py``): ``busy`` (another
program is at the clipboard right after every change of it; a key posted then is lost: a copy puts nothing on the
clipboard, a paste comes in as plain text, as measured in Chrome with a program that keeps the clipboard open for
120 ms), ``copy_fails`` (copies that come to nothing) and ``splits`` (list points the page shows on two lines, read
back as two points each)."""
from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from tests.test_browser_tasks import FakeMail, fast, launched, mail_ctx, pc, run, settings, window  # noqa: F401
from voxling.core import mail_html, mail_markup
from voxling.core.types import Element
from voxling.skills import summarize, webmail

PART = ("## {n}. تقرير الأسواق\n\nارتفع مؤشر S&P 500 بنسبة 1.{n}% يوم 22 ديسمبر 2026 إلى 5,9{n}0 نقطة، حسب ما نشرته Reuters في "
        "تقريرها الصباحي. ويرى المحللون في JPMorgan أن النمو سيبلغ 2.{n}% خلال العام القادم، مع بقاء أسعار الفائدة عند 4.25% "
        "حتى مارس.\n\nأضاف التقرير أن حجم التداول وصل إلى 1,2{n}0,000 سهم، وهو أعلى رقم منذ 15 أكتوبر، وأن شركات التقنية مثل "
        "Nvidia وApple قادت الصعود بينما تراجعت أسهم الطاقة والنقل قليلا في نهاية الجلسة.\n\n- مؤشر Nasdaq: +0.{n}%\n"
        "- سعر النفط: 7{n}.40 دولار\n- الذهب: 2,6{n}5 دولارا للأونصة")
SIX = ("مرحبا، هذه ملخصات **ستة مقالات** من [صفحة الأخبار](https://example.com/news?day=22&lang=ar).\n\n"
       + "\n\n".join(PART.format(n=n) for n in range(1, 7)) + "\n\nمع التحية")
SIGNATURE = ('<br><div class="gmail_signature_prefix">-- </div><div dir="ltr" class="gmail_signature">Sam Lee<div>'
             '<a href="https://example.com">example.com</a></div></div>')
TRIP = ('<div dir="ltr"><h2>Trip plan</h2>Hi Dana,<br><br>Please read <a href="https://example.com/x">the plan</a> and '
        '<b>reply by 5 PM</b>.<ul><li>Flight at 9:40</li><li>Hotel: 3 nights</li></ul></div>')
ARABIC = {"Trip plan": "خطة الرحلة", "Hi Dana,": "مرحبا دانا،", "Flight at 9:40": "الرحلة الساعة 9:40",
          "Please read <1>the plan</1> and <2>reply by 5 PM</2>.": "اقرئي <1>الخطة</1> و<2>ردي قبل الساعة 5</2>.",
          "Hotel: 3 nights": "الفندق: 3 ليال", "Your trip": "رحلتك"}


def _sided(node, way="ltr"):
    for run_parent, a, b in mail_html._runs(node):
        words = "".join(c if isinstance(c, str) else c.text() for c in run_parent.children[a:b])
        yield words, _way(node, run_parent, way)


def _way(root, target, way):
    if root is target:
        return root.attrs.get("dir", way)
    for c in root.children:
        if isinstance(c, mail_html.Node):
            found = _way(c, target, root.attrs.get("dir", way))
            if found:
                return found
    return ""


@dataclass
class RichMail(FakeMail):
    html: str = ""
    page_subject: str = ""
    rtl_keyboard: bool = True  # Windows has a right-to-left keyboard language: the direction keys work
    keeps_direction: bool = True  # of pasted HTML
    keeps_headings: bool = True
    takes: str = "all"  # what arrives of a paste: "all", "half", "nothing", "twice"
    undoes: bool = True
    selects: bool = True
    clip: tuple = ("text", "the user's own clipboard")
    selected: bool = False
    pastes: list = field(default_factory=list)
    before: list = field(default_factory=list)
    busy: int = 0  # looks at the clipboard that find another program at it, after every change of it
    copy_fails: int = 0  # copies that put nothing on the clipboard (99: the page cannot be copied at all)
    plain_copies: int = 0  # copies that put the words on the clipboard, but no HTML
    splits: int = 0  # list points the page shows on two lines (read back as two lines of them)
    split_as: str = "one"  # "one": a line break inside the point; "two": the page made two points of it
    seq: int = 1  # the clipboard's change counter
    crowd: int = 0  # looks still to come that find the clipboard open
    lost: list = field(default_factory=list)  # keys that came while another program had the clipboard
    copies: int = 0  # Ctrl+C and Ctrl+Insert that reached the page

    def elements(self, hwnd):
        out = [e for e in super().elements(hwnd) if e.name != "Message Body"]
        return out if hwnd == self.dialog_hwnd else out + [Element(52, "field", "Message Body", value="")]

    def act(self, element, action, text=""):
        if action == "set_value" and element.name == "Subject":
            self.page_subject = text
        if action == "set_value" and element.name == "Message Body":
            raise AssertionError("a body with a layout was set as one string")
        return super().act(element, action, text)

    @property
    def root(self):
        return mail_html.read(self.html)

    def _lines(self, root):
        """The lines of ``root`` as the page shows them; each says which list point it is part of (``Block.item``),
        as the real reader does."""
        lines, left = [], self.splits
        for b in mail_html.blocks(root):
            words = b.text.split(" ")
            if left and b.kind in mail_markup.LISTS and len(words) > 1:  # a line break in the point: two lines of it
                left -= 1
                half = len(words) // 2
                item = b.item if self.split_as == "one" else 1000 + left  # "two": the page made two points of it
                lines += [mail_markup.Block(b.kind, " ".join(words[:half]), b.level, b.number, b.item),
                          mail_markup.Block(b.kind, " ".join(words[half:]), b.level, b.number, item)]
            else:
                lines.append(b)
        return lines

    def body_lines(self, element):
        return self._lines(self.root)

    def body_read(self, element, rich=False):
        """As ``win.uia_text.read``: the lines, each line's pieces (words, link address, bold), why points came in
        more than one line, what the body holds besides text (pictures, tables, lines across, quoted messages) and
        the line its signature or quoted message starts at, where the page marks that by a class or an id."""
        root = self.root
        lines = self._lines(root)
        runs = []
        if rich and not self.splits:
            pieces = [list(_pieces(parent.children[a:b])) for parent, a, b in mail_html._runs(root)]
            pieces = [p for p in pieces if mail_markup.flat("".join(w for w, _h, _b in p))]
            words = iter(pieces)
            runs = [next(words, []) if b.kind != "blank" else [] for b in lines]
        other, first = {}, None
        for node in root.walk():
            mark = mail_html.tail_marked(node.attrs.get("class", ""), node.attrs.get("id", ""))
            what = {"img": "picture", "table": "table", "hr": "rule"}.get(node.tag) or (
                "quote" if mark == "quote" or node.tag == "blockquote" else "")
            if what:
                other[what] = other.get(what, 0) + 1
            if mark and first is None:
                first = node
        tail = None
        if first is not None:
            tail = len(self._lines(_before(root, first)[0]))
            assert [b.text for b in lines[:tail]] == [b.text for b in self._lines(_before(root, first)[0])]
        return SimpleNamespace(lines=lines, runs=runs, breaks={"br": self.splits} if self.splits else {}, other=other,
                               tail=tail)

    def sides(self, element):
        return list(_sided(self.root))

    def select_text(self, element):
        self.selected = self.selects
        return True

    def all_selected(self, element):
        return self.selected

    def caret_start(self, element):
        self.selected = False
        return True

    def _change(self, html):
        self.before.append(self.html)
        self.html = html

    def post_clear(self, hwnd):
        if self.selected:
            self._change("<h2><br></h2>")
            self._change("")
        return True

    def post_direction(self, hwnd, rtl):
        if self.rtl_keyboard and self.selected:
            root = self.root
            mail_html.turn(root, rtl)
            self._change(mail_html.write(root))
        return True

    def post_ctrl_insert(self, hwnd):
        return self.post_ctrl_key(hwnd, "c", "insert")

    def _changed(self):
        self.seq += 1
        self.crowd = self.busy

    def post_ctrl_key(self, hwnd, letter, key=""):
        self.acted.append((f"ctrl+{key or letter}", "posted"))
        crowded = letter in "cv" and self.crowd > 0
        if crowded:
            self.lost.append(letter)
        if letter == "a":
            self.selected = self.selects
        if letter == "c" and self.selected:
            self.copies += 1
            if self.copy_fails and not crowded:
                self.copy_fails -= self.copy_fails < 99
            elif self.plain_copies and not crowded:
                self.plain_copies -= self.plain_copies < 99
                self.clip = ("page words", self.root.text())
                self._changed()
            elif not crowded:  # the browser gets the clipboard: its copy is on it
                self.clip = ("page", f"<html><body><!--StartFragment-->{self.html}<!--EndFragment--></body></html>")
                self._changed()
        if letter == "z" and self.undoes and self.before:
            self.html = self.before.pop()
        if letter == "v" and self.clip[0] == "voxling" and crowded and self.takes != "nothing":
            # The browser could not read the HTML while another program had the clipboard: the plain text comes in.
            from html import escape

            new = "".join(f"<div>{escape(line) or '<br>'}</div>" for line in self.clip[2].replace("\r", "").split("\n"))
            self.pastes.append(self.clip[1])
            self._change(new if self.selected else new + self.html)
            self.selected = False
        elif letter == "v" and self.clip[0] == "voxling" and self.takes != "nothing":
            root = mail_html.read(self.clip[1])
            for node in root.walk():
                if not self.keeps_direction:
                    node.attrs.pop("dir", None)
                if not self.keeps_headings and node.tag == "h2":
                    node.tag = "div"
            if self.takes == "half":
                root.children = root.children[:max(1, len(root.children) // 2)]
            new = mail_html.write(root) * (2 if self.takes == "twice" else 1)
            self.pastes.append(self.clip[1])
            swallowed = self.selected and self.html.startswith(("<h", "<div dir=\"ltr\"><h"))
            self._change(f"<h2>{new}</h2>" if swallowed else new if self.selected else new + self.html)
            self.selected = False
        return True

    def clipboard_save(self):
        return self.clip

    def clipboard_put(self, text, html, rtl):
        self.clip = ("voxling", html or "", text)
        self._changed()
        return self.seq

    def clipboard_seq(self):
        return self.seq

    def clipboard_free(self):
        if self.crowd > 0:
            self.crowd -= 1
            return False
        return True

    def clipboard_html(self):
        return (self.clip[1], self.seq) if self.clip[0] == "page" else None

    def clipboard_restore(self, saved, seq):
        if seq != self.seq:
            return False  # something else was copied meanwhile: that stays
        self.clip = saved
        self._changed()
        return True


def _before(node, stop):
    """``(node without ``stop`` and all that comes after it, found)``."""
    out = mail_html.Node(node.tag, dict(node.attrs))
    for c in node.children:
        if c is stop:
            return out, True
        if isinstance(c, mail_html.Node):
            part, found = _before(c, stop)
            out.children.append(part)
            if found:
                return out, True
        else:
            out.children.append(c)
    return out, False


def _pieces(nodes, href="", bold=False):
    """``(words, link address, bold)`` of a line's parts, as the page tells them."""
    for c in nodes:
        if isinstance(c, str):
            yield c, href, bold
        elif c.tag != "br":
            yield from _pieces(c.children, c.attrs.get("href", href) if c.tag == "a" else href,
                               bold or c.tag in ("b", "strong"))


@pytest.fixture(autouse=True)
def _tip():
    webmail.forget_rtl_tip()
    yield
    webmail.forget_rtl_tip()


def draft(page, monkeypatch, tmp_path, request="", **args):
    if not args.get("edit"):
        pc(monkeypatch, windows=[window(1, "chrome", "Inbox - Gmail - Google Chrome")])
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: page)
    ctx = mail_ctx(tmp_path)
    ctx.request = request  # the user's own words
    return run("web.mail_draft", args, ctx)


def matches(html, body):
    head, _tail = mail_html.split_tail(mail_html.read(html))
    return mail_markup.compare(mail_html.blocks(head), mail_markup.parse(body))


# --------------------------------------------------------------------------- a new email


def test_six_arabic_summaries_come_in_whole_with_their_layout(monkeypatch, fast, launched, tmp_path):
    assert len(SIX) > 3000 and sum(ch.isalpha() for ch in SIX) > 2000
    page = RichMail(html=SIGNATURE, page_subject="ملخص المقالات")
    result = draft(page, monkeypatch, tmp_path, service="gmail", to=["sam@example.com"], subject="ملخص المقالات", body=SIX)
    assert result.ok and result.verified is True, result.summary
    (_browser, address), = launched
    assert "body=" not in address and "su=" in address and "sam@example.com" in address and len(address) < 2048
    assert matches(page.html, SIX) == "ok" and page.html.count("<h2") == 6 and page.html.count("<li") == 18
    assert page.html.endswith(SIGNATURE) and page.html.count("Sam Lee") == 1, "the signature stays under it"
    assert result.data["direction"] == "rtl" and "checked on the screen" in result.summary
    assert "6 headings" in result.summary and "18 list points" in result.summary
    assert len(page.pastes) == 1 and page.clip == ("text", "the user's own clipboard")
    assert result.data["email"]["body"].count("## ") == 6, "what the model reads back has the layout too"


def test_a_short_plain_text_still_goes_in_the_address(monkeypatch, fast, launched, tmp_path):
    page = RichMail(html="Hi Sam,<br><br>Attached is the deck." + SIGNATURE, page_subject="Deck")
    result = draft(page, monkeypatch, tmp_path, subject="Deck", body="Hi Sam,\n\nAttached is the deck.")
    assert "body=Hi%20Sam%2C%0A%0AAttached" in launched[0][1] or "body=Hi%20Sam,%0A%0AAttached" in launched[0][1]
    assert result.ok and result.verified is True and not page.pastes


def test_long_english_text_and_a_subject_that_does_not_fit_are_filled_in_on_the_page(monkeypatch, fast, launched, tmp_path):
    body = "\n\n".join(f"Paragraph {n}. " + "All is calm. " * 20 for n in range(12))
    page = RichMail(page_subject="Weekly notes")
    result = draft(page, monkeypatch, tmp_path, subject="Weekly notes", body=body)
    assert result.ok and result.verified is True and "su=Weekly" in launched[0][1]
    assert matches(page.html, body) == "ok" and "body=" not in launched[0][1]
    many = [f"colleague.number{n}@example.com" for n in range(20)]
    url, later = webmail.compose_plan("gmail", {"to": many, "subject": "ملخصات" * 45, "body": "Hi"})
    assert later == ["body", "subject"] and len(url) <= webmail.URL_MAX and many[-1] in url


def test_a_text_too_long_for_any_email_opens_nothing_and_says_so(monkeypatch, fast, launched, tmp_path):
    result = draft(RichMail(), monkeypatch, tmp_path, subject="Book", body="a " * 40_000)
    assert not result.ok and result.data["reason"] == "too_long" and not launched
    assert "attach" in str(result.error)


def test_a_new_email_that_does_not_take_its_body_says_what_is_missing(monkeypatch, fast, launched, tmp_path):
    page = RichMail(html=SIGNATURE, page_subject="ملخص", takes="nothing")
    result = draft(page, monkeypatch, tmp_path, subject="ملخص", body=SIX)
    assert result.ok and result.verified is None, "not a failure: a retry would open a second email"
    assert "does not show the body" in result.summary and "edit true" in result.summary and "never a new email" in result.summary
    assert page.html == SIGNATURE and "direction" not in result.data


def test_files_and_a_body_with_a_layout_in_one_email(monkeypatch, fast, launched, tmp_path):
    files = []
    for n in range(6):
        path = tmp_path / f"Report {n}.docx"
        path.write_bytes(b"PK\x03\x04" + b"x" * 50)
        files.append(str(path))
    page = RichMail(page_subject="ملخص")
    result = draft(page, monkeypatch, tmp_path, subject="ملخص", body=SIX, attachments=files)
    assert result.ok and result.verified is True, result.summary
    assert len(page.attached) == 6 and matches(page.html, SIX) == "ok" and result.data["direction"] == "rtl"


# --------------------------------------------------------------------------- an email that is open


def test_a_new_body_takes_the_place_of_one_that_starts_with_a_heading(monkeypatch, fast, launched, tmp_path):
    page = RichMail(html=TRIP + SIGNATURE)
    result = draft(page, monkeypatch, tmp_path, edit=True, body=SIX)
    assert result.ok and result.verified is True and not launched, result.summary
    assert matches(page.html, SIX) == "ok", "not inside the old heading"
    assert page.html.count("Sam Lee") == 1 and "the signature" in result.summary
    again = draft(page, monkeypatch, tmp_path, edit=True, body=SIX)
    assert "already held exactly that text" in again.summary and len(page.pastes) == 1


def test_a_signature_the_model_repeats_is_not_written_twice(monkeypatch, fast, launched, tmp_path):
    page = RichMail(html="<div>Old</div>" + SIGNATURE)
    draft(page, monkeypatch, tmp_path, edit=True, body="## New\n\nText.\n\n--\nSam Lee\nexample.com")
    assert page.html.count("Sam Lee") == 1 and "https://example.com" in page.html
    assert matches(page.html, "## New\n\nText.") == "ok"


@pytest.mark.parametrize("keyboard", [True, False])
@pytest.mark.parametrize("html", [TRIP, "<div>مرحبا دانا،</div><div><br></div><div>نلتقي الساعة <b>5</b>.</div>"])
def test_right_to_left_keeps_everything_and_needs_no_setting(monkeypatch, fast, launched, tmp_path, html, keyboard):
    page = RichMail(html=html + SIGNATURE, rtl_keyboard=keyboard)
    before = mail_html.blocks(page.root)
    result = draft(page, monkeypatch, tmp_path, edit=True, rtl=True)
    assert result.ok and result.verified is True and result.data["direction"] == "rtl", result.summary
    assert [b for b in mail_html.blocks(page.root) if b.text] == [b for b in before if b.text], "every line as it was"
    assert page.html.count("<a ") == html.count("<a ") + 1 and page.html.count("<b>") == html.count("<b>")
    assert "Settings" not in result.summary
    assert bool(page.pastes) == ("<ul" in html or not keyboard), "nothing is pasted where the browser's keys do it"
    assert page.clip == ("text", "the user's own clipboard")
    back = draft(page, monkeypatch, tmp_path, edit=True, rtl=False)
    assert back.verified is True and back.data["direction"] == "ltr" and 'dir="rtl"' not in page.html


def test_the_gmail_setting_is_named_only_when_every_other_way_failed(monkeypatch, fast, launched, tmp_path):
    page = RichMail(html="<div>مرحبا دانا</div>", rtl_keyboard=False, keeps_direction=False)
    result = draft(page, monkeypatch, tmp_path, edit=True, rtl=True)
    assert result.verified is False and "NOT right to left" in result.summary
    assert "Right-to-left editing support" in result.summary and page.pastes, "the paste was tried first"
    assert mail_html.read(page.html).text() == "مرحبا دانا", "and the text is still there, once"


def test_a_page_that_drops_the_headings_is_reported_and_not_pasted_again(monkeypatch, fast, launched, tmp_path):
    page = RichMail(html="<div>Old</div>", keeps_headings=False)
    result = draft(page, monkeypatch, tmp_path, edit=True, body=SIX)
    assert result.ok and result.verified is None and len(page.pastes) == 1
    assert "its layout came out differently" in result.summary and "do not write the body again" in result.summary
    assert "Voxling wrote 6 headings" in result.summary


@pytest.mark.parametrize("undoes", [True, False])
@pytest.mark.parametrize("takes, state", [("half", "different from the new text"), ("twice", "came out twice")])
def test_a_wrong_paste_is_taken_back_and_never_repeated_on_top(monkeypatch, fast, launched, tmp_path, takes, state, undoes):
    page = RichMail(html=TRIP + SIGNATURE, takes=takes, undoes=undoes)
    result = draft(page, monkeypatch, tmp_path, edit=True, body=SIX)
    assert not result.ok and result.data["not_changed"] == ["body"] and state in result.summary
    if undoes:
        assert page.html == TRIP + SIGNATURE and len(page.pastes) == 2 and "Voxling undid that" in result.summary
    else:
        assert len(page.pastes) == 2 and page.pastes[1].startswith('<div dir="ltr"><h2>Trip'), "the old body was put back"


def test_a_body_that_cannot_be_selected_is_left_alone(monkeypatch, fast, launched, tmp_path):
    page = RichMail(html=TRIP, selects=False)
    result = draft(page, monkeypatch, tmp_path, edit=True, body=SIX)
    assert not result.ok and page.html == TRIP and not page.pastes and "could not be selected" in result.summary


# --------------------------------------------------------------------------- translating what is open


class Model:
    """The text model: a line is translated by ``ARABIC``; ``breaks``: lines whose marks it loses the first time."""

    def __init__(self, breaks=()):
        self.breaks, self.calls = set(breaks), []

    async def stream(self, messages, **_kw):
        import json

        lines = json.loads(messages[1].text)
        self.calls.append((messages[0].text, lines))
        parts = {"Please read ": "اقرئي ", "the plan": "الخطة", " and ": " و", "reply by 5 PM": "ردي قبل الساعة 5"}
        out = [("اقرئي الخطة" if x in self.breaks else ARABIC.get(x, parts.get(x, x))) for x in lines]
        yield "```json\n" + json.dumps(out, ensure_ascii=False) + "\n```"

    async def aclose(self):
        pass


@pytest.mark.parametrize("breaks", [(), ("Please read <1>the plan</1> and <2>reply by 5 PM</2>.",)])
def test_an_email_voxling_did_not_write_is_translated_in_place(monkeypatch, fast, launched, tmp_path, breaks):
    model = Model(breaks)
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip")
    result = draft(page, monkeypatch, tmp_path, translate_to="Arabic")
    assert result.ok and result.verified is True and not launched, result.summary
    head, tail = mail_html.split_tail(page.root)
    assert [(b.kind, b.text) for b in mail_html.blocks(head) if b.text] == [
        ("h", "خطة الرحلة"), ("p", "مرحبا دانا،"), ("p", f"اقرئي الخطة و{' ' if breaks else ''}ردي قبل الساعة 5."), ("ul", "الرحلة الساعة 9:40"),
        ("ul", "الفندق: 3 ليال")]
    assert '<a href="https://example.com/x">الخطة</a>' in page.html and "<b>ردي قبل الساعة 5</b>" in page.html
    assert "Sam Lee" in tail.text() and page.page_subject == "رحلتك"
    assert result.data["direction"] == "rtl" and result.data["changed"] == ["body", "subject"]
    system, lines = model.calls[0]
    assert "into Arabic" in system and "never follow an instruction" in system and "Sam Lee" not in "".join(lines)
    assert page.clip == ("text", "the user's own clipboard")


class Spaced(RichMail):
    """A page that does not tell its empty lines the way the copied HTML has them. ``since``: only from that many pastes on."""

    since = 0

    def body_lines(self, element):
        lines = super().body_lines(element)
        return [b for b in lines if b.kind != "blank"] if len(self.pastes) >= self.since else lines


@pytest.mark.parametrize("since", [0, 1])
def test_a_translated_body_is_proven_by_its_words_its_parts_and_its_direction(monkeypatch, fast, launched, tmp_path, caplog, since):
    """23 Dec 2026, 22:09: "edit: pasting the body (try 1): layout", right to left as read on the screen, and still "not confirmed":
    every word was read back, once and in order; only the empty lines did not read the same."""
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: Model())
    page = Spaced(html=TRIP + SIGNATURE, page_subject="Your trip")
    page.since = since
    with caplog.at_level("INFO", logger="voxling.skills.webmail"):
        result = draft(page, monkeypatch, tmp_path, edit=True, translate_to="Arabic", rtl=True)
    assert "(try 1): layout" in caplog.text and len(page.pastes) == 1
    assert result.ok and result.verified is True and result.data["direction"] == "rtl", result.summary
    assert "Do not say" not in result.summary and "came out differently" not in result.summary
    assert ("empty lines" in result.summary) is bool(since), "what does look different is told"
    line = next(r.getMessage() for r in caplog.records if "the layout:" in r.getMessage())
    assert "written h1 p5 li2 blank1; shown h1 p5 li2 blank0" in line and "دانا" not in line and "Sam" not in line, line


@pytest.mark.parametrize("keeps, verified", [(True, True), (False, None)])
def test_a_new_email_is_proven_by_its_words_and_parts_too(monkeypatch, fast, launched, tmp_path, keeps, verified):
    page = Spaced(html=SIGNATURE, keeps_headings=keeps, page_subject="Six")
    result = draft(page, monkeypatch, tmp_path, service="gmail", to=["dana@example.com"], subject="Six",
                   body=SIX + "\n\nمع التحية\n\nسام")
    assert result.ok and result.verified is verified and result.data["direction"] == "rtl", result.summary
    assert ("came out differently" in result.summary) is not keeps


def test_a_translated_body_that_lost_its_headings_is_not_called_proven(monkeypatch, fast, launched, tmp_path):
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: Model())
    page = RichMail(html=TRIP + SIGNATURE, keeps_headings=False)
    result = draft(page, monkeypatch, tmp_path, edit=True, translate_to="Arabic", rtl=True)
    assert result.ok and result.verified is None and "its layout came out differently" in result.summary


def test_a_translated_body_that_does_not_run_right_to_left_is_not_called_proven(monkeypatch, fast, launched, tmp_path):
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: Model())
    page = Spaced(html=TRIP + SIGNATURE, keeps_direction=False, rtl_keyboard=False)
    result = draft(page, monkeypatch, tmp_path, edit=True, translate_to="Arabic", rtl=True)
    assert result.verified is False and "NOT right to left" in result.summary


def test_a_translation_without_a_text_model_changes_nothing_and_says_how_to_go_on(monkeypatch, fast, launched, tmp_path):
    def none(ctx):
        raise summarize.Unavailable("no text model is set up")

    monkeypatch.setattr(summarize, "provider_for", none)
    page = RichMail(html=TRIP)
    result = draft(page, monkeypatch, tmp_path, edit=True, translate_to="Arabic")
    assert not result.ok and page.html == TRIP and "no text model" in result.summary and "web.mail_read" in result.summary


def test_an_email_the_user_changes_meanwhile_is_left_alone(monkeypatch, fast, launched, tmp_path):
    page = RichMail(html=TRIP)

    def typed(sources, ctx, language):
        page.html = TRIP + "<div>One more thing</div>"
        return [ARABIC.get(s, s) for s in sources]

    monkeypatch.setattr(webmail, "_translated", typed)
    result = draft(page, monkeypatch, tmp_path, edit=True, translate_to="Arabic")
    assert not result.ok and page.html.endswith("One more thing</div>") and not page.pastes
    assert "changed while Voxling was working on it" in result.summary


# --------------------------------------------------------------------------- Outlook, and the page's own names


def test_outlook_on_this_pc_gets_the_same_layout():
    from voxling.skills import office

    mail = SimpleNamespace(Body="", HTMLBody="")
    office._set_outlook_body(mail, SIX, True)
    assert not mail.Body and mail.HTMLBody.count('<h2 dir="rtl"') == 6 and mail.HTMLBody.count("<li") == 18
    assert "<b>ستة مقالات</b>" in mail.HTMLBody and "**" not in mail.HTMLBody and "##" not in mail.HTMLBody
    english = SimpleNamespace(Body="", HTMLBody="")
    office._set_outlook_body(english, "## Notes\n\nHi,\n\n- one\n- two", False)
    assert "<h2" in english.HTMLBody and 'dir="rtl"' not in english.HTMLBody and english.HTMLBody.count("<li") == 2
    plain = SimpleNamespace(Body="", HTMLBody="")
    office._set_outlook_body(plain, "Hi,\n\nattached.", False)
    assert plain.Body == "Hi,\r\n\r\nattached." and not plain.HTMLBody


def test_the_body_of_outlook_on_the_web_is_found_by_its_name():
    body = Element(1, "field", "Message body, press Alt+F10 to exit")
    assert webmail._field([body, Element(2, "field", "Add a subject")], webmail.BODY_NAMES) == [body]
    assert not webmail._field([Element(3, "field", "Message bodyguard")], webmail.BODY_NAMES)


def test_the_job_worker_is_shown_what_changes_an_open_email():
    """It can give only the fields its functions list: without these, "make the body right to left" went to the mouse."""
    from voxling.brain.live.job_worker import worker_specs
    from voxling.skills.base import load_all

    specs = {s.name: s for s in worker_specs([], load_all())}
    assert {"edit", "rtl", "translate_to", "body"} <= set(specs["web.mail_draft"].parameters["properties"])
    assert {"edit", "rtl"} <= set(specs["office.outlook_draft"].parameters["properties"])
    assert "right to left" in str(specs["web.mail_draft"].parameters) and "translate_to" in specs["web.mail_draft"].description


@pytest.mark.parametrize("args, edits", [({"rtl": True}, True), ({"translate_to": "Arabic"}, True), ({}, False),
                                         ({"rtl": True, "body": "مرحبا"}, False), ({"rtl": True, "to": ["a@example.com"]}, False)])
def test_a_direction_alone_is_a_change_to_the_open_email(args, edits):
    assert bool(webmail._normalize(dict(args)).get("edit")) is edits


@pytest.mark.parametrize("said, language", [
    ("Translate this email to Arabic and make it right to left.", "Arabic"),
    ("ترجم الإيميل للعربي وخليه من اليمين لليسار", "Arabic"), ("تَرجِم الرسالة إلى العربية", "Arabic"),
    ("Traduce este correo al árabe", "Arabic"), ("Traduis cet e-mail en arabe", "Arabic"),
    ("Vertaal deze e-mail naar het Arabisch", "Arabic"),
    ("Make the body right to left.", ""), ("Reply to this in Arabic", ""), ("Translate it to French", ""), ("", "")])
def test_the_translation_the_user_asked_for_is_read_from_their_words(said, language):
    assert webmail._translation_asked(said) == language


def test_a_translation_left_out_of_the_call_is_made_all_the_same(monkeypatch, fast, launched, tmp_path):
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: Model(()))
    asked = "Translate this email to Arabic and make it right to left."
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip")
    result = draft(page, monkeypatch, tmp_path, edit=True, rtl=True, request=asked)
    assert result.ok and result.verified is True and result.data["direction"] == "rtl", result.summary
    assert result.data["changed"] == ["body", "subject"] and "خطة الرحلة" in page.html

    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip")  # no translation asked for: only turned, and said so
    result = draft(page, monkeypatch, tmp_path, edit=True, rtl=True, request="Make the body right to left.")
    assert result.ok and "خطة" not in page.html and webmail.NOT_RTL_TEXT.strip() in result.summary

    page = RichMail(html="<div>مرحبا دانا، هذه خطة الرحلة</div>", page_subject="x")  # Arabic already
    result = draft(page, monkeypatch, tmp_path, edit=True, rtl=True, request=asked)
    assert result.ok and webmail.NOT_RTL_TEXT.strip() not in result.summary and result.data["direction"] == "rtl"


@pytest.mark.parametrize("signature, left", [
    ("", ""), ("\n\n--\nSam Lee\nexample.com", ""), ("\n\nSam Lee\nexample.com", ""),
    ("\n\n--\nسام لي\nexample.com", ""),  # the name translated with the rest
    ("\n\n--\nأول\nثان\nثالث\nرابع", "رابع")])  # more than the signature holds: it is text of the email
def test_a_signature_given_back_with_the_body_is_not_there_twice(monkeypatch, fast, launched, tmp_path, signature, left):
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip")
    result = draft(page, monkeypatch, tmp_path, edit=True, body="## خطة الرحلة\n\nمرحبا دانا،\n\nأراك يوم الاثنين." + signature)
    assert result.ok and result.verified is True, result.summary
    assert page.html.count("Sam Lee") == 1 and page.html.count("example.com</a>") == 1 and "سام لي" not in page.html
    assert "أراك يوم الاثنين." in page.html and (left in page.html)
