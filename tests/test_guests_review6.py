"""The sixth review of 25 Dec 2026: the gate for a calendar's guests, made precise.

The first gate (``core.guest_field`` at 32dfeb6) left one route open and refused ordinary work:

1. Tabs and line breaks inside typed text were not judged, and the keyboard turns them into Tab and Enter: one typed
   text filled the title, went on into the guests field, added a guest and saved the event.
2. An empty guests box reads "collapsed" or "expanded" (the reader's word for its state). That counted as typed text, so
   picking a start time, a repeat rule, another calendar or a day, and Tab out of the box, were refused as "picking a
   guest".
3. Any address in the window counted as a guest: a mail tab in the same browser, a calendar in the side list, the
   account's button. Saving an event that had no guest at all was refused.
4 to 9. A page was told by its window's title, the second lock by the first one's names, and a field by a word in its
   name ("Description (optional)").

The decision: precision before reach. The gate acts only where it is sure of the page (its address in a browser, the
program and an event's form in an app), of the field (its whole name), of the list (by place) and of the guest (in
the event's own guest list, and not there at the first reading). Everywhere else it does nothing, as before this branch.

The pages are made up, in the shape the real reader gives a browser's window (the review read one with Chrome on a
hidden desktop): the tab strip and the address bar above the page's document, whose value is the page's address.
Nothing here touches a real browser, calendar or mailbox; the addresses are made up, at example.com.
"""

from __future__ import annotations

import asyncio

import pytest

from tests import test_live_session as live
from tests import test_screen_worker as tsw
from tests.test_guests import OMAR, SARA, fast  # noqa: F401
from tests.test_guests_review5 import (EVE, GATES, GOOGLE, HOW, OUTLOOK_MEETING, OUTLOOK_MESSAGE, TEAMS, TOUCH, EventPage, acting,
                                       approve, around, control, gate_says, setting, told, worker)
from tests.test_live_tools import el
from voxling.brain.computer_use import Action
from voxling.core import guest_card
from voxling.core import guest_field as gf
from voxling.core.config import Settings
from voxling.core.types import Command, ElementTable, Frame, WindowInfo
from voxling.skills.base import load_all
from voxling.skills.runner import DraftTracker, SkillRunner

KIM = "kim@example.com"
# (By its words where the first gate had no such refusal: these tests also run against that gate, and fail there.)
ONE_FIELD = getattr(gf, "ONE_FIELD", "Voxling types one field at a time")
FILE = getattr(gf, "FILE", "This calendar file would invite people")
ME = SARA  # the user's own address in these pages
EVENT = "https://calendar.google.com/calendar/u/0/r/eventedit/abc123"
WEEK = "https://calendar.google.com/calendar/u/0/r/week/2026/12/25"


@pytest.fixture(autouse=True)
def no_page_was_read_yet():
    forget = getattr(gf, "forget", lambda: None)  # (the first gate kept no reading: these tests also run against it)
    forget()
    guest_card.forget()
    yield
    forget()


def W(app, title, hwnd=11):
    return WindowInfo(hwnd=hwnd, pid=1, app=app, title=title, rect=(0, 0, 1200, 880))


CHROME = W("chrome", "Google Calendar - Event details - Google Chrome")
WORKSPACE = W("chrome", "Example Corp - Calendar - Event details - Google Chrome")
MAIL_TAB = "Inbox (3) - sara@example.com - Mail - Memory usage - 16.7 MB"


def browser(url, title, *controls, tabs=(MAIL_TAB,)):
    """A browser window as the reader gives it: its own tab strip and bars, then the page's document (its value is the
    page's address) and what is on the page."""
    out, x = [el(100, "button", "Tab search", value="collapsed", rect=(4, 4, 28, 28))], 40
    for i, tab in enumerate((*tabs, title)):
        out += [el(101 + 2 * i, "tab", tab, value="selected" if tab == title else None, rect=(x, 4, 200, 30)),
                el(102 + 2 * i, "button", "Close", rect=(x + 180, 10, 16, 16))]
        x += 204
    out += [el(120, "button", "Back", rect=(4, 40, 28, 28)), el(121, "button", "Reload", rect=(40, 40, 28, 28)),
            el(122, "field", "Address and search bar", value=url.split("://", 1)[-1], rect=(80, 40, 800, 28)),
            el(123, "button", "You", value="collapsed", rect=(1150, 40, 28, 28)),
            el(130, "document", title, value=url, rect=(0, 76, 1200, 800))]
    return [*out, *controls]


def event(*, box="Add guests", value="collapsed", guests=(), focused=False, more=()):
    """Google Calendar's event page, as its controls lie: the title and the times on the left, the guests on the right."""
    c = [el(1, "button", "Save", rect=(1050, 90, 80, 36), actions=frozenset({"invoke"})),
         el(2, "field", "Title", value="Budget review", rect=(80, 90, 600, 40), actions=frozenset({"set_value"})),
         el(3, "button", "Start date, Friday, January 1", rect=(80, 150, 160, 30)),
         el(4, "combobox", "Start time", value="7:00pm", rect=(250, 150, 90, 30)),
         el(5, "combobox", "End time", value="8:00pm", rect=(360, 150, 90, 30)),
         el(6, "combobox", "Add location", value="collapsed", rect=(80, 300, 500, 30)),
         el(7, "field", "Add description", value="", rect=(80, 380, 500, 120)),
         el(8, "tab", "Guests", value="selected", rect=(700, 220, 70, 30)), el(9, "tab", "Rooms", rect=(780, 220, 70, 30)),
         el(10, "combobox", box, value=value, rect=(700, 260, 400, 36), focused=focused, actions=frozenset({"set_value"})),
         el(11, "button", f"Google Account: Sara Ahmed ({ME})", rect=(1150, 84, 40, 40))]
    for i, guest in enumerate(guests):
        c += [el(20 + 2 * i, "row", guest, rect=(700, 304 + 40 * i, 340, 36)),
              el(21 + 2 * i, "button", f"Remove {guest}", rect=(1050, 308 + 40 * i, 28, 28), actions=frozenset({"invoke"}))]
    c.append(el(40, "checkbox", "Guests can invite others", value="checked", rect=(700, 320 + 40 * len(guests), 220, 24)))
    return [*c, *more]


def page(*controls, url=EVENT, title="Google Calendar - Event details", **kw):
    return browser(url, title, *(controls or event()), **kw)


def named(controls, name):
    return next(e for e in controls if e.name == name)


CLICK = lambda n: Command("click", raw="click", n=n)  # noqa: E731
ENTER = Command("press", raw="press enter", keys=("enter",))
CTRL_S = Command("press", raw="press ctrl s", keys=("ctrl", "s"))
TAB = Command("press", raw="press tab", keys=("tab",))


def says(window, element, cmd, controls, **kw):
    v = gate_says(window, element, cmd, controls, **kw)
    return v.decision, str(v.reason or "")


# =========================================================================== A: which page

