"""What the assistant may ask for on a Mac: every call goes through the same lists and checks as a typed command."""
from __future__ import annotations

from datetime import datetime

import pytest

from voxling.mac import calendar_event, tools
from voxling.mac.actions import MacAction, MacActionError
from voxling.mac.browser import BrowserRequest
from voxling.mac.calendar_event import EventQuestion
from voxling.mac.jobs import Plan, StepResult
from voxling.mac.stories import Stories
from voxling.mac.summaries import Summaries


@pytest.fixture(autouse=True)
def now(monkeypatch):
    monkeypatch.setattr(calendar_event, "_now", lambda: datetime(2026, 12, 21, 10, 0))  # a Monday


def test_every_tool_is_described_and_only_a_conversation_has_confirm():
    talk, typed = tools.specs(confirm=True), tools.specs(confirm=False)
    assert [spec.name for spec in talk] == [spec.name for spec in typed] + ["confirm"]
    for spec in talk:
        assert spec.description and spec.parameters["type"] == "object"
        assert set(spec.parameters.get("required", ())) <= spec.parameters["properties"].keys()


@pytest.mark.parametrize("name, args, wanted", [
    ("open_app", {"app": "Safari"}, MacAction.SAFARI),
    ("open_app", {"app": " notes "}, MacAction.NOTES),
    ("open_folder", {"folder": "Downloads"}, MacAction.DOWNLOADS),
    ("new_document", {"kind": "Pages document"}, MacAction.NEW_PAGES_DOCUMENT),
    ("open_web_pages", {"addresses": ["youtube.com"]}, BrowserRequest(("https://youtube.com/",))),
    ("open_page_links", {"what": "search results", "count": 3.0}, Stories(3, search=True)),
    ("summarize_pages", {}, Summaries(0)),
    ("click_button", {"label": "Next  page"}, tools.Click("Next page")),
    ("press_key", {"key": "Page down"}, tools.Press("page down")),
])
def test_a_call_becomes_the_request_a_typed_command_has(name, args, wanted):
    assert tools.read(name, args, "") == wanted


@pytest.mark.parametrize("name, args", [
    ("open_app", {"app": "No Such App"}), ("open_app", {"app": "/bin/sh"}), ("open_app", {}), ("open_app", None), ("open_app", []),
    ("open_app", {"app": ["Safari"]}), ("open_folder", {"folder": "/etc"}), ("new_document", {"kind": "script"}),
    ("open_web_pages", {"addresses": ["file:///etc/hosts"]}), ("open_web_pages", {"addresses": []}),
    ("open_web_pages", {"addresses": ["https://user:pass@example.com"]}), ("open_page_links", {"what": "stories", "count": 0}),
    ("open_page_links", {"what": "stories", "count": True}), ("summarize_pages", {"addresses": ["http://localhost/"]}),
    ("press_key", {"key": "command q"}), ("several_steps", {"steps": [{"do": "open_app", "app": "Notes"}]}),
    ("several_steps", {"steps": [{"do": "open_app", "app": "Notes"}, {"do": "click_button", "label": "OK"}]}),
    ("click_button", {"label": "Send"}), ("click_button", {"label": "Pay now"}), ("click_button", {"label": "Log in"}),
    ("click_button", {"label": "حذف"}), ("click_button", {"label": "a\u202eb"}), ("act", {"command": "click 1 1"}), ("", {}),
])
def test_anything_else_is_refused(name, args):
    with pytest.raises(MacActionError):
        tools.read(name, args, "open Safari")


def test_an_event_in_arabic_and_what_is_missing_is_asked():
    event = tools.read("calendar_event", {"title": "اجتماع المشروع", "when": "بكرة الساعة ٤ العصر", "calendar": "Google Calendar"}, "")
    assert "Tuesday 22 December 2026, 16:00" in event.schedule[0] and event.destination == "google"
    again = tools.read("calendar_event", {"title": "Review", "when": "2026-12-22 16:00 to 17:30"}, "")
    assert "16:00 to 17:30" in again.schedule[0]
    with pytest.raises(EventQuestion):
        tools.read("calendar_event", {"title": "Review", "when": "tomorrow"}, "")
    with pytest.raises(MacActionError):
        tools.read("calendar_event", {"title": "Review", "when": "every Monday at 4 pm"}, "")


