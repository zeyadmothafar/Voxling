"""Enter after typed text, in a chat app and in a mail app: asked about, unless the box is positively harmless.

On 24 Dec 2026 "Press Enter?" was asked twice while Voxling filled in the event form of Teams' calendar: the gate took
every window of a chat app for a chat. The question is left out now where the control with the keyboard is positively a
text box whose Enter sends nothing (a search box, a recipients line, a subject, a calendar form's own boxes, a mail's
own text), and nowhere else: a review of the first version of this rule found two ways a chat message went out with no
question (a chat's name inside the name of its message box; an Enter that sent nothing and still made Voxling forget
what it had typed), and a list of places that were asked about before and no more. Each of them is a test here.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.test_screen_worker import Events, Input, Monitor, Screen
from voxling.brain.executor import Executor, TurnContext
from voxling.core.commands import parse_line
from voxling.core.config import Settings
from voxling.core.safety import HARMLESS, MESSAGE, UNKNOWN, SafetyGate, chat_name, enter_box, unsent_after_enter
from voxling.core.types import Command, Element, ElementTable, Frame, Verdict, WindowInfo

GATE = SafetyGate()

# Since 25 Dec 2026 (the fifth review of the guests-by-name work) the gate refuses every key that enters text or takes
# an entry of a list in the guests / attendees field of a calendar's event page: guests are invited only by the event
# skill and its card (``core.guest_field``, ``tests/test_guests_review5.py``). Enter in such a field is still a
# harmless box for THIS rule (``enter_box``); what the gate says of it is that refusal, and no longer "allow".
GUESTS_FIELD = "Guests are invited only by Voxling's calendar step"


def refused_as_a_guests_field(v: Verdict) -> bool:
    return v.decision == "deny" and GUESTS_FIELD in str(v.reason)

TEAMS_CHAT = WindowInfo(hwnd=1, app="ms-teams.exe", title="Chat | Sam Lee | Microsoft Teams")
TEAMS_CALENDAR = WindowInfo(hwnd=2, app="ms-teams.exe", title="Calendar | Microsoft Teams")
WEB_TEAMS_CALENDAR = WindowInfo(hwnd=3, app="msedge.exe", title="Calendar | Microsoft Teams - Work - Microsoft Edge")
WEB_CHAT = WindowInfo(hwnd=4, app="chrome.exe", title="(2) WhatsApp - Google Chrome")
WEB_FORM = WindowInfo(hwnd=5, app="chrome.exe", title="Google Calendar - Event details - Google Chrome")
SLACK = WindowInfo(hwnd=6, app="slack.exe", title="job-search - Acme - Slack")
OUTLOOK = WindowInfo(hwnd=7, app="outlook.exe", title="Lunch on Friday - Message (HTML)")
GMAIL = WindowInfo(hwnd=8, app="msedge.exe", title="Inbox (3) - Gmail - Microsoft Edge")
NOTEPAD = WindowInfo(hwnd=9, app="notepad.exe", title="notes - Notepad")


def box(name: str, role: str = "field") -> Element:
    return Element(n=1, role=role, name=name, focused=True)


def enter(window: WindowInfo, element: Element | None, *, keys: str = "enter", typed: str = "see you at 5") -> Verdict:
    return GATE.check(parse_line(f"press {keys}"), mode="drive", window=window, element=element, recent_text=typed)


# --------------------------------------------------------------------------- the two ways a message went out unasked


@pytest.mark.parametrize("name", [
    "Message to #job-search", "Message #job-search", "Message to Search Party", "Type to Wedding Guests",
    "Message Wedding Guests", "Reply to Event Planning", "Message #meeting-notes", "Write to Find My Friends",
    "Mensaje para #buscar-trabajo", "Bericht aan #zoeken", "Message à #recherche", "رسالة الى بحث",
    "Wedding Guests", "Event planning", "Meeting notes", "job-search"])
def test_a_chat_named_like_a_harmless_box_does_not_make_its_message_box_harmless(name):
    """B1 of the review: "Message to #job-search" held a search word, "Type to Wedding Guests" a guests word, and
    Enter sent with no question."""
    for role in ("field", "combobox", "document"):
        assert enter_box(box(name, role)) != HARMLESS, (name, role)
        v = enter(SLACK, box(name, role))
        assert (v.decision, v.risk) == ("confirm", "send"), (name, role)


class Focus:
    """The window's controls for the executor: the one with the keyboard is whichever the test names."""

    def __init__(self) -> None:
        self.focus: Element | None = None

    def focused_element(self, frame, hwnd):
        return self.focus

    def snapshot(self, frame, hwnd=None, *, limit=160):
        return ElementTable(elements=[], window=None, frame_seq=frame.seq)

    def is_current(self, element):
        return True


