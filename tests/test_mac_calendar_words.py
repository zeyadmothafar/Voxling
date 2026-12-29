"""A calendar sentence on the Mac: every natural order of time, title and calendar, and text pasted from a document.

The first test on a real Mac (29 Dec 2026): "schedule an event tomorrow at 4pm in Google Calendar called Review" was
refused with "Enter one calendar request on a single line." It had been pasted; the field shows a line break as a space.
"""
from __future__ import annotations

from datetime import datetime

import pytest

from voxling.mac import calendar_event, jobs
from voxling.mac.actions import MacAction, MacActionError, match_action, one_line

from .test_mac_features import panel, submit  # noqa: F401 - a fixture

NOW = datetime(2026, 12, 29, 12, 0)
GUIDE = "schedule an event tomorrow at 4pm in Google Calendar called Review"


@pytest.fixture(autouse=True)
def noon(monkeypatch):
    monkeypatch.setattr(calendar_event, "_now", lambda: NOW)


def read(text):
    plan = jobs.match_local(text)
    assert isinstance(plan, calendar_event.EventPlan), text
    return plan.subject, plan.destination, plan.schedule[0].partition(" (")[0]


TOMORROW = "Wednesday 30 December 2026, 16:00 to 17:00"


@pytest.mark.parametrize("text", [
    GUIDE,
    "schedule an event tomorrow at 4pm called Review in Google Calendar",
    "schedule an event called Review tomorrow at 4pm in Google Calendar",
    "schedule an event called Review in Google Calendar tomorrow at 4pm",
    "schedule an event called Review, tomorrow at 4pm, in Google Calendar.",
    "schedule an event in Google Calendar called Review tomorrow at 4pm",
    "schedule an event in Google Calendar tomorrow at 4pm called Review",
    "schedule an event in Google Calendar tomorrow called Review at 4pm",
    "schedule an event tomorrow in Google Calendar at 4pm called Review",
    "schedule an event at 4pm called Review tomorrow in my Google Calendar",
    "schedule a Google Calendar event tomorrow at 4pm called Review",
    "schedule a Google Calendar event called Review for tomorrow at 4pm",
    "in Google Calendar, schedule an event tomorrow at 4pm called Review",
    "tomorrow at 4pm schedule an event called Review in Google Calendar",
    "please add an event to Google Calendar called Review tomorrow from 4pm to 5pm",
    'schedule an event "Review" tomorrow at 4pm in Google Calendar',
])
def test_every_natural_order_is_read(text):
    assert read(text) == ("Review", "google", TOMORROW)


@pytest.mark.parametrize("pasted", [
    GUIDE + "\n", GUIDE.replace("4pm in", "4pm\nin"), GUIDE.replace("4pm in", "4pm \r\n in"), GUIDE.replace(" ", "\u00a0"),
    GUIDE.replace("4pm in", "4pm\u2028in"), GUIDE.replace("an event", "an\tevent"), f"\u2066{GUIDE}\u2069",
    f"\u200e{GUIDE}\u200f", f"\ufeff{GUIDE}"])
def test_a_pasted_sentence_is_read_as_the_field_shows_it(pasted):
    assert read(pasted) == ("Review", "google", TOMORROW)


def test_the_window_offers_a_pasted_sentence_for_review(panel):
    submit(panel, "Practice", GUIDE.replace("4pm in", "4pm\nin"))
    assert "30 December 2026" in panel.response.toPlainText() and "Google Calendar" in panel.response.toPlainText()


def test_other_pasted_commands_are_read_too():
    assert match_action("Open\u200e Notes\n") is MacAction.NOTES
    assert "Gmail" in jobs.match_local("email sam@example.com about\nlunch in Gmail").title
    assert len(jobs.match_local("open Notes\nopen Calculator").steps) == 2  # one command on each line is still a chain
    assert len(jobs.match_local("open Notes then\nopen Calculator").steps) == 2
    assert one_line("می\u200cخواهم  two spaces") == "می\u200cخواهم  two spaces"  # nothing a word needs is taken away


