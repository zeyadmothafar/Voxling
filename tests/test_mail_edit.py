"""Changing the email Voxling already opened, and right-to-left bodies that are checked before they are claimed.

On 20 Dec the user asked for the Gmail draft's body in Arabic: Voxling called web.mail_draft again, which opened a
second draft in a new tab. Then it was asked for a right-to-left body; it clicked and pasted, said it was done,
and the body still ran left to right. Now a change goes to the open draft (``edit``, also when the model asks for
a new one while the request changes the old one), an Arabic body is made right to left with the service's own
button, and the direction is read back from where the body's lines sit: "checked", "set but couldn't check", or
NOT right to left, never a guess.

A fake browser window (``tests.test_browser_tasks.FakeMail``) and a fake Outlook: no browser, no Office, no mail.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from voxling.core.types import Element
from voxling.skills import office, webmail
from voxling.skills.base import REGISTRY
from voxling.skills.runner import DraftTracker, SkillRunner
from voxling.win.input import cf_html, rtl_html, rtl_text

from tests.test_browser_tasks import FakeMail, fast, launched, mail_ctx, ok, pc, run, settings, window  # noqa: F401

ARABIC_BODY = "عزيزي زياد،\nمرفق ملخص البيانات المالية المفصل.\nمع التحية"


@pytest.fixture(autouse=True)
def _fresh_tip():
    webmail.forget_rtl_tip()
    office._LAST_OUTLOOK.clear()
    yield
    webmail.forget_rtl_tip()


@dataclass
class EditMail(FakeMail):
    """The Gmail compose window of the 20 Dec draft: subject, To and body fields and (when Gmail's
    right-to-left editing support is on) a right-to-left button that works on the selected body."""
    body: str = "Dear Ziad, please find attached the detailed summary."
    subject: str = "Financial summary"
    to: str = ""
    rtl_button: bool = True
    rtl_works: bool = True
    direction: str = "ltr"
    reads: bool = True  # the screen can tell which side the lines sit on
    takes_text: bool = True  # UI Automation's set_value changes the body (real Gmail: it does not)
    selected: int = 0
    # A posted Ctrl+V: "replace" puts the clipboard over the selected body (as a browser does), "append" adds it at
    # the end (a page where the selection was lost), "nothing" (keys that never arrive).
    paste: str = ""  # default: "replace" when set_value works, else "nothing" (an old fake page)
    html_dir: bool = True  # the page keeps dir="rtl" of pasted HTML (Gmail might drop it)
    direction_keys: bool = False  # Windows has a right-to-left keyboard, so the browser's own direction keys work
    clip: tuple = ("text", "the user's own clipboard")
    clip_restored: int = 0
    undo: list = None  # bodies before each paste, for Ctrl+Z
    pasted: int = 0

    def __post_init__(self):
        self.undo = []
        if not self.paste:
            self.paste = "replace" if self.takes_text else "nothing"

    def elements(self, hwnd):
        out = [e for e in super().elements(hwnd) if e.name not in ("Subject", "Message Body")]
        if hwnd == self.dialog_hwnd:
            return out
        out += [Element(50, "field", "Subject", value=self.subject),
                Element(51, "combobox", "To recipients", value=self.to),
                Element(52, "field", "Message Body", value=self.body)]
        if self.rtl_button:
            out.append(Element(53, "button", "Right-to-left (Ctrl-Right Shift)", actions=frozenset({"invoke"})))
        return out

    def act(self, element, action, text=""):
        if action == "set_value" and element.name in ("Subject", "To recipients", "Message Body"):
            self.acted.append((element.name, action))
            if self.takes_text:
                attr = {"Subject": "subject", "To recipients": "to", "Message Body": "body"}[element.name]
                setattr(self, attr, text)
                if attr == "body":
                    self.direction = "ltr"  # new text comes in left to right
            return ok()
        if element.name.startswith("Right-to-left"):
            self.acted.append((element.name, action))
            if self.rtl_works and self.selected:
                self.direction = "rtl"
            return ok()
        return super().act(element, action, text)

    def text_direction(self, element):
        return self.direction if self.reads else ""

    def select_text(self, element):
        self.selected += 1
        return True

    def caret_start(self, element):
        return True

    def post_direction(self, hwnd, rtl):
        self.acted.append(("direction keys", "posted"))
        if self.direction_keys:
            self.direction = "rtl" if rtl else "ltr"
        return True

    def read_text(self, element):
        return {"Message Body": self.body, "Subject": self.subject, "To recipients": self.to}.get(element.name)

    def clipboard_save(self):
        return [self.clip]

    def clipboard_put(self, text, html, rtl):
        self.clip = ("voxling", text, html, rtl)
        return 7

    def clipboard_restore(self, saved, seq):
        self.clip, self.clip_restored = saved[0], self.clip_restored + 1
        return True

    def post_ctrl_key(self, hwnd, letter):
        self.acted.append((f"ctrl+{letter}", "posted"))
        if letter == "z":
            if self.undo:
                self.body, self.direction = self.undo.pop()
            return True
        if self.paste == "nothing" or self.clip[0] != "voxling":
            return True
        _kind, text, html, _rtl = self.clip
        self.undo.append((self.body, self.direction))
        self.pasted += 1
        self.body = text if self.paste == "replace" else f"{self.body}\n{text}"
        self.direction = "rtl" if html and 'dir="rtl"' in html and self.html_dir else "ltr"
        return True


def _edit(fake, monkeypatch, tmp_path, **args):
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    return run("web.mail_draft", {"edit": True, **args}, mail_ctx(tmp_path))


def test_the_body_is_changed_in_the_open_draft_and_no_second_email_opens(monkeypatch, fast, launched, tmp_path):
    fake = EditMail()
    result = _edit(fake, monkeypatch, tmp_path, body=ARABIC_BODY)
    assert not launched, "no browser was started: no second email"
    assert fake.body == ARABIC_BODY and result.ok
    assert result.summary.startswith("Changed the email already open in Gmail; no new email was opened.")
    assert "Changed and checked: body." in result.summary
    # Arabic: right to left by default, through the selected body and Gmail's button, checked on the screen.
    assert fake.selected == 1 and fake.direction == "rtl"
    assert "The body is right to left: checked on the screen." in result.summary
    assert result.verified is True and result.data["direction"] == "rtl"
    assert not any(name == "Send" for name, _ in fake.acted)


def test_subject_and_recipients_change_in_place_too(monkeypatch, fast, launched, tmp_path):
    fake = EditMail()
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    ctx = mail_ctx(tmp_path)
    ctx.request = "change the subject to الملخص المالي and send it to sam"  # a subject changes only when asked
    result = run("web.mail_draft", {"edit": True, "subject": "الملخص المالي", "to": ["sam@example.com"]}, ctx)
    assert not launched and result.ok and fake.subject == "الملخص المالي" and fake.to == "sam@example.com"
    assert result.data["changed"] == ["subject", "to"] and "direction" not in result.data  # no body: no direction
    assert fake.body.startswith("Dear Ziad")


def test_without_gmails_right_to_left_button_it_is_not_claimed_and_the_setting_is_explained_once(
        monkeypatch, fast, launched, tmp_path):
    fake = EditMail(rtl_button=False, html_dir=False)  # a page that drops the pasted HTML's direction
    result = _edit(fake, monkeypatch, tmp_path, body=ARABIC_BODY)
    assert result.ok and fake.body == ARABIC_BODY, "the text itself changed"
    assert result.verified is False and result.data["direction"] == "ltr"
    assert result.data["direction_reason"] == "no_rtl_button"
    assert ("The body is NOT right to left yet (neither right to left text nor the browser's own direction keys "
            "changed it, and the email shows no right to left button). Do not say it is.") in result.summary
    assert ("direction keys", "posted") in fake.acted, "every other way was tried before Gmail's setting is named"
    assert "Right-to-left editing support" in result.summary and "Never try it with act" in result.summary
    again = _edit(fake, monkeypatch, tmp_path, rtl=True)
    assert "Right-to-left editing support" not in again.summary, "told once"
    assert "NOT right to left" in again.summary


def test_a_direction_the_screen_cannot_read_is_reported_as_set_but_unchecked(monkeypatch, fast, launched, tmp_path):
    fake = EditMail(reads=False)
    result = _edit(fake, monkeypatch, tmp_path, body=ARABIC_BODY)
    assert result.data["direction"] == "unchecked" and result.verified is None
    assert "you set it right to left but couldn't check it. Never say it is done." in result.summary
    assert "checked on the screen" not in result.summary


def test_a_button_that_changes_nothing_is_not_right_to_left(monkeypatch, fast, launched, tmp_path):
    fake = EditMail(rtl_works=False, html_dir=False)
    result = _edit(fake, monkeypatch, tmp_path, body=ARABIC_BODY)
    assert result.data["direction"] == "ltr" and result.data["direction_reason"] == "not_taken"
    assert result.verified is False and "NOT right to left" in result.summary


def test_the_direction_alone_is_checked_and_set(monkeypatch, fast, launched, tmp_path):
    fake = EditMail(body=ARABIC_BODY)
    result = _edit(fake, monkeypatch, tmp_path, rtl=True)
    assert result.ok and result.verified is True and fake.direction == "rtl"
    assert not any(action == "set_value" for _name, action in fake.acted), "the text was left as it is"
    fake.selected = 0
    again = _edit(fake, monkeypatch, tmp_path, rtl=True)
    assert again.verified is True and fake.selected == 0, "already right to left: nothing pressed"


def test_no_open_draft_changes_nothing_and_opens_nothing(monkeypatch, fast, launched, tmp_path):
    fake = EditMail(attach_buttons=0)  # no compose window in the browser
    result = _edit(fake, monkeypatch, tmp_path, body=ARABIC_BODY)
    assert not result.ok and result.data["reason"] == "no_compose" and not launched
    assert "No new email was opened" in result.summary and fake.body.startswith("Dear Ziad")


def test_a_text_the_page_did_not_take_is_said(monkeypatch, fast, launched, tmp_path):
    fake = EditMail(takes_text=False)
    result = _edit(fake, monkeypatch, tmp_path, body="Dear Ziad, the new text.")
    assert not result.ok and result.data["not_changed"] == ["body"] and "NOT changed: body" in result.summary


def test_a_new_arabic_draft_is_made_right_to_left_and_checked(monkeypatch, fast, launched, tmp_path):
    pc(monkeypatch, windows=[window(1, "chrome", "Inbox - Gmail - Google Chrome")])
    fake = EditMail(body="", subject="الملخص")
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_draft", {"service": "gmail", "subject": "الملخص", "body": ARABIC_BODY}, mail_ctx(tmp_path))
    assert len(launched) == 1 and result.ok and fake.direction == "rtl"
    assert "body=" not in launched[0][1] and fake.body == ARABIC_BODY and fake.pasted == 1, "pasted, not in the address"
    assert result.data["direction"] == "rtl" and "checked on the screen" in result.summary
    english = EditMail(subject="Summary")
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: english)
    result = run("web.mail_draft", {"service": "gmail", "subject": "Summary", "body": english.body}, mail_ctx(tmp_path))
    assert result.ok and "direction" not in result.data
    assert result.verified is True and result.data["email"]["body"] == english.body, "read back from the page"
    assert not english.pasted, "an English draft is left as the page made it"


# --------------------------------------------------------------------------- the runner: a change is an edit


def _runner(tmp_path):
    return SkillRunner(SimpleNamespace(**vars(settings()), confirmations=False, skills_enabled=True),
                       home=tmp_path, registry={"web.mail_draft": REGISTRY["web.mail_draft"]})


async def _call(r, request, args):
    r.drafts = DraftTracker(request)
    return await r.call("web.mail_draft", args, mode="background", confirm=None)


def test_a_second_draft_for_a_change_edits_the_first_and_attaches_nothing_twice(monkeypatch, fast, launched, tmp_path,
                                                                                caplog):
    pc(monkeypatch, windows=[window(1, "chrome", "Inbox - Gmail - Google Chrome")])
    deck = tmp_path / "Financial_Summary.docx"
    deck.write_bytes(b"PK\x03\x04" + b"x" * 100)
    fake = EditMail()
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    r = _runner(tmp_path)
    caplog.set_level("INFO", logger="voxling.skills.runner")

    async def main():
        first = await _call(r, "Save it on my desktop and then put it in a new Gmail draft and attach the document.",
                            {"service": "gmail", "subject": "Financial summary", "body": "Dear Ziad,",
                             "attachments": [str(deck)]})
        assert first["ok"], first
        assert fake.attached == [deck.name] and len(launched) == 1
        # 20 Dec 14:01:54: the same skill again, with every field and the same file.
        second = await _call(r, "I want the email draft to be in Arabic.",
                             {"service": "gmail", "to": ["sam@example.com"], "subject": "ملخص",
                              "body": ARABIC_BODY, "attachments": [str(deck)]})
        return second

    second = asyncio.run(main())
    assert second["ok"], second
    assert len(launched) == 1, "no second compose window"
    assert fake.attached == [deck.name], "the file is not attached twice"
    assert fake.body == ARABIC_BODY and fake.to == "sam@example.com" and fake.direction == "rtl"
    assert "editing it" in caplog.text


def test_a_request_for_another_email_still_opens_one(monkeypatch, fast, launched, tmp_path):
    pc(monkeypatch, windows=[window(1, "chrome", "Inbox - Gmail - Google Chrome")])
    fake = EditMail()
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    r = _runner(tmp_path)

    async def main():
        await _call(r, "Draft an email to Sam in Gmail.", {"service": "gmail", "to": ["sam@example.com"],
                                                            "subject": "Hi", "body": "Hello"})
        return await _call(r, "Now write another email to Dana.", {"service": "gmail", "to": ["dana@example.com"],
                                                                    "subject": "Hi", "body": "Hello"})

    out = asyncio.run(main())
    assert out["ok"] and len(launched) == 2, out


def test_the_change_patterns():
    assert DraftTracker("I want the email draft to be in Arabic.").mail_change
    assert DraftTracker("I want the body to be right to left.").mail_change
    assert DraftTracker("Add a professional email body.").mail_change
    assert DraftTracker("خلي الايميل بالعربي").mail_change
    assert not DraftTracker("Write a new email to Dana.").mail_change
    assert not DraftTracker("Make another copy of that draft.").mail_change
    assert not DraftTracker("Open the calculator.").mail_change


# --------------------------------------------------------------------------- Outlook on this PC (COM)


class _Mail:
    Class = 43

    def __init__(self, subject=""):
        self.To = self.CC = self.BCC = self.Body = self.HTMLBody = ""
        self.Subject, self.Sent = subject, False
        self.files: list[str] = []
        self.Attachments = SimpleNamespace(Add=self.files.append, Count=0)

    def Display(self, modal):
        self.Attachments.Count = len(self.files)


class _Outlook:
    Name = "Outlook"

    def __init__(self):
        self.mails: list[_Mail] = []
        self.Inspectors = SimpleNamespace(Count=0, Item=lambda i: SimpleNamespace(CurrentItem=self.mails[i - 1]))

    def CreateItem(self, kind):
        mail = _Mail()
        self.mails.append(mail)
        self.Inspectors.Count = len(self.mails)
        return mail


class _Com(office.ComLayer):
    def __init__(self):
        self.app = _Outlook()

    def call(self, fn, timeout):
        return fn()

    def active(self, progid):
        return self.app if progid == office.OUTLOOK else None

    def create(self, progid):
        return self.app

    def front(self, hwnd):
        pass


@pytest.fixture
def outlook():
    layer = _Com()
    previous = office.use_com_layer(layer)
    yield layer.app
    office.use_com_layer(previous)


def _office(name, tmp_path, **args):
    from voxling.skills.base import SkillContext
    from voxling.skills.runner import check_args

    checked, error = check_args(REGISTRY[name].params, args)
    assert not error, error
    return asyncio.run(REGISTRY[name].run(checked, SkillContext(settings=None, home=tmp_path)))


def test_outlook_arabic_body_is_html_right_to_left_and_unchecked_said_honestly(outlook, tmp_path):
    r = _office("office.outlook_draft", tmp_path, subject="الملخص", body=ARABIC_BODY)
    mail, = outlook.mails
    assert r.ok and not mail.Body and 'dir="rtl"' in mail.HTMLBody and "text-align:right" in mail.HTMLBody
    assert "مرفق ملخص البيانات المالية المفصل." in mail.HTMLBody
    assert r.data["direction"] == "unchecked" and "couldn't check it" in r.summary
    english = _office("office.outlook_draft", tmp_path, subject="Summary", body="Hi,\nattached.")
    assert outlook.mails[1].Body == "Hi,\r\nattached." and "direction" not in english.data


def test_outlook_edit_changes_the_open_draft_found_by_its_subject(outlook, tmp_path):
    _office("office.outlook_draft", tmp_path, subject="Financial summary", body="Dear Ziad,")
    other = outlook.CreateItem(0)  # another email the user is writing
    other.Subject = "Lunch"
    r = _office("office.outlook_draft", tmp_path, edit=True, body=ARABIC_BODY, to=["sam@example.com"])
    first = outlook.mails[0]
    assert r.ok and len(outlook.mails) == 2, "no new draft"
    assert first.To == "sam@example.com" and 'dir="rtl"' in first.HTMLBody and other.HTMLBody == ""
    assert "no new draft was opened" in r.summary and "couldn't check it" in r.summary


def test_outlook_edit_with_no_draft_open_opens_nothing(outlook, tmp_path):
    r = _office("office.outlook_draft", tmp_path, edit=True, body="New text")
    assert not r.ok and r.data["reason"] == "no_compose" and not outlook.mails


# --------------------------------------------------------------------------- the clipboard for a paste


def test_arabic_is_pasted_as_right_to_left_html_too():
    assert rtl_text(ARABIC_BODY) and not rtl_text("Dear Ziad, attached.")
    html = rtl_html("عزيزي زياد\n\nمع التحية")
    assert html.count('<div dir="rtl" style="text-align:right">') == 3 and "<br>" in html
    data = cf_html(html)
    head = data.split(b"<html>")[0].decode("ascii")
    fields = dict(line.split(":", 1) for line in head.strip().splitlines()[1:])
    assert data[int(fields["StartFragment"]):int(fields["EndFragment"])].decode("utf-8") == html
    assert data[int(fields["StartHTML"]):int(fields["EndHTML"])].decode("utf-8").startswith("<html>")


def test_the_paste_takes_html_only_in_a_browser_or_outlook(monkeypatch):
    from voxling.win import input as win_input

    sets: list[tuple] = []
    monkeypatch.setattr(win_input, "_clipboard_get_text", lambda: ("text", "the user's"))
    monkeypatch.setattr(win_input, "_clipboard_set_text", lambda text, html=None: sets.append((text, html)) or 1)
    monkeypatch.setattr(win_input, "_focused_password_box", lambda: False)
    monkeypatch.setattr(win_input, "_clipboard_seq", lambda: 1)
    backend = win_input.SendInputBackend(paste_restore_s=0.01) if hasattr(win_input, "SendInputBackend") else None
    if backend is None:
        pytest.skip("no SendInput backend class here")
    monkeypatch.setattr(backend, "_send_one", lambda ev, gen: True)
    for app, rich in (("chrome", True), ("outlook", True), ("notepad", False)):
        monkeypatch.setattr(win_input, "FOREGROUND_APP", lambda app=app: app)
        sets.clear()
        backend._paste("مرحبا بك يا زياد", backend._generation)
        assert sets and (sets[0][1] is not None) == rich, app
    monkeypatch.setattr(win_input, "FOREGROUND_APP", lambda: "chrome")
    sets.clear()
    backend._paste("Dear Ziad", backend._generation)
    assert sets[0][1] is None, "English stays plain text"