class Front:
    def __init__(self, window: WindowInfo) -> None:
        self.window = window

    def foreground(self):
        return self.window

    def is_foreground(self, hwnd):
        return True

    def window_at(self, sx, sy):
        return self.window

    def activate(self, hwnd):
        return True


def chat(window: WindowInfo = SLACK, *, answer: bool = True):
    """An executor on a chat window, with a way to press and type as the screen worker does (one context a step,
    the typed text carried along)."""
    s = Settings()
    s.mode, s.drive_allowed, s.drive_fallback = "drive", True, "session"
    screen, focus, events = Screen(), Focus(), Events(answer)
    inp = Input(screen)
    ex = Executor(settings=s, capture=screen, elements=focus, shell=Front(window), input_backend=inp,
                  monitor=Monitor(), gate=SafetyGate(confirmations=True), events=events)
    frame = Frame(jpeg=b"", width=800, height=600, region=(0, 0, 800, 600), display_id=1, seq=1)
    state = {"typed": ""}

    def step(line: str, on: Element | None):
        focus.focus = on
        ctx = TurnContext(mode="drive", frame=frame, window=window, recent_text=state["typed"])
        result = asyncio.run(ex.run(parse_line(line), ctx))
        state["typed"] = ctx.recent_text
        return result

    def enters() -> int:
        return len([e for e in inp.events if e.kind == "key_down" and e.key == "enter"])

    return step, events, enters, state


MESSAGE_BOX = box("Message to #general")


@pytest.mark.parametrize("picked", [box("Search"), box("To"), box("Add title")],
                         ids=["the search box", "the To line", "a form's title"])
def test_an_enter_that_sends_nothing_does_not_make_voxling_forget_the_message(picked):
    """B2 of the review: every Enter emptied the note of what was typed, so after one that was not asked about (in
    the search box, the To line) the Enter that sent the message was not asked about either."""
    step, events, enters, state = chat(answer=False)
    assert step('type "the build is ready"', MESSAGE_BOX).ok
    assert step("press enter", picked).ok and not events.confirms  # sends nothing: no question
    assert "the build is ready" in state["typed"]
    assert not step("press enter", MESSAGE_BOX).ok  # the user says no
    assert len(events.confirms) == 1 and events.confirms[0]["title"] == 'Send the message to "#general"'
    assert enters() == 1  # the message did not go


def test_a_mention_picked_with_enter_is_asked_about_and_so_is_the_send_after_it():
    """The review's own case: "... ready @maria", Enter picks the mention, Enter sends."""
    step, events, enters, state = chat(answer=True)
    assert step('type "the build is ready @maria"', MESSAGE_BOX).ok
    assert step("press enter", box("Maria Lopez", "row")).ok
    assert [c["title"] for c in events.confirms] == ['Press Enter on "Maria Lopez"']
    assert "cannot tell what Enter does" in str(events.confirms[0]["detail"])
    assert "ready @maria" in state["typed"]  # a yes to that Enter was no yes to the message
    assert step("press enter", MESSAGE_BOX).ok
    assert [c["title"] for c in events.confirms][1:] == ['Send the message to "#general"']
    assert state["typed"] == "" and enters() == 2  # sent, with the user's yes to exactly that
    assert step("press enter", MESSAGE_BOX).ok and len(events.confirms) == 2  # nothing typed since: nothing to send


