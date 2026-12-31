"""An open email is changed the first time, also on a page that behaves as the real Gmail did on 24 Dec 2026.

What the log of that morning says (counts and states only):

* a new email with six headings and thirty list points: "pasting the body (try 1): other", undone, "(try 2): layout",
  "written h6 p0 li30 blank11; shown h6 p0 li36 blank0", and the body was "not confirmed";
* "Translate the email body to Arabic", twice: "the open body could not be copied", and nothing was changed;
* "Bring back the English one": 27 s, a Word file read again and its text written again;
* six files: the attach button pressed twice for nothing, then a file window for each file, 39 s.

The stand-ins fail the same ways here (``RichMail``: ``busy``, ``copy_fails``, ``splits``; ``FakeMail``:
``ready_from``, ``one_at_a_time``). Measured in Chrome out of sight: with another program at the clipboard for
120 ms after every change of it, a Ctrl+C posted at once puts nothing on the clipboard (the page does get its copy
event), and a Ctrl+V posted at once brings the plain text in."""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from tests.test_browser_tasks import FakeMail, deck, fast, launched, mail_ctx, run  # noqa: F401
from tests.test_mail_layout import ARABIC, SIGNATURE, TRIP, Model, RichMail, draft
from voxling.core import mail_html, mail_markup
from voxling.skills import summarize, webmail

# Six headings with five points each, as on 24 Dec.
THIRTY = "\n\n".join(f"## Report {n}\n\n" + "\n".join(
    f"- Point {i} of report {n}: sales rose {n}.{i}% in the quarter" for i in range(1, 6)) for n in range(1, 7))


def words(page):
    head, _tail = mail_html.split_tail(page.root)
    return [(b.kind, b.text) for b in mail_html.blocks(head) if b.text]


# --------------------------------------------------------------------------- the stand-in fails as the page did


def test_the_stand_in_loses_a_key_that_comes_while_another_program_has_the_clipboard():
    page = RichMail(html=TRIP, busy=3)
    page.clipboard_put("", "", False)  # until 24 Dec: the clipboard was emptied, and Ctrl+C came at once
    page.post_ctrl_key(1, "a")
    page.post_ctrl_key(1, "c")
    assert page.clipboard_html() is None and page.lost == ["c"], "the copy came to nothing"
    page.clipboard_put("Hello\n- one", "<h2>Hello</h2><ul><li>one</li></ul>", False)
    page.select_text(None)
    page.post_ctrl_key(1, "v")  # ...and Ctrl+V right after the new text went on it
    assert {b.kind for b in mail_html.blocks(page.root)} == {"p"}, "the plain text came in, without its layout"
    assert page.lost == ["c", "v"]


# --------------------------------------------------------------------------- right the first time


def test_a_new_body_is_right_the_first_time_with_another_program_at_the_clipboard(monkeypatch, fast, launched, tmp_path, caplog):
    page = RichMail(html=SIGNATURE, page_subject="Six", busy=3)
    with caplog.at_level("INFO", logger="voxling.skills.webmail"):
        result = draft(page, monkeypatch, tmp_path, service="gmail", to=["dana@example.com"], subject="Six", body=THIRTY)
    assert result.ok and result.verified is True, result.summary
    assert page.lost == [] and len(page.pastes) == 1, "no key came while the clipboard was open elsewhere"
    assert "(try 1): ok" in caplog.text and "(try 2)" not in caplog.text
    assert "another program had the clipboard open" in caplog.text
    assert page.clip == ("text", "the user's own clipboard")


def test_list_points_the_page_shows_on_two_lines_are_proven_on_the_first_paste(monkeypatch, fast, launched, tmp_path, caplog):
    page = RichMail(html="<div><br></div>", page_subject="Six", splits=6)  # no signature, as that morning
    with caplog.at_level("INFO", logger="voxling.skills.webmail"):
        result = draft(page, monkeypatch, tmp_path, service="gmail", to=["dana@example.com"], subject="Six", body=THIRTY)
    assert result.ok and result.verified is True, result.summary
    assert len(page.pastes) == 1 and "(try 1): layout" in caplog.text and "(try 2)" not in caplog.text
    line = next(r.getMessage() for r in caplog.records if "the layout:" in r.getMessage())
    assert "written h6 p0 li30 blank11; shown h6 p0 li36" in line and "shown before h0 p0 li0 blank1" in line, line
    assert "in more than one line: headings 0, list points 6, paragraphs 0 (br=6)" in line, line
    assert "Report" not in line and "sales" not in line, "counts only"
    assert "came out differently" not in result.summary