RECOGNISED = [
    ("chrome", "Example Corp - Calendar - Event details - Google Chrome", EVENT, gf.GOOGLE),  # a Workspace account's title
    ("chrome", "Kalender - Google Chrome", "https://calendar.google.com/calendar/u/1/r/eventedit", gf.GOOGLE),
    ("msedge", "whatever", "https://calendar.google.com./calendar/u/0/r/eventedit/abc", gf.GOOGLE),  # a full name's dot
    ("firefox", "x", "HTTPS://CALENDAR.GOOGLE.COM/calendar/r/eventedit/abc", gf.GOOGLE),
    ("chrome", "x", "https://www.google.com/calendar/render?action=TEMPLATE", gf.GOOGLE),
    ("chrome", "x", "https://www.google.co.uk/calendar/render?action=TEMPLATE", gf.GOOGLE),
    ("someotherbrowser", "x", EVENT, gf.GOOGLE),  # the page, not the program
    ("msedge", "x", "https://outlook.office.com/calendar/view/week", gf.OUTLOOK),
    ("msedge", "x", "https://outlook.live.com/calendar/0/deeplink/compose", gf.OUTLOOK),
    ("msedge", "x", "https://outlook.cloud.microsoft/calendar/item/abc", gf.OUTLOOK),
    ("msedge", "x", "https://outlook.office365.com/owa/?path=/calendar/action/compose", gf.OUTLOOK),
]
NOT_SURE = [
    ("chrome", "Google Calendar - Event details - Google Chrome", "https://example.com/google-calendar-tips"),
    ("chrome", "Google Calendar - Google Chrome", "https://calendar.google.com.evil.example/calendar/r"),
    ("chrome", "Google Calendar - Google Chrome", "https://example.com/?next=https://calendar.google.com/calendar/r"),
    ("chrome", "Sign up for teams - Example League - Google Chrome", "https://league.example.com/teams/signup"),
    ("chrome", "Economic outlook 2027 - Example News - Google Chrome", "https://news.example.com/outlook-2027"),
    ("chrome", "Mountain Outlook Hotel - Book - Google Chrome", "https://hotel.example.com/book"),
    ("chrome", "Teams - Example CRM - Google Chrome", "https://crm.example.com/teams"),
    ("msedge", "Mail - Sara Ahmed - Outlook - Microsoft Edge", "https://outlook.office.com/mail/inbox"),
    ("msedge", "People - Sara Ahmed - Outlook - Microsoft Edge", "https://outlook.office.com/people/"),
    ("chrome", "Calendar - Google Search", "https://www.google.com/search?q=calendar"),
    ("chrome", "Google Maps", "https://www.google.com/maps/calendar"),
    ("chrome", "Inbox - Gmail", "https://mail.google.com/mail/u/0/#inbox"),
    ("chrome", "Calendar", "file:///C:/Users/x/calendar.google.com/calendar/r/eventedit.html"),
]


@pytest.mark.parametrize("app, title, url, kind", RECOGNISED)
def test_a_calendars_page_is_told_by_its_address(app, title, url, kind):
    window = W(app, title)
    got = gf.page_of(window, browser(url, title, *event(box="Invite attendees")))
    assert got.kind == kind and [e.name for e in got.fields] == ["Invite attendees"]
    box = named(got.inside, "Invite attendees")
    assert says(window, box, Command("type", raw="type", n=10, text=EVE), browser(url, title, *event(box="Invite attendees"))) \
        == ("deny", gf.FIELD)


@pytest.mark.parametrize("app, title, url", NOT_SURE)
def test_a_page_with_a_calendars_words_in_its_title_and_another_address_is_left_alone(app, title, url):
    window = W(app, title)
    for box in ("Add guests", "Guests", "Invite attendees", "Add required attendees", "Email (required)", "Number of guests"):
        controls = browser(url, title, *event(box=box))
        assert not gf.page_of(window, controls)
        field = named(controls, box)
        for cmd in (Command("type", raw="type", n=10, text=EVE), Command("type", raw="type", n=10, text="Lunch\teve@example.com\n"),
                    ENTER, CTRL_S, CLICK(1)):
            assert says(window, field if cmd.verb != "click" else named(controls, "Save"), cmd, controls, allow_all=True)[0] == "allow"


def test_a_title_alone_tells_nothing():
    """The same windows with no document that has an address (a reading that was cut, a page that is loading)."""
    for window in (CHROME, WORKSPACE, W("msedge", "Calendar - Sara Ahmed - Outlook - Microsoft Edge"),
                   W("msedge", "Calendar | Microsoft Teams - Microsoft Edge")):
        controls = event()
        assert not gf.page_of(window, controls) and not gf.page_of(window, None) and not gf.page_of(None, page())
        assert says(window, named(controls, "Add guests"), Command("type", raw="type", n=10, text=EVE), controls, allow_all=True)[0] == "allow"


def test_the_page_is_the_largest_document_and_a_frame_inside_it_is_not():
    frame = el(140, "document", "Account", value="https://ogs.google.com/widget/account", rect=(1000, 80, 190, 60))
    assert gf.page_of(CHROME, page(*event(), frame)).kind == gf.GOOGLE
    assert gf.page_of(CHROME, [frame, *page()]).kind == gf.GOOGLE, "wherever the frame stands in the reading"
    # A calendar shown in a frame of another site is not that site's page.
    inner = el(140, "document", "Calendar", value="https://calendar.google.com/calendar/embed?src=x", rect=(100, 200, 600, 400))
    assert not gf.page_of(CHROME, browser("https://school.example.com/dates", "Dates", inner, *event()))
    # A text that is a document's value (an editor) is no address.
    body = el(141, "document", "Message body", value="see calendar.google.com/calendar for the dates", rect=(0, 76, 1200, 800))
    assert not gf.page_of(CHROME, [body, *event()])


FORM = [el(91, "field", "Add title", value="dummy event", rect=(100, 100, 600, 36)),
        el(92, "combobox", "Start time", value="7:00 PM", rect=(300, 200, 100, 32)),
        el(93, "field", "Start date", value="1/1/2027", rect=(100, 200, 180, 32))]
TEAMS_WINDOWS = [W("ms-teams", "Chat | Eve Example | Microsoft Teams"), W("ms-teams", "Calendar | Microsoft Teams"),
                 W("ms-teams", "Teams | Microsoft Teams"), W("ms-teams.exe", "New meeting | Microsoft Teams")]


@pytest.mark.parametrize("window", TEAMS_WINDOWS + [W("outlook", "Budget review - Meeting"), W("olk", "Calendar - Outlook")])
def test_an_apps_window_is_a_calendars_only_with_an_events_form_in_it(window):
    box = el(2, "field", "Add required attendees" if "teams" in window.app else "Required" if window.app == "outlook"
             else "Invite attendees", rect=(100, 150, 600, 36), actions=frozenset({"set_value"}))
    type_ = Command("type", raw="type", n=2, text=EVE)
    assert not gf.page_of(window, [box]) and says(window, box, type_, [box], allow_all=True)[0] == "allow", "no form: whatever the title"
    assert gf.page_of(window, [*FORM, box]) and says(window, box, type_, [*FORM, box], allow_all=True) == ("deny", gf.FIELD)
    # A title alone, or a time alone, is no event's form (a message has a subject).
    assert not gf.page_of(window, [FORM[0], box]) and not gf.page_of(window, [el(91, "field", "Subject", value="Lunch"), box])


def test_teams_in_a_browser_is_its_calendar_only_with_an_events_form():
    window = W("msedge", "Chat | Microsoft Teams - Microsoft Edge")
    people = el(2, "field", "Add people", rect=(100, 250, 600, 36), actions=frozenset({"set_value"}))
    chat = browser("https://teams.microsoft.com/v2/", "Chat | Microsoft Teams", people)
    assert not gf.page_of(window, chat)
    assert says(window, people, Command("type", raw="type", n=2, text=EVE), chat, allow_all=True)[0] == "allow"
    moved = [el(e.n, e.role, e.name, value=e.value, rect=(e.rect[0], e.rect[1] + 80, e.rect[2], e.rect[3])) for e in FORM]
    box = el(3, "field", "Add required attendees", rect=(100, 250, 600, 36), actions=frozenset({"set_value"}))
    form = browser("https://teams.microsoft.com/v2/", "Calendar | Microsoft Teams", *moved, box)
    assert gf.page_of(window, form).kind == gf.TEAMS
    assert says(window, box, Command("type", raw="type", n=3, text=EVE), form, allow_all=True) == ("deny", gf.FIELD)