def test_shift_enter_and_a_typed_line_break_outside_the_message_box_keep_the_message_unsent():
    step, events, enters, state = chat(answer=False)
    assert step('type "line one"', MESSAGE_BOX).ok
    assert step("press shift+enter", MESSAGE_BOX).ok and not events.confirms  # a new line in the message
    assert step('type "budget\\n"', box("Search")).ok and not events.confirms
    assert "line one" in state["typed"]
    assert not step("press enter", MESSAGE_BOX).ok and len(events.confirms) == 1


def test_outside_chat_and_mail_an_enter_submits_what_was_typed_as_before():
    step, events, enters, state = chat(NOTEPAD)
    assert step('type "hello"', box("Text editor", "document")).ok and state["typed"] == "hello"
    assert step("press enter", box("Text editor", "document")).ok and state["typed"] == "" and not events.confirms
    for window, element, keys, kept in [
            (SLACK, box("Search"), {"enter"}, True), (SLACK, MESSAGE_BOX, {"enter"}, False),
            (SLACK, None, {"enter"}, False), (SLACK, box("Sam Lee", "row"), {"enter"}, True),
            (SLACK, box("Search"), {"ctrl", "enter"}, False), (SLACK, MESSAGE_BOX, {"shift", "enter"}, True),
            (OUTLOOK, box("To"), {"enter"}, True), (OUTLOOK, box("Message body", "document"), {"enter"}, True),
            (OUTLOOK, None, {"enter"}, False), (GMAIL, box("To"), {"enter"}, False),
            (NOTEPAD, box("Search"), {"enter"}, False), (None, None, {"enter"}, False)]:
        assert unsent_after_enter(window, element, keys) is kept, (window, element, keys)


def test_the_focus_is_read_again_when_a_question_took_the_window_from_the_front():
    """A note of the review: the control with the keyboard was read before the mouse-and-keyboard question and not
    after it. An app may put the keyboard into its message box when its window comes back to the front."""
    s = Settings()
    s.mode, s.drive_allowed, s.drive_fallback = "drive", True, "session"
    screen, focus, events = Screen(), Focus(), Events(False)
    inp = Input(screen)

    class Behind(Front):
        """Not in front at first; coming forward, the app puts the keyboard into its message box."""

        front = False

        def is_foreground(self, hwnd):
            return self.front

        def activate(self, hwnd):
            self.front, focus.focus = True, MESSAGE_BOX
            return True

    ex = Executor(settings=s, capture=screen, elements=focus, shell=Behind(SLACK), input_backend=inp,
                  monitor=Monitor(), gate=SafetyGate(confirmations=True), events=events)
    focus.focus = box("Search")  # what the gate saw: harmless
    ctx = TurnContext(mode="drive", frame=Frame(jpeg=b"", width=800, height=600, region=(0, 0, 800, 600), seq=1),
                      window=SLACK, recent_text="the build is ready")
    result = asyncio.run(ex.run(parse_line("press enter"), ctx))
    assert not result.ok and result.error == "cancelled"
    assert [c["title"] for c in events.confirms] == ['Send the message to "#general"']
    assert not [e for e in inp.events if e.kind == "key_down"]


# --------------------------------------------------------------------------- asked about, as before


def test_a_teams_chat_is_asked_about_and_the_question_says_where():
    v = enter(TEAMS_CHAT, box("Type a message"))
    assert (v.decision, v.risk) == ("confirm", "send")
    assert v.ask == 'Send the message in "Chat | Sam Lee | Microsoft Teams"'  # the window, as it names itself
    assert "sends the message" in v.reason and "see you at 5" not in v.reason


@pytest.mark.parametrize("name", ["Type a message", "Message Sam Lee", "Message to #general", "Reply", "Start a post",
                                  "اكتب رسالة", "اكتب رسالة جديدة", "Escribe un mensaje", "Saisissez un message",
                                  "Typ een bericht", "Nachricht eingeben", "Message about the event title", "Aa",
                                  "Write a message…", "Add a comment", "Start a new conversation", ""])
def test_message_boxes_in_the_languages_voxling_speaks_are_asked_about(name):
    for role in ("field", "document"):
        assert enter_box(box(name, role)) == MESSAGE, (name, role)
    v = enter(SLACK, box(name))
    assert v.decision == "confirm" and v.ask.startswith("Send the message")


