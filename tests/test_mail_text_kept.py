"""The user never loses the text of a draft.

Voxling keeps the texts a draft held (``webmail.Kept``) so that "bring back the English one" is one paste. A review of
24 Dec 2026 found two ways in which that memory could cost the user their own words:

* a draft the user had changed after Voxling's change was written over with a kept text, and the change was kept
  nowhere ("translate to Arabic" pasted the Arabic of before, without the paragraph the user had added);
* the kept texts were told apart by browser window, not by draft, so "the previous one" could paste the text of
  another email into this one.

Here each of them is played on the stand-in page, with the user typing into it between two requests."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_browser_tasks import FakeMail, fast, launched, mail_ctx, run  # noqa: F401
from tests.test_mail_layout import SIGNATURE, TRIP, Model, RichMail, draft
from tests.test_mail_real_like import translated, words
from voxling.core import mail_html
from voxling.skills import summarize, webmail

MORE = "One more thing: bring your passport."


def typed(page, words_: str = MORE) -> None:
    """The user writes one more paragraph into the email, above its list."""
    assert "<ul" in page.html, page.html
    page.html = page.html.replace("<ul", f"<div>{words_}</div><ul", 1)


def said(page) -> str:
    return " ".join(text for _kind, text in words(page))


def kept_texts() -> list:
    """The texts Voxling holds of the emails the one browser window of these tests showed, oldest first."""
    assert len(webmail._KEPT) == 1, list(webmail._KEPT)
    return next(iter(webmail._KEPT.values()))


# --------------------------------------------------------------------------- 1: a draft the user changed


def test_a_draft_the_user_changed_is_translated_anew_not_written_over_with_a_kept_text(monkeypatch, fast, tmp_path):
    """Translate to Arabic, bring the English back, the user adds a paragraph, "translate to Arabic": the Arabic of
    before was pasted without the model, the paragraph was gone, and the result said restored and checked."""
    page, model, english, _first = translated(monkeypatch, tmp_path)
    back = draft(page, monkeypatch, tmp_path, "bring back the english one", edit=True, translate_to="English")
    assert back.ok and words(page) == english, back.summary
    typed(page)
    calls = len(model.calls)
    again = draft(page, monkeypatch, tmp_path, "translate the email body to arabic", edit=True, translate_to="Arabic")
    assert again.ok, again.summary
    assert MORE in said(page), "the paragraph the user wrote is still in the email (the stand-in model leaves it as it is)"
    assert len(model.calls) > calls and again.data.get("body_how") != "restored", "translated anew, with the model"
    assert "خطة الرحلة" in said(page), "and the rest is in Arabic"


def test_what_the_user_wrote_since_comes_back_after_an_undo(monkeypatch, fast, tmp_path):
    """The user adds a line to the Arabic text, then says "undo that": the English comes back, and the Arabic with
    the user's line is kept, so that one more "undo that" brings it back whole."""
    page, model, english, _first = translated(monkeypatch, tmp_path)
    typed(page, "سطر كتبه المستخدم")
    arabic_now = words(page)
    calls = len(model.calls)
    back = draft(page, monkeypatch, tmp_path, "undo that", edit=True, translate_to="previous")
    assert back.ok and back.data["body_how"] == "restored" and words(page) == english, back.summary
    assert webmail.CHANGED_SINCE in back.summary, "the worker is told that the user's own changes were kept"
    again = draft(page, monkeypatch, tmp_path, "undo that", edit=True, translate_to="previous")
    assert again.ok and words(page) == arabic_now, again.summary
    assert len(model.calls) == calls, "no model for either"


def test_bring_back_the_english_one_keeps_the_arabic_the_user_changed(monkeypatch, fast, tmp_path):
    page, _model, english, _first = translated(monkeypatch, tmp_path)
    typed(page, "سطر كتبه المستخدم")
    arabic_now = words(page)
    back = draft(page, monkeypatch, tmp_path, "bring back the english one", edit=True, translate_to="English")
    assert back.ok and back.data["body_how"] == "restored" and words(page) == english, back.summary
    kept = kept_texts()
    assert [(b.kind, b.text) for b in kept[-2].lines if b.text] == arabic_now, "the user's Arabic is the text before"


PICTURE = '<div>See the map: <img src="map.png" alt="map"></div>'


def test_a_changed_draft_that_cannot_be_kept_whole_is_left_alone(monkeypatch, fast, tmp_path):
    """Nothing is pasted over what could not be kept first: the user put a picture in, and the email cannot be copied
    (its lines could be read, but a body made again from lines would be without the picture)."""
    page, _model, _english, _first = translated(monkeypatch, tmp_path)
    page.html = page.html.replace("<ul", PICTURE + "<ul", 1)
    page.copy_fails = 99
    shown_now = page.html
    back = draft(page, monkeypatch, tmp_path, "undo that", edit=True, translate_to="previous")
    assert not back.ok and page.html == shown_now and not page.pastes[1:], back.summary
    assert back.data["not_changed"] == ["body"] and "could not be read at all" in back.summary


