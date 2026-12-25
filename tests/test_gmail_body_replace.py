"""The 20 Dec Gmail job, end to end in fakes: "summarise the Excel file, put it in Word, put it in a Gmail email,
translate the body to Arabic, make it right to left".

What went wrong on the user's PC (Voxling 0.5.3, runs 20261220-164841, -165058 and -165338):

* a second office.word_new made Document2 beside Document1 for "more detailed and better formatted";
* office.word_save without a path asked "Saves the changes over the Word file on disk?" for a document that had
  never been saved, then failed ("never saved");
* office.word_read asked first for a path that led to no file, then went through at once with the real path;
* web.mail_draft edit could not change Gmail's body (UI Automation's set_value does nothing there), and the model
  pasted with act four times on top of it: the English, then two Arabic copies, in one body;
* the screen check said "yes" to that body.

Now the body is replaced by selecting only the body (UI Automation) and pasting the new body over it as HTML and text
(a Ctrl+V posted to the browser window), then read back: exactly once, nothing else; the user's clipboard is put
back. act refuses to paste into a body that has text. A second office.word_new changes the first document.

Fakes only: ``tests.test_mail_edit.EditMail`` for the browser, the fake Word of ``tests.test_skills_office``.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_browser_tasks import fast, launched, mail_ctx, pc, run, settings, window  # noqa: F401
from tests.test_excel_to_word import call, runner, word_docs  # noqa: F401
from tests.test_mail_edit import ARABIC_BODY, EditMail
from tests.test_skills_office import com  # noqa: F401
from voxling.brain.live import prompt as live_prompt
from voxling.brain.live.resolve import Observation, Prepared
from voxling.brain.live.tools import LiveTools
from voxling.core.commands import parse_line
from voxling.core.types import Element, ElementTable, WindowInfo
from voxling.skills import office, webmail
from voxling.skills.base import REGISTRY, FunctionSkill, SkillContext, SkillResult
from voxling.skills.runner import DraftTracker, SkillRunner
from voxling.win.input import body_html, cf_html

ENGLISH = "Dear Ziad,\nHere is the summary of the financial report.\nTotal assets are 2,201,000."
ARABIC_2 = "ملخص التقرير المالي: إجمالي الأصول 2,201,000 وإجمالي الديون 19,000.\nمع خالص التحية"


def _edit(fake, monkeypatch, tmp_path, **args):
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    return run("web.mail_draft", {"edit": True, **args}, mail_ctx(tmp_path))


# --------------------------------------------------------------------------- the body is replaced, once


def test_the_body_is_replaced_by_a_paste_over_the_whole_body_once(monkeypatch, fast, launched, tmp_path):
    fake = EditMail(body=ENGLISH, takes_text=False, paste="replace")  # real Gmail: set_value changes nothing
    result = _edit(fake, monkeypatch, tmp_path, body=ARABIC_BODY)
    assert result.ok and result.verified is True and not launched
    assert fake.body == ARABIC_BODY and fake.pasted == 1, "one paste, over the selected body"
    assert fake.selected >= 1 and ("ctrl+v", "posted") in fake.acted
    assert not any(action == "set_value" for name, action in fake.acted if name == "Message Body")
    assert result.data["body_how"] == "paste" and result.data["changed"] == ["body"]
    assert "exactly the new text, once, and nothing else" in result.summary
    assert result.data["email"]["body"] == ARABIC_BODY, "the result says what the email shows now"
    assert fake.clip == ("text", "the user's own clipboard") and fake.clip_restored == 1, "the clipboard came back"
    assert fake.direction == "rtl" and result.data["direction"] == "rtl"


def test_a_translation_replaces_the_body_and_never_adds_to_it(monkeypatch, fast, launched, tmp_path):
    fake = EditMail(body=ENGLISH, takes_text=False, paste="replace")
    first = _edit(fake, monkeypatch, tmp_path, body=ARABIC_BODY)
    second = _edit(fake, monkeypatch, tmp_path, body=ARABIC_2)
    assert first.ok and second.ok and second.verified is True
    assert fake.body == ARABIC_2, "only the second text: no English, no first Arabic copy"
    assert "Dear" not in fake.body and "مرفق" not in fake.body
    again = _edit(fake, monkeypatch, tmp_path, body=ARABIC_2)
    assert again.ok and fake.pasted == 2, "the same text again pastes nothing"
    assert "already held exactly that text" in again.summary


def test_the_right_to_left_body_goes_on_the_clipboard_as_html_with_dir_rtl(monkeypatch, fast, launched, tmp_path):
    html = body_html(ARABIC_BODY, True)
    assert html.count('<div dir="rtl" style="text-align:right">') == 3
    assert body_html("Hi\n\nBye", False) == '<div dir="ltr">Hi</div><div dir="ltr"><br></div><div dir="ltr">Bye</div>'
    assert b'<body dir="ltr">' in cf_html(body_html("Hi", False), rtl=False)
    assert b'<body dir="rtl">' in cf_html(html)
    seen = []
    fake = EditMail(body=ENGLISH, takes_text=False, paste="replace")
    put = fake.clipboard_put
    fake.clipboard_put = lambda text, h, rtl: seen.append((text, h, rtl)) or put(text, h, rtl)
    _edit(fake, monkeypatch, tmp_path, body=ARABIC_BODY)
    text, h, rtl = seen[0]
    assert text == ARABIC_BODY and h == html and rtl is True


def test_the_read_back_catches_old_text_left_in_the_body_and_undoes_it(monkeypatch, fast, launched, tmp_path):
    # A page where the selection was lost: the paste lands at the end, beside the old text.
    fake = EditMail(body=ENGLISH, takes_text=False, paste="append")
    result = _edit(fake, monkeypatch, tmp_path, body=ARABIC_BODY)
    assert not result.ok and result.verified is False and result.data["not_changed"] == ["body"]
    assert fake.body == ENGLISH, "each wrong paste was undone: the body is as it was"
    assert fake.pasted == 2, "tried once more, then stopped"
    assert [a for a, how in fake.acted if how == "posted"].count("ctrl+z") == 2
    assert "came out with other text still in the body" in result.summary
    assert "Voxling undid that" in result.summary and "Never paste or type into the body with act" in result.summary
    assert "Changed and checked" not in result.summary


def test_a_wrong_paste_that_cannot_be_undone_is_said_as_it_is(monkeypatch, fast, launched, tmp_path):
    fake = EditMail(body=ENGLISH, takes_text=False, paste="append")
    fake.post_ctrl_key = (lambda orig: (lambda hwnd, letter: True if letter == "z" else orig(hwnd, letter)))(
        fake.post_ctrl_key)
    result = _edit(fake, monkeypatch, tmp_path, body=ARABIC_BODY)
    assert not result.ok and "could NOT be undone" in result.summary and "Tell the user exactly that" in result.summary
    assert fake.pasted == 1, "no second paste on top of a body that is already wrong"


def test_the_body_check_counts_copies_by_words_not_by_where_they_sit():
    check = webmail.body_check
    assert check(ARABIC_BODY, ARABIC_BODY, ENGLISH) == "ok"
    assert check(ARABIC_BODY.replace("\n", ""), ARABIC_BODY, ENGLISH) == "ok", "the browser joins its paragraphs"
    # Chromium read the line with numbers back in another order (Chrome, Edge and Brave, 20 Dec).
    reordered = "19,000 وإجمالي الديون 2,201,000ملخص التقرير المالي: إجمالي الأصول .مع خالص التحية"
    assert check(reordered, ARABIC_2, ENGLISH) == "ok"
    assert check(f"{ARABIC_BODY}\n{ARABIC_BODY}", ARABIC_BODY, ENGLISH) == "duplicate"
    assert check(f"{ENGLISH}\n{ARABIC_BODY}", ARABIC_BODY, ENGLISH) == "leftover"
    assert check(ENGLISH, ARABIC_BODY, ENGLISH) == "unchanged"
    assert check("\u200f" + ARABIC_BODY + "\u200b", ARABIC_BODY, "") == "ok", "invisible marks do not count"


def test_without_a_clipboard_to_put_back_nothing_is_pasted(monkeypatch, fast, launched, tmp_path):
    fake = EditMail(body=ENGLISH, takes_text=True)
    fake.clipboard_save = lambda: None  # busy, or too big to keep
    result = _edit(fake, monkeypatch, tmp_path, body=ARABIC_BODY)
    assert fake.pasted == 0 and not result.ok and fake.body == ENGLISH
    assert "the clipboard was busy" in result.summary, "and its layout is never lost by setting it as one string"
    empty = EditMail(body="", takes_text=True)
    empty.clipboard_save = lambda: None
    result = _edit(empty, monkeypatch, tmp_path, body="Dear Ziad, attached.")
    assert result.ok and result.data["body_how"] == "set_value" and empty.body == "Dear Ziad, attached.", "one line can"


def test_right_to_left_alone_turns_the_body_where_it_is(monkeypatch, fast, launched, tmp_path):
    fake = EditMail(body=ARABIC_BODY, rtl_button=False, takes_text=False, paste="replace", direction_keys=True)
    result = _edit(fake, monkeypatch, tmp_path, rtl=True)
    assert result.ok and result.verified is True and fake.direction == "rtl" and fake.body == ARABIC_BODY
    assert fake.pasted == 0 and "checked on the screen" in result.summary, "the browser's own keys: nothing is pasted"


# --------------------------------------------------------------------------- reading the open email


def test_web_mail_read_says_what_the_open_email_holds(monkeypatch, fast, tmp_path):
    fake = EditMail(body=ARABIC_BODY, to="sam@example.com", direction="rtl")
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_read", {}, mail_ctx(tmp_path))
    assert result.ok and result.data["body"] == ARABIC_BODY and result.data["subject"] == "Financial summary"
    assert result.data["to"] == "sam@example.com" and result.data["direction"] == "rtl"
    assert "COMPLETE new body" in result.summary and not fake.acted, "it changes nothing"
    assert REGISTRY["web.mail_read"].read_only


def test_web_mail_read_lists_the_files_the_email_shows():
    elements = [Element(1, "link", "Attachment: Financial Summary.docx. Press enter to view the attachment"),
                Element(2, "button", "Remove attachment Financial Summary.docx"),
                Element(3, "field", "Message Body", value="see report.pdf")]
    assert webmail._chips(elements) == ["Financial Summary.docx"], "the body's own words are not attachments"


def test_a_new_draft_is_read_back_from_the_page(monkeypatch, fast, launched, tmp_path):
    pc(monkeypatch, windows=[window(1, "chrome", "Inbox - Gmail - Google Chrome")])
    fake = EditMail(body="Hello Sam,\n\n--\nZiad's signature", subject="Hi")
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_draft", {"service": "gmail", "subject": "Hi", "body": "Hello Sam,"}, mail_ctx(tmp_path))
    assert result.ok and result.verified is True and "read back" in result.summary, "a signature is fine"
    missing = EditMail(body="", subject="Hi")
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: missing)
    result = run("web.mail_draft", {"service": "gmail", "subject": "Hi", "body": "Hello Sam,"}, mail_ctx(tmp_path))
    assert result.ok and result.verified is None, "never a failure: a retry would open a second email"
    assert "does not show the body" in result.summary and "never a new email" in result.summary


# --------------------------------------------------------------------------- act never pastes into a full body


def _obs(body_value: str, focused: bool = False, title: str = "Compose Mail - Gmail - Google Chrome") -> Observation:
    elements = [Element(50, "field", "Subject", value="Financial summary", rect=(10, 10, 300, 20)),
                Element(52, "field", "Message Body", value=body_value, focused=focused, rect=(10, 60, 600, 300))]
    win = WindowInfo(hwnd=100, title=title, app="chrome")
    return Observation(frame=None, table=ElementTable(elements=elements, window=win), window=win)


def _guard(obs: Observation, *lines: str) -> list[str]:
    tools = SimpleNamespace(_body_aimed=False, skills=SimpleNamespace(enabled=True, names=lambda: ["web.mail_draft"]))
    out = []
    for line in lines:
        cmd = parse_line(line)
        out.append(LiveTools._mail_body_typing(tools, Prepared([cmd], line, None), obs))
    return out


def test_act_refuses_to_paste_into_a_body_that_has_text_and_names_the_skill():
    said, = _guard(_obs("Dear Ziad, here is the summary."), 'paste #52 "إليك ملخص المستند"')
    assert "Nothing was typed" in said and '"web.mail_draft"' in said and '"edit": true' in said
    assert "COMPLETE" in said and "web.mail_read" in said
    # The 20 Dec lines: click the body, press ctrl+a, paste (no target: it lands where the click put the focus).
    click, keys, paste = _guard(_obs("Dear Ziad"), "click #52", "press ctrl+a", 'paste "ملخص"')
    assert not click and not keys and paste, "the paste after a click on the body is refused"
    assert _guard(_obs("Dear Ziad", focused=True), 'type "more"')[0], "typing into the focused body too"


def test_act_still_types_into_an_empty_body_and_into_other_fields():
    assert _guard(_obs(""), 'paste #52 "Hello Sam"') == [""], "an empty body takes typed text"
    assert _guard(_obs("Dear Ziad"), 'type #50 "New subject"') == [""], "the subject is not the body"
    assert _guard(_obs("Dear Ziad", title="Untitled - Notepad"), 'paste #52 "x"') == [""], "not a web email"
    tools = SimpleNamespace(_body_aimed=False, skills=SimpleNamespace(enabled=False, names=lambda: []))
    assert LiveTools._mail_body_typing(tools, Prepared([parse_line('paste #52 "x"')], "", None),
                                       _obs("Dear Ziad")) == "", "no skill to do it instead: the keyboard it is"


# --------------------------------------------------------------------------- one Word document per job


def _talk(r: SkillRunner, request: str, name: str, **args):
    r.drafts = DraftTracker(request)
    return call(r, name, **args)


def test_a_second_word_new_for_the_same_document_changes_it(com, runner, word_docs):
    first = _talk(runner, "Open the calculations sheet, summarize it and put the summary in a new Word document.",
                  "office.word_new", title="Financial summary", text="Assets 2.2 million.\nDebt 19 thousand.")
    assert first["ok"], first
    docs = com.running[office.WORD].docs
    assert len(docs) == 1
    second = _talk(runner, "I want the information to be more detailed and formatted in a better way.",
                   "office.word_new", title="Financial summary", paragraphs=[
                       {"style": "Heading 1", "text": "Assets"}, {"text": "Total assets: 2,201,000."},
                       {"style": "Heading 1", "text": "Debt"}, {"text": "Total debt: 19,000."}])
    assert second["ok"], second
    assert len(com.running[office.WORD].docs) == 1, "no Document2"
    assert [p[0] for p in docs[0].paras] == ["Financial summary", "Assets", "Total assets: 2,201,000.", "Debt",
                                             "Total debt: 19,000."], "the old text is gone, the new one is there once"
    assert second["data"]["replaced"] and "instead of making a second one" in second["summary"]
    # "Put it in a Word document" in the same conversation: the same document again.
    third = _talk(runner, "Put it in a Word document.", "office.word_new", title="Financial summary", text="Short.")
    assert third["ok"] and len(com.running[office.WORD].docs) == 1


def test_a_retry_in_the_same_request_changes_the_document_it_made(com, runner, word_docs):
    request = "Summarize it and put the summary in a new Word document."
    r = runner
    r.drafts = DraftTracker(request)
    call(r, "office.word_new", title="Summary", text="One.")
    call(r, "office.word_new", title="Summary", text="One, better.")
    assert len(com.running[office.WORD].docs) == 1
    call(r, "office.word_new", title="Letter to the landlord", text="Dear landlord,\nThe heating is broken.")
    assert len(com.running[office.WORD].docs) == 2, "other content in the same request is a document of its own"


def test_a_separate_copy_or_a_new_document_is_made_when_asked(com, runner, word_docs):
    _talk(runner, "Put the summary in a Word document.", "office.word_new", title="Summary", text="One.")
    _talk(runner, "Make a separate copy of it in Arabic.", "office.word_new", title="ملخص", text="واحد.")
    assert len(com.running[office.WORD].docs) == 2
    _talk(runner, "Now write it in a new Word document, shorter.", "office.word_new", title="Summary", text="1.")
    assert len(com.running[office.WORD].docs) == 3


def test_asking_to_add_goes_to_the_end_of_the_same_document(com, runner, word_docs):
    _talk(runner, "Put the summary in a Word document.", "office.word_new", title="Summary", text="One.")
    out = _talk(runner, "Add a line about the debt.", "office.word_new", text="Debt: 19,000.")
    assert out["ok"] and out["skill"] == "office.word_append", out
    doc, = com.running[office.WORD].docs
    assert [p[0] for p in doc.paras] == ["Summary", "One.", "Debt: 19,000."]


def test_the_model_cannot_aim_word_new_at_a_document_of_its_choosing(com, runner, word_docs):
    word = com.running.get(office.WORD)
    out = _talk(runner, "Write my notes in Word.", "office.word_new", text="Notes.", document="Report.docx")
    assert out["ok"] and not out["data"].get("replaced"), "a new document, never one the user has open"
    del word


def test_a_closed_document_means_a_new_one_after_all(com, runner, word_docs):
    _talk(runner, "Put the summary in a Word document.", "office.word_new", title="Summary", text="One.")
    com.running[office.WORD].docs.clear()  # the user closed it
    out = _talk(runner, "Make it more detailed.", "office.word_new", title="Summary", text="One. Two.")
    assert out["ok"] and out["skill"] == "office.word_new" and not out["data"].get("replaced"), out
    assert len(com.running[office.WORD].docs) == 1


# --------------------------------------------------------------------------- no needless approvals


def test_reading_a_file_voxling_made_or_one_that_is_not_there_asks_nothing(tmp_path):
    from voxling.skills.files import _users_root

    ctx = SkillContext(settings=None, home=tmp_path)
    # A guessed user name ("C:\\Users\\User\\..."): no such profile, nothing to read, nothing asked; the run says
    # "no file". A missing file in a system folder still asks (tests/test_audit3_security.py).
    guessed = _users_root() / "NoSuchUserVoxlingTest" / "Desktop" / "Financial Summary.docx"
    assert office._source_risk([str(guessed)], ctx).level == "safe"
    made = tmp_path / "AppData" / "Roaming" / "Financial Summary.docx"
    made.parent.mkdir(parents=True)
    made.write_bytes(b"PK\x03\x04")
    assert office._source_risk([str(made)], ctx).level == "confirm", "AppData still asks for a file of the user's"
    mine = SkillContext(settings=None, home=tmp_path, made=(str(made),))
    assert office._source_risk([str(made)], mine).level == "safe", "a document Voxling just made asks nothing"


def test_a_wrong_folder_for_a_file_voxling_made_means_that_file(tmp_path):
    made = tmp_path / "Desktop" / "Financial Summary.docx"
    made.parent.mkdir(parents=True)
    made.write_bytes(b"PK\x03\x04")
    (tmp_path / "Documents").mkdir()
    ctx = SkillContext(settings=None, home=tmp_path, made=(str(made),))
    guessed = str(tmp_path.parent / "User" / "Desktop" / "Financial Summary.docx")
    assert office._found(guessed, ctx) == str(made)
    plain = SkillContext(settings=None, home=tmp_path)
    assert Path(office._found(guessed, plain)) == made, "found on the user's own Desktop by its name"


def test_saving_a_document_that_was_never_saved_asks_where_or_goes_where_the_user_said(tmp_path, monkeypatch):
    seen: list[dict] = []

    async def save(args, ctx):
        seen.append(dict(args))
        return SkillResult(True, "Saved.", {"document": "Financial summary.docx", "was": args.get("document"),
                                            "path": args.get("path")})

    real = REGISTRY["office.word_save"]
    stand_in = FunctionSkill("office.word_save", real.summary, real.params, save, real.describe_fn, real.risk_fn)
    asked: list = []

    async def confirm(request):
        asked.append(request)
        return True

    async def never_saved(skill, args):
        return ("document", "Document2", "Financial summary.docx")

    monkeypatch.setattr(office, "never_saved_file", never_saved)
    (tmp_path / "Desktop").mkdir()
    (tmp_path / "Documents").mkdir()
    r = SkillRunner(SimpleNamespace(confirmations=True, skills_enabled=True, save_ask=True, save_folder=""),
                    home=tmp_path, registry={"office.word_save": stand_in})
    r.drafts = DraftTracker("Yes, save the file on my desktop and then go to Gmail.")
    out = asyncio.run(r.call("office.word_save", {}, mode="background", confirm=confirm))
    assert out["ok"], out
    assert not asked, "no 'save over the file on disk?' for a document with no file"
    assert seen[0]["document"] == "Document2" and Path(seen[0]["path"]).parent == tmp_path / "Desktop"
    # Nothing said about where: the question where to save, as for every new file (never a yes/no about disk).
    r.drafts = DraftTracker("Save it.")
    out = asyncio.run(r.call("office.word_save", {}, mode="background", confirm=confirm))
    assert out["status"] == "asking" and not asked and len(seen) == 1, out


def test_where_to_save_carries_over_a_request_the_service_cut_in_two():
    from voxling.brain.live.asked import NEW, goes_on

    first = "Yes, save the file on my desktop and then go to Gmail."
    for rest in ("And then attach this file to the email.", "then open Gmail", "ثم افتح الايميل"):
        assert goes_on(rest, first, NEW, cut=True), rest
    assert not goes_on("Write a letter to the bank", first, NEW, cut=True)


# --------------------------------------------------------------------------- the screen check


def test_the_screen_check_question_for_an_email_body_rules_out_duplicates():
    q = live_prompt.done_question("Can you put the summary in Arabic language in this email body?")
    assert "the body contains only the requested text, once, in the requested language" in q
    assert "duplicated paragraphs" in q and "two languages mixed mean no" in q
    q = live_prompt.done_question("Can you put the summary in Arabic language?", "Compose Mail - Gmail - Chrome")
    assert "only the requested text, once" in q, "the email in front is enough"
    assert "only the requested text" not in live_prompt.done_question("Open the calculator.", "Calculator")
    assert "the same paragraph twice" in live_prompt.CHECK_SYSTEM


def test_the_prompt_says_replace_never_append():
    from voxling.brain import prompt

    assert "always give the COMPLETE new body" in prompt.DOCUMENT_WORKFLOW
    assert "write the whole body translated: replace, never add" in prompt.DOCUMENT_WORKFLOW
    assert "Never paste or type into an email's body with act" in prompt.DOCUMENT_WORKFLOW
    assert "paste the whole body text again" not in webmail.rtl_summary("ltr", "no_rtl_button", "gmail")


@pytest.fixture(autouse=True)
def _tip():
    webmail.forget_rtl_tip()
    yield
    webmail.forget_rtl_tip()