@pytest.mark.parametrize("name, role", [
    ("Invite someone or dial a number", "field"),  # in a meeting: Enter may ring a person
    ("Channel name", "field"), ("Group name", "field"), ("Name your group", "field"), ("Group subject", "field"),
    ("Chat name", "field"), ("Name", "field"),  # Enter can make the channel or rename the chat for everyone
    ("Set a status", "field"), ("What's your status?", "field"), ("Add a topic", "field"), ("Topic", "field"),
    ("Add people", "field"), ("Add members", "field"), ("Add participants", "field"), ("People", "combobox"),
    ("Enter name or email", "field"), ("Participants", "field"), ("Ajouter des participants", "field"),
    ("Deelnemers", "field"), ("Invite", "field"), ("Search or start new chat", "field"),
    ("Search for people to invite", "field"), ("Ask Meta AI or Search", "field"), ("History is on", "field"),
    ("Password", "field"), ("zzz qqq", "field"),
    ("Attach", "button"), ("Join now", "button"), ("Sam Lee, last message yesterday", "row"), ("Maria Lopez", "row"),
    ("Open thread", "link"), ("Search", "button"), ("Add title", "row"), ("Calendar", "tab"), ("Search", "menuitem"),
    ("Add title", "group"), ("Search", "document"),
])
def test_what_was_asked_about_before_and_is_not_positively_harmless_is_asked_about(name, role):
    """S1 of the review: each of these was asked about before the rule changed, and not after."""
    assert enter_box(box(name, role)) == UNKNOWN, (name, role)
    # On the calendar's own view of Teams a text box named for the people of an event is its guests field: refused.
    guests = role == "field" and name in ("Invite someone or dial a number", "Add participants", "Participants",
                                          "Ajouter des participants", "Deelnemers", "Invite", "Search for people to invite")
    for window in (TEAMS_CHAT, TEAMS_CALENDAR, SLACK, WEB_CHAT):
        v = enter(window, box(name, role))
        if guests and window is TEAMS_CALENDAR:
            assert refused_as_a_guests_field(v), (name, role, window.title)
            continue
        assert (v.decision, v.risk) == ("confirm", "send"), (name, role, window.title)
        assert v.ask == f'Press Enter on "{name}"' and "cannot tell what Enter does" in v.reason


def test_what_cannot_be_told_is_asked_about():
    assert enter(TEAMS_CHAT, None).decision == "confirm"  # no control is known to have the keyboard
    assert enter(TEAMS_CALENDAR, None).decision == "confirm"
    assert enter(SLACK, box("", "group")).decision == "confirm"
    assert enter(SLACK, box("", "button")).ask == 'Send the message in "job-search - Acme - Slack"'
    assert enter(SLACK, None, typed="").decision == "allow"  # nothing was typed: nothing to send
    assert enter(SLACK, None, keys="shift+enter").decision == "allow"  # a new line, as before


def test_a_send_shortcut_is_asked_about_wherever_the_keyboard_is():
    for name in ("Search", "Add title", "To"):
        for window in (SLACK, TEAMS_CALENDAR, OUTLOOK):
            v = enter(window, box(name), keys="ctrl+enter")
            assert (v.decision, v.risk) == ("confirm", "send"), (name, window.title)
        assert enter(SLACK, box(name), keys="alt+enter").decision == "confirm"


# --------------------------------------------------------------------------- left out: positively harmless


@pytest.mark.parametrize("name", ["Add title", "Add a title", "Title", "Meeting title", "Event title",
                                  "Add required attendees", "Add optional attendees", "Invite required attendees",
                                  "Invite attendees", "Add guests", "Add location", "Search for a location",
                                  "Search for a room or location", "Location", "Start time", "End time", "Start date",
                                  "End date", "Start time 10:00 AM", "Repeat", "Add a description", "Details",
                                  "Add a subject", "Subject"])