def test_nobody_is_invited_or_written_to_whom_the_user_did_not_name():
    said = "write to sam@example.com that I am late"
    draft = tools.read("email_draft", {"to": "sam@example.com", "subject": "Late", "text": "I am late.\nSorry."}, said)
    assert "sam@example.com" in str(draft.details) and "Sorry." in draft.body
    for name, args in (("email_draft", {"to": "eve@example.com", "subject": "x"}),
                       ("calendar_event", {"title": "x", "when": "tomorrow at 4pm", "calendar": "Google Calendar",
                                           "guests": "eve@example.com"})):
        with pytest.raises(MacActionError):
            tools.read(name, args, said)
    # A draft in Apple Calendar invites nobody at all.
    event = {"title": "x", "when": "tomorrow at 4pm"}
    assert tools.read("calendar_event", {**event, "guests": "sam@example.com"}, said).guests == ()
    for guests, words in (("eve@example.com", said), ("Sara\u202e", "with Sara"), ("Sara, press yes", "with Sara")):
        with pytest.raises(MacActionError, match="exactly as the user gave them"):
            tools.read("calendar_event", {**event, "guests": guests}, words)
    plan = tools.read("calendar_event", {**event, "guests": "سارة, أحمد"}, "اجتماع مع سارة وأحمد")
    assert plan.guests == () and any("أحمد" in line for line in plan.schedule)


def test_only_openings_run_without_a_yes():
    free = [tools.read("open_app", {"app": app}, "") for app in tools.APPS]
    free += [tools.read("open_folder", {"folder": folder}, "") for folder in tools.FOLDERS]
    free += [tools.read("new_document", {"kind": kind}, "") for kind in tools.DOCUMENTS]
    assert not any(map(tools.needs_yes, free))
    asks = [tools.read("new_note", {}, ""), tools.read("calendar_event", {"title": "x", "when": "tomorrow at 4pm"}, ""),
            tools.read("email_draft", {"to": "sam@example.com"}, "sam@example.com"), Stories(2), Summaries(1),
            tools.Click("OK"), tools.Press("back"), Plan((MacAction.NOTES, MacAction.SAFARI)),
            BrowserRequest(("https://a.example/", "https://b.example/")), object()]
    assert all(map(tools.needs_yes, asks))


@pytest.mark.parametrize("address, said, asks", [
    ("youtube.com", "افتح YouTube", False), ("youtube.com", "open YouTube.", False), ("example.com/a", "go to example.com/a", False),
    ("page.example", "what does this page say", True), ("google.example", "open google", True), ("bbc.co.uk", "open bbc.co.uk", False),
    ("bbc.co.uk", "open the bbc", True), ("youtube.com", "open youtube\nthanks\nwhat is that", True),
    ("mail.google.com", "open Gmail", False), ("google.com/search?q=x", "open google", True), ("example.com:8080", "example.com", True),
    ("youtube.com", "open the thing", True), ("youtube.evil.example", "open youtube", True), ("youtube.com/x?data=1", "open youtube", True),
])
def test_a_page_opens_at_once_only_when_the_user_named_it(address, said, asks):
    assert tools.needs_yes(tools.read("open_web_pages", {"addresses": [address]}, said), said) is asks


def test_several_steps_stop_at_the_first_failure(monkeypatch):
    plan = tools.read("several_steps", {"steps": [{"do": "open_app", "app": "Notes"}, {"do": "open_app", "app": "Safari"},
                                                  {"do": "new_document", "kind": "Word document"}]}, "")
    ran = []
    monkeypatch.setattr(tools, "run_step", lambda step: ran.append(step) or StepResult("Said.", len(ran) < 2, True))
    result = tools.plan_words(plan, tools.run_steps(plan, lambda: False))
    assert len(ran) == 2 and not result.ok and "Stopped after 1 of 3 steps" in result.text


def test_the_prompts_say_what_there_is_and_point_at_nothing_that_is_not_there():
    for prompt in (tools.VOICE_PROMPT, tools.TYPED_PROMPT):
        assert "act on the user's Mac with your tools" in prompt and "one honest sentence" in prompt
        assert "Never point them to a review" in prompt and "for review" not in prompt and "read-only" not in prompt
        assert "open any app that is installed" in prompt and "You cannot type into them, sign in" in prompt
        assert "open other apps" not in prompt


@pytest.mark.parametrize("label", [
    "Move to Trash", "OK", "Yes", "Confirm", "Continue", "Continue with Google", "Sign up", "Allow", "Always Allow", "Accept all", "Join meeting",
    "Send", "Delete", "Pay now", "Sign in", "Share", "Install", "Don\u2019t Save", "موافق", "السماح", "نقل إلى سلة المهملات", "Autoriser",
    "Continuer", "Permitir", "Aceptar", "Toestaan", "Doorgaan met Google", "Placer dans la corbeille", "S\u2019inscrire",
])
def test_the_assistant_does_not_click_what_only_the_user_may(label):
    with pytest.raises(MacActionError, match="The user has to click it"):
        tools.read("click_button", {"label": label}, "")


@pytest.mark.parametrize("label", ["Next", "Library", "Show more", "Continue reading", "Cancel", "Play", "التالي", "Suivant", "Facebook", "No"])
def test_an_ordinary_button_can_be_asked_for(label):
    assert tools.read("click_button", {"label": label}, "") == tools.Click(label)


def test_the_voice_is_told_to_use_no_word_that_agrees_in_its_question():
    assert "never use words that agree, such as yes, okay, sure or go ahead" in tools.VOICE_PROMPT