def test_list_points_that_are_not_the_ones_written_are_still_not_proven():
    want = mail_markup.parse("## Plan\n\n- first point here\n- second point here")
    def point(words, item):
        return mail_markup.Block("ul", words, 0, 0, item)

    two = [mail_markup.Block("h", "Plan", 2), point("first point", 1), point("here", 1), point("second point here", 2)]
    assert mail_markup.in_parts(two, want) == {"h": 0, "li": 1, "p": 0}
    # 24 Dec 2026: the lines of one point as written must be one point of the page.
    as_three = [two[0], point("first point", 1), point("here", 2), point("second point here", 3)]
    assert mail_markup.in_parts(as_three, want) is None, "three points on the page, not two"
    untold = [two[0], point("first point", 0), point("here", 0), point("second point here", 0)]
    assert mail_markup.in_parts(untold, want) is None, "the page does not tell which point a line is part of"
    in_one = [two[0], point("first point here", 1), point("second point here", 1)]
    assert mail_markup.in_parts(in_one, want) is None, "two points as written inside one point of the page"
    whole = [two[0], point("first point here", 0), point("second point here", 0)]
    assert mail_markup.in_parts(whole, want) == {"h": 0, "li": 0, "p": 0}, "nothing in parts: nothing to prove"
    other = [*two[:3], mail_markup.Block("ul", "second point there")]
    assert mail_markup.in_parts(other, want) is None, "other words"
    as_text = [two[0], mail_markup.Block("p", "first point"), mail_markup.Block("ul", "here"), two[3]]
    assert mail_markup.in_parts(as_text, want) is None, "a part of a point that is not a point"
    assert mail_markup.in_parts([*two, mail_markup.Block("ul", "one more")], want) is None, "a point too many"
    assert mail_markup.in_parts(two[:3], want) is None, "a point missing"


# --------------------------------------------------------------------------- a copy that comes to nothing


def test_an_email_is_translated_with_another_program_at_the_clipboard(monkeypatch, fast, tmp_path, caplog):
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip", busy=3)
    with caplog.at_level("INFO", logger="voxling.skills.webmail"):
        result = draft(page, monkeypatch, tmp_path, edit=True, translate_to="Arabic")
    assert result.ok and result.verified is True, result.summary
    assert page.lost == [] and page.copies == 1 and len(page.pastes) == 1
    assert "could not be copied" not in caplog.text and "made again" not in result.summary
    assert words(page)[0] == ("h", "خطة الرحلة") and '<a href="https://example.com/x">الخطة</a>' in page.html


def test_a_copy_that_comes_to_nothing_is_made_another_way(monkeypatch, fast, tmp_path, caplog):
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: Model())
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip", copy_fails=1)
    with caplog.at_level("INFO", logger="voxling.skills.webmail"):
        result = draft(page, monkeypatch, tmp_path, edit=True, translate_to="Arabic")
    assert result.ok and result.verified is True, result.summary
    assert ("ctrl+insert", "posted") in page.acted and page.copies == 2
    assert webmail.MADE_AGAIN not in result.summary and "<b>ردي قبل الساعة 5</b>" in page.html
    line = next(r.getMessage() for r in caplog.records if "copying the open body (try 1" in r.getMessage())
    assert "unchanged" in line and "Dana" not in line and "Trip" not in line, line


@pytest.mark.parametrize("splits", [0, 1])
def test_an_email_that_cannot_be_copied_is_translated_from_what_the_page_shows(monkeypatch, fast, tmp_path, caplog, splits):
    """24 Dec 2026, twice: "edit: the open body could not be copied", and the user heard that it could not be done."""
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip", copy_fails=99, splits=splits)
    with caplog.at_level("INFO", logger="voxling.skills.webmail"):
        result = draft(page, monkeypatch, tmp_path, edit=True, translate_to="Arabic")
    assert result.ok and result.data["changed"] == ["body", "subject"], result.summary
    assert "the open body could not be copied" in caplog.text and "made again from the page" in caplog.text
    assert webmail.MADE_AGAIN in result.summary, "the user is told what such a copy does not keep"
    head, tail = mail_html.split_tail(page.root)
    assert "خطة الرحلة" in head.text() and "Trip plan" not in head.text() and "الفندق: 3 ليال" in head.text()
    assert "Sam Lee" in tail.text() and page.html.count("Sam Lee") == 1, "the signature is there once, not translated"
    if not splits:  # the page told each line's parts: the link and the bold words are where they were
        assert '<a href="https://example.com/x">الخطة</a>' in page.html and "ردي قبل الساعة 5</b>" in page.html
        assert [k for k, _t in words(page)] == ["h", "p", "p", "ul", "ul"]
    assert "Sam Lee" not in "".join(sum((lines for _system, lines in model.calls), []))
    for record in caplog.records:
        assert "Dana" not in record.getMessage() and "Sam" not in record.getMessage()
    assert page.clip == ("text", "the user's own clipboard")