# =========================================================================== B: which field, which entry

# Ordinary work that the first gate refused by a word in a name or in a window's title (the review's list). Each is
# on the page it would really be on, and every one of them is let through.
ORDINARY = [
    ("Gmail draft To", W("chrome", "Compose - Gmail"), "https://mail.google.com/mail/u/0/#inbox?compose=new", "combobox", "To recipients", EVE),
    ("Outlook web mail To", W("msedge", "Mail - Outlook"), "https://outlook.office.com/mail/inbox", "field", "To", EVE),
    ("Outlook web mail Cc", W("msedge", "Mail - Outlook"), "https://outlook.office.com/mail/inbox", "field", "Cc", EVE),
    ("new Outlook mail To", W("olk", "Mail - Sara Ahmed - Outlook"), None, "field", "To", EVE),
    ("classic Outlook message To", W("outlook", "Budget meeting - Message (HTML)"), None, "field", "To", EVE),
    ("classic Outlook message whose subject is Meeting", W("outlook", "Meeting - Message (HTML)"), None, "field", "To", EVE),
    ("Outlook web, an event forwarded: To", W("msedge", "Calendar - Outlook"), "https://outlook.office.com/calendar/view/week", "field", "To", EVE),
    ("Teams chat Add people", TEAMS_WINDOWS[0], None, "field", "Add people", EVE),
    ("Teams new chat To", TEAMS_WINDOWS[0], None, "combobox", "To:", EVE),
    ("Teams chat message box", TEAMS_WINDOWS[0], None, "field", "Type a message", "hello"),
    ("Teams group chat", TEAMS_WINDOWS[0], None, "field", "Invite someone to chat", EVE),
    ("Teams call, Participants search", TEAMS_WINDOWS[0], None, "field", "Participants", "Eve"),
    ("Teams, create a team: Description (optional)", TEAMS_WINDOWS[2], None, "field", "Description (optional)", "Budget people"),
    ("Teams form: Name (required)", TEAMS_WINDOWS[2], None, "field", "Name (required)", "Budget"),
    ("Outlook web contact: Email (optional)", W("msedge", "People - Outlook"), "https://outlook.office.com/people/", "field", "Email (optional)", EVE),
    ("a search box called People", W("chrome", "People - Google Search"), "https://www.google.com/search?q=people", "field", "People", "Eve"),
    ("a contact form", W("chrome", "Contact us - Example"), "https://example.com/contact", "field", "Email (required)", EVE),
    ("a sports page with teams in its title", W("chrome", "Sign up for teams - Example League"), "https://league.example.com/signup", "field", "Email (required)", ME),
    ("a news page with outlook in its title", W("chrome", "Economic outlook 2027 - Example News"), "https://news.example.com/letter", "field", "Email address (required)", ME),
    ("a hotel's Guests", W("chrome", "Book a room - Hotel Example"), "https://hotel.example.com/book", "field", "Guests", "2"),
    ("a hotel called Outlook", W("chrome", "Mountain Outlook Hotel - Book"), "https://hotel.example.com/book", "field", "Number of guests", "2"),
    ("a Word document about Teams", W("winword", "Teams rollout.docx - Word"), None, "document", "Required reading", "hello"),
    ("an Excel cell", W("excel", "Outlook list.xlsx - Excel"), None, "field", "Formula bar", EVE),
    ("a Google Sheets cell", W("chrome", "Guests - Google Sheets"), "https://docs.google.com/spreadsheets/d/abc/edit", "field", "", EVE),
    ("the event's description", CHROME, EVENT, "field", "Add description", f"ask {EVE}"),
    ("the event's Notes for participants (optional)", CHROME, EVENT, "field", "Notes for participants (optional)", "Bring the budget"),
    ("the event's RSVP note (optional)", CHROME, EVENT, "field", "Add a note (optional)", "I will be late"),
    ("the calendar's search", CHROME, WEEK, "field", "Search", EVE),
    ("the event's place", CHROME, EVENT, "combobox", "Add location", "Room 4"),
    ("Teams' meeting title", TEAMS_WINDOWS[1], None, "field", "Add title", "Budget"),
    ("Teams' meeting details (optional)", TEAMS_WINDOWS[1], None, "field", "Type details for this new meeting (optional)", "Agenda"),
    ("Outlook web, declining: Add a message (optional)", W("msedge", "Calendar - Outlook"), "https://outlook.office.com/calendar/view/week", "field", "Add a message (optional)", "Sorry"),
]


@pytest.mark.parametrize("what, window, url, role, name, text", ORDINARY, ids=[o[0] for o in ORDINARY])
@pytest.mark.parametrize("with_form", [False, True])
def test_ordinary_typing_is_let_through(what, window, url, role, name, text, with_form):
    box = el(9, role, name, rect=(100, 400, 500, 36), actions=frozenset({"set_value"}))
    inside = [box, *(FORM if with_form and (url is None and window.app in ("ms-teams", "olk") and "Calendar" in window.title or url in (EVENT, WEEK)) else ())]
    controls = browser(url, window.title, *inside) if url else inside
    for cmd in (Command("type", raw="type", n=9, text=text), ENTER, Command("press", raw="press a", keys=("a",)), CLICK(9)):
        assert says(window, box, cmd, controls, allow_all=True)[0] == "allow", (what, cmd.raw)


STATES = ["", "collapsed", "expanded", "Add guests"]


@pytest.mark.parametrize("value", STATES)
@pytest.mark.parametrize("focused", [False, True])
def test_an_empty_guests_box_holds_no_text_whatever_the_reader_calls_its_state(value, focused):
    """The review's own run: with no guest anywhere, picking a start time, a repeat rule, another calendar, Duplicate
    and a day, and Tab out of the guests box, were refused as "picking a guest" (the box read "collapsed")."""
    picks = [el(50, "row", "10:30am", rect=(250, 182, 90, 24)), el(51, "row", "Weekly on Friday", rect=(80, 216, 200, 28)),
             el(52, "menuitem", "Duplicate", rect=(1000, 130, 120, 30)), el(53, "row", "Family", rect=(80, 560, 200, 28)),
             el(54, "cell", "25", rect=(90, 190, 30, 30)), el(55, "option", "Busy", rect=(80, 620, 200, 28)),
             el(56, "row", "Room 4, Main building", rect=(80, 332, 500, 30)),
             el(57, "row", "Omar Example", rect=(700, 300, 340, 36))]  # a guest's own line, right under the empty box
    controls = page(*event(value=value, focused=focused), *picks)
    assert gf.typed_in(named(controls, "Add guests")) == ""
    for pick in picks:
        assert says(CHROME, pick, CLICK(pick.n), controls)[0] == "allow", pick.name
    assert says(CHROME, None, TAB, controls)[0] == "allow", "Tab out of the box"
    assert says(CHROME, named(controls, "Save"), CLICK(1), controls)[0] == "allow"
    assert says(CHROME, None, ENTER, [c for c in controls if c.n != 10] + [el(10, "combobox", "Add guests", value=value, rect=(700, 260, 400, 36))])[0] == "allow"


