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


# A review of 31 Dec 2026: the full stop of a title ended the sentence, and "Dear Mr. Smith," gave the subject "Smith".
@pytest.mark.parametrize("greeting, text", [
    ("Dear Mr. Smith,", "The order is ready."), ("Dear Prof. Lee and Ms. Kim,", "The lab opens on Monday."),
    ("Dear Dr. J. Lee:", "The lab opens on Monday."), ("Hello Mr. and Mrs. Jones,", "Welcome to the club."),
    ("Estimado Sr. García,", "La reunión pasa al martes."), ("Querida Dra. Ruiz:", "La reunión pasa al martes."),
    ("Cher M. Dupont,", "La réunion est déplacée."), ("Bonjour Mme. Petit,", "La réunion est déplacée."),
    ("Geachte heer J. de Vries,", "De afspraak is verzet."), ("Beste mevr. Bakker,", "De afspraak is verzet."),
    ("عزيزي د. أحمد،", "تم نقل الاجتماع إلى يوم الثلاثاء."), ("السيد م. كريم،", "تم نقل الاجتماع إلى يوم الثلاثاء."),
    ("Sara,", "The tickets are here."), ("سارة،", "التذاكر جاهزة."), ("Sara", "The tickets are here."),
    ("Mr. Smith", "The order is ready."), ("Madame, Monsieur,", "La réunion est déplacée."), ("Hi Sara, Tom and Lee,", "The plan is ready."),
    ("Good morning, Sara,", "The plan is ready."), ("¡Hola Ana!", "La cena es el martes."), ("Muy señor mío:", "Le envío la factura."),
    ("Dear Ms. Smith-Jones, PhD,", "The lab opens on Monday."), ("Ciao Sara,", "The plan is ready."), ("Team!", "The plan is ready."),
    ("Dear members of the garden club board,", "The plan is ready."),
])
def test_a_greeting_line_is_never_the_subject(greeting, text):
    assert mail_subject.for_body(f"{greeting}\n\n{text}") == text.rstrip(".")
    assert mail_subject.for_body(greeting) == ""


@pytest.mark.parametrize("body, subject", [
    ("Dear Dr. Jones, the meeting is moved to Tuesday.", "The meeting is moved to Tuesday"),
    ("Hi Sara, Tom and Lee, the plan is ready.", "The plan is ready"), ("Hi Sam. The printer is broken.", "The printer is broken"),
    ("Madame, Monsieur, la réunion est déplacée.", "La réunion est déplacée"), ("مرحبا سام، تم نقل الاجتماع.", "تم نقل الاجتماع"),
    ("Please call me. The car is ready.", "Please call me"), ("The answer is no. We need more time.", "The answer is no"),
    ("We meet at approx. noon on Friday. Bring food.", "We meet at approx. noon on Friday"),
    ("The order for Mr. Smith is ready. Please pay.", "The order for Mr. Smith is ready"),
    ("We meet at 3 p.m. on Friday. Bring food.", "We meet at 3 p.m. on Friday"),
    ("Hi Sam,\n\nLet's meet with Dr. Lee on Monday.\n\nBest,\nRobin", "Let's meet with Dr. Lee on Monday"),
    ("I am writing to ask for a refund.", "A refund"), ("Best wishes for the new year", "Best wishes for the new year"),
])
def test_an_abbreviation_does_not_end_the_sentence(body, subject):
    assert mail_subject.for_body(body) == subject


@pytest.mark.parametrize("end", [
    "Kind regards,\nRobin", "Yours sincerely,\nDr. J. Lee\nThe Garden Club", "Thanks, Robin", "Thanks!\nRobin",
    "Met vriendelijke groet,\nRobin", "Un cordial saludo,\nRobin", "Bien cordialement,\nRobin", "مع أطيب التحيات،\nسام",
    "وتفضلوا بقبول فائق الاحترام\nسام"])
def test_a_sign_off_and_the_name_under_it_are_never_the_subject(end):
    assert mail_subject.for_body(f"Hi Sam,\n\n{end}") == ""


@pytest.mark.parametrize("private", [
    "Write to kim@example.com.", "The password is rose.", "Your PIN is 1234.", "The door code is 4711.",
    "Call me at +1 555 010 0199.", "Call me at 555-010-0199.", "The account is 12345678.", "Password: rose.", "PIN 1234 opens it.",
    "The password for the guest network is rose.", "See https://example.com/a for it.", "See www.example.com for it.",
    "Mijn wachtwoord is roos.", "La contraseña es rosa.", "La clave es 4711.", "Le mot de passe est rose.", "Le code est 4711.",
    "كلمة المرور هي وردة.", "رمز التحقق 4711.", "رقمي ٠١٠٠٥٥٥٠١٩٩ للتواصل."])
def test_nothing_private_goes_into_the_subject(private):
    assert mail_subject.for_body(f"Hi Sam,\n\n{private} The garden fair is on Saturday.") == "The garden fair is on Saturday"
    assert mail_subject.for_body(f"Hi Sam,\n\n{private}") == ""
    assert mail_subject.for_body(f"## {private}\n\nThe garden fair is on Saturday.") == "The garden fair is on Saturday"