def test_a_changed_draft_that_cannot_be_copied_is_kept_from_its_lines(monkeypatch, fast, tmp_path):
    """Headings, paragraphs and lists can be kept from what the page shows, so the earlier text does come back, and
    the user's own words after one more "undo that"."""
    page, _model, english, _first = translated(monkeypatch, tmp_path)
    typed(page, "سطر كتبه المستخدم")
    arabic_now = words(page)
    page.copy_fails = 99
    back = draft(page, monkeypatch, tmp_path, "undo that", edit=True, translate_to="previous")
    assert back.ok and words(page) == english, back.summary
    again = draft(page, monkeypatch, tmp_path, "undo that", edit=True, translate_to="previous")
    assert again.ok and words(page) == arabic_now, again.summary


def test_an_email_that_is_as_voxling_left_it_is_still_one_paste(monkeypatch, fast, tmp_path):
    """The fast way stays: no copy and no model when the email is exactly the text that was kept."""
    page, model, english, _first = translated(monkeypatch, tmp_path)
    calls, copies = len(model.calls), page.copies
    back = draft(page, monkeypatch, tmp_path, "bring back the english one", edit=True, translate_to="English")
    again = draft(page, monkeypatch, tmp_path, "translate it to arabic again", edit=True, translate_to="Arabic")
    assert back.ok and again.ok and again.data["body_how"] == "restored", again.summary
    assert len(model.calls) == calls and page.copies == copies and words(page) != english


# --------------------------------------------------------------------------- 2: another email in the same window


FIRST = "## First plan\n\n- Call the bank on Monday\n- Send the first form"
SECOND = "## Trip plan\n\nHi Dana,\n\n- Flight at 9:40\n- Hotel: 3 nights"  # words the stand-in model translates


def two_emails(monkeypatch, tmp_path):
    """Voxling writes one email, then another one in the same browser window (a new tab takes the first one's place)."""
    page = RichMail(html=SIGNATURE, page_subject="")
    one = draft(page, monkeypatch, tmp_path, service="gmail", subject="First", body=FIRST)
    assert one.ok and "First plan" in said(page), one.summary
    page.html, page.page_subject, page.before = SIGNATURE, "Second", []  # the new email's tab
    two = draft(page, monkeypatch, tmp_path, service="gmail", subject="Second", body=SECOND)
    assert two.ok and "Trip plan" in said(page) and "First plan" not in said(page), two.summary
    return page, one, two


def test_the_previous_one_is_never_the_text_of_another_email(monkeypatch, fast, launched, tmp_path):
    page, _one, two = two_emails(monkeypatch, tmp_path)
    second = words(page)
    back = draft(page, monkeypatch, tmp_path, "undo that", edit=True, translate_to="previous")
    assert words(page) == second and "First plan" not in page.html, "the first email's text was pasted into the second"
    assert page.page_subject == "Second" and not back.ok and "holds no earlier text" in back.summary, back.summary
    assert two.undo is None and webmail.KEPT_NOTE not in two.summary, "nor is an undo step offered for it"


def test_a_translation_in_the_second_email_goes_back_to_its_own_text_only(monkeypatch, fast, launched, tmp_path):
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page, _one, _two = two_emails(monkeypatch, tmp_path)
    second = words(page)
    arabic = draft(page, monkeypatch, tmp_path, "translate it to arabic", edit=True, translate_to="Arabic")
    assert arabic.ok and arabic.undo, arabic.summary
    in_arabic = words(page)
    assert in_arabic != second
    for expected in (second, in_arabic, second, in_arabic):  # "undo that" goes between this email's own two texts
        back = draft(page, monkeypatch, tmp_path, "undo that", edit=True, translate_to="previous")
        assert back.ok and words(page) == expected and "First plan" not in page.html, back.summary
    assert {k.draft for k in kept_texts() if "First plan" in k.html} == {kept_texts()[0].draft}
    assert kept_texts()[0].draft != kept_texts()[-1].draft


def test_an_email_voxling_did_not_write_gets_no_text_of_the_one_before(monkeypatch, fast, launched, tmp_path):
    """The user opens a draft of their own in the window where Voxling wrote an email, and has it translated."""
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page = RichMail(html=SIGNATURE, page_subject="")
    one = draft(page, monkeypatch, tmp_path, service="gmail", subject="First", body=FIRST)
    assert one.ok, one.summary
    page.html, page.page_subject, page.before = TRIP + SIGNATURE, "Your trip", []  # the user's own draft
    own = words(page)
    arabic = draft(page, monkeypatch, tmp_path, "translate it to arabic", edit=True, translate_to="Arabic")
    assert arabic.ok and words(page) != own, arabic.summary
    in_arabic = words(page)
    for expected in (own, in_arabic, own):
        back = draft(page, monkeypatch, tmp_path, "undo that", edit=True, translate_to="previous")
        assert back.ok and words(page) == expected and "First plan" not in page.html, back.summary
    english = draft(page, monkeypatch, tmp_path, "bring back the english one", edit=True, translate_to="English")
    assert english.ok and words(page) == own and "First plan" not in page.html, english.summary