def test_a_body_that_cannot_be_read_at_all_is_left_alone(monkeypatch, fast, tmp_path):
    class Unread(RichMail):
        """UI Automation does not give the body's lines in time; only the box's own value, as one text."""

        def body_lines(self, element):
            return None

        def body_read(self, element, rich=False):
            return None

        def elements(self, hwnd):
            return [dataclasses.replace(e, value=self.root.text()) if e.name == "Message Body" else e
                    for e in super().elements(hwnd)]

    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page = Unread(html=TRIP + SIGNATURE, copy_fails=99)
    result = draft(page, monkeypatch, tmp_path, edit=True, translate_to="Arabic")
    assert not result.ok and page.html == TRIP + SIGNATURE and not page.pastes and not model.calls, result.summary
    assert result.data["not_changed"] == ["body"] and "could not be read at all" in result.summary


# --------------------------------------------------------------------------- the text the draft held before


def translated(monkeypatch, tmp_path, **knobs):
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip", **knobs)
    english = words(page)
    first = draft(page, monkeypatch, tmp_path, edit=True, translate_to="Arabic")
    assert first.ok and first.verified is True and words(page) != english, first.summary
    return page, model, english, first


@pytest.mark.parametrize("asked, said", [("English", "bring back the english one"), ("previous", "undo that"),
                                         ("english", "translate it back to english"), ("original", "")])
def test_the_english_text_comes_back_without_a_model_a_file_or_a_copy(monkeypatch, fast, tmp_path, caplog, asked, said):
    """24 Dec 2026: "bring back the English one" took 27 s; a Word file was read and its text written again."""
    page, model, english, first = translated(monkeypatch, tmp_path)
    assert webmail.KEPT_NOTE in first.summary, "the job worker is told that the earlier text is kept"
    arabic, calls, copies = words(page), len(model.calls), page.copies
    at = fast[0]
    with caplog.at_level("INFO", logger="voxling.skills.webmail"):
        back = draft(page, monkeypatch, tmp_path, said, edit=True, translate_to=asked)
    assert back.ok and back.verified is True and back.data["body_how"] == "restored", back.summary
    assert words(page) == english and '<a href="https://example.com/x">the plan</a>' in page.html
    assert "<b>reply by 5 PM</b>" in page.html and page.html.count("Sam Lee") == 1
    assert len(model.calls) == calls and page.copies == copies, "no model, and nothing copied from the page"
    assert back.data["direction"] == "ltr" and page.page_subject == "Your trip"
    assert "put back the text this draft held earlier" in back.summary
    assert fast[0] - at <= 5.0, "seconds on the stand-in's clock"
    assert "an earlier body of the draft was put back" in caplog.text
    # And "undo that" once more: the Arabic one, as it was.
    again = draft(page, monkeypatch, tmp_path, edit=True, translate_to="previous")
    assert again.ok and words(page) == arabic and again.data["direction"] == "rtl" and len(model.calls) == calls
    assert page.page_subject == ARABIC["Your trip"] and page.clip == ("text", "the user's own clipboard")


def test_undo_that_puts_the_earlier_text_back(monkeypatch, fast, tmp_path):
    """24 Dec 2026, with the real voice model: "Bring back the English one" went to its Undo tool, and there was
    nothing to undo for an email."""
    page, model, english, first = translated(monkeypatch, tmp_path)
    assert first.undo == [{"skill": "web.mail_draft", "args": {"edit": True, "service": "gmail", "translate_to": "previous"}}]
    calls = len(model.calls)
    back = draft(page, monkeypatch, tmp_path, **first.undo[0]["args"])
    assert back.ok and back.verified is True and words(page) == english and len(model.calls) == calls


