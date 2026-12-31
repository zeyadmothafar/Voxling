"""A new email that was given no subject gets one that fits its text.

31 Dec 2026: "write an email that ..." put a good text into a new Gmail email and left the subject empty. The model is
asked for a subject wherever it writes a body; when it gives none, one is taken from the body's own words. A subject
that is there is never replaced. Fakes only: no browser, no Outlook, no mail, no model."""
from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from voxling.skills import mail_subject, webmail
from voxling.skills.base import REGISTRY, SkillContext, load_all

from tests.test_browser_tasks import fast, launched, mail_ctx, pc, run, window  # noqa: F401
from tests.test_mail_edit import ARABIC_BODY, EditMail, _edit, _fresh_tip, _office, outlook  # noqa: F401

BODY = "Hi Sam,\n\nThe team lunch moves to Friday at noon.\n\nKind regards,\nRobin"
SUBJECT = "The team lunch moves to Friday at noon"


# =========================================================================== the subject from the body


@pytest.mark.parametrize("body, subject", [
    (BODY, SUBJECT),
    ("Dear Sam,\nI hope you are doing well. I wanted to let you know that the garden plan is ready.", "The garden plan is ready"),
    ("Hi Sam, the printer on floor two is broken.", "The printer on floor two is broken"),
    ("Hi Sam the printer on floor two is broken", "Hi Sam the printer on floor two is broken"),
    ("السلام عليكم ورحمة الله وبركاته\nموعد الحفل يوم الجمعة", "موعد الحفل يوم الجمعة"),
    ("## Plan for the spring fair\n\nHi Sam,\nhere is the plan.", "Plan for the spring fair"),
    ("Hello Sam,\n\n## **Garden** report\n- roses\n- tulips", "Garden report"),
    ("Can you send me the tickets?", "Can you send me the tickets?"),
    ("Beste Sam,\n\nIk hoop dat het goed met je gaat. De vergadering is verplaatst naar dinsdag.\n\nGroeten,\nRobin",
     "De vergadering is verplaatst naar dinsdag"),
    ("Hola Sam:\n\nEspero que estés bien. La reunión pasa al martes.\n\nSaludos", "La reunión pasa al martes"),
    ("Bonjour Sam,\n\nLa réunion est déplacée à mardi.\n\nCordialement", "La réunion est déplacée à mardi"),
    ("مرحبا سام،\n\nأتمنى أن تكون بخير. تم نقل الاجتماع إلى يوم الثلاثاء.\n\nمع التحية", "تم نقل الاجتماع إلى يوم الثلاثاء"),
    ("**See [the plan](https://example.com/plan)** for the fair", "See the plan for the fair"),
])
def test_the_subject_is_the_first_thing_the_email_says(body, subject):
    assert mail_subject.for_body(body) == subject


def test_a_long_sentence_is_cut_at_a_whole_word_or_clause():
    long = ("The yearly garden fair of the neighbourhood association needs forty volunteers who can carry tables, chairs "
            "and plants from early in the morning")
    got = mail_subject.for_body(long)
    assert long.startswith(got) and long[len(got)] in " ," and len(got) <= mail_subject.MOST_CHARS
    assert len(got.split()) <= mail_subject.MOST_WORDS
    assert mail_subject.for_body("The fair is on Saturday, so please bring your own chairs and tables and a few plants"
                                 ) == "The fair is on Saturday"


@pytest.mark.parametrize("body", ["", "   \n", "Hi Sam,\n\nKind regards,\nRobin"[:8], "Hi Sam,", "Hi Sam,\n\nThanks!",
                                  "https://example.com/a"])
def test_a_body_that_says_nothing_gives_no_subject(body):
    assert mail_subject.for_body(body) == ""


def test_a_file_path_never_becomes_a_subject():
    got = mail_subject.for_body("C:\\Users\\sam\\plan.docx\nThe plan is attached.")
    assert got == "The plan is attached"


@pytest.mark.parametrize("said, none", [
    ("write an email to sam without a subject", True), ("leave the subject empty", True), ("mail zonder onderwerp", True),
    ("un correo sin asunto", True), ("un mail sans objet", True), ("ايميل بدون موضوع", True),
    ("write an email to sam about the lunch", False), ("", False)])
def test_no_subject_is_added_when_the_user_wants_none(said, none):
    ctx = SimpleNamespace(request=said, lines=())
    assert (mail_subject.missing({"body": BODY}, ctx) == "") is none


# =========================================================================== Gmail and Outlook on the web


def _sent_subject(url: str) -> str:
    query = parse_qs(urlsplit(url).query)
    return (query.get("su") or query.get("subject") or [""])[0]


@pytest.mark.parametrize("service, title", [("gmail", "Inbox - Gmail - Google Chrome"),
                                            ("outlook", "Mail - Outlook - Google Chrome")])
def test_a_new_web_email_without_a_subject_gets_one(monkeypatch, fast, launched, tmp_path, service, title):  # noqa: F811
    pc(monkeypatch, windows=[window(1, "chrome", title)])
    monkeypatch.setattr(webmail, "OUTLOOK_DESKTOP", lambda: False)
    fake = EditMail(body=BODY, subject=SUBJECT, service=service, title=title)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_draft", {"service": service, "body": BODY}, mail_ctx(tmp_path))
    assert len(launched) == 1 and _sent_subject(launched[0][1]) == SUBJECT
    assert result.ok and f'"{SUBJECT}"' in result.summary and "Tell the user" in result.summary