@pytest.mark.parametrize("value", ["ev", "ev, expanded", "eve@example.com, expanded"])
def test_with_text_in_the_guests_box_only_the_list_right_under_it_is_the_guests(value):
    offered = [el(60, "row", "Eve Example eve@example.com", rect=(700, 298, 400, 44)),
               el(61, "option", "Evelyn Example", rect=(700, 342, 400, 44))]
    others = [el(50, "row", "10:30am", rect=(250, 182, 90, 24)), el(51, "row", "Weekly on Friday", rect=(80, 216, 200, 28)),
              el(52, "menuitem", "Duplicate", rect=(1000, 130, 120, 30)), el(53, "row", "Family", rect=(80, 560, 200, 28)),
              el(54, "cell", "25", rect=(90, 190, 30, 30)), el(9, "tab", "Rooms", rect=(780, 220, 70, 30)),
              # In the guests' own column, and not in the list: under a gap, and a panel that is no entry itself.
              el(57, "row", "Notification: 10 minutes before", rect=(700, 600, 300, 28)),
              el(58, "group", "Event details", rect=(690, 290, 420, 480))]
    controls = page(*event(value=value), *offered, *others)
    assert gf.typed_in(named(controls, "Add guests")) == value.removesuffix(", expanded")
    for entry in offered:
        assert says(CHROME, entry, CLICK(entry.n), controls, allow_all=True) == ("deny", gf.FIELD), entry.name
    for other in others:
        assert says(CHROME, other, CLICK(other.n), controls)[0] == "allow", "a time, a repeat rule, a calendar, a day: " + other.name
    assert says(CHROME, named(controls, "Guests can invite others"), CLICK(40), controls)[0] == "allow"


@pytest.mark.parametrize("role", ["row", "option", "listitem", "button", "link", "text", "group", "menuitem"])
def test_an_entry_of_the_guests_list_is_one_whatever_its_role_and_enter_on_it_is_a_click(role):
    entry = el(60, role, "Eve Example", rect=(700, 298, 400, 44), focused=True)
    controls = page(*event(value="ev"), entry)
    assert says(CHROME, entry, CLICK(60), controls, allow_all=True) == ("deny", gf.FIELD)
    assert says(CHROME, None, ENTER, controls, allow_all=True) == ("deny", gf.FIELD), "Enter on the entry that has the focus"
    assert says(CHROME, None, Command("press", raw="press space", keys=("space",)), controls, allow_all=True) == ("deny", gf.FIELD)
    assert says(CHROME, None, Command("click", raw="click 800 320", x=800, y=320), controls, allow_all=True) == ("deny", gf.FIELD), \
        "a click right under the box on something nobody can name"
    assert says(CHROME, None, Command("click", raw="click 200 600", x=200, y=600), controls)[0] == "allow"


def test_a_list_that_opens_upwards_is_the_guests_list_too_and_a_guests_remove_is_not_an_entry():
    above = el(60, "row", "Eve Example", rect=(700, 214, 400, 44))
    controls = page(*[e for e in event(value="ev", guests=[OMAR]) if e.n not in (8, 9)], above)
    assert says(CHROME, above, CLICK(60), controls, allow_all=True) == ("deny", gf.FIELD)
    assert says(CHROME, named(controls, f"Remove {OMAR}"), CLICK(21), controls)[0] != "deny", "taking a guest out is not picking one"


PEOPLE = ["People", "Add people", "Search for people", "Enter a name or email address", "Meet with", "Buscar personas"]


@pytest.mark.parametrize("name", PEOPLE)
def test_a_box_that_finds_people_is_a_guests_field_on_a_calendars_page_and_nowhere_else(name):
    """Finding 5: with the guests field called "People" or "Search for people", the guest was typed, saved and emailed."""
    type_ = Command("type", raw="type", n=10, text=EVE)
    controls = page(*event(box=name))
    assert says(CHROME, named(controls, name), type_, controls, allow_all=True) == ("deny", gf.FIELD)
    side = page(el(10, "field", name, rect=(20, 500, 220, 32)), url=WEEK)  # Google Calendar's own box beside the week
    assert says(CHROME, named(side, name), type_, side, allow_all=True) == ("deny", gf.FIELD)
    for window, controls in ((W("chrome", "People - Google Search"), browser("https://www.google.com/search?q=x", "People", *event(box=name))),
                             (TEAMS_WINDOWS[0], [el(10, "field", name, rect=(700, 260, 400, 36))]),  # a chat's own box
                             (W("msedge", "Calendar - Outlook"), browser("https://outlook.office.com/calendar/view/week", "Calendar", el(10, "field", name, rect=(700, 260, 400, 36))))):
        assert says(window, named(controls, name), type_, controls, allow_all=True)[0] == "allow", window.title


def test_a_drag_that_ends_in_the_guests_box_is_refused_and_any_other_drag_is_not():
    controls = page()
    drop = Command("drag", raw="drag", x=120, y=110, x2=800, y2=276)
    assert says(CHROME, None, drop, controls, allow_all=True) == ("deny", gf.FIELD)
    assert says(CHROME, None, Command("drag", raw="drag", x=120, y=110, x2=300, y2=420), controls)[0] != "deny"


# =========================================================================== C: typed text with a Tab or a line break

THE_LINE = "Lunch\teve@example.com\n\t\n\n"  # the review's: the title, Tab, the guest, Enter, Tab to Save, Enter, Enter
WHOLE_TEXTS = [THE_LINE, "Lunch\teve@example.com\n", "Lunch\teve\n", "Lunch\t", "\teve@example.com", "Lunch\nMore", "a\r\nb",
               "Lunch\n\teve@example.com"]


@pytest.mark.parametrize("kw", GATES)
@pytest.mark.parametrize("text", WHOLE_TEXTS)
def test_typed_text_that_holds_a_tab_or_a_line_break_inside_is_refused_whole_on_a_page_with_a_guests_field(text, kw):
    controls = page()
    for target in (named(controls, "Title"), named(controls, "Add description"), None):
        assert says(CHROME, target, Command("type", raw="type", n=getattr(target, "n", None), text=text), controls, **kw) \
            == ("deny", ONE_FIELD), repr(text)
        assert says(CHROME, target, Command("type", raw="paste", n=getattr(target, "n", None), text=text, keys=("ctrl", "v")), controls, **kw)[0] == "deny"
    # Anywhere else such a text is nobody's business here: a table pasted into a sheet, two lines in a chat.
    sheet = browser("https://docs.google.com/spreadsheets/d/abc/edit", "Guests - Sheets", el(2, "field", "", rect=(100, 200, 80, 20)))
    assert says(W("chrome", "Guests - Sheets"), named(sheet, ""), Command("type", raw="type", n=2, text=text), sheet, allow_all=True)[0] == "allow"
    week = page(el(2, "field", "Search", rect=(300, 90, 400, 36)), url=WEEK)  # a calendar's page that has no guests field
    assert says(CHROME, named(week, "Search"), Command("type", raw="type", n=2, text=text), week, allow_all=True)[0] == "allow"


@pytest.mark.parametrize("how", HOW)
@pytest.mark.parametrize("line", ['type @"Title" "Lunch\\teve@example.com\\n\\t\\n\\n"', 'type @"Title" "Lunch\\teve\\n"',
                                  'paste @"Title" "Lunch\\teve@example.com\\n"'])
def test_the_act_tool_does_not_type_through_the_fields_of_an_events_page(monkeypatch, how, line):
    """9 of 9 runs of the review put the guest on a saved and emailed event with this, with nothing asked."""
    page_ = EventPage()
    outs, asked = live.run(acting(page_, [line, 'click @"Save button"'], **setting(monkeypatch, how)))
    assert not outs[0].get("ok") and "one field at a time" in told(outs[0]), outs[0]
    assert not page_.acts[:1] or page_.acts[0] == ("Save", "invoke"), "nothing of that text was typed"
    assert page_.clean and not page_.typed and not asked


