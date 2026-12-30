"""An email draft to someone who is saved in Settings > People needs their name only (``skills.recipients``).

30 Dec 2026: only a calendar event's guests were looked up in the people list; "email Sara" still needed her address.
Now the three skills that open a draft take a name in to, cc and bcc: the one saved person who is clearly meant gets
their saved address in the field; two who fit, or nobody, opens nothing and asks, by name.

No browser, no mail program and no Outlook is started: the opener and Office are stand-ins. The people are made up, every
address is at example.com, and the list is a throwaway file.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.test_skills_office import com  # noqa: F401 - the made-up Office
from voxling.core import people as P
from voxling.core.config import Settings
from voxling.skills import office, web
from voxling.skills import recipients as R
from voxling.skills.base import REGISTRY, SkillContext, SkillResult, load_all
from voxling.skills.runner import DraftTracker, SkillRunner

SARA, AHMED, OMAR = "sara@example.com", "ahmed@example.com", "omar.said@example.com"
ADD = "add them in Settings > People and the name is enough next time."


@pytest.fixture(autouse=True)
def the_list(monkeypatch, tmp_path):
    monkeypatch.setattr(P, "store_path", lambda: tmp_path / "people.json")  # the people list of this test, and no other
    store = P.PeopleStore()
    found, unread = P.parse_lines("Sara <sara@example.com>\nAhmed <ahmed@example.com>\nOmar Said <omar.said@example.com>\n"
                                  "Mona Adel <mona.adel@example.com>\nMona Nabil <mona.nabil@example.com>")
    assert not unread
    store.add_many(found)
    return store


@pytest.fixture
def opened(monkeypatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(web, "OPENER", lambda url: (calls.append(url), (True, "Opened"))[1])
    return calls


def ctx(*lines: str) -> SimpleNamespace:
    return SimpleNamespace(lines=lines, request=lines[0] if lines else "")


def settled(to, *lines, **more):
    return R.settle({"to": to, **more}, ctx(*lines), "web.email")


# --------------------------------------------------------------------------- a name becomes the saved address


@pytest.mark.parametrize("to, addresses", [
    (["Sara"], [SARA]), (["سارة"], [SARA]), (["Sarah"], [SARA]), (["أحمد"], [AHMED]), (["Achmed"], [AHMED]),
    (["Sara", "Ahmed"], [SARA, AHMED]), (["سارة وأحمد"], [SARA, AHMED]), ("Sara and Ahmed", [SARA, AHMED]),
    ("Sara, Ahmed", [SARA, AHMED]), (["عمر سعيد"], [OMAR]), (["Omar"], [OMAR]), (["Mona Adel"], ["mona.adel@example.com"]),
    (["منى نبيل"], ["mona.nabil@example.com"]), (["لسارة"], [SARA]),
    (["Sara", "kim@example.com"], [SARA, "kim@example.com"]),  # an address the user gave stays as it is
    (["sam at example dot com", "Sara"], ["sam@example.com", SARA]),  # ... also one said in words
    (["Sara", "sara"], [SARA]),  # the same person twice is one
])
def test_a_saved_persons_name_becomes_their_address(to, addresses):
    got = settled(to)
    assert isinstance(got, dict) and got["to"] == addresses


def test_who_was_taken_from_the_list_is_noted_with_the_name_they_are_saved_under():
    got = settled(["سارة"], cc=["Omar"], bcc="ahmad")
    assert (got["to"], got["cc"], got["bcc"]) == ([SARA], [OMAR], [AHMED])
    assert got[R.FOUND] == [("Sara", SARA), ("Omar Said", OMAR), ("Ahmed", AHMED)]


def test_a_call_with_addresses_only_is_left_as_it_is():
    args = {"to": ["a@example.com", "b@example.com"], "subject": "Hi"}
    assert R.settle(args, ctx(), "web.email") is args
    assert R.settle({"subject": "Hi"}, ctx(), "web.email") == {"subject": "Hi"}


# --------------------------------------------------------------------------- nobody is guessed


@pytest.mark.parametrize("to, question", [
    (["Kim"], "What is the email address of Kim? Not in your people list yet: " + ADD),
    (["كريم"], "What is the email address of كريم? Not in your people list yet: " + ADD),
    (["Sara", "Kim", "Lee"], "What is the email address of Kim, Lee? Not in your people list yet: " + ADD),
    (["Mona"], "Which Mona do you mean: Mona Adel, Mona Nabil?"),
    (["منى"], "Which منى do you mean: Mona Adel, Mona Nabil?"),
    (["عمرو"], "\"عمرو\" is not in your people list. Did you mean Omar Said?"),  # Amr: alike, another name
    (["Said"], "\"Said\" is not in your people list. Did you mean Omar Said?"),  # a family name alone
    (["Sara Khan"], "\"Sara Khan\" is not in your people list. Did you mean Sara?"),
])
def test_when_it_is_not_clear_who_is_meant_nothing_is_opened_and_the_question_names_them(to, question):
    got = settled(to)
    assert isinstance(got, SkillResult) and not got.ok
    assert got.data["reason"] == "recipient_address" and got.data["ask_user"] is True and got.data["question"] == question
    assert got.summary.startswith("Nothing was opened: ") and "Never guess or build an address" in got.summary
    assert "@" not in got.summary and "@" not in question  # no saved address of someone who was not chosen


def test_outlook_keeps_a_name_it_may_know_itself_and_still_asks_which_of_two():
    kept = R.settle({"to": ["Kim", "أحمد"]}, ctx(), "office.outlook_draft", keep_unknown=True)
    assert kept["to"] == ["Kim", AHMED] and kept[R.FOUND] == [("Ahmed", AHMED)]
    asked = R.settle({"to": ["Mona"]}, ctx(), "office.outlook_draft", keep_unknown=True)
    assert isinstance(asked, SkillResult) and asked.data["question"] == "Which Mona do you mean: Mona Adel, Mona Nabil?"


def test_two_names_that_arrived_as_one_come_apart_by_the_users_own_words():
    assert settled(["Sara Ahmed"], "ابعت إيميل لسارة وأحمد عن الاجتماع")["to"] == [SARA, AHMED]
    one = settled(["Sara Ahmed"], "email Sara Ahmed about the meeting")  # one person was said, and nobody of that name
    assert isinstance(one, SkillResult) and "Sara Ahmed" in one.data["question"]


# --------------------------------------------------------------------------- the skills themselves


def call(name: str, said: str, **args):
    load_all()
    runner = SkillRunner(Settings())
    runner.drafts = DraftTracker(said)
    asked: list = []

    async def confirm(request):
        asked.append(str(request["title"]))
        return True

    return asyncio.run(runner.call(name, args, mode="background", confirm=confirm)), asked


def test_email_sara_opens_a_draft_to_her_saved_address_and_asks_nothing(opened):
    out, asked = call("web.email", "ابعت إيميل لسارة وأحمد", to=["سارة", "أحمد"], subject="Budget")
    assert out["ok"] and not asked, out
    url, = opened
    assert url.startswith(f"mailto:{SARA},{AHMED}?") and parse_qs(urlsplit(url).query)["subject"] == ["Budget"]
    assert "not sent" in out["summary"]
    assert f"From the user's people list: Sara <{SARA}>, Ahmed <{AHMED}>." in out["summary"]  # said back, with the address


def test_email_to_someone_who_is_not_saved_opens_nothing_and_asks_for_that_person(opened):
    out, asked = call("web.email", "email Sara and Kim", to=["Sara", "Kim"], subject="Budget")
    assert not out["ok"] and not opened and not asked
    assert out["data"]["question"] == "What is the email address of Kim? Not in your people list yet: " + ADD
    assert 'Voxling has no email address for "Kim"' in out["summary"] and SARA not in out["summary"]


def test_email_to_a_name_two_people_have_opens_nothing_and_names_both(opened):
    out, _asked = call("web.email", "email Mona", to=["Mona"])
    assert not out["ok"] and not opened
    assert out["data"]["question"] == "Which Mona do you mean: Mona Adel, Mona Nabil?"
    assert '"Mona Adel" or "Mona Nabil"' in out["summary"] and "@" not in out["summary"]


def test_the_sentence_about_a_draft_names_who_was_found():
    args = R.settle({"to": ["سارة"]}, ctx(), "web.email")
    assert REGISTRY["web.email"].describe(args) == f"Open a new email to Sara <{SARA}> (not sent)."
    assert REGISTRY["web.email"].describe({"to": ["a@example.com"]}) == "Open a new email to a@example.com (not sent)."


def test_the_webmail_draft_asks_before_any_page_is_touched():
    load_all()
    prepare = REGISTRY["web.mail_draft"].prepare_fn
    got = asyncio.run(prepare({"service": "gmail", "to": ["Kim"], "subject": "Hi"}, SkillContext(settings=SimpleNamespace())))
    assert isinstance(got, SkillResult) and got.data["reason"] == "recipient_address"
    assert "web.mail_draft again" in got.summary
    args = R.settle({"service": "gmail", "to": ["سارة"]}, ctx(), "web.mail_draft")
    assert args["to"] == [SARA] and "Sara <sara@example.com>" in REGISTRY["web.mail_draft"].describe(args)


def test_the_outlook_draft_gets_the_saved_address_and_is_never_sent(com, tmp_path):  # noqa: F811
    load_all()
    skill = REGISTRY["office.outlook_draft"]
    context = SkillContext(settings=None, home=tmp_path)
    args = asyncio.run(skill.prepare_fn({"to": ["سارة", "Kim"], "cc": ["Ahmad"], "subject": "Report", "body": "Hi"}, context))
    result = asyncio.run(skill.do(args, context))
    mail, = com.running[office.OUTLOOK].mails
    assert mail.displays == [(False, f"{SARA}; Kim", AHMED, "Report", "Hi", [])]  # Kim: Outlook's own address book
    assert result.ok and f"From the user's people list: Sara <{SARA}>, Ahmed <{AHMED}>." in result.summary