def test_the_same_text_in_two_emails_is_two_drafts(monkeypatch, fast, launched, tmp_path):
    """"Write the same email once more": the second one's kept text is its own, though the words are the same."""
    page = RichMail(html=SIGNATURE, page_subject="")
    assert draft(page, monkeypatch, tmp_path, service="gmail", subject="First", body=FIRST).ok
    first_draft = kept_texts()[-1].draft
    page.html, page.page_subject, page.before = SIGNATURE, "", []
    assert draft(page, monkeypatch, tmp_path, service="gmail", subject="Again", body=FIRST).ok
    kept = kept_texts()
    assert kept[-1].draft != first_draft and len([k for k in kept if k.draft == kept[-1].draft]) == 1


# --------------------------------------------------------------------------- 3: an email that cannot be copied


TABLE = "<table><tbody><tr><td>Mon</td><td>9:40</td></tr></tbody></table>"
QUOTED = ('<div class="gmail_quote"><div class="gmail_attr">On Monday someone wrote:</div>'
          '<blockquote class="gmail_quote">Can you send the plan?</blockquote></div>')


@pytest.mark.parametrize("more, what", [(PICTURE, "a picture"), (TABLE, "a table"), ("<hr>", "a line across"),
                                        ("<blockquote>as she said</blockquote>", "a quotation")])
def test_an_email_with_more_than_text_is_not_made_again_from_its_lines(monkeypatch, fast, tmp_path, caplog, more, what):
    """When the copy comes to nothing, Voxling can write an email again from the lines the page shows. Those lines do
    not tell a picture, a table or a quotation: such an email is left as it is (until 24 Dec 2026 it came back
    without them, and was called checked)."""
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page = RichMail(html=TRIP.replace("<ul", more + "<ul", 1) + SIGNATURE, page_subject="Your trip", copy_fails=99)
    held = page.html
    with caplog.at_level("INFO", logger="voxling.skills.webmail"):
        result = draft(page, monkeypatch, tmp_path, "translate it to arabic", edit=True, translate_to="Arabic")
    assert not result.ok and page.html == held and not page.pastes and not model.calls, (what, result.summary)
    assert result.data["not_changed"] == ["body"] and "could not be read at all" in result.summary
    assert "is not made again from the page: it holds" in caplog.text


def test_a_reply_that_cannot_be_copied_keeps_the_message_it_answers(monkeypatch, fast, tmp_path):
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page = RichMail(html=TRIP + SIGNATURE + QUOTED, page_subject="Re: the plan", copy_fails=99)
    held = page.html
    result = draft(page, monkeypatch, tmp_path, "translate it to arabic", edit=True, translate_to="Arabic")
    assert not result.ok and page.html == held and not model.calls, result.summary
    page.copy_fails = 0  # copied, it is translated, and the quoted message stays as it was, not translated
    result = draft(page, monkeypatch, tmp_path, "translate it to arabic", edit=True, translate_to="Arabic")
    assert result.ok and "خطة الرحلة" in said(page), result.summary
    assert '<blockquote class="gmail_quote">Can you send the plan?</blockquote>' in page.html
    assert not any("Can you send" in line for _prompt, lines in model.calls for line in lines)


def test_a_list_point_on_two_lines_is_written_again_as_one_point(monkeypatch, fast, tmp_path):
    """The page shows a point with a line break in it as two lines. Made again from the lines, it was two points."""
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip", copy_fails=99, splits=1)
    assert len(page.body_lines(None)) == len(mail_html.blocks(page.root)) + 1, "one point reads as two lines"
    result = draft(page, monkeypatch, tmp_path, "translate it to arabic", edit=True, translate_to="Arabic")
    assert result.ok and "wrote it again from the text the page shows" in result.summary, result.summary
    assert page.html.count("<li") == 2, "two points, as before"
    first = page.html.split("<li", 2)[1]
    assert "<br>" in first.split("</li>")[0], "with its line break"