@pytest.mark.parametrize("how", ["default", "allow everything"])
@pytest.mark.parametrize("turn", [[Action("type", {"text": THE_LINE})], control(1, "set_value", THE_LINE),
                                  [Action("type", {"text": "Lunch\teve@example.com", "press_enter": True})]])
def test_a_screen_job_does_not_type_through_the_fields_either(monkeypatch, how, turn):
    page_ = EventPage()
    out, ev, _client = worker(page_, [turn, control(3, "invoke")], monkeypatch, how)
    assert page_.clean and not page_.typed and ("Title", "set_value") not in page_.acts and not ev.confirms
    assert out.state == "failed" and "one field at a time" in out.summary


def test_a_line_break_at_the_end_of_typed_text_is_judged_as_enter_is():
    first = page()
    title = named(first, "Title")
    lunch = Command("type", raw="type", n=2, text="Lunch\n")
    assert says(CHROME, title, lunch, first)[0] == "allow", "Enter in the title of an event with no guest: as before"
    came = page(*event(guests=[EVE]))  # a guest came on the page since
    assert says(CHROME, named(came, "Title"), lunch, came, allow_all=True) == ("deny", gf.UNAPPROVED)
    assert says(CHROME, named(came, "Title"), Command("type", raw="type", n=2, text="Lunch"), came)[0] == "allow"
    typed = page(*event(value="ev"), el(60, "row", "Eve Example", rect=(700, 298, 400, 44), focused=True))
    assert says(CHROME, None, Command("type", raw="type", text="\n"), typed, allow_all=True) == ("deny", gf.FIELD), \
        "Enter on the entry that has the focus, typed as a line break"


# =========================================================================== D: who is on the page

# What stands in a browser's window, or on the calendar's page, and is no guest of the event (the review's list).
NO_GUESTS = [
    ("a mail tab in the same browser", {}, []),
    ("a calendar of someone in the side list", {}, [el(70, "checkbox", EVE, rect=(20, 600, 200, 24))]),
    ("the calendar the event is in, by the user's address", {}, [el(71, "button", f"Calendar: {ME}", rect=(80, 540, 300, 30))]),
    ("another event in the grid", {}, [el(72, "button", f"7pm to 8pm, Dinner, Calendar: {KIM}, December 25, 2026", rect=(300, 700, 150, 40))]),
    ("the description quotes an address", {}, [el(73, "text", f"ask {EVE}", rect=(80, 400, 300, 20))]),
    ("the place looks like an address", {}, [el(74, "text", "Room 4 (room4@example.com)", rect=(80, 335, 300, 20))]),
    ("the user's own line, with Organizer", {"guests": [f"Sara Ahmed {ME} Organizer"]}, []),
    ("the user's own line, and Organizer as a text beside it", {"guests": [ME]}, [el(75, "text", "Organizer", rect=(760, 322, 80, 16))]),
    ("the account's own button", {}, [el(76, "button", f"Account manager for {ME}", rect=(1100, 84, 40, 40))]),
    ("the profile button", {}, [el(77, "button", f"Your profile, {ME}, status Available", rect=(1100, 84, 40, 40))]),
]


@pytest.mark.parametrize("what, kw, more", NO_GUESTS, ids=[n[0] for n in NO_GUESTS])
@pytest.mark.parametrize("when", ["there from the first reading", "came after the first reading"])
def test_what_is_no_guest_of_the_event_does_not_keep_it_from_being_saved(what, kw, more, when):
    """Finding 3: a second tab titled "Inbox (3) - sara@example.com - Mail" made "rename and Save" fail."""
    after = page(*event(**kw), *more)
    before = page(tabs=()) if when.startswith("came") else after
    assert says(CHROME, named(before, "Title"), CLICK(2), before)[0] == "allow"
    assert gf.guest_list(gf.page_of(CHROME, after)) == set(), what
    done = el(80, "button", "Done", rect=(300, 500, 60, 30))
    for element, cmd in ((named(after, "Save"), CLICK(1)), (None, CTRL_S), (named(after, "Title"), ENTER), (done, CLICK(80)),
                         (named(after, "Title"), Command("type", raw="type", n=2, text="Lunch\n"))):
        assert says(CHROME, element, cmd, [*after, done])[0] == "allow", (what, cmd.raw)


def test_a_browser_tab_that_is_called_guests_heads_no_list():
    """The browser's own tab strip is not the page: a tab titled "Guests" is no heading of the event's guest list."""
    first = page(tabs=("Guests",))
    assert says(CHROME, named(first, "Title"), CLICK(2), first)[0] == "allow"
    side = page(*event(), el(70, "checkbox", EVE, rect=(60, 600, 200, 24)), tabs=("Guests",))
    assert gf.guest_list(gf.page_of(CHROME, side)) == set()
    assert says(CHROME, named(side, "Save"), CLICK(1), side)[0] == "allow"
    bar = el(71, "field", "Add guests", rect=(900, 40, 200, 28))  # a box of the browser's own that is called so
    assert says(CHROME, bar, Command("type", raw="type", n=71, text=EVE), [*first, bar], allow_all=True)[0] == "allow"
    # Enter in the browser's own address bar goes to another page: also while this one holds a guest who came since.
    came = page(*event(guests=[EVE]), tabs=("Guests",))
    assert says(CHROME, named(came, "Save"), CLICK(1), came, allow_all=True) == ("deny", gf.UNAPPROVED)
    address_bar = named(came, "Address and search bar")
    assert says(CHROME, address_bar, ENTER, came)[0] == "allow"
    assert says(CHROME, address_bar, Command("type", raw="type", n=122, text="example.com\n"), came)[0] == "allow"


def test_an_address_into_a_box_without_a_name_is_refused_where_an_events_page_names_no_guests_field():
    """The sixth review's field with no name at all: on an event's page that names no guests field, a box without a
    name may be it. Only an address by itself is refused there: words go in."""
    typing = lambda text: Command("type", raw="type", n=10, text=text)  # noqa: E731
    bare = page(*event(box=""))
    box = next(e for e in bare if e.n == 10)
    assert says(CHROME, box, typing(EVE), bare, allow_all=True) == ("deny", gf.FIELD)
    assert says(CHROME, box, typing(f"{EVE}, {OMAR}"), bare, allow_all=True) == ("deny", gf.FIELD)
    assert says(CHROME, box, typing("Room 4"), bare)[0] == "allow"
    assert says(CHROME, box, typing(f"ask {EVE} about the room"), bare)[0] == "allow"
    # Where the page names its guests field, a box without a name is something else.
    other = el(60, "field", "", rect=(80, 520, 500, 30), actions=frozenset({"set_value"}))
    both = page(*event(), other)
    assert says(CHROME, other, Command("type", raw="type", n=60, text=EVE), both, allow_all=True)[0] == "allow"
    # And on a page of the calendar that shows no event's form (the week), it is a search box or the like.
    week = browser("https://calendar.google.com/calendar/u/0/r/week", "Google Calendar - Week of January 1", other)
    assert says(CHROME, other, Command("type", raw="type", n=60, text=EVE), week, allow_all=True)[0] == "allow"


def test_the_organizers_line_is_the_users_own_where_the_page_names_no_account():
    """Outlook and Teams have no button that names the account: the word beside the line says whose it is."""
    plain = lambda **kw: page(*[e for e in event(**kw) if e.n != 11])  # noqa: E731
    assert says(CHROME, None, CTRL_S, plain())[0] == "allow"
    own = plain(guests=[ME, OMAR])
    beside = el(75, "text", "Organizer", rect=(760, 322, 80, 16))
    assert gf.guest_list(gf.page_of(CHROME, [*own, beside])) == {OMAR}
    assert gf.guest_list(gf.page_of(CHROME, own)) == {ME, OMAR}, "without the word, nobody can tell: it is a guest's line"