def test_the_event_form_of_teams_calendar_is_not_asked_about(name):
    """What happened on 24 Dec 2026, and all this rule set out to change."""
    guests = name in ("Add required attendees", "Add optional attendees", "Invite required attendees", "Invite attendees",
                      "Add guests")
    for window in (TEAMS_CALENDAR, WEB_TEAMS_CALENDAR):
        for role in ("field", "combobox"):
            assert enter_box(box(name, role)) == HARMLESS, (name, role)
            v = enter(window, box(name, role))
            if guests:  # not asked about, and not pressed either: the guests field is the event skill's alone
                assert refused_as_a_guests_field(v), (name, role)
            else:
                assert v.decision == "allow", (name, role)


@pytest.mark.parametrize("name", ["Search", "Search (Ctrl+E)", "Search Acme Inc", "Search messages", "Find in chat",
                                  "Filter by name", "Jump to...", "بحث", "Buscar", "Rechercher", "Zoeken", "Suchen",
                                  "To", "To:", "Cc", "Bcc", "Para", "Aan",
                                  "العنوان", "إضافة عنوان", "Título", "Agregar título", "Añadir invitados",
                                  "Agregar asistentes obligatorios", "Titre", "Ajouter un titre", "Ajouter des invités",
                                  "Ajouter des participants obligatoires", "Titel", "Titel toevoegen",
                                  "Gasten toevoegen", "Vereiste deelnemers toevoegen", "Titel hinzufügen",
                                  "Erforderliche Teilnehmer hinzufügen", "إضافة الحضور المطلوبين"])
def test_search_boxes_recipient_lines_and_form_boxes_in_the_languages_voxling_speaks(name):
    assert enter_box(box(name)) == HARMLESS, name
    v = enter(TEAMS_CHAT, box(name))
    if name in ("Añadir invitados", "Agregar asistentes obligatorios", "Ajouter des invités",
                "Ajouter des participants obligatoires", "Gasten toevoegen", "Vereiste deelnemers toevoegen",
                "إضافة الحضور المطلوبين"):
        # The whole name of a calendar's guests field, in any window of an app that has a calendar: refused.
        assert refused_as_a_guests_field(v), name
    else:
        assert v.decision == "allow"


def test_a_web_chat_is_asked_about_and_a_web_form_is_not():
    v = enter(WEB_CHAT, box("Type a message"))
    assert (v.decision, v.risk) == ("confirm", "send")
    assert v.ask == 'Send the message in "(2) WhatsApp - Google Chrome"'
    assert enter(WEB_CHAT, box("Search")).decision == "allow"
    for name in ("Add title", "Search", "Add location", "Type a message", "Channel name"):
        assert enter(WEB_FORM, box(name)).decision == "allow", name  # no chat and no mail app: never asked about
    assert refused_as_a_guests_field(enter(WEB_FORM, box("Add guests")))  # ... but the guests field is the skill's alone


# --------------------------------------------------------------------------- mail apps


@pytest.mark.parametrize("name, role", [("Message body", "document"), ("Message body", "field"),
                                        ("Message body, press Alt+F10 to exit", "field"), ("Page 1 content", "document"),
                                        ("Cuerpo del mensaje", "document"), ("Corps du message", "document"),
                                        ("To", "field"), ("Cc", "field"), ("Bcc", "field"), ("Subject", "field"),
                                        ("Add a subject", "field"), ("Search", "field"), ("Title", "field"),
                                        ("Location", "field"), ("Start time", "combobox")])
def test_in_a_mail_app_the_mails_own_boxes_are_not_asked_about(name, role):
    assert enter_box(box(name, role), mail=True) == HARMLESS, (name, role)
    assert enter(OUTLOOK, box(name, role)).decision == "allow", (name, role)


@pytest.mark.parametrize("name, role", [("Type a message", "field"), ("Send update to attendees", "button"),
                                        ("Yes", "button"), ("OK", "button"), ("Delete", "button"),
                                        ("Sam Lee, Lunch on Friday", "row"), ("Reading pane", "document"),
                                        ("Message", "document"), ("Required", "field"), ("zzz qqq", "field")])
