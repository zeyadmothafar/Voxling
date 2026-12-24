"""Enter is asked about only where it sends: a chat's own message box, and a mail's send shortcut.

On 24 Dec 2026 "Press Enter?" was asked twice while Voxling filled in the event form of Teams' calendar: the gate took
every window of a chat app for a chat. Now the control that has the keyboard decides, and the question says what would
happen and to whom.
"""
from __future__ import annotations

import pytest

from voxling.core.commands import parse_line
from voxling.core.safety import SafetyGate, chat_name, is_message_box
from voxling.core.types import Command, Element, Verdict, WindowInfo

GATE = SafetyGate()
TEAMS_CHAT = WindowInfo(hwnd=1, app="ms-teams.exe", title="Chat | Sam Lee | Microsoft Teams")
TEAMS_CALENDAR = WindowInfo(hwnd=2, app="ms-teams.exe", title="Calendar | Microsoft Teams")
WEB_TEAMS_CALENDAR = WindowInfo(hwnd=3, app="msedge.exe", title="Calendar | Microsoft Teams - Work - Microsoft Edge")
WEB_CHAT = WindowInfo(hwnd=4, app="chrome.exe", title="(2) WhatsApp - Google Chrome")
WEB_FORM = WindowInfo(hwnd=5, app="chrome.exe", title="Google Calendar - Event details - Google Chrome")
SLACK = WindowInfo(hwnd=6, app="slack.exe", title="Sam Lee (DM) - Acme - Slack")
OUTLOOK = WindowInfo(hwnd=7, app="outlook.exe", title="Lunch on Friday - Message (HTML)")
GMAIL = WindowInfo(hwnd=8, app="msedge.exe", title="Inbox (3) - Gmail - Microsoft Edge")


def box(name: str, role: str = "field") -> Element:
    return Element(n=1, role=role, name=name, focused=True)


def enter(window: WindowInfo, element: Element | None, *, keys: str = "enter", typed: str = "see you at 5") -> Verdict:
    return GATE.check(parse_line(f"press {keys}"), mode="drive", window=window, element=element, recent_text=typed)


def test_a_teams_chat_is_asked_about_and_the_question_names_the_chat():
    v = enter(TEAMS_CHAT, box("Type a message"))
    assert (v.decision, v.risk) == ("confirm", "send")
    assert v.ask == 'Send the message to "Sam Lee"'
    assert "sends the message" in v.reason and "see you at 5" not in v.reason


@pytest.mark.parametrize("name", ["Add title", "Add required attendees", "Enter name or email", "Search for a location",
                                  "Start time", "End date", "Type details for this new meeting", "Add optional attendees",
                                  "Meeting title", "Repeat"])
def test_the_event_form_of_teams_calendar_is_not_asked_about(name):
    for window in (TEAMS_CALENDAR, WEB_TEAMS_CALENDAR):
        assert enter(window, box(name)).decision == "allow", name
        assert enter(window, box(name, "combobox")).decision == "allow", name


def test_a_web_chat_is_asked_about_and_a_web_form_is_not():
    v = enter(WEB_CHAT, box("Type a message"))
    assert (v.decision, v.risk) == ("confirm", "send")
    assert v.ask == 'Send the message in "(2) WhatsApp - Google Chrome"'  # the page says no name: where, then
    assert enter(WEB_CHAT, box("Search or start a new chat")).decision == "allow"
    for name in ("Add guests", "Add title", "Search", "Add location"):
        assert enter(WEB_FORM, box(name)).decision == "allow", name


@pytest.mark.parametrize("name", ["Type a message", "Message Sam Lee", "Message to #general", "Reply", "Start a post",
                                  "اكتب رسالة", "اكتب رسالة جديدة", "Escribe un mensaje", "Saisissez un message",
                                  "Typ een bericht", "Nachricht eingeben", "Message about the event title", ""])
def test_message_boxes_in_the_languages_voxling_speaks_are_asked_about(name):
    assert is_message_box(box(name)) and is_message_box(box(name, "document"))
    assert enter(SLACK, box(name)).decision == "confirm"