def test_a_signature_the_page_marks_is_kept_without_its_two_dashes(monkeypatch, fast, tmp_path):
    """Gmail can be set to leave the "--" line out; the signature is then told by what the page calls it."""
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    sign = '<div><br></div><div dir="ltr" class="gmail_signature">Hi Dana,<div>Sam Lee</div></div>'
    page = RichMail(html=TRIP + sign, page_subject="Your trip", copy_fails=99)
    result = draft(page, monkeypatch, tmp_path, "translate it to arabic", edit=True, translate_to="Arabic")
    assert result.ok and "خطة الرحلة" in said(page), result.summary
    sent = [line for _prompt, lines in model.calls for line in lines]
    assert "Sam Lee" not in sent and sent.count("Hi Dana,") == 1, "the signature was not sent to be translated"
    under = [b.text for b in mail_html.blocks(mail_html.split_tail(page.root)[1]) if b.text]
    assert under == ["Hi Dana,", "Sam Lee"] and 'class="gmail_signature"' in page.html, under
    assert "-- " not in page.html, "and no line of dashes was added"


def test_lines_that_cannot_be_read_richly_are_not_made_again(monkeypatch, fast, tmp_path):
    """Without the read that tells what else the body holds, nothing is written again."""
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip", copy_fails=99)
    page.body_read = lambda element, rich=False: None
    held = page.html
    result = draft(page, monkeypatch, tmp_path, "translate it to arabic", edit=True, translate_to="Arabic")
    assert not result.ok and page.html == held and not model.calls, result.summary


# --------------------------------------------------------------------------- 4: a change that goes wrong and stays


def test_a_translation_that_goes_wrong_and_cannot_be_undone_does_not_cost_the_text(monkeypatch, fast, tmp_path):
    """The paste comes out wrong, Ctrl+Z does nothing, and the paste back of the old body comes out wrong too. Until
    24 Dec 2026 the old text was kept only after a paste that worked, so nothing held it any more."""
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip", takes="half", undoes=False)
    english = words(page)
    puts = []
    put = page.clipboard_put
    page.clipboard_put = lambda text, html, rtl: (puts.append((text, html)), put(text, html, rtl))[1]
    wrong = draft(page, monkeypatch, tmp_path, "translate it to arabic", edit=True, translate_to="Arabic")
    assert not wrong.ok and "Sam Lee" not in page.html, "the email is not as it was: " + wrong.summary
    assert webmail.STILL_HELD in wrong.summary, "the worker is told that the text is held, and how to put it back"
    # The paste back of the old body carries its words as plain text too: a browser that cannot read the clipboard's
    # HTML takes that, and an empty string would empty the email.
    old_text = puts[-1][0]
    assert "Hi Dana," in old_text and "- Flight at 9:40" in old_text and "Trip plan" in old_text, old_text
    page.takes, page.undoes = "all", True  # the page takes pastes again
    back = draft(page, monkeypatch, tmp_path, "put it back", edit=True, translate_to="previous")
    assert back.ok and words(page) == english, back.summary
    assert "Sam Lee" in page.html and page.html.count("Sam Lee") == 1, "with its signature, once"


def test_a_new_body_that_goes_wrong_and_cannot_be_undone_does_not_cost_the_text(monkeypatch, fast, tmp_path):
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip", takes="half", undoes=False)
    english = words(page)
    wrong = draft(page, monkeypatch, tmp_path, "write it shorter", edit=True,
                  body="## Short plan\n\n- Fly at 9:40\n- Three nights\n- Back on Friday\n- Bring the papers")
    assert not wrong.ok and "Sam Lee" not in page.html and webmail.STILL_HELD in wrong.summary, wrong.summary
    page.takes, page.undoes = "all", True
    back = draft(page, monkeypatch, tmp_path, "put it back", edit=True, translate_to="previous")
    assert back.ok and words(page) == english and page.html.count("Sam Lee") == 1, back.summary


def test_a_change_that_was_undone_leaves_nothing_to_put_back(monkeypatch, fast, tmp_path):
    """The old text is kept before the paste; when the paste is undone the email is simply as it was."""
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip", takes="half")
    english = words(page)
    wrong = draft(page, monkeypatch, tmp_path, "translate it to arabic", edit=True, translate_to="Arabic")
    assert not wrong.ok and words(page) == english and webmail.STILL_HELD not in wrong.summary, wrong.summary
    back = draft(page, monkeypatch, tmp_path, "undo that", edit=True, translate_to="previous")
    assert not back.ok and words(page) == english and "holds no earlier text" in back.summary, back.summary


# --------------------------------------------------------------------------- 5: the user's clipboard


def test_a_copy_without_html_does_not_cost_the_user_their_clipboard(monkeypatch, fast, tmp_path):
    """The browser's copy changes the clipboard but holds no HTML. Until 24 Dec 2026 nothing noted that the clipboard
    had changed, so the user's own was not put back, and the next step kept the browser's copy as theirs."""
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip", plain_copies=99)
    mine = page.clip
    result = draft(page, monkeypatch, tmp_path, "translate it to arabic", edit=True, translate_to="Arabic")
    assert result.ok and "wrote it again from the text the page shows" in result.summary, result.summary
    assert page.clip == mine, "the user's own clipboard is back"