def test_in_a_mail_app_everything_else_is_asked_about_as_before(name, role):
    """S1 of the review: a mail app's chat pane sends at Enter, and a dialog's default button confirms (send the
    update, delete). Plain Enter is asked about there as it was; only the mail's own boxes are left out."""
    for app in ("outlook.exe", "olk.exe", "thunderbird.exe"):
        v = enter(WindowInfo(hwnd=7, app=app, title="Inbox - Mail"), box(name, role))
        assert (v.decision, v.risk) == ("confirm", "send"), (name, role, app)


def test_a_mail_app_with_nothing_known_is_asked_about_and_a_mail_page_only_at_its_send_shortcut():
    v = enter(OUTLOOK, None)
    assert (v.decision, v.risk) == ("confirm", "send") and v.ask.startswith("Send the email in ")
    assert "cannot tell what Enter does" in v.reason
    assert enter(GMAIL, None).decision == "allow" and enter(GMAIL, box("zzz")).decision == "allow"  # as before
    for window in (OUTLOOK, GMAIL):
        v = enter(window, box("Message body", "document"), keys="ctrl+enter")
        assert (v.decision, v.risk) == ("confirm", "send") and v.ask.startswith("Send the email in ")
        assert "Ctrl+Enter sends the email" in v.reason
    assert GATE.check(parse_line("press alt+s"), mode="drive", window=OUTLOOK).risk == "send"


# --------------------------------------------------------------------------- a line break in typed text, and the title


def test_a_line_break_typed_into_a_chat_asks_unless_the_box_is_harmless():
    text = Command("type", text="on my way\n")
    assert GATE.check(text, mode="drive", window=SLACK, element=box("Message Sam Lee")).decision == "confirm"
    assert GATE.check(text, mode="drive", window=SLACK, element=None).decision == "confirm"
    assert GATE.check(text, mode="drive", window=SLACK, element=box("Channel name")).decision == "confirm"
    assert GATE.check(text, mode="drive", window=SLACK, element=box("Sam Lee", "row")).decision == "confirm"
    assert GATE.check(text, mode="drive", window=TEAMS_CALENDAR, element=box("Add a description")).decision == "allow"
    assert GATE.check(text, mode="drive", window=SLACK, element=box("Search")).decision == "allow"


@pytest.mark.parametrize("name, who", [
    ("Message to #general", "#general"), ("Message #general", "#general"), ("Message Sam Lee", "Sam Lee"),
    ("Reply to Sam Lee", "Sam Lee"), ("Type to Sam Lee…", "Sam Lee"), ("Send a message to Sam Lee", "Sam Lee"),
    ("Type a message", ""), ("Reply in thread", ""), ("Reply", ""), ("Message", ""), ("Search", ""), ("", "")])
def test_who_a_message_goes_to_is_what_its_own_box_says(name, who):
    assert chat_name(box(name)) == who
    assert chat_name(None) == ""


def test_a_windows_title_is_not_taken_for_a_person():
    """A note of the review: a recipient guessed from the window's title can be wrong. The question names the window."""
    for window in (TEAMS_CHAT, WindowInfo(hwnd=1, app="discord", title="#general | Server - Discord"),
                   WindowInfo(hwnd=1, app="chrome", title="Sam Lee | Microsoft Teams - Google Chrome")):
        for element in (None, box("Type a message")):
            v = enter(window, element)
            assert v.ask == f'Send the message in "{window.title}"'
    assert enter(WindowInfo(hwnd=1, app="telegram", title=""), None).ask == 'Send the message in "telegram"'


def test_allow_everything_and_asking_off_keep_their_own_rules():
    """An ordinary message goes without a question when the user turned the questions off; nothing here widens that."""
    v = SafetyGate(allow_all=True).check(parse_line("press enter"), mode="drive", window=TEAMS_CHAT,
                                         element=box("Type a message"), recent_text="see you at 5")
    assert v.decision == "allow" and v.waived
    card = SafetyGate(allow_all=True).check(parse_line("press enter"), mode="drive", window=TEAMS_CHAT,
                                            element=box("Type a message"), recent_text="card 4111 1111 1111 1111")
    assert card.decision == "confirm"