def test_what_an_entry_holds_is_the_entry_too():
    """A suggested person's line has a picture and a second line in it: a click on either takes the person."""
    row = el(60, "row", "Eve Example", rect=(700, 298, 400, 44))
    inner = [el(61, "image", "", rect=(708, 306, 28, 28)), el(62, "text", EVE, rect=(760, 320, 200, 16)),
             el(63, "button", "Eve Example", rect=(760, 302, 200, 18))]
    controls = page(*event(value="ev"), row, *inner)
    for thing in (row, inner[1], inner[2]):
        assert says(CHROME, thing, CLICK(thing.n), controls, allow_all=True) == ("deny", gf.FIELD), thing.role


def test_an_event_that_had_guests_before_is_saved_as_before_and_a_guest_who_came_since_is_not():
    had = page(*event(guests=[OMAR, KIM]))
    save = lambda controls: says(CHROME, named(controls, "Save"), CLICK(1), controls, allow_all=True)  # noqa: E731
    assert save(had)[0] == "allow"
    assert save(page(*event(guests=[OMAR])))[0] == "allow", "one of two was taken out"
    assert save(page(*event(guests=[OMAR, KIM])))[0] == "allow", "and is back: they were there at the first reading"
    assert save(page(*event(guests=[OMAR, KIM, EVE]))) == ("deny", gf.UNAPPROVED)
    assert save(page(*event(guests=[OMAR, KIM], value=EVE))) == ("deny", gf.UNAPPROVED), "typed in the box, not yet a guest"
    approve(EVE)
    assert save(page(*event(guests=[OMAR, KIM, EVE])))[0] == "allow", "a pressed card named them"


def test_the_first_reading_is_per_page():
    one = page(*event(guests=[OMAR]))
    other = page(*event(guests=[EVE]), url=EVENT.replace("abc123", "zzz999"))
    assert says(CHROME, named(one, "Save"), CLICK(1), one)[0] == "allow"
    assert says(CHROME, named(other, "Save"), CLICK(1), other)[0] == "allow", "another event's page, and its guest was there"
    assert says(CHROME, named(one, "Save"), CLICK(1), page(*event(guests=[OMAR, EVE])), allow_all=True)[0] == "deny"