@pytest.mark.parametrize("name", ["Search", "بحث", "Buscar", "Rechercher", "Zoeken", "Add a subject", "العنوان",
                                  "إضافة عنوان", "Título", "Añadir invitados", "Titre", "Ajouter des invités",
                                  "Titel", "Gasten toevoegen", "Channel name", "To", "Cc"])
def test_other_boxes_of_a_chat_app_are_not(name):
    assert not is_message_box(box(name))
    assert enter(TEAMS_CHAT, box(name)).decision == "allow"


def test_what_cannot_be_told_is_asked_about():
    assert enter(TEAMS_CHAT, None).decision == "confirm"  # no control is known to have the keyboard
    assert enter(TEAMS_CALENDAR, None).decision == "confirm"
    assert enter(SLACK, box("zzz qqq")).decision == "confirm"  # a name that says nothing
    assert enter(SLACK, box("", "group")).decision == "confirm"
    assert enter(SLACK, None, typed="").decision == "allow"  # nothing was typed: nothing to send


def test_enter_on_a_button_is_judged_as_the_press_it_is():
    assert enter(TEAMS_CHAT, box("Attach", "button")).decision == "allow"
    sent = enter(TEAMS_CHAT, box("Send", "button"))
    assert (sent.decision, sent.risk) == ("confirm", "send")
    assert enter(TEAMS_CHAT, box("Sam Lee, last message yesterday", "row")).decision == "allow"


def test_a_mail_is_asked_about_at_its_send_shortcut_only():
    for window in (OUTLOOK, GMAIL):
        assert enter(window, box("To")).decision == "allow"
        assert enter(window, box("Message body", "document")).decision == "allow"
        v = enter(window, box("Message body", "document"), keys="ctrl+enter")
        assert (v.decision, v.risk) == ("confirm", "send") and v.ask.startswith("Send the email in ")
    assert GATE.check(parse_line("press alt+s"), mode="drive", window=OUTLOOK).risk == "send"


def test_a_line_break_typed_into_a_chat_asks_only_in_the_message_box():
    text = Command("type", text="on my way\n")
    assert GATE.check(text, mode="drive", window=SLACK, element=box("Message Sam Lee")).decision == "confirm"
    assert GATE.check(text, mode="drive", window=SLACK, element=None).decision == "confirm"
    assert GATE.check(text, mode="drive", window=TEAMS_CALENDAR,
                      element=box("Type details for this new meeting", "document")).decision == "allow"


@pytest.mark.parametrize("window, element, name", [
    (TEAMS_CHAT, None, "Sam Lee"),
    (SLACK, box("Message to #general"), "#general"),
    (SLACK, box("Type a message"), "Sam Lee (DM)"),
    (WindowInfo(hwnd=1, app="discord", title="#general | Server - Discord"), None, "#general"),
    (WindowInfo(hwnd=1, app="telegram", title="Telegram (12)"), None, ""),
    (WEB_CHAT, box("Type a message"), ""),
    (WindowInfo(hwnd=1, app="chrome", title="Sam Lee | Microsoft Teams - Google Chrome"), None, "Sam Lee"),
])
def test_who_a_message_goes_to_is_read_off_the_screen(window, element, name):
    assert chat_name(window, element) == name


def test_allow_everything_and_asking_off_keep_their_own_rules():
    """An ordinary message goes without a question when the user turned the questions off; nothing here widens that."""
    v = SafetyGate(allow_all=True).check(parse_line("press enter"), mode="drive", window=TEAMS_CHAT,
                                         element=box("Type a message"), recent_text="see you at 5")
    assert v.decision == "allow" and v.waived
    card = SafetyGate(allow_all=True).check(parse_line("press enter"), mode="drive", window=TEAMS_CHAT,
                                            element=box("Type a message"), recent_text="card 4111 1111 1111 1111")
    assert card.decision == "confirm"