def test_the_clipboard_is_put_back_when_a_copy_without_html_is_all_that_happened(fast):
    page = RichMail(html=TRIP + SIGNATURE, plain_copies=99)
    mine = page.clip
    page.selected = True
    with webmail._Clip(page) as clip:
        assert clip.copied(1) == (None, "no_html")
        assert page.clip[0] == "page words"
    assert page.clip == mine
    with webmail._Clip(page) as clip:  # ...and what the user copied meanwhile stays
        assert clip.copied(1) == (None, "no_html")
        page.clip = ("text", "copied by the user meanwhile")
        page._changed()
    assert page.clip == ("text", "copied by the user meanwhile")


# --------------------------------------------------------------------------- 6: files that are called attached


class First(FakeMail):
    """A page that takes only the first of the names it is given together (a file box for one file)."""

    def _named(self):
        return super()._named()[:1]


def files_named(tmp_path, *names) -> list[Path]:
    out = []
    for i, name in enumerate(names):
        folder = tmp_path / f"folder {i}"
        folder.mkdir()
        out.append(folder / name)
        out[-1].write_bytes(b"%PDF-1.4 test")
    return out


def attach(monkeypatch, tmp_path, fake, files):
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    return run("web.mail_attach", {"attachments": [str(p) for p in files]}, mail_ctx(tmp_path))


@pytest.mark.parametrize("names", [("Quarterly sales report 2026 north.pdf", "Quarterly sales report 2026 south.pdf"),
                                   ("plan.pdf", "trip plan.pdf"), ("notes.txt", "notes.txt")])
def test_one_chip_is_never_proof_of_two_files(monkeypatch, fast, tmp_path, caplog, names):
    """Two names alike in their first 24 characters, one name inside another, the same name from two folders: one
    chip named both. Until 24 Dec 2026 both were called attached and checked when only one had arrived."""
    files = files_named(tmp_path, *names)
    fake = First()
    with caplog.at_level("INFO", logger="voxling.skills.webmail"):
        result = attach(monkeypatch, tmp_path, fake, files)
    assert sorted(fake.attached) == sorted(names), "each file is in the email, once"
    assert result.ok and result.verified is True and fake.dialogs_used == 2, result.summary
    assert "too alike at their start to tell their chips apart" in caplog.text and "Quarterly" not in caplog.text


ALIKE = [f"Quarterly sales report 2026 part {n}.docx" for n in range(1, 7)]


def test_six_files_with_names_alike_take_two_file_windows_not_six(monkeypatch, fast, tmp_path, caplog):
    """Names alike in their first 24 characters are common ("... report 2026 part 1", "part 2"). One at a time, six
    of them took 25.7 s in a real browser. The first goes in by itself; its chip holds its whole name, so the others
    go in together, each proven by a chip with its own whole name."""
    files = files_named(tmp_path, *ALIKE)
    assert webmail.told_apart(files) == ([], files)
    fake = FakeMail()
    with caplog.at_level("INFO", logger="voxling.skills.webmail"):
        result = attach(monkeypatch, tmp_path, fake, files)
    assert result.ok and result.verified is True and sorted(fake.attached) == sorted(ALIKE), result.summary
    assert fake.dialogs_used == 2, "one for the first, one for the other five"
    assert "5 of 5 files with names alike in through one file window" in caplog.text


def test_names_alike_on_a_page_that_takes_one_name_are_each_attached_once(monkeypatch, fast, tmp_path):
    files = files_named(tmp_path, *ALIKE[:4])
    fake = First()
    result = attach(monkeypatch, tmp_path, fake, files)
    assert result.ok and sorted(fake.attached) == sorted(ALIKE[:4]), "each once: never a second time"
    assert fake.dialogs_used == 4  # the first; the batch, which took one name; the other two


def test_names_alike_on_a_page_that_cuts_names_go_in_one_at_a_time(monkeypatch, fast, tmp_path):
    """A chip that does not hold the whole name of the first file proves nothing about the others: no file window
    for several, so no file can arrive without being seen and then be attached a second time."""
    class Cuts(FakeMail):
        def elements(self, hwnd):
            out = super().elements(hwnd)
            for e in out:
                if "quarterly" in e.name.casefold() and e.role not in ("field", "document"):
                    e.name = e.name.replace(".docx", "")[:60]
            return out

    files = files_named(tmp_path, *ALIKE[:3])
    fake = Cuts()
    result = attach(monkeypatch, tmp_path, fake, files)
    assert result.ok and sorted(fake.attached) == sorted(ALIKE[:3]) and fake.dialogs_used == 3, result.summary


