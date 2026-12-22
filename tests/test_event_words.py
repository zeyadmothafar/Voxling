"""The runner's part: an event's time from the user's own words, against the time the model gave
(``SkillRunner._event_words``). A right time is never replaced by a wrong one; when the words and the model disagree
and neither is clearly right, the user is asked. Nothing here opens a calendar: the skill is a stand-in.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest

from voxling.skills import events
from voxling.skills.base import REGISTRY, FunctionSkill, SkillResult, load_all
from voxling.skills.runner import DraftTracker, SkillRunner
from voxling.skills.when import WhenAsk, parse_when, question

from tests.test_browser_tasks import settings

load_all()
TUE = datetime(2026, 12, 22, 14, 30)
MON = datetime(2026, 12, 21, 9, 0)
EVENT = events.NAME


@pytest.fixture
def runner(monkeypatch, tmp_path):
    """A runner whose calendar skill only writes down what it was given."""
    made: list[dict] = []
    real = REGISTRY[EVENT]

    async def run(args, ctx):
        made.append(args)
        return SkillResult(True, "Made it.", {"saved": True})

    fake = FunctionSkill(real.name, real.summary, real.params, run, real.describe, real.risk)
    r = SkillRunner(SimpleNamespace(**vars(settings()), confirmations=False, skills_enabled=True), home=tmp_path,
                    registry={EVENT: fake})
    r.given = made
    monkeypatch.setattr(events, "NOW", lambda: TUE)
    return r


def ask_for(r, request, when, title="Review", new_request=True):
    if new_request:
        r.drafts = DraftTracker(request)
    args = {"title": title, **({"when": when} if when else {})}
    return asyncio.run(r.call(EVENT, args, mode="background", confirm=None))


def start_of(args) -> str:
    from voxling.skills.when import parse_when

    return f"{parse_when(args['when'], events.NOW(), args.get('duration')).start:%Y-%m-%d %H:%M}"


@pytest.mark.parametrize("now,request_text,right", [
    (TUE, "create an event the Friday after next at 3pm called Review", "2027-01-01 15:00"),
    (TUE, "add a meeting a week from Friday at 3pm called Review", "2027-01-01 15:00"),
    (TUE, "create an event tonight at 12 am called Review", "2026-12-23 00:00"),
    (TUE, "create an event tonight at 12:00 called Review", "2026-12-23 00:00"),
    (TUE, "create an event two weeks from tomorrow at 3pm called Review", "2027-01-06 15:00"),
    (TUE, "add the invoice from last Monday, event on Friday at 3pm", "2026-12-25 15:00"),
    (TUE, "crea un evento el viernes de la semana que viene a las 3:00 pm", "2027-01-01 15:00"),
    (TUE, "crée un événement vendredi en huit à 15:00", "2027-01-01 15:00"),
    (TUE, "maak een afspraak vanavond om 8 uur", "2026-12-22 20:00"),
    (MON, "create an event next week Tuesday at 3pm", "2026-12-29 15:00"),
    (MON, "maak een afspraak volgende week dinsdag om 15:00", "2026-12-29 15:00"),
    (MON, "اعمل حدث الثلاثاء الأسبوع الجاي الساعة 3:00 م", "2026-12-29 15:00"),
])
def test_a_right_date_from_the_model_is_never_replaced(runner, monkeypatch, now, request_text, right):
    monkeypatch.setattr(events, "NOW", lambda: now)
    out = ask_for(runner, request_text, right)
    if out["status"] == "asking":  # worked out from the words: the user hears that exact day first, never another one
        assert runner.given == [] and parse_when(request_text, now).interpreted
        assert out["data"]["question"] == question(WhenAsk("", "check", (datetime.fromisoformat(right),)))
        out = ask_for(runner, "yes", right)
    assert out["ok"], out
    assert start_of(runner.given[0]) == right


def test_the_users_plain_words_still_win_over_a_wrong_day_from_the_model(runner):
    out = ask_for(runner, "create an event tomorrow at 4 p.m. called Review", "Tuesday 4pm")
    assert out["ok"] and start_of(runner.given[0]) == "2026-12-23 16:00"
    out = ask_for(runner, "maak een afspraak morgen om 16 uur", "2026-12-22 16:00")
    assert out["ok"] and start_of(runner.given[1]) == "2026-12-23 16:00"


def test_a_missing_time_is_filled_from_the_words(runner):
    assert ask_for(runner, "an event on Friday 1 January at 3pm for 30 minutes", None)["ok"]
    assert runner.given[0]["when"] == "2027-01-01 15:00" and runner.given[0]["duration"] == 30


def test_when_an_interpreted_phrase_and_the_model_disagree_the_user_is_asked(runner):
    out = ask_for(runner, "create an event the Friday after next at 3pm", "2027-01-08 15:00")
    assert not out["ok"] and out["status"] == "asking" and not runner.given
    assert out["data"]["ask_user"] is True and out["data"]["saved"] is False
    assert out["data"]["question"] == ("Which do you mean: Friday 1 January 2027, 15:00 or Friday 8 January 2027, "
                                       "15:00?")
    assert out["data"]["question"] in out["summary"]


def test_two_meanings_are_asked_even_when_the_model_picked_one_and_the_answer_goes_through(runner):
    said = "create an event next Friday at 3pm called Review"
    out = ask_for(runner, said, "2026-12-25 15:00")
    assert out["status"] == "asking" and "Friday 1 January 2027" in out["data"]["question"] and not runner.given
    again = ask_for(runner, said, "2026-12-25 15:00", new_request=False)  # the model may not answer for the user
    assert again["status"] == "asking" and not runner.given
    assert ask_for(runner, "the first of January", "2027-01-01 15:00")["ok"]
    assert start_of(runner.given[0]) == "2027-01-01 15:00"


def test_the_same_question_is_not_asked_in_a_loop(runner):
    said = "create an event next Friday at 3pm"
    assert ask_for(runner, said, "next Friday at 3pm")["status"] == "asking"
    out = ask_for(runner, "I said next Friday at 3pm", "2026-12-25 15:00")
    assert out["ok"] and start_of(runner.given[0]) == "2026-12-25 15:00"


def test_a_time_that_has_passed_is_asked_about_and_can_be_confirmed(runner):
    out = ask_for(runner, "put a meeting today at 9am", "2026-12-22 09:00")
    assert out["status"] == "asking" and "has already passed" in out["data"]["question"] and not runner.given
    assert ask_for(runner, "yes, it was this morning, for my records", "2026-12-22 09:00")["ok"]


def test_words_the_reader_does_not_know_ask_and_never_save_a_guess(runner):
    out = ask_for(runner, "lunch on the first Friday of Ramadan at 1pm", "the first Friday of Ramadan at 1pm")
    assert out["status"] == "asking" and out["data"]["question"] == "Which day and time do you mean?"
    # The model worked a date out by itself: the user confirms it.
    out = ask_for(runner, "lunch the day after Christmas at 1pm", "2026-12-27 13:00")
    assert out["status"] == "asking" and out["data"]["question"] == "Is Sunday 27 December 2026, 13:00 right?"
    assert not runner.given
    assert ask_for(runner, "yes", "2026-12-27 13:00")["ok"]


def test_a_day_in_the_events_name_is_not_its_day(runner):
    out = ask_for(runner, "create an event tomorrow at 4pm called Monday review", "tomorrow at 4pm",
                  title="Monday review")
    assert out["ok"] and start_of(runner.given[0]) == "2026-12-23 16:00"


def test_another_time_in_the_request_leaves_the_models_reading(runner):
    out = ask_for(runner, "my call ends at 3pm, so add an event tomorrow at 5pm", "tomorrow at 5pm")
    assert out["ok"] and start_of(runner.given[0]) == "2026-12-23 17:00"


@pytest.mark.parametrize("text,clock", [
    ("an event tonight at 8:00", "20:00"), ("an event tomorrow at 4:30 in the afternoon", "16:30"),
    ("an event tomorrow at 10 am", "10:00"), ("Move the appointment from 9 am to 10 am", "10:00"),
    ("Book a meeting from 9 AM to 10 AM", ""), ("ce soir à 8h", ""),
])
def test_the_requested_time_counts_the_part_of_the_day(text, clock):
    """web.calendar refuses any other start than this: "tonight at 8:00" used to demand 08:00."""
    assert DraftTracker(text).requested_time == clock


@pytest.mark.parametrize("words,day", [
    ("next week Tuesday at 3pm", "2026-12-29 15:00"),
    ("the Friday after next at 3pm", "2027-01-01 15:00"),
    ("tonight at 12", "2026-12-23 00:00"),
])
@pytest.mark.parametrize("exact", [False, True])
def test_the_exact_day_is_said_before_an_interpreted_one_is_saved(runner, words, day, exact):
    """Audit G1: the words, or the date the model worked out from them, wait for the user's yes, once."""
    first = ask_for(runner, f"create an event {words} called Review", day if exact else words)
    assert runner.given == [] and first["data"]["ask_user"] is True
    assert first["data"]["question"].startswith("Is ")
    again = ask_for(runner, "", day, new_request=False)  # the model answers for the user
    assert runner.given == [] and again["data"]["ask_user"] is True
    ask_for(runner, "yes", day)
    assert [start_of(a) for a in runner.given] == [day]