def test_a_subject_the_user_gave_is_kept_and_an_empty_email_gets_none(monkeypatch, fast, launched, tmp_path):  # noqa: F811
    pc(monkeypatch, windows=[window(1, "chrome", "Inbox - Gmail - Google Chrome")])
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: EditMail(body=BODY, subject="Lunch"))
    result = run("web.mail_draft", {"service": "gmail", "subject": "Lunch", "body": BODY}, mail_ctx(tmp_path))
    assert _sent_subject(launched[0][1]) == "Lunch" and "No subject was given" not in result.summary
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: EditMail(body="", subject=""))
    run("web.mail_draft", {"service": "gmail"}, mail_ctx(tmp_path))
    assert _sent_subject(launched[1][1]) == ""


def test_an_arabic_email_gets_an_arabic_subject(monkeypatch, fast, launched, tmp_path):  # noqa: F811
    pc(monkeypatch, windows=[window(1, "chrome", "Inbox - Gmail - Google Chrome")])
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: EditMail(body="", subject="مرفق ملخص البيانات المالية المفصل"))
    assert run("web.mail_draft", {"service": "gmail", "body": ARABIC_BODY}, mail_ctx(tmp_path)).ok
    assert _sent_subject(launched[0][1]) == "مرفق ملخص البيانات المالية المفصل"


def test_a_text_written_into_an_open_email_without_a_subject_gives_it_one(monkeypatch, fast, launched, tmp_path):  # noqa: F811
    fake = EditMail(body="", subject="")
    result = _edit(fake, monkeypatch, tmp_path, body=BODY)
    assert result.ok and fake.subject == SUBJECT and not launched
    assert f'"{SUBJECT}"' in result.summary


@pytest.mark.parametrize("there", ["Re: Lunch", "Lunch"])
def test_a_subject_that_is_there_is_never_replaced(monkeypatch, fast, launched, tmp_path, there):  # noqa: F811
    fake = EditMail(subject=there)
    result = _edit(fake, monkeypatch, tmp_path, body=BODY)
    assert result.ok and fake.subject == there and ("Subject", "set_value") not in fake.acted
    assert "No subject was given" not in result.summary


def test_an_email_whose_subject_cannot_be_read_is_left_alone(monkeypatch, fast, launched, tmp_path):  # noqa: F811
    class Unread(EditMail):
        def elements(self, hwnd):
            out = super().elements(hwnd)
            for e in out:
                if e.name == "Subject":
                    e.value = None
            return out

        def read_text(self, element):
            return None if element.name == "Subject" else super().read_text(element)

    class Reply(EditMail):  # a reply in its thread shows no subject field
        def elements(self, hwnd):
            return [e for e in super().elements(hwnd) if e.name != "Subject"]

    for fake in (Unread(subject="Lunch"), Reply(subject="Re: Lunch")):
        before = fake.subject
        _edit(fake, monkeypatch, tmp_path, body=BODY)
        assert fake.subject == before and ("Subject", "set_value") not in fake.acted


# =========================================================================== Outlook on this PC, the default mail app


def test_a_new_outlook_draft_without_a_subject_gets_one(outlook, tmp_path):  # noqa: F811
    r = _office("office.outlook_draft", tmp_path, body=BODY)
    assert r.ok and outlook.mails[0].Subject == SUBJECT and f'"{SUBJECT}"' in r.summary
    r = _office("office.outlook_draft", tmp_path, subject="Lunch", body=BODY)
    assert outlook.mails[1].Subject == "Lunch" and "No subject was given" not in r.summary


def test_an_open_outlook_draft_keeps_its_subject_and_gets_one_only_when_it_has_none(outlook, tmp_path):  # noqa: F811
    _office("office.outlook_draft", tmp_path)
    assert outlook.mails[0].Subject == ""
    r = _office("office.outlook_draft", tmp_path, edit=True, body=BODY)
    assert r.ok and outlook.mails[0].Subject == SUBJECT and f'"{SUBJECT}"' in r.summary
    r = _office("office.outlook_draft", tmp_path, edit=True, body="Hi Sam,\n\nThe lunch is cancelled.")
    assert r.ok and outlook.mails[0].Subject == SUBJECT, "found again by its new subject, which stays"
    outlook.mails[0].Subject = "RE: Lunch"
    _office("office.outlook_draft", tmp_path, edit=True, body=BODY)
    assert outlook.mails[0].Subject == "RE: Lunch"


def test_the_default_mail_app_gets_a_subject_too(monkeypatch):
    from voxling.skills import web

    opened: list[str] = []
    monkeypatch.setattr(web, "_launch", lambda url, *_: opened.append(url))
    monkeypatch.setattr(web, "_has_mail_app", lambda: True)
    result = run("web.email", {"body": "Hi Sam, the printer is broken."}, SkillContext(settings=None, secrets={}))
    assert result.ok and parse_qs(urlsplit(opened[0]).query)["subject"] == ["The printer is broken"]


def test_the_model_is_asked_to_write_the_subject():
    load_all()
    for name in ("web.mail_draft", "office.outlook_draft", "web.email", "web.mail_with_files"):
        said = REGISTRY[name].params["properties"]["subject"]["description"]
        assert "always write one" in said and "body's language" in said