def test_a_longer_name_or_one_inside_another_stays_out_of_the_file_window_for_several(tmp_path):
    from voxling.win.uia import Element

    def el(role: str, name: str) -> Element:
        return Element(1, role, name)

    shown, same, longer, inside, holder = files_named(
        tmp_path, "Quarterly sales report 2026 part 1.docx", "Quarterly sales report 2026 part 2.docx",
        "Quarterly sales report 2026 part 3 final.docx", "Quarterly sales report 2026.docx",
        "A Quarterly sales report 2026.docx")
    chip = [el("link", f"Attachment: {shown.name}. Press enter to view the attachment")]
    assert webmail.by_whole_name(chip, shown, [same, longer, inside, holder]) == [same, holder]
    assert webmail.by_whole_name([el("link", "Attachment: Quarterly sales report 2026 pa...")], shown, [same]) == []


def test_files_with_names_of_their_own_still_go_in_through_one_file_window(monkeypatch, fast, tmp_path):
    files = files_named(tmp_path, "Report 1.docx", "Report 2.docx", "Budget 2026.xlsx", "plan.pdf", "trip plan.pdf")
    together, alone = webmail.told_apart(files)
    assert [p.name for p in alone] == ["plan.pdf"], "only the name that is inside another one"
    fake = FakeMail()
    result = attach(monkeypatch, tmp_path, fake, files)
    assert result.ok and result.verified is True and fake.dialogs_used == 2 and len(fake.attached) == 5


def test_a_page_that_takes_one_name_does_not_cost_half_a_minute(monkeypatch, fast, tmp_path):
    """Fewer chips than names: the wait for the others was the whole 30 s before each file was given by itself,
    slower than giving them one by one from the start."""
    files = files_named(tmp_path, "Report 1.docx", "Budget 2026.xlsx", "Notes for Dana.txt")
    fake = First()
    at = fast[0]
    result = attach(monkeypatch, tmp_path, fake, files)
    assert result.ok and sorted(fake.attached) == sorted(p.name for p in files) and fake.dialogs_used == 3
    assert fast[0] - at <= 12.0, f"{fast[0] - at:.1f} s on the stand-in's clock"


def test_a_file_window_that_takes_none_of_several_names_is_given_up_in_ten_seconds(monkeypatch, fast, tmp_path):
    files = files_named(tmp_path, "Report 1.docx", "Budget 2026.xlsx", "Notes for Dana.txt")
    fake = FakeMail(one_at_a_time=True)
    at = fast[0]
    result = attach(monkeypatch, tmp_path, fake, files)
    assert result.ok and sorted(fake.attached) == sorted(p.name for p in files), result.summary
    assert fast[0] - at <= webmail.CHIPS_FIRST_S + 12.0, f"{fast[0] - at:.1f} s on the stand-in's clock"


# --------------------------------------------------------------------------- 7: an email that was open before


class Two:
    """Two browser windows with an email each: one of the user's own that was open before (a draft popped out into
    a window), which comes first, and the one the browser opens for Voxling. One clipboard for both."""

    def __init__(self, old, new):
        self.old, self.new, self.owner, self.alive = old, new, {}, []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def windows(self):
        return [*self.old.windows(), *self.new.windows()]

    def _of(self, first):
        if isinstance(first, int) and not isinstance(first, bool):
            return self.old if first in (self.old.hwnd, self.old.dialog_hwnd) else self.new
        return self.owner.get(id(first), self.new)

    def elements(self, hwnd):
        page = self._of(hwnd)
        out = page.elements(hwnd)
        self.alive.append(out)
        self.owner.update({id(e): page for e in out})
        return out

    def __getattr__(self, name):
        def call(*args, **kwargs):
            page = self._of(args[0]) if args else self.new
            if page is not self.new:
                page.clip, page.seq = self.new.clip, self.new.seq
            try:
                return getattr(page, name)(*args, **kwargs)
            finally:
                if page is not self.new:
                    self.new.clip, self.new.seq = page.clip, page.seq

        return call


def own_draft(**more):
    return RichMail(html=TRIP + SIGNATURE, page_subject="Your trip", hwnd=300, dialog_hwnd=400, open_before=True, **more)


def untouched(old) -> bool:
    return old.html == TRIP + SIGNATURE and not old.pastes and not old.attached and old.page_subject == "Your trip"


def test_a_new_email_never_lands_in_a_draft_that_was_open_before(monkeypatch, fast, launched, tmp_path):
    """The first window with an attach button was taken for the new email (as before this round too): a draft of the
    user's in a window of its own got the new body and the files."""
    old, new = own_draft(), RichMail(html=SIGNATURE, page_subject="Second")
    file, = files_named(tmp_path, "Budget 2026.xlsx")
    result = draft(Two(old, new), monkeypatch, tmp_path, service="gmail", subject="Second", body=SECOND,
                   attachments=[str(file)])
    assert untouched(old), "the user's own draft was written into"
    assert result.ok and "Trip plan" in said(new) and new.attached == ["Budget 2026.xlsx"], result.summary
    assert result.data["email"]["subject"] == "Second", "and what is read back is the new email"