def test_a_change_of_more_than_the_text_is_not_called_undoable(monkeypatch, fast, tmp_path):
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip")
    result = draft(page, monkeypatch, tmp_path, edit=True, body="A new text.\n\n- one\n- two", subject="Another subject", request="change the text and the subject")
    assert result.ok and result.undo is None, "the subject would not come back with the text"
    same = draft(page, monkeypatch, tmp_path, edit=True, body="A new text.\n\n- one\n- two")
    assert same.ok and same.undo is None, "nothing changed: nothing to undo"


def test_a_language_the_draft_is_in_already_changes_nothing(monkeypatch, fast, tmp_path):
    page, model, _english, _first = translated(monkeypatch, tmp_path)
    html, calls = page.html, len(model.calls)
    result = draft(page, monkeypatch, tmp_path, edit=True, translate_to="Arabic")
    assert result.ok and page.html == html and len(model.calls) == calls and "already in Arabic" in result.summary


def test_previous_with_nothing_kept_changes_nothing_and_says_so(monkeypatch, fast, tmp_path):
    page = RichMail(html=TRIP + SIGNATURE)
    result = draft(page, monkeypatch, tmp_path, edit=True, translate_to="previous")
    assert not result.ok and page.html == TRIP + SIGNATURE and not page.pastes
    assert "holds no earlier text" in result.summary and result.data["not_changed"] == ["body"]


def test_a_body_written_over_the_email_can_be_taken_back(monkeypatch, fast, tmp_path):
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip")
    english = words(page)
    new = draft(page, monkeypatch, tmp_path, edit=True, body="## Change of plan\n\nWe leave a day later.\n\n- Flight at 11:05")
    assert new.ok and words(page)[0] == ("h", "Change of plan") and webmail.KEPT_NOTE in new.summary
    back = draft(page, monkeypatch, tmp_path, edit=True, translate_to="previous")
    assert back.ok and back.verified is True and words(page) == english and page.html.count("Sam Lee") == 1


ARABIC_BODY = "## خطة الرحلة\n\nمرحبا دانا،\n\nاقرئي الخطة وردي قبل الساعة 5.\n\n- الرحلة الساعة 9:40\n- الفندق: 3 ليال"


@pytest.mark.parametrize("said, restored", [("bring back the english one", True), ("رجع النسخة الانجليزية", True),
                                            ("translate it to english", False), ("", False)])
def test_a_text_the_job_worker_wrote_over_the_english_one(monkeypatch, fast, tmp_path, said, restored):
    """The job worker translated the text itself and wrote it as a new body (24 Dec, after the translation failed).
    "Bring back the English one" then means the text that was there; "translate it to English" is a translation,
    and so is a call whose words are not known: another text is never put in the place of a translation."""
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip")
    english = words(page)
    assert draft(page, monkeypatch, tmp_path, edit=True, body=ARABIC_BODY, rtl=True).ok
    back = draft(page, monkeypatch, tmp_path, said, edit=True, translate_to="English")
    assert (back.data.get("body_how") == "restored") is restored, back.summary
    assert (words(page) == english) is restored and bool(model.calls) is not restored


def test_the_kept_text_of_another_email_is_never_put_in_this_one(monkeypatch, fast, tmp_path):
    page, model, _english, _first = translated(monkeypatch, tmp_path)
    page.html = "<div>Lunch on Friday?</div><div>See you there.</div>" + SIGNATURE  # the user opened another draft
    page.before.clear()
    result = draft(page, monkeypatch, tmp_path, edit=True, translate_to="previous")
    assert not result.ok and "Lunch on Friday?" in page.html and "holds no earlier text" in result.summary


def test_kept_texts_are_forgotten_after_the_conversation(monkeypatch, fast, tmp_path):
    page, _model, _english, _first = translated(monkeypatch, tmp_path)
    fast[0] += webmail.KEPT_S + 1
    result = draft(page, monkeypatch, tmp_path, edit=True, translate_to="previous")
    assert not result.ok and "holds no earlier text" in result.summary


# --------------------------------------------------------------------------- files