@pytest.mark.parametrize("text", [
    "The dress code for the party is casual", "Order 123456 has not arrived", "La clave es llegar temprano", "My new passport has arrived",
    "I need the postal code 10115", "The secret of good bread is time", "Le code de la route a changé", "Reset my password today please",
    "Order no. 5 is ready"])
def test_a_word_that_can_be_a_secret_is_none_without_its_value(text):
    assert mail_subject.for_body(f"Hi Sam,\n\n{text}.") == text


@pytest.mark.parametrize("text", ["The fair is on 12/31/2026", "Budget 2026-2027 is ready", "The bus leaves at 8"])
def test_a_date_or_a_small_number_is_not_private(text):
    assert mail_subject.for_body(text) == text


@pytest.mark.parametrize("lines, none", [
    (["there is no subject, please add one"], False), (["the email has no subject"], False),
    (["it went without a subject, add one"], False), (["er is geen onderwerp, voeg er een toe"], False),
    (["why is there no subject"], False), (["i see no subject"], False), (["ik zie geen onderwerp"], False), (["por qué está sin asunto"], False),
    (["ليش الايميل بدون موضوع"], False), (["why is the subject empty"], False), (["an email to sam, no subject"], True),
    (["write to sam with no subject please"], True), (["i want no subject"], True), (["een mail met geen onderwerp"], True),
    (["write an email without a subject", "make it longer"], True),
    (["write an email without a subject", "add a subject after all"], False)])
def test_that_there_is_no_subject_is_not_a_wish_for_none(lines, none):
    assert mail_subject.wants_none(SimpleNamespace(request=" ".join(lines), lines=lines)) is none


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


def _edit_as(fake, monkeypatch, tmp_path, *said, **args):
    """An edit after the user said these lines."""
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    ctx = mail_ctx(tmp_path)
    ctx.request, ctx.lines = " ".join(said), list(said)
    return run("web.mail_draft", {"edit": True, **args}, ctx)


class Reply(EditMail):
    """An answer in its thread: it shows no subject field."""

    def elements(self, hwnd):
        return [e for e in super().elements(hwnd) if e.name != "Subject"]


@pytest.mark.parametrize("said", [
    ["make it shorter"], ["write a mail with subject lunch", "make it shorter"], ["change the text but keep the subject"], [],
    ["tell him his job title is manager now"], ["should the title change", "yes please"], ["اكتب له العنوان الجديد للمكتب"], ["call it a day and say thanks"],
    ["rewrite it without changing the subject"], ["change the text, not the subject"], ["verander de tekst, niet het onderwerp"], ["say that i want to change the title of the report"]])
def test_a_subject_sent_along_with_an_edit_does_not_replace_the_one_there(monkeypatch, fast, launched, tmp_path, said):  # noqa: F811
    fake = EditMail(subject="Re: Lunch")
    result = _edit_as(fake, monkeypatch, tmp_path, *said, body=BODY, subject="Team lunch on Friday")
    assert result.ok and fake.subject == "Re: Lunch" and ("Subject", "set_value") not in fake.acted
    assert "Friday at noon" in fake.body and 'The subject "Re: Lunch" stays' in result.summary


@pytest.mark.parametrize("said", [
    ["make it shorter and change the subject"], ["change the subject", "team lunch on friday"], ["should the subject change", "yes please"], ["call the email team lunch and cc sam"], ["rename this draft"], ["noem de mail teamlunch"],
    ["verander het onderwerp"], ["cambia el asunto"], ["change l'objet"], ["غير الموضوع"]])
def test_a_subject_the_user_asked_to_change_is_changed(monkeypatch, fast, launched, tmp_path, said):  # noqa: F811
    fake = EditMail(subject="Re: Lunch")
    result = _edit_as(fake, monkeypatch, tmp_path, *said, body=BODY, subject="Team lunch on Friday")
    assert result.ok and fake.subject == "Team lunch on Friday" and "did not ask" not in result.summary


def test_an_edit_that_is_only_a_subject_is_done(monkeypatch, fast, launched, tmp_path):  # noqa: F811
    fake = EditMail(subject="Lunch")
    assert _edit_as(fake, monkeypatch, tmp_path, "something shorter", subject="Food").ok and fake.subject == "Food"


def test_an_edit_that_gives_something_else_is_not_only_a_subject(monkeypatch, fast, launched, tmp_path):  # noqa: F811
    fake = EditMail(subject="Re: Lunch")
    _edit_as(fake, monkeypatch, tmp_path, "make it left to right", rtl=False, subject="Lunch")
    assert fake.subject == "Re: Lunch"
    for more in ({"rtl": False}, {"body": ""}, {"cc": []}):
        assert mail_subject.for_edit({"subject": "Food", **more}, None, "Re: Lunch") == (None, "")
    assert mail_subject.for_edit({"subject": "", "body": BODY}, None, "") == (SUBJECT, SUBJECT), "an empty one is none"
    assert mail_subject.for_edit({"subject": "Food", "edit": True, "service": "gmail", "body": None}, None, "Re: Lunch") == ("Food", "")