@pytest.mark.parametrize("words", ["tomorrow at 4pm", "today at 10 p.m.", "Friday at 3pm", "tonight at 8"])
def test_plain_words_are_saved_without_a_question(runner, words):
    ask_for(runner, f"create an event {words} called Review", words)
    assert len(runner.given) == 1


def test_the_length_said_is_kept_across_the_question(runner):
    out = ask_for(runner, "an event the Friday after next at 3pm for 30 minutes", None)
    assert out["data"]["ask_user"] is True and "30 minutes" in out["summary"] and runner.given == []


def test_a_day_the_user_was_already_told_is_not_asked_twice(runner):
    """"Which do you mean: Friday 25 December or Friday 1 January?" "The Friday after next": both days were named."""
    said = "create an event next Friday at 3pm called Review"
    assert ask_for(runner, said, "next Friday at 3pm")["status"] == "asking"
    assert ask_for(runner, "the Friday after next at 3pm", "the Friday after next at 3pm")["ok"]
    assert [start_of(a) for a in runner.given] == ["2027-01-01 15:00"]
    # another question in between ("in Teams or Google?") does not bring the first one back
    assert ask_for(runner, "in Teams", "the Friday after next at 3pm")["ok"]


def test_another_event_later_is_asked_about_again(runner):
    ask_for(runner, "create an event next week Tuesday at 3pm called Review", "next week Tuesday at 3pm")
    assert ask_for(runner, "yes", "2026-12-29 15:00")["ok"]
    out = ask_for(runner, "and one next week Wednesday at 3pm called Plan", "next week Wednesday at 3pm", title="Plan")
    assert out["status"] == "asking" and "30 December" in out["data"]["question"] and len(runner.given) == 1


@pytest.mark.parametrize("action,request_, extra", [
    ("delete", "delete the review today at 10 am", {}),  # 10:00 has passed: no question which day a NEW event is for
    ("change", "move the review to tomorrow at 9", {"new_when": "tomorrow 9:00"}),
])
def test_the_words_about_an_event_that_is_there_are_not_the_time_of_a_new_one(runner, action, request_, extra):
    runner.drafts = DraftTracker(request_)
    args = {"title": "Review", "action": action, "when": "today 10:00", **extra}

    async def yes(_request):  # deleting an event always asks
        return True

    out = asyncio.run(runner.call(EVENT, dict(args), mode="background", confirm=yes))
    assert out.get("status") != "asking", out
    assert runner.given and runner.given[0].get("when") == "today 10:00"
