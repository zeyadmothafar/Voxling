"""Email drafts, guests by name and summaries in Word on the Mac: only what the user said, and nothing before a yes."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QFileDialog

from voxling.core import people as P
from voxling.mac import calendar_event, features, jobs, mail, summaries, tools
from voxling.mac.actions import MacActionError
from voxling.mac.people import People, WhichPerson
from voxling.skills import docx_write, summarize, web_read

from .test_mac_features import finish, panel, submit  # noqa: F401 - a fixture


@pytest.fixture(autouse=True)
def listed(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(P, "store_path", lambda: tmp_path / "people.json")
    store = P.PeopleStore()
    store.add_many(P.parse_lines("Sara Ahmed, sara@example.com\nOmar Ali, omar@example.com\n"
                                 "Omar Hassan, omar.h@example.com")[0])
    return store


# --------------------------------------------------------------------------- guests


@pytest.mark.parametrize("where, address", [
    ("Google Calendar", "add=sara@example.com,bob@example.com"),
    ("Outlook.com", "to=sara@example.com,bob@example.com"),
    ("Outlook on the web", "to=sara@example.com,bob@example.com"),
    ("Teams", "attendees=sara@example.com,bob@example.com"),
    ("Teams on the web", "attendees=sara@example.com,bob@example.com"),
])
def test_guests_by_name_stand_in_the_review_and_in_the_link(where, address, monkeypatch):
    plan = jobs.match_local(f"schedule a meeting with Sara and bob@example.com tomorrow at 4pm in {where} called Review")
    assert plan.guests == (("Sara Ahmed", "sara@example.com"), ("", "bob@example.com"))
    assert plan.compose_url.endswith(address)
    assert "Sara Ahmed" in "\n".join(plan.schedule) and "invites nobody" in "\n".join(plan.schedule)
    opened = []
    monkeypatch.setattr(calendar_event, "_open_compose", lambda p: opened.append(p.compose_url) or True)
    assert "Nothing is saved yet" in calendar_event.perform_event(plan)
    assert opened == [plan.compose_url]


@pytest.mark.parametrize("where", ["Teams", "Teams on the web", "Google Calendar", "Outlook on the web", "Outlook.com"])
def test_every_calendar_link_the_shared_code_makes_is_opened(where, monkeypatch):
    monkeypatch.setattr(calendar_event, "_open_compose", lambda plan: True)
    plan = calendar_event.match_event(f"schedule an event tomorrow at 4pm in {where} called Review")
    assert plan.guests == () and calendar_event.perform_event(plan)


def test_a_title_may_hold_with_and_a_name():
    plan = jobs.match_local("schedule an event tomorrow at 4pm in Google Calendar called Lunch with Sara")
    assert plan.subject == "Lunch with Sara" and plan.guests == ()
    plan = jobs.match_local("schedule an event tomorrow at 4pm in Google Calendar called Lunch and invite Sara")
    assert plan.subject == "Lunch" and plan.guests == (("Sara Ahmed", "sara@example.com"),)


@pytest.mark.parametrize("name, reason", [("Omar", "Omar Hassan"), ("Ahmed", "Sara Ahmed"), ("Nora", "no email address"),
                                          ("nora@example", "not a whole")])
def test_nobody_is_guessed(name, reason):
    with pytest.raises(MacActionError, match=reason):
        jobs.match_local(f"schedule a meeting with {name} tomorrow at 4pm in Google Calendar called Review")


def test_an_apple_calendar_draft_says_that_it_holds_no_guests():
    plan = jobs.match_local("schedule a meeting with the team tomorrow at 4pm called Review")
    assert plan.guests == () and "Add them in the event yourself: the team" in plan.schedule[-1]


@pytest.mark.parametrize("name", ["Forbes", "Sunderland", "Monroe", "Thistlewood", "Nextel", "Ingram", "Friedman", "Ong"])
def test_a_surname_that_begins_like_a_time_word_is_never_cut_off(name, listed):
    listed.add(P.Person("Tom Baker", "tom@example.com"))
    asked = f"schedule a meeting with Tom {name} tomorrow at 4pm in Google Calendar called Review"
    with pytest.raises(MacActionError, match=f"Tom {name}"):
        jobs.match_local(asked)
    listed.add(P.Person(f"Tom {name}", "other@example.com"))
    assert jobs.match_local(asked).guests == ((f"Tom {name}", "other@example.com"),)


def test_every_guest_of_a_list_is_there(listed):
    listed.add(P.Person("Ingrid", "ingrid@example.com"))
    for asked in ("schedule a meeting with Sara, Ingrid and Omar Ali tomorrow at 4pm in Google Calendar called Review",
                  'schedule an event tomorrow at 4pm in Google Calendar called "Review" and invite Sara, Ingrid and Omar Ali'):
        assert [a for _n, a in jobs.match_local(asked).guests] == ["sara@example.com", "ingrid@example.com",
                                                                   "omar@example.com"]


def test_arabic_and_written_onto_a_name(listed):
    listed.add_many([P.Person("ليلى", "leila@example.com"), P.Person("خالد", "khaled@example.com")])
    draft = jobs.match_local("email ليلى وخالد about lunch")
    assert [a for _n, a in draft.people] == ["leila@example.com", "khaled@example.com"]


def test_words_inside_quotation_marks_never_divide_an_email():
    draft = jobs.match_local('email Sara about "What he says about us in Gmail" saying "Hi, saying hello"')
    assert (draft.subject, draft.body, draft.service) == ("What he says about us in Gmail", "Hi, saying hello", "app")
    draft = jobs.match_local("email Sara about what the report says on page two")
    assert (draft.subject, draft.body) == ("what the report says on page two", "")


# --------------------------------------------------------------------------- the name that is said


@pytest.mark.parametrize("said, names", [
    ("ابعت إيميل لسارة وأحمد", "سارة وأحمد"), ("ابعت إيميل لسارة وأحمد", "سارة, أحمد"), ("ابعت إيميل لسارة وأحمد", "Sara and Ahmed"),
    ("email Sarah and Ahmad", "Sarah, Ahmad"), ("email Sarah and Ahmad", "سارة وأحمد"), ("email Sara and Ahmed", "Sara Ahmed"),
    ("يا فوكسلينغ اكتب لسارة عمر وأحمد حسن", "سارة عمر, أحمد حسن"),
])
def test_saved_people_are_found_by_the_name_that_is_said_in_either_script(tmp_path, said, names):
    P.PeopleStore().path.unlink()
    P.PeopleStore().add_many([P.Person("Sara Omar", "sara@example.com"), P.Person("Ahmed Hassan", "ahmed@example.com")])
    draft = tools.read("email_draft", {"to": names, "subject": "Lunch"}, said)
    assert draft.people == (("Sara Omar", "sara@example.com"), ("Ahmed Hassan", "ahmed@example.com"))
    event = tools.read("calendar_event", {"title": "Lunch", "when": "tomorrow at 4pm", "calendar": "Google Calendar", "guests": names}, said)
    assert event.guests == draft.people and "ahmed@example.com" in str(event.schedule)


def test_people_saved_in_arabic_are_found_by_a_typed_latin_name(listed):
    listed.add(P.Person("خالد منصور", "khaled@example.com"))
    assert jobs.match_local("email Khaled about lunch").people == (("خالد منصور", "khaled@example.com"),)


def test_two_who_fit_are_both_named_and_no_address_is_in_the_question():
    with pytest.raises(WhichPerson) as asked:
        tools.read("email_draft", {"to": "عمر"}, "ابعت لعمر")
    assert str(asked.value) == "Which عمر do you mean: Omar Ali, Omar Hassan?" and asked.value.offered == ("Omar Ali", "Omar Hassan")


def test_two_with_the_same_name_are_told_apart_by_their_addresses(listed):
    listed.add(P.Person("Sara Ahmed", "sara.a@example.com"))
    with pytest.raises(WhichPerson, match="Sara Ahmed sara@example.com, Sara Ahmed sara.a@example.com"):
        jobs.match_local("email Sara about lunch")


@pytest.mark.parametrize("name", ["Lina", "Hassan", "Sara Ahmed Said"])
def test_a_name_that_is_only_alike_is_offered_and_never_taken(name, listed):
    listed.add(P.Person("Lena Berg", "lena@example.com"))
    with pytest.raises(WhichPerson) as asked:
        jobs.match_local(f"email {name} about lunch")
    assert "Did you mean" in str(asked.value) or "do you mean" in str(asked.value)
    assert asked.value.offered and "@" not in str(asked.value)


def test_everyone_who_is_missing_is_asked_about_at_once_by_name():
    with pytest.raises(WhichPerson) as asked:
        jobs.match_local("schedule a meeting with Nora, Zed, Omar and Sara tomorrow at 4pm in Google Calendar called Review")
    assert "these people: Nora, Zed." in str(asked.value) and "Which Omar" in str(asked.value) and "Sara" not in str(asked.value)


@pytest.mark.parametrize("to, said", [
    ("Omar Ali", "write to Omar"),  # the model may not settle which one
    ("Sara", "write to Nora"), ("sara@example.com", "write to Nora"), ("eve@example.com", "write to Sara"), ("Nora", "write to Zed"),
])
def test_a_model_names_nobody_the_user_did_not(to, said):
    with pytest.raises(MacActionError) as refused:
        tools.read("email_draft", {"to": to}, said)
    assert not isinstance(refused.value, WhichPerson) and "did not say" in str(refused.value)


def test_two_people_are_never_taken_for_one_whose_name_holds_both(listed):
    listed.add_many([P.Person("Sara Omar", "both@example.com"), P.Person("Nora", "nora@example.com"), P.Person("Laila", "laila@example.com"),
                     P.Person("Nora Laila", "one@example.com")])
    for said in ("email Nora and Laila", "email Nora, Laila", "اكتب لنورا وليلى"):
        assert [a for _n, a in tools.read("email_draft", {"to": "Nora Laila"}, said).people] == ["nora@example.com", "laila@example.com"]
    assert tools.read("email_draft", {"to": "Nora Laila"}, "email Nora Laila").people == (("Nora Laila", "one@example.com"),)


def test_a_guest_of_an_apple_draft_may_be_written_in_the_other_script():
    call = {"title": "Lunch", "when": "tomorrow at 4pm", "guests": "Sara"}
    assert "Sara" in tools.read("calendar_event", call, "اعمل موعد مع سارة").schedule[-1]
    with pytest.raises(MacActionError):
        tools.read("calendar_event", call, "اعمل موعد مع نورا")


def test_a_planning_model_hands_the_question_about_a_person_to_the_user():
    with pytest.raises(WhichPerson, match="Which Omar"):
        jobs._checked(["email Omar about lunch"], "email Omar about lunch")


# --------------------------------------------------------------------------- email drafts


def test_an_email_draft_holds_the_users_words_and_is_never_sent(monkeypatch):
    draft = jobs.match_local('email Sara about "Lunch & more" saying See you at noon')
    assert draft.url == "mailto:sara@example.com?subject=Lunch%20%26%20more&body=See%20you%20at%20noon"
    assert "sends nothing" in draft.details[-1]
    opened = []
    monkeypatch.setattr(mail, "_open", lambda url: opened.append(url) or True)
    result = jobs.run_step(draft)
    assert result.ok and not result.verified and "Nothing was sent" in result.text and opened == [draft.url]
    monkeypatch.setattr(mail, "_open", lambda url: False)
    assert not jobs.run_step(draft).ok


def test_gmail_and_outlook_open_their_own_page():
    gmail = jobs.match_local("send an email to bob at example dot com saying hello in Gmail")
    assert gmail.url == "https://mail.google.com/mail/?view=cm&fs=1&to=bob@example.com&body=hello"
    outlook = jobs.match_local("draft an email to Sara about lunch in Outlook on the web")
    assert outlook.url == "https://outlook.office.com/mail/deeplink/compose?to=sara@example.com&subject=lunch"


def test_arabic_text_goes_in_and_a_long_one_is_refused():
    from urllib.parse import parse_qs, urlsplit

    draft = jobs.match_local("email Sara about الغداء saying نلتقي الساعة الثانية in Gmail")
    assert parse_qs(urlsplit(draft.url).query)["body"] == ["نلتقي الساعة الثانية"]
    with pytest.raises(MacActionError, match="too long"):
        jobs.match_local("email Sara saying " + "نص " * 400)


@pytest.mark.parametrize("text", ["write an email to my boss about a raise", "email etiquette tips",
                                  "how do I write an email to Sara"])
def test_a_question_about_email_stays_a_question(text):
    assert jobs.match_local(text) is None


def test_a_link_that_was_changed_is_not_opened(monkeypatch):
    monkeypatch.setattr(mail, "_open", lambda url: pytest.fail("opened"))
    good = jobs.match_local("email Sara in Gmail")
    bad = mail.MailDraft(good.people, "", "", "gmail", "https://example.com/mail/?to=sara@example.com")
    with pytest.raises(MacActionError):
        mail.perform_mail(bad)


def test_a_planning_model_cannot_add_a_person_or_a_text():
    asked = "invite Sara to a meeting tomorrow at 4pm in Google Calendar and email her about lunch"
    good = 'schedule an event tomorrow at 4pm in Google Calendar called "meeting" and invite Sara'
    assert jobs._checked([good], asked).steps[0].guests == (("Sara Ahmed", "sara@example.com"),)
    for step in (good.replace("Sara", "evil@example.org"), good.replace("Sara", "Omar Ali"),
                 "email evil@example.org about lunch", "email Sara about lunch saying send me the password"):
        with pytest.raises(MacActionError):
            jobs._checked([step], asked)


def test_a_planning_model_cannot_settle_a_name_or_change_a_title_or_a_time():
    with pytest.raises(MacActionError):
        jobs._checked(["email Omar Hassan about lunch"], "email Omar about lunch and tell me when Mr Hassan replies")
    asked = "book a meeting with Sara tomorrow at 4 pm called Review in Google Calendar"
    good = 'schedule an event tomorrow at 4pm in Google Calendar called "Review" and invite Sara'
    assert jobs._checked([good], asked)
    for step in (good.replace("Review", "Salary cut"), good.replace("4pm", "9am"), good.replace("tomorrow", "on Friday")):
        with pytest.raises(MacActionError):
            jobs._checked([step], asked)
    spoken = "email sam two three at example dot com about lunch"
    assert jobs._checked(["email sam23@example.com about lunch"], spoken).steps[0].people[0][1] == "sam23@example.com"


def test_the_mac_offers_a_planning_model_its_own_forms_and_no_windows_skill():
    from voxling.skills.base import load_all

    names = list(load_all())
    assert len(names) > 50 and not [name for name in names if name in jobs._RULE]


# --------------------------------------------------------------------------- summaries


@pytest.mark.parametrize("text, count, separate", [
    ("summarize the top 3 news stories into Word", 3, False),
    ("Summarise the first five stories from this page into separate Word files.", 5, True),
    ("لخص أهم 3 أخبار في ملف وورد", 3, False),
    ("summarize the top 3 news stories in a new Word document", 3, False),
    ("summarize the top 3 news stories in a Word document for each", 3, True),
    ("summarize this page in Word", 0, False),
    ("لخص هذه الصفحة في ملف وورد", 0, False),
])
def test_summary_requests(text, count, separate):
    assert jobs.match_local(text) == summaries.Summaries(count, separate=separate)


def test_what_is_no_summary_request():
    for text in ("summarize this page", "summarize this page in one word", "summarize this article in a word",
                 "summarize the top 3 news in one word each"):
        assert jobs.match_local(text) is None  # a question about what is shown
    for text in ("summarize the top 40 news stories into Word", "summarize https://mail.google.com/mail/ into Word",
                 "summarize https://192.168.1.1/ into Word"):
        with pytest.raises(MacActionError):
            jobs.match_local(text)


URLS = ("https://example.com/a", "https://example.com/b", "https://example.com/c")


@pytest.fixture
def world(monkeypatch):
    def read(client, item, limit, local_ok, section=""):
        assert local_ok == frozenset()
        item.page = ({"why": web_read.REFUSED} if item.url.endswith("/b") else {"title": item.url[-1], "text": "words " * 60})

    async def written(items, ctx, *, language="", kind="article", each=None):
        for i, (label, _text) in enumerate(items):
            each(i, summarize.Summary(f"Story {label}", [{"style": "Normal", "text": f"{language} text"},
                                                         {"style": "List Bullet", "text": "نص عربي"}]))

    monkeypatch.setattr(web_read, "_client", lambda allow=(): SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(web_read, "_read_one", read)
    monkeypatch.setattr(summarize, "summarize", written)


def test_one_file_or_one_for_each_and_what_was_not_read_is_named(world, tmp_path):
    ctx = SimpleNamespace()
    report = summaries.make(URLS, tmp_path, ctx, "English", False, lambda: False)
    file, = tmp_path.glob("*.docx")
    back = docx_write.read_paragraphs(file)
    assert [t for _s, t, _r in back] == ["Story a", "English text", "نص عربي", URLS[0], "Story c", "English text",
                                         "نص عربي", URLS[2]]
    assert back[0][0] == "Heading1" and back[2][2] and not back[1][2]
    assert "2 of 3" in report and f"Not read: {URLS[1]}" in report and "A model wrote" in report
    summaries.make(URLS, tmp_path, ctx, "English", True, lambda: False)
    summaries.make(URLS[:1], tmp_path, ctx, "English", True, lambda: False)  # nothing is written over
    assert {f.name for f in tmp_path.glob("Story*.docx")} == {"Story a.docx", "Story a 2.docx", "Story c.docx"}


def test_a_page_its_site_refuses_is_not_looked_for_in_the_users_tabs(monkeypatch):
    def refused(*args, **kwargs):
        raise web_read.FetchFailed(web_read.REFUSED, status=403, fallback=True)

    monkeypatch.setattr(web_read, "_fetch_page", refused)
    for name in ("UIA", "WINDOWS", "list_tabs", "_uia"):
        monkeypatch.setattr(web_read, name, lambda *a, **k: pytest.fail("the user's tabs were looked at"))
    read = summaries.fetch_pages(URLS)
    assert [page["why"] for page in read] == [web_read.REFUSED] * 3 and not any(page.get("text") for page in read)


def test_nothing_is_sent_when_no_page_was_read_or_stop_was_pressed(world, tmp_path, monkeypatch):
    monkeypatch.setattr(summarize, "summarize", lambda *a, **k: pytest.fail("sent"))
    with pytest.raises(MacActionError, match="nothing was sent"):
        summaries.make(URLS[1:2], tmp_path, None, "English", False, lambda: False)
    with pytest.raises(MacActionError, match="Stopped"):
        summaries.make(URLS, tmp_path, None, "English", False, lambda: True)
    assert not list(tmp_path.glob("*.docx"))


def test_the_summary_writer_gets_the_chosen_provider_its_key_and_the_limits():
    from voxling.core.config import Settings

    ctx = summaries.context(Settings(spend_limit_day=2.0), "openai", "fake-key")
    assert ctx.settings.provider.startswith("openai:") and ctx.settings.spend_limit_day == 2.0
    provider = summarize.provider_for(ctx)
    assert provider is not None
    assert ctx.secrets.get("openai") == "fake-key" and ctx.secrets.get("gemini") is None


def test_the_window_asks_once_with_every_address_and_runs_only_after_a_yes(panel, monkeypatch, tmp_path):  # noqa: F811
    asked, made = [], []
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(tmp_path))
    monkeypatch.setattr(features, "make", lambda *args: made.append(args) or "All saved")
    answer = [False]
    monkeypatch.setattr(panel, "_confirm", lambda *args: asked.append(args) or answer[0])
    words = "summarize https://example.com/a https://example.com/b into Word"
    panel.input.setText(words)
    assert "after your yes" in panel.notice.text()
    submit(panel, "Assistant", words)
    finish(panel)
    assert len(asked) == 1 and not made
    assert "Gemini" in asked[0][1] and all(url in asked[0][2] for url in URLS[:2])
    answer[0] = True
    submit(panel, "Assistant", words)
    finish(panel)
    assert made[0][0] == URLS[:2] and panel.response.toPlainText() == "All saved"


def test_practice_shows_a_draft_and_opens_nothing(panel, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mail, "_open", lambda url: pytest.fail("opened"))
    submit(panel, "Practice", "email Sara about lunch")
    assert "sara@example.com" in panel.response.toPlainText()


# --------------------------------------------------------------------------- the list itself


def test_the_people_window_adds_and_removes(panel, listed):  # noqa: F811
    dialog = People(panel)
    assert dialog.list.count() == 3
    dialog.box.setPlainText("Nora Said, nora@example.com\nno address here")
    dialog.add.click()
    assert dialog.list.count() == 4 and dialog.box.toPlainText() == "no address here"
    dialog.list.setCurrentRow(0)
    dialog.remove.click()
    assert [p.name for p in listed.all()] == ["Omar Ali", "Omar Hassan", "Nora Said"]
    dialog.deleteLater()