@pytest.fixture
def six(tmp_path) -> list[Path]:
    files = []
    for n in range(1, 7):
        folder = tmp_path / ("reports" if n < 5 else "more reports")
        folder.mkdir(exist_ok=True)
        files.append(folder / f"Report {n}.docx")
        files[-1].write_bytes(b"PK\x03\x04report")
    return files


def test_six_files_go_in_through_one_file_window(monkeypatch, fast, six, tmp_path, caplog):
    fake = FakeMail()
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    at = fast[0]
    with caplog.at_level("INFO", logger="voxling.skills.webmail"):
        result = run("web.mail_attach", {"attachments": [str(p) for p in six]}, mail_ctx(tmp_path))
    assert result.ok and result.verified is True and result.data["attached"] == [p.name for p in six]
    assert fake.dialogs_used == 1 and fake.attached == [p.name for p in six]
    assert fake.typed == " ".join(f'"{p.resolve()}"' for p in six), "every name in quotes, with its folder"
    assert [how for name, how in fake.acted if name == "Attach files"] == ["invoke"]
    assert "6 of 6 files in through one file window" in caplog.text and "Report" not in caplog.text
    assert fast[0] - at <= 12.0, "seconds on the stand-in's clock"


def test_one_file_still_goes_in_as_its_plain_path(monkeypatch, fast, deck, tmp_path):
    fake = FakeMail()
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    at = fast[0]
    assert run("web.mail_attach", {"attachments": [str(deck)]}, mail_ctx(tmp_path)).ok
    assert fake.typed == str(deck.resolve()) and fake.dialogs_used == 1 and fast[0] - at <= 5.0


def test_a_file_window_that_takes_one_name_gets_the_files_one_at_a_time(monkeypatch, fast, six, tmp_path, caplog):
    fake = FakeMail(one_at_a_time=True)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    with caplog.at_level("INFO", logger="voxling.skills.webmail"):
        result = run("web.mail_attach", {"attachments": [str(p) for p in six]}, mail_ctx(tmp_path))
    assert result.ok and result.verified is True and fake.attached == [p.name for p in six]
    assert fake.dialogs_used == 7 and "0 of 6 files in through one file window" in caplog.text


def test_files_the_email_shows_after_one_file_window_are_not_attached_again(monkeypatch, fast, six, tmp_path):
    class Four(FakeMail):
        """The page takes the first four of the names it is given together."""

        def _named(self):
            return super()._named()[:4]

    fake = Four()
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_attach", {"attachments": [str(p) for p in six]}, mail_ctx(tmp_path))
    assert result.ok and sorted(fake.attached) == [p.name for p in six], "each file once"
    assert fake.dialogs_used == 3


def test_an_attach_button_that_ignores_two_presses_costs_them_once(monkeypatch, fast, six, tmp_path):
    """24 Dec 2026: Invoke twice (10 s) before the posted click opened the file window, and again in every run. (In
    Gmail the posted click comes first since 25 Dec; Outlook on the web keeps the usual order.)"""
    def attach():
        fake = FakeMail(opens_with=("post_click", "mouse_click"), on_screen=True, service="outlook",
                        title="Mail - Outlook - Google Chrome")
        monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
        at = fast[0]
        result = run("web.mail_attach", {"attachments": [str(p) for p in six]}, mail_ctx(tmp_path))
        assert result.ok and fake.dialogs_used == 1, result.summary
        return [how for name, how in fake.acted if name == "Attach file"], fast[0] - at

    presses, first = attach()
    assert presses == ["invoke", "invoke", "post_click"]
    kept = json.loads(webmail._presses_path().read_text(encoding="utf-8"))
    assert kept == {"chrome|outlook|attach button": "post_click"}, "which press, where: nothing of the user's"
    webmail._PRESS_WORKED.clear()  # Voxling starts again: only the file is left
    monkeypatch.setattr(webmail, "_presses_loaded", False)
    presses, second = attach()
    assert presses == ["post_click"] and second <= first - 8.0 and second <= 12.0


def test_a_real_click_is_not_remembered_between_runs(monkeypatch):
    monkeypatch.setitem(webmail._PRESS_WORKED, ("chrome", "gmail", "attach button"), "mouse_click")
    webmail._save_presses()
    assert json.loads(webmail._presses_path().read_text(encoding="utf-8")) == {}