@pytest.mark.parametrize("words, title, when", [
    ("tomorrow at 4pm called Plan for Friday", "Plan for Friday", TOMORROW),
    ("tomorrow at 4pm called Friday review", "Friday review", TOMORROW),
    ("tomorrow at 4pm called Walk for 30 minutes", "Walk for 30 minutes", TOMORROW),
    ("called Plan for the week tomorrow at 4pm", "Plan for the week", TOMORROW),
    ("called Lunch for two tomorrow at 4pm", "Lunch for two", TOMORROW),
    ("called Party for 10 tomorrow at 4pm", "Party for 10", TOMORROW),
    ("called Dinner at Noon tomorrow at 4pm", "Dinner at Noon", TOMORROW),
    ("called Meeting at 3 Main Street tomorrow at 4pm", "Meeting at 3 Main Street", TOMORROW),
    ("called Lunch with Sara tomorrow at 4pm", "Lunch with Sara", TOMORROW),
    ("called Weekly review tomorrow at 4pm", "Weekly review", TOMORROW),
    ("called Budget 2027 on 5 January at 4pm", "Budget 2027", "Tuesday 5 January 2027, 16:00 to 17:00"),
    ("called Review on Friday from 1pm to 2pm", "Review", "Friday 1 January 2027, 13:00 to 14:00"),
])
def test_words_of_the_title_stay_in_the_title(words, title, when):
    assert read("schedule an event " + words) == (title, "apple", when)


@pytest.mark.parametrize("words, missing", [
    ("called Review", "Which day and time"),
    ("called Review tomorrow", "What time does the event start?"),
    ("tomorrow called Review", "What time does the event start?"),
    ("called Review yesterday at 4pm", "Which day and time"),
    ("called Review next Friday at 4pm", "Which do you mean"),
    ("tomorrow at 4pm", "Give the event a title"),
    ("called tomorrow at 4pm", "Give the event a title"),
    ("called Review tomorrow at 4pm in Yahoo Calendar", "Choose one calendar by name"),
    ("tomorrow at 4pm called Review in Yahoo Calendar", "Choose one calendar by name"),
    ("called Review in Yahoo Calendar tomorrow at 4pm", "Choose one calendar by name"),
    ("called Review every Monday at 4pm", "single event"),
    ("called Review weekly tomorrow at 4pm", "single event"),
    ("called Review tomorrow at 4pm every week", "single event"),
    ("called Review tomorrow at 4pm London time", "single event"),
    ("\u202etomorrow at 4pm called Review", "hidden characters"),
    ("tomorrow at 4pm called " + "x" * 600, "under 600 characters"),
])
def test_what_is_missing_is_said(words, missing):
    with pytest.raises(MacActionError, match=missing.replace("?", r"\?")):
        jobs.match_local("schedule an event " + words)


@pytest.mark.parametrize("words", [
    "called Review with sam@example.com tomorrow at 4pm in Google Calendar",
    "called Review tomorrow at 4pm and invite sam@example.com in Google Calendar",
    "called Review and invite sam@example.com tomorrow at 4pm in Google Calendar",
    "with sam@example.com called Review tomorrow at 4pm in Google Calendar",
])
def test_a_guest_is_never_lost_in_the_title(words):
    plan = jobs.match_local("schedule an event " + words)
    assert plan.subject == "Review" and [address for _name, address in plan.guests] == ["sam@example.com"]


def test_a_question_about_events_stays_a_question():
    for text in ("how do I schedule an event tomorrow at 4pm called Review", "tomorrow I must schedule an event",
                 "did you schedule an event?"):
        assert jobs.match_local(text) is None


def test_with_no_calendar_named_nothing_is_saved(monkeypatch):
    """The yes makes a file and shows it in Finder. The event is in Apple Calendar only when the user opens that file."""
    shown = []
    monkeypatch.setattr(calendar_event, "_reveal", shown.append)
    plan = jobs.match_local("schedule an event tomorrow at 4pm called Review")
    assert plan.title == "Prepare a draft of “Review” for Apple Calendar" and not plan.compose_url
    result = jobs.run_step(plan)
    try:
        assert result.ok and not result.verified and "Nothing is in your calendar yet" in result.text
        assert shown[0].suffix == ".ics" and b"SUMMARY:Review" in shown[0].read_bytes()
    finally:
        shown[0].unlink()