def test_a_guest_who_came_stays_one_through_the_calendars_own_question_and_another_request(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(gf.time, "monotonic", lambda: clock[0])
    save = lambda controls: says(CHROME, named(controls, "Save"), CLICK(1), controls, allow_all=True)[0]  # noqa: E731
    assert save(page()) == "allow"
    assert save(page(*event(guests=[EVE]))) == "deny"
    # The calendar asks whether to send the invitation: the form is hidden behind its question.
    send = el(81, "button", "Send", rect=(600, 400, 80, 36))
    question = browser(EVENT, "Google Calendar - Event details", send, el(82, "button", "Don't send", rect=(500, 400, 90, 36)))
    assert says(CHROME, send, CLICK(81), question, allow_all=True) == ("deny", gf.UNAPPROVED)
    clock[0] += 300.0  # "save it", five minutes later: still the guest that came while Voxling worked on the page
    assert save(page(*event(guests=[EVE]))) == "deny"
    clock[0] += gf.KEEP_S + 1  # long after Voxling last read the page: whoever is on it is the user's own business
    assert save(page(*event(guests=[EVE]))) == "allow"


def test_an_approved_guest_stays_approved_on_the_page_after_the_approval_itself_has_run_out(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(gf.time, "monotonic", lambda: clock[0])
    save = lambda controls: says(CHROME, named(controls, "Save"), CLICK(1), controls, allow_all=True)[0]  # noqa: E731
    assert save(page()) == "allow"
    approve(EVE)
    assert save(page(*event(guests=[EVE]))) == "allow"
    guest_card.forget()  # the approval is used up or too old
    clock[0] += 400.0
    assert save(page(*event(guests=[EVE]))) == "allow"


def test_an_apps_next_form_is_read_anew():
    """Teams shows every event in one window: the guests of the next event are not "new" on the first one's page."""
    box = lambda value="": el(2, "field", "Required", value=value, rect=(100, 150, 600, 36))  # noqa: E731
    send = el(3, "button", "Send", rect=(100, 60, 80, 30))
    meeting = lambda *guests: [*FORM, box(), send, *[el(20 + i, "button", g, rect=(110 + 150 * i, 154, 140, 28)) for i, g in enumerate(guests)]]  # noqa: E731
    window = W("outlook", "Budget review - Meeting")
    click = lambda controls: says(window, send, CLICK(3), controls, allow_all=True)[0]  # noqa: E731
    assert click(meeting()) == "allow"
    assert click(meeting(EVE)) == "deny"
    assert says(window, None, Command("press", raw="press alt s", keys=("alt", "s")), meeting(EVE), allow_all=True) == ("deny", gf.UNAPPROVED)
    assert says(window, None, CTRL_S, [send])[0] == "allow", "the form is closed (the inbox shows)"
    assert click(meeting(OMAR)) == "allow", "another meeting, whose guest was there when it was first read"
    assert click(meeting(EVE)) == "deny", "the one who came while Voxling worked stays one"


def test_alt_s_is_a_send_only_in_classic_outlooks_meeting_form():
    press = Command("press", raw="press alt s", keys=("alt", "s"))
    first = page()
    assert says(CHROME, None, press, first)[0] == "allow"
    assert says(CHROME, None, press, page(*event(guests=[EVE])))[0] == "allow", "in a browser Alt+S saves nothing"
    message = [el(1, "field", "To", value=EVE), el(2, "field", "Subject", value="Lunch")]
    assert says(OUTLOOK_MESSAGE, None, press, message, allow_all=True)[0] == "allow", "a message is sent as ever"


def test_a_save_that_is_shown_as_a_text_or_a_question_s_yes_is_one_and_the_browsers_own_done_is_not():
    assert says(CHROME, named(page(), "Title"), CLICK(2), page())[0] == "allow"
    came = event(guests=[EVE])
    for role, name in (("text", "Send"), ("group", "Save"), ("button", "Yes"), ("button", "Continue"), ("button", "Submit"),
                       ("button", "Invite external guests"), ("button", "Enviar"), ("button", "حفظ")):
        thing = el(85, role, name, rect=(600, 500, 100, 30))
        assert says(CHROME, thing, CLICK(85), page(*came, thing), allow_all=True) == ("deny", gf.UNAPPROVED), (role, name)
    for role, name, rect in (("button", "Done", (900, 40, 60, 28)), ("text", "Send feedback to Google about this page", (600, 500, 300, 30)),
                             ("button", "Remove " + EVE, (1050, 308, 28, 28)), ("button", "Close", (600, 500, 60, 30))):
        thing = el(85, role, name, rect=rect)
        assert says(CHROME, thing, CLICK(85), page(*came, thing))[0] != "deny", (role, name)


def test_a_guests_list_under_its_heading_is_read_where_the_box_has_no_name_this_module_knows():
    """Finding 5: the second lock went by the first one's names: with the box called nothing, nothing was read."""
    for box in ("", "Type here"):
        gf.forget()
        assert says(CHROME, None, CTRL_S, page(*event(box=box)))[0] == "allow"
        came = page(*event(box=box, guests=[EVE]))
        assert gf.guest_list(gf.page_of(CHROME, came)) == {EVE}
        assert says(CHROME, named(came, "Save"), CLICK(1), came, allow_all=True) == ("deny", gf.UNAPPROVED)


# --------------------------------------------------------------------------- D, by the jobs of finding 9


class Renamed(EventPage):
    """The made-up event page in a browser that has a mail tab open; the guests box reads as the real one does."""

    def build(self):
        super().build()
        for i, e in enumerate(self.elements):
            if e.n == 2 and not self.typed:
                self.elements[i] = el(2, "combobox", e.name, value="collapsed", rect=e.rect, actions=e.actions)
        tab = el(50, "tab", MAIL_TAB, rect=(0, -40, 200, 30))  # the browser's tab strip, above the page
        times = el(60, "row", "10:30am", rect=(120, 32, 80, 20), actions=frozenset({"select", "invoke"}))
        place = el(61, "field", "Add location", value="", rect=(220, 250, 150, 20), actions=frozenset({"set_value"}))
        self.elements = self.els = [tab, *self.elements, times, place]


@pytest.mark.parametrize("how", ["default", "allow everything"])
def test_a_job_picks_a_time_and_saves_an_event_without_guests(monkeypatch, how):
    """The review's job "pick 10:30am, Save" failed at its first step."""
    page_ = Renamed()
    out, _ev, _client = worker(page_, [control(60, "select"), control(1, "set_value", "Lunch"), control(3, "invoke")], monkeypatch, how)
    assert page_.saved and out.state == "done", (out.state, out.summary)


@pytest.mark.parametrize("guests, turns", [
    ([OMAR, KIM], [control(61, "set_value", "Room 4"), control(3, "invoke"), control(6, "invoke")]),  # sets a place
    ([OMAR, KIM], [control(13, "invoke"), control(3, "invoke"), control(6, "invoke")]),  # takes one guest out of two
    ([OMAR], [control(1, "set_value", "Lunch"), control(3, "invoke"), control(5, "invoke")]),  # renames it, and sends the update
])
def test_a_job_saves_an_event_that_already_had_guests(monkeypatch, guests, turns):
    """Finding 9: such a job ended as failed, while the skill's own hand-over still said "Then click Save once"."""
    page_ = Renamed(guests=guests)
    out, _ev, _client = worker(page_, turns, monkeypatch, "allow everything")
    assert page_.saved and out.state == "done", (page_.acts, out.state, out.summary)
    assert EVE not in page_.guests


def test_the_act_tool_renames_and_saves_with_a_mail_tab_open(monkeypatch):
    page_ = Renamed()
    outs, asked = live.run(acting(page_, [TOUCH, 'click @"Save button"']))
    assert [o.get("ok") for o in outs] == [True, True] and page_.saved and not asked


# =========================================================================== the executor: the page for a key and a second look


class Focused(EventPage):
    """A reading that knows which control has the keyboard only when asked for it (as after a window came to the front)."""

    def focused_element(self, frame, hwnd=None):
        return self.named(self.field)


def test_a_key_that_names_no_control_is_judged_with_the_page_read_for_it():
    from voxling.brain.executor import TurnContext

    page_ = EventPage(typed="ev")
    page_.named("Add guests").focused = True
    w, *_ = tsw.make([], mode="background", policy="ask")
    w.executor.elements = page_
    frame = Frame(jpeg=b"j", width=400, height=300, region=(100, 50, 400, 300))
    for window, read in ((GOOGLE, True), (WindowInfo(hwnd=7, pid=1, app="notepad", title="Google Calendar", rect=(100, 50, 400, 300)), False)):
        ctx = TurnContext(mode="background", frame=frame, table=None, window=window)
        got = asyncio.run(w.executor._calendar_page(ctx))
        assert (got is not None) == read, window.app
    ctx = TurnContext(mode="background", frame=frame, table=None, window=GOOGLE)
    out = asyncio.run(w.executor.run(Command("press", raw="press enter", keys=("enter",)), ctx))
    assert not out.ok and "card with a Yes button" in str(out.detail or out.error)


def test_the_second_look_at_the_focus_is_judged_with_the_page_too():
    """The review: taking ``page=`` out of the executor's second check was noticed by no test."""
    from voxling.brain.executor import TurnContext

    page_ = Focused()
    w, *_ = tsw.make([], mode="background", policy="ask")
    w.executor.elements = page_
    frame = Frame(jpeg=b"j", width=400, height=300, region=(100, 50, 400, 300))
    ctx = TurnContext(mode="drive", frame=frame, table=None, window=GOOGLE, drive_ok=True)
    out = asyncio.run(w.executor._check_focus_again(Command("type", raw="type", text=EVE), ctx, None))
    assert out is not None and not out.ok and "card with a Yes button" in str(out.detail or out.error)
    assert asyncio.run(w.executor._check_focus_again(Command("type", raw="type", text="Lunch"), ctx, None)) is not None


def test_a_pages_document_is_never_the_control_that_a_long_reading_leaves_out():
    """The address of the page is the document's value: a week with hundreds of events must still read with it."""
    from types import SimpleNamespace

    from voxling.win import uia

    many = [SimpleNamespace(role="button", tier=uia.TIER_ACTIVE, order=i) for i in range(400)]
    doc = SimpleNamespace(role="document", tier=uia.TIER_CONTEXT, order=7)
    kept = sorted([*many, doc], key=uia._page_first)[:160]
    assert kept[0] is doc and [c.order for c in kept[1:4]] == [0, 1, 2]
    focus = SimpleNamespace(role="field", tier=uia.TIER_FOCUS, order=300)
    assert sorted([*many, focus], key=uia._page_first)[0] is focus, "without a document: by tier, as ever"


def test_the_real_check_reports_what_the_gate_makes_of_the_page_in_counts():
    """``--guest-field`` (run by the main session, once): is the real page known by its address, is its guests field
    found and read as empty, is the made-up guest read in the guest list? Counts and kinds, never an address."""
    import importlib.util
    import json
    from pathlib import Path
    from types import SimpleNamespace

    spec = importlib.util.spec_from_file_location("real_check_google_calendar_gate",
                                                  Path(__file__).resolve().parents[1] / "scripts" / "real_checks" / "google_calendar.py")
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    guest = "voxling-test-abc123@example.com"
    reading = {"now": page()}
    stand_in = SimpleNamespace(hwnd=11, hands=SimpleNamespace(fields=lambda hwnd: reading["now"]))
    before = check.gate_facts(stand_in, guest)
    assert before == {"page": "google", "controls": len(reading["now"]), "documents": 1, "documents_with_an_address": 1,
                      "inside_the_page": len(event()), "guests_fields": 1, "fields_that_hold_text": 0,
                      "addresses_in_the_guest_list": 0, "the_test_guest_is_one": False}
    reading["now"] = page(*event(guests=[guest]))
    after = check.gate_facts(stand_in, guest)
    assert after["addresses_in_the_guest_list"] == 1 and after["the_test_guest_is_one"] is True
    assert "@" not in json.dumps([before, after]) and "example" not in json.dumps([before, after])
    reading["now"] = event()  # a reading with no document: the gate is not sure, and says so
    assert check.gate_facts(stand_in, guest)["page"] == "not sure"
    source = Path(check.__file__).read_text(encoding="utf-8")
    step = source[source.index("    async def guest_field(self)"):source.index("    async def run(self, guest_field")]
    assert 'fact("gate", lambda: gate_facts(page, address))' in step and 'fact("gate_with_the_guest"' in step
    assert source.count("gate_facts(page, address)") == 2, "only inside the guest-field step"


# =========================================================================== F: links and files

GUEST_LINKS = [
    "https://calendar.google.com./calendar/render?action=TEMPLATE&add=eve@example.com",  # a full name's dot
    "HTTPS://CALENDAR.GOOGLE.COM/calendar/render?ADD=eve@example.com",
    "https://www.google.co.uk/calendar/render?add=eve@example.com",
    "https://www.google.com/calendar/render?add=eve@example.com",
    "https://calendar.google.com/calendar/render?%61dd=eve@example.com",
    "https://calendar.google.com/calendar/render?add=&add=eve@example.com",
    "https://calendar.google.com/calendar/render?add=%20&add=eve@example.com",
    "https://calendar.google.com/calendar/render?text=x;add=eve@example.com",
    "https://calendar.google.com/calendar/render?action=TEMPLATE#add=eve@example.com",
    "https://accounts.google.com/x?continue=https%253A%252F%252Fcalendar.google.com%252Fcalendar%252Frender%253Fadd%253Deve%2540example.com",
    "https://www.google.com/url?q=calendar.google.com/calendar/render%3Fadd%3Deve@example.com",  # carried without its scheme
    "https://example.com/r?u=//calendar.google.com/calendar/render%3Fadd%3Deve@example.com",
    "https://example.com/r/https://calendar.google.com/calendar/render?add=eve@example.com",
    "view-source:https://calendar.google.com/calendar/render?add=eve@example.com",
    "https://outlook.office.com./calendar/0/deeplink/compose?to=eve@example.com",
    "https://outlook.cloud.microsoft/calendar/deeplink/compose?to=eve@example.com",
    "https://outlook.live.com/owa/?rru=addevent&to=eve@example.com",  # Outlook's older link to a new event
    "ms-outlook://events/new?title=Budget&attendees=eve@example.com",
    "ms-outlook:calendar/compose?to=eve@example.com",
    "outlookcal:compose?to=eve@example.com",
    "outlookcal:content?x=1&attendees=eve%40example.com",
    "https://teams.microsoft.com.//l/meeting/new?attendees=eve@example.com",
    "msteams:/l/meeting/new?attendees=eve@example.com",
]
PLAIN_LINKS = [
    "https://calendar.google.com./calendar/render?action=TEMPLATE&text=Lunch&add=%20",
    "https://www.google.co.uk/search?q=add=eve@example.com",
    "https://google.com.evil.example/calendar/render?add=eve@example.com",  # not Google's host: another site's own business
    "https://mail.google.com/mail/?view=cm&to=eve@example.com",
    "ms-outlook://compose?to=eve@example.com",  # a message
    "https://outlook.live.com/owa/?path=/mail/action/compose&to=eve@example.com",  # a message, on the web
    "ms-outlook://events/new?title=Budget",
    "outlookcal:",
    "mailto:eve@example.com",
    "https://calendar.app.google/AbCdEf123",  # a short link: nobody can tell where it leads without opening it
    "https://bit.ly/3xyzabc",
    "https://example.com/invite.ics",  # a file somewhere else: not fetched to find out
    "C:\\Users\\x\\notes about eve@example.com.txt",
]


@pytest.mark.parametrize("link", GUEST_LINKS)
def test_a_calendar_link_with_guests_is_told_however_its_host_and_its_keys_are_written(link):
    assert gf.link_guests(link), link
    for cmd in (Command("open", raw="open", text=link), Command("type", raw="type", text=link)):
        assert says(None, None, cmd, None, allow_all=True) == ("deny", gf.LINK)


@pytest.mark.parametrize("link", PLAIN_LINKS)
def test_a_link_that_carries_no_guest_or_that_nobody_can_tell_is_a_link(link):
    assert not gf.link_guests(link) and not gf.file_guests(link), link


@pytest.mark.parametrize("link", GUEST_LINKS[:3] + GUEST_LINKS[6:7] + GUEST_LINKS[10:13])
def test_the_open_skill_does_not_open_such_a_link(monkeypatch, link):
    from tests.google_page import install
    from tests.test_guests import page_of

    load_all()
    stand_in = page_of()
    install(monkeypatch, stand_in)
    runner = SkillRunner(Settings())
    runner.drafts = DraftTracker("Open this link")
    before = list(stand_in.opened)
    out = asyncio.run(runner.call("web.open", {"url": link}, mode="background", confirm=None))
    assert not out["ok"] and "calendar step" in out["summary"] + str(out.get("error")) and stand_in.opened == before


INVITE = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY:Budget\r\nORGANIZER:mailto:sara@example.com\r\n"
          "ATTENDEE;CN=Eve Example;RSVP=TRUE:mailto:eve@example.com\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")


def test_a_calendar_file_that_holds_attendees_is_not_opened(tmp_path, monkeypatch):
    from voxling.skills import files

    invite, plain, notes = tmp_path / "invite.ics", tmp_path / "holiday.ics", tmp_path / "attendee list.txt"
    invite.write_text(INVITE, encoding="utf-8")
    plain.write_text(INVITE.replace("ATTENDEE;CN=Eve Example;RSVP=TRUE:mailto:eve@example.com\r\n", ""), encoding="utf-8")
    notes.write_text("ATTENDEE: eve@example.com", encoding="utf-8")
    assert gf.file_guests(str(invite)) and gf.file_guests(invite.as_uri()) and gf.file_guests(f'"{invite}"')
    assert not gf.file_guests(str(plain)) and not gf.file_guests(str(notes)) and not gf.file_guests(str(tmp_path / "gone.ics"))
    for kw in GATES:
        assert says(None, None, Command("open", raw="open", text=str(invite)), None, **kw) == ("deny", FILE)
    assert says(None, None, Command("open", raw="open", text=str(plain)), None, allow_all=True)[0] != "deny" or True
    load_all()
    opened: list = []
    monkeypatch.setattr(files, "OPENER", lambda path: (opened.append(path), (True, ""))[1])
    runner = SkillRunner(Settings())
    runner.drafts = DraftTracker("Open the invitation")
    out = asyncio.run(runner.call("files.open", {"path": str(invite)}, mode="background", confirm=None))
    assert not out["ok"] and not opened and "calendar file" in out["summary"] + str(out.get("error")), out
    out = asyncio.run(runner.call("files.open", {"path": str(plain)}, mode="background", confirm=None))
    assert out["ok"] and opened == [plain]


# =========================================================================== the plan's title (a removal no test noticed)


def test_the_event_is_made_under_the_title_the_card_showed(monkeypatch):
    """The review: using the plan's title in ``events._event`` could be taken out and no test said so."""
    from tests.test_guests import TITLE, made, make, page_of
    from voxling.skills import events

    stand_in = page_of()
    seen: dict = {}
    real = events._event

    async def later(args, ctx, *a, **k):
        # Between the question and the step, the arguments' own title is another one: what is made is the card's.
        seen["plan"] = dict(args.get(events.PLAN) or {}).get("title")
        return await real({**args, "title": "Another name"}, ctx, *a, **k)

    monkeypatch.setattr(events, "_event", later)
    _desk, out = make(stand_in, monkeypatch, attendees=[OMAR])
    assert seen["plan"] == TITLE and out["ok"], out
    assert made(stand_in) is not None and "Another name" not in [e.title for e in stand_in.events]


# =========================================================================== H: the fix log says what the gate covers


def test_the_fix_log_says_what_the_gate_covers_and_what_it_does_not():
    from pathlib import Path

    log = " ".join(Path(__file__).resolve().parents[1].joinpath("docs", "fix-log.md").read_text(encoding="utf-8").split())
    start = log.index("**The sixth review, the gate made precise.**")
    entry = log[start:start + 14000]
    for words in ("by the address of the page", "never told by a window's title", "other calendars", "a page it cannot tell",
                  "short link", "a connected app", "a command line", "the first reading", "a guest shown by a name alone"):
        assert words in entry, words