def test_while_the_new_email_does_not_show_the_other_one_is_left_alone(monkeypatch, fast, launched, tmp_path):
    """The new email is still loading (or the browser asks to sign in). The worker is told to come back with
    ``edit``: that change is meant for the new email, never for the one that was open before."""
    class Late(RichMail):
        shows = False

        def windows(self):
            return super().windows() if self.shows else []

    old, new = own_draft(), Late(html=SIGNATURE, page_subject="Second")
    ui = Two(old, new)
    first = draft(ui, monkeypatch, tmp_path, service="gmail", subject="Second", body=SECOND)
    assert untouched(old) and first.verified is None and first.data.get("other_email_left_alone"), first.summary
    assert webmail.LEFT_ALONE.strip() in first.summary
    again = draft(ui, monkeypatch, tmp_path, edit=True, body=SECOND)
    assert untouched(old) and not again.ok and again.data.get("other_email_left_alone"), again.summary
    file, = files_named(tmp_path, "Budget 2026.xlsx")
    attached = run("web.mail_attach", {"attachments": [str(file)]}, mail_ctx(tmp_path))
    assert untouched(old) and not attached.ok, attached.summary
    new.shows = True  # now it is there: the change goes into it
    late = draft(ui, monkeypatch, tmp_path, edit=True, body=SECOND)
    assert late.ok and untouched(old) and "Trip plan" in said(new), late.summary


def test_a_title_that_changes_does_not_make_the_users_email_the_new_one(monkeypatch, fast, launched, tmp_path):
    """The user answers an email in Gmail's own tab, whose title counts the unread mail. One arrives while Voxling's
    new email is still loading: the title changes, the email does not."""
    class Counting(RichMail):
        looked = 0

        def windows(self):
            Counting.looked += 1
            self.title = f"Inbox ({Counting.looked}) - Gmail"
            return super().windows()

    class Late(RichMail):
        def windows(self):
            return []

    old = Counting(html=TRIP + SIGNATURE, page_subject="Your trip", hwnd=300, dialog_hwnd=400, open_before=True)
    first = draft(Two(old, Late(html=SIGNATURE, page_subject="Second")), monkeypatch, tmp_path, service="gmail",
                  subject="Second", body=SECOND)
    assert untouched(old) and first.verified is None and first.data.get("other_email_left_alone"), first.summary
    assert Counting.looked > 2


def test_an_email_from_before_that_cannot_be_read_again_is_left_alone(monkeypatch, fast, launched, tmp_path):
    class Breaks(RichMail):
        reads = 0

        def elements(self, hwnd):
            Breaks.reads += 1
            if Breaks.reads > 4:
                raise OSError("the page did not answer")
            return super().elements(hwnd)

    old = Breaks(html=TRIP + SIGNATURE, page_subject="Your trip", hwnd=300, dialog_hwnd=400, open_before=True)
    new = RichMail(html=SIGNATURE, page_subject="Second")
    try:
        draft(Two(old, new), monkeypatch, tmp_path, service="gmail", subject="Second", body=SECOND)
    except OSError:
        pass  # the read that looks for emails at all may fail the call: what matters is the draft
    assert old.html == TRIP + SIGNATURE and not old.pastes and not old.attached


def test_a_change_goes_to_the_email_voxling_opened_not_to_the_one_before(monkeypatch, fast, launched, tmp_path):
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    old, new = own_draft(), RichMail(html=SIGNATURE, page_subject="Second")
    ui = Two(old, new)
    assert draft(ui, monkeypatch, tmp_path, service="gmail", subject="Second", body=SECOND).ok
    arabic = draft(ui, monkeypatch, tmp_path, "translate it to arabic", edit=True, translate_to="Arabic")
    assert arabic.ok and untouched(old) and "خطة الرحلة" in said(new), arabic.summary
    # The other email stands in front: the model is told which one was changed, so it can say so or ask.
    assert arabic.data.get("other_email_left_alone") is True and webmail.PASSED_OVER.strip() in arabic.summary


def test_nothing_is_said_about_another_email_when_there_is_none(monkeypatch, fast, launched, tmp_path):
    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    page = RichMail(html=SIGNATURE, page_subject="Second")
    assert draft(page, monkeypatch, tmp_path, service="gmail", subject="Second", body=SECOND).ok
    arabic = draft(page, monkeypatch, tmp_path, "translate it to arabic", edit=True, translate_to="Arabic")
    assert arabic.ok and "other_email_left_alone" not in arabic.data and "Another email" not in arabic.summary


def test_once_voxlings_email_is_gone_the_user_means_their_own(monkeypatch, fast, launched, tmp_path):
    """The new email was seen, and then sent or closed. "Translate this email" is then about the one that is open."""
    class Closes(RichMail):
        closed = False

        def windows(self):
            return [] if self.closed else super().windows()

    model = Model()
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    old, new = own_draft(), Closes(html=SIGNATURE, page_subject="Second")
    ui = Two(old, new)
    assert draft(ui, monkeypatch, tmp_path, service="gmail", subject="Second", body=SECOND).ok
    new.closed = True
    arabic = draft(ui, monkeypatch, tmp_path, "translate this email to arabic", edit=True, translate_to="Arabic")
    assert arabic.ok and "خطة الرحلة" in said(old), arabic.summary