def test_a_file_window_that_is_just_opening_is_waited_for(monkeypatch, fast, deck, tmp_path, caplog):
    """A page that keeps a press until its scripts are ready answers it late; while its file window opens, the page
    shows no attach button for a moment. Voxling gave up right there ("the attach button is gone"), with the file
    window about to show: Chrome, on a page whose scripts were ready 12.5 s after it loaded."""
    class Late(FakeMail):
        gone, looks = False, 0

        def _press(self, how):
            self.presses += 1  # no press opens anything by itself

        def elements(self, hwnd):
            out = super().elements(hwnd)
            if self.presses >= 2 and hwnd == self.hwnd and not self.dialog_open and not self.attached:
                self.gone = True
                return [e for e in out if e.name != "Attach files"]
            return out

        def file_dialogs(self, hwnd):
            if self.gone and not self.attached:
                self.looks += 1
                self.dialog_open = self.dialog_open or self.looks >= 3
            return super().file_dialogs(hwnd)

    fake = Late(on_screen=True)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    with caplog.at_level("INFO", logger="voxling.skills.webmail"):
        result = run("web.mail_attach", {"attachments": [str(deck)]}, mail_ctx(tmp_path))
    assert result.ok and result.verified is True and fake.attached == [deck.name], result.summary
    assert [how for name, how in fake.acted if name == "Attach files"] == ["post_click", "invoke"], "no press on top of it"
    assert "came late" in caplog.text and "is gone" not in caplog.text


# --------------------------------------------------------------------------- the whole page is not read over and over


def reads_of(page) -> list[int]:
    """Counts the reads of every control of the page (0.6 to 0.75 s each in the real Gmail on 24 Dec 2026)."""
    count, real = [0], page.elements

    def elements(hwnd):
        count[0] += 1
        return real(hwnd)

    page.elements = elements
    return count


def test_a_read_of_the_whole_page_is_used_again_until_something_is_done_to_the_page(fast):
    class Screen:
        reads = 0

        def elements(self, hwnd):
            self.reads += 1
            return [self.reads]

        def post_ctrl_key(self, hwnd, letter):
            return True

        def body_lines(self, element):
            return []

    screen = Screen()
    page = webmail._Page(screen)
    first = page.elements(1)
    first.append("changed by the one who asked")
    assert page.elements(1) == [1] and screen.reads == 1, "one right after the other: read once, and each gets its own list"
    assert page.elements(2) == [2], "another window"
    assert page.body_lines(None) == [] and page.elements(2) == [2], "reading something changes nothing"
    assert page.post_ctrl_key(2, "v") and page.elements(2) == [3], "after a key the page is read anew"
    fast[0] += webmail.PAGE_KEPT_S
    assert page.elements(2) == [4], "and when the read is no longer fresh: the page may have changed by itself"
    assert getattr(page, "clipboard_free", None) is None, "a call the screen does not have stays missing"


def test_every_wait_for_the_page_looks_less_often_than_a_read_is_kept():
    """A wait that looked sooner would see the same read again, and so see a change that much later."""
    assert webmail.PAGE_KEPT_S < min(webmail.STEP_S, webmail.SAME_STEP_S, webmail.SETTLE_STEP_S / 2)
    assert {"act", "post_ctrl_key", "post_click", "select_text", "fill_file_name"} <= webmail._PAGE_CHANGERS
    assert webmail._PAGE_CHANGERS <= {name for name in vars(webmail.MailUI) if not name.startswith("_")}


def test_bringing_a_text_back_reads_the_whole_page_three_times_not_nine(monkeypatch, fast, tmp_path):
    """The stand-in page was read in 0.14 s, so nine reads looked like nothing; in the real Gmail they were six seconds."""
    page, _model, english, _first = translated(monkeypatch, tmp_path)
    reads = reads_of(page)
    back = draft(page, monkeypatch, tmp_path, "bring back the english one", edit=True, translate_to="English")
    assert back.ok and back.verified is True and words(page) == english, back.summary
    assert reads[0] <= 3, reads[0]


def test_a_translation_reads_the_whole_page_four_times_not_thirteen(monkeypatch, fast, tmp_path):
    """Once to find the email, once after the copy and the model's answer (the user may have changed the email
    meanwhile), and twice for the subject: before it is set and to see that it took."""
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip")
    reads = reads_of(page)
    result = draft(page, monkeypatch, tmp_path, "translate the email body to arabic", edit=True, translate_to="Arabic")
    assert result.ok and result.verified is True, result.summary
    assert reads[0] <= 4, reads[0]