@pytest.mark.parametrize("said, stays", [
    ("make it shorter", True), ("change the subject", True), ("why is there no subject", True), ("remove the subject", False),
    ("send it without a subject", False), ("zonder onderwerp graag", False), ("احذف الموضوع", False)])
def test_an_empty_subject_takes_none_away_unless_that_was_asked(monkeypatch, fast, launched, tmp_path, said, stays):  # noqa: F811
    for args in ({"body": BODY, "subject": ""}, {"subject": ""}):
        fake = EditMail(subject="Re: Lunch")
        _edit_as(fake, monkeypatch, tmp_path, said, **args)
        assert fake.subject == ("Re: Lunch" if stays else ""), args


def test_an_answer_without_a_subject_field_does_not_fail_over_it(monkeypatch, fast, launched, tmp_path):  # noqa: F811
    fake = Reply(subject="Re: Lunch")
    result = _edit_as(fake, monkeypatch, tmp_path, "make it shorter", body=BODY, subject="Team lunch")
    assert result.ok and result.data["not_changed"] == [] and "Friday at noon" in fake.body
    asked = _edit_as(Reply(), monkeypatch, tmp_path, "change the subject to team lunch", subject="Team lunch")
    assert not asked.ok and asked.data["not_changed"] == ["subject"], "what was asked and not done is said"


def test_undo_takes_the_added_subject_out_again(monkeypatch, fast, tmp_path):  # noqa: F811
    from tests.test_mail_real_like import SIGNATURE, TRIP, RichMail, draft

    page = RichMail(html=TRIP + SIGNATURE, page_subject="")
    first = draft(page, monkeypatch, tmp_path, edit=True, body=BODY)
    assert first.ok and page.page_subject == SUBJECT and first.undo
    back = draft(page, monkeypatch, tmp_path, **first.undo[0]["args"])
    assert back.ok and page.page_subject == "", back.summary
    # A subject the user wrote meanwhile is theirs.
    again = draft(page, monkeypatch, tmp_path, edit=True, body=BODY)
    page.page_subject = "My own"
    draft(page, monkeypatch, tmp_path, **again.undo[0]["args"])
    assert page.page_subject == "My own"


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


def test_an_outlook_edit_keeps_the_subject_unless_the_user_asked(outlook, tmp_path):  # noqa: F811
    _office("office.outlook_draft", tmp_path, subject="RE: Lunch", body=BODY)

    def edit(said, subject):
        ctx = SkillContext(settings=None, home=tmp_path, request=said, lines=[said])
        return run("office.outlook_draft", {"edit": True, "body": BODY, "subject": subject}, ctx)
    r = edit("make it shorter", "Team lunch")
    assert r.ok and outlook.mails[0].Subject == "RE: Lunch" and 'The subject "RE: Lunch" stays' in r.summary
    edit("translate it to dutch", "Teamlunch")
    assert outlook.mails[0].Subject == "RE: Teamlunch", "translated, and still an answer"
    edit("change the subject", "Food")
    assert outlook.mails[0].Subject == "Food"


def test_an_added_subject_never_makes_the_email_too_long_to_open(monkeypatch):
    from voxling.skills import web

    opened: list[str] = []
    monkeypatch.setattr(web, "_launch", lambda url, *_: opened.append(url))
    monkeypatch.setattr(web, "_has_mail_app", lambda: True)
    text = "تم نقل اجتماع الفريق السنوي الكبير إلى يوم الثلاثاء القادم " + "ونرجو من الجميع الحضور " * 14
    for letters in range(270, len(text)):  # up to the longest text that fits without a subject
        body = text[:letters].strip()
        try:
            web.mailto_url({"body": body})
        except web.Refused:
            break
        assert run("web.email", {"body": body}, SkillContext(settings=None, secrets={})).ok, letters
    assert letters > 300 and "subject=" in opened[0] and "subject=" not in opened[-1]
    assert any("subject=" in u and len(parse_qs(urlsplit(u).query)["subject"][0].split()) < 9 for u in opened)
    with pytest.raises(web.Refused):  # one the user gave is never dropped
        web.mailto_url({"body": body[:-3], "subject": "Lunch " * 20})


def test_the_model_is_told_to_leave_the_subject_alone_on_an_edit():
    load_all()
    for name in ("web.mail_draft", "office.outlook_draft"):
        said = REGISTRY[name].params["properties"]["subject"]["description"]
        assert "For a new email" in said and "With edit true, leave it out unless the user asked" in said


def test_the_model_is_asked_to_write_the_subject():
    load_all()
    for name in ("web.mail_draft", "office.outlook_draft", "web.email", "web.mail_with_files"):
        said = REGISTRY[name].params["properties"]["subject"]["description"]
        assert "always write one" in said and "body's language" in said