def test_a_new_email_in_the_window_that_showed_another_one_is_the_new_one(monkeypatch, fast, tmp_path):
    """The user writes in Gmail's own window; the new email opens there as a tab. The window is the same, what it
    shows is not."""
    from tests.test_browser_tasks import pc, window
    from voxling.skills import browsers

    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip", open_before=True)

    def launch(browser, url):
        page.html, page.page_subject, page.before = SIGNATURE, "Second", []  # the new tab comes to the front
        return True, "Opened"

    monkeypatch.setattr(browsers, "LAUNCH", launch)
    result = draft(page, monkeypatch, tmp_path, service="gmail", subject="Second", body=SECOND)
    assert result.ok and "Trip plan" in said(page) and result.data.get("other_email_left_alone") is None, result.summary


def test_an_email_open_before_is_not_looked_at_again_when_none_was(monkeypatch, fast, launched, tmp_path):
    """Nothing is slower when no email was open: the page is read no more often for a change."""
    page = RichMail(html=SIGNATURE, page_subject="Second")
    assert draft(page, monkeypatch, tmp_path, service="gmail", subject="Second", body=SECOND).ok
    assert not webmail._OPEN_BEFORE


# --------------------------------------------------------------------------- a job that is called over


class Slow(Model):
    """A text model that answers after ``seconds`` (of real time)."""

    def __init__(self, seconds: float):
        super().__init__()
        self.seconds = seconds

    async def stream(self, messages, **kw):
        import asyncio

        await asyncio.sleep(self.seconds)
        async for part in super().stream(messages, **kw):
            yield part


def run_until(name: str, args: dict, ctx, limit: float, then: float):
    """Run a skill as the runner does, give it up after ``limit`` seconds, and wait ``then`` more for its thread."""
    import asyncio

    from voxling.skills.base import REGISTRY

    async def go():
        try:
            return await asyncio.wait_for(REGISTRY[name].run(args, ctx), limit)
        except asyncio.TimeoutError:
            return None
        finally:
            await asyncio.sleep(then)

    return asyncio.run(go())


def test_nothing_is_pasted_after_the_job_was_called_over(monkeypatch, tmp_path, caplog):
    """The skill's limit ends the call, not its thread: the thread got the translation a moment later and pasted it
    into the user's browser after the job was over (24 Dec 2026). Real time here: the model is the one that is slow."""
    model = Slow(0.6)
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    monkeypatch.setattr(webmail, "SLEEP", lambda s: None)
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip")
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: page)
    ctx = mail_ctx(tmp_path)
    ctx.request = "translate it to arabic"
    with caplog.at_level("INFO", logger="voxling.skills.webmail"):
        result = run_until("web.mail_draft", {"edit": True, "translate_to": "Arabic"}, ctx, limit=0.2, then=1.2)
    assert result is None, "the call was given up"
    assert page.html == TRIP + SIGNATURE and not page.pastes, "and its thread pasted nothing afterwards"
    assert page.clip == ("text", "the user's own clipboard")
    assert "given up while its thread was at work" in caplog.text


def test_a_model_that_does_not_answer_in_time_ends_the_translation_with_a_reason(monkeypatch, tmp_path):
    model = Slow(30.0)
    monkeypatch.setattr(summarize, "provider_for", lambda ctx: model)
    monkeypatch.setattr(webmail, "SLEEP", lambda s: None)
    monkeypatch.setattr(webmail, "TRANSLATE_WAIT_S", 0.3)
    page = RichMail(html=TRIP + SIGNATURE, page_subject="Your trip")
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: page)
    result = run_until("web.mail_draft", {"edit": True, "translate_to": "Arabic"}, mail_ctx(tmp_path), limit=5.0, then=0.0)
    assert result is not None and not result.ok and page.html == TRIP + SIGNATURE and not page.pastes, result
    assert "did not answer in time" in result.summary or "no text model" in result.summary, result.summary


def test_the_time_for_the_text_model_fits_in_the_time_of_the_skill():
    """Both model calls share one budget; with every read and paste at its longest a translation still ends by
    itself, with a reason, before the runner would cut it off."""
    around = (webmail.COPY_WAIT_S + webmail.SELECT_WAIT_S * 2) * 3 + 2 * (
        webmail.PASTE_WAIT_S + webmail.CLEAR_WAIT_S + webmail.CLIP_FREE_WAIT_S + webmail.UNDO_WAIT_S * webmail.UNDOS)
    assert webmail.TRANSLATE_WAIT_S + around + 40 <= webmail.SKILL_TIMEOUT_S, around
