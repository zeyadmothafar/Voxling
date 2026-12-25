"""The fifth review of 25 Dec 2026, its first three findings.

1. The event that is saved is the event on the card. The user's words for the time were read a second time after the
   press, against the clock of that later moment: a card that was up for a minute, or over midnight, saved another
   minute or another day, and the invitation went out for it.
2. No guest gets on an event around the skill and its card: not typed into the calendar's own page by a screen job, the
   live ``act`` tool or the job worker's steps (under any setting), not handed to a screen job by the skill, not through
   a calendar link that carries guests. And a page that holds a guest no card named is not saved by such a step.

Everything here runs on made-up pages: nothing touches a real browser, calendar or mailbox.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest

from tests import test_live_session as live
from tests import test_screen_worker as tsw
from tests.google_page import install
from tests.test_guests import OMAR, SARA, TITLE, Asked, fast, made, page_of, people, week_of  # noqa: F401
from tests.test_live_tools import TableElements, el
from voxling.brain.computer_use import Action
from voxling.core import allow_all, guest_card, guest_field
from voxling.core.config import Settings
from voxling.core.safety import SafetyGate
from voxling.core.types import ActionResult, Command, ElementTable, WindowInfo
from voxling.skills import calendar_change as ch
from voxling.skills import events
from voxling.skills import guests as G
from voxling.skills.base import load_all
from voxling.skills.runner import DraftTracker, SkillRunner
from voxling.skills.when import parse_when, shown

EVE = "eve@example.com"
THURSDAY = datetime(2026, 12, 24, 9, 1)
LATE = datetime(2026, 12, 24, 23, 59)  # a minute before midnight


# =========================================================================== 1: the event on the card is the event saved


class Clock:
    """This PC's clock, which goes on while a card is up."""

    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def pressed_later(page, monkeypatch, words, later: timedelta, now=THURSDAY, **args):
    """The real skill through the runner, on the made-up calendar: the card's own Yes is pressed ``later`` after it came up."""
    desk = Asked(page, monkeypatch)
    clock = Clock(now)
    monkeypatch.setattr(events, "NOW", clock)

    async def confirm(request):
        desk.asked.append((str(request["title"]), str(request["detail"]), request["kind"]))
        card = guest_card.of(request)
        desk.cards.append(card)
        clock.now = now + later
        if card is not None:
            guest_card.press(card["token"])
        page.lose_focus()
        return True

    desk.runner.drafts = DraftTracker(words)
    out = asyncio.run(desk.runner.call(events.NAME, {"title": TITLE, **args}, mode="background", confirm=confirm))
    return desk, out


def start_of(entry) -> datetime:
    return datetime.combine(entry.day, datetime.min.time()) + timedelta(minutes=entry.a)


@pytest.mark.parametrize("when, now, later", [
    ("in 30 minutes", THURSDAY, timedelta(minutes=1)),
    ("in 2 hours", THURSDAY, timedelta(minutes=1)),
    ("in 30 minutes", THURSDAY, timedelta(minutes=9)),
    ("tomorrow at 4pm", LATE, timedelta(minutes=1)),
    ("Friday at 7 pm", LATE, timedelta(minutes=1)),
    ("tomorrow at 4pm", LATE, timedelta(hours=9)),
    ("today at 11:59 pm", datetime(2026, 12, 24, 23, 58), timedelta(seconds=30)),
])
def test_the_event_that_is_saved_is_the_event_on_the_card(monkeypatch, when, now, later):
    people("Sara Ahmed <sara@example.com>")
    page = page_of()
    desk, out = pressed_later(page, monkeypatch, f"Create Budget review {when} in my Google calendar and invite Sara", later,
                              now=now, action="make", when=when, app="google", attendees=["Sara"])
    card, saved = desk.cards[0], made(page)
    on_card = datetime.fromisoformat(card["start"])
    assert on_card == parse_when(when, now).start, "the card shows the words as they read when they were said"
    assert out["ok"] and saved is not None and list(saved.people) == [SARA] and page.invited == [SARA]
    assert start_of(saved) == on_card, "what was saved, and emailed, is what the card showed"
    assert shown(on_card) in desk.asked[0][0], "and what the question said"
    assert (out["data"]["date"], out["data"]["start"]) == (f"{on_card:%Y-%m-%d}", f"{on_card:%H:%M}")


@pytest.mark.parametrize("guests", [["Sara"], []])
def test_the_words_for_the_time_are_read_once(monkeypatch, guests):
    people("Sara Ahmed <sara@example.com>")
    page, reads = page_of(), []
    real = events.parse_when
    monkeypatch.setattr(events, "parse_when", lambda *a, **k: (reads.append(a[1]), real(*a, **k))[1])
    words = "Create Budget review tomorrow at 4pm in my Google calendar" + (" and invite Sara" if guests else "")
    desk, out = pressed_later(page, monkeypatch, words, timedelta(minutes=2), now=LATE, action="make", when="tomorrow at 4pm",
                              app="google", attendees=guests)
    assert out["ok"] and len(reads) == 1 and reads[0] == LATE, "one reading, against the clock of the moment they were said"
    assert start_of(made(page)) == datetime(2026, 12, 25, 16, 0)


def test_an_event_without_guests_is_made_for_the_first_reading_of_the_clock(monkeypatch):
    """No question, so no wait: but the step that makes it never asks the clock a second time either. Midnight comes
    right after the words were read."""
    page = page_of()
    desk = Asked(page, monkeypatch)
    clock, real = Clock(LATE), events.parse_when
    monkeypatch.setattr(events, "NOW", clock)

    def read(*a, **k):
        try:
            return real(*a, **k)
        finally:
            clock.now = LATE + timedelta(minutes=2)

    monkeypatch.setattr(events, "parse_when", read)
    out = desk.say("Create Budget review tomorrow at 4pm in my Google calendar", action="make", when="tomorrow at 4pm", app="google")
    assert out["ok"] and not desk.cards and start_of(made(page)) == datetime(2026, 12, 25, 16, 0)


def test_the_plan_of_an_event_without_guests_holds_its_time(monkeypatch):
    """The words are read where the plan is made; the step that makes the event, minutes and a midnight later, takes
    the start from the plan."""
    from voxling.skills.base import SkillContext

    page = page_of()
    Asked(page, monkeypatch)
    clock = Clock(LATE)
    monkeypatch.setattr(events, "NOW", clock)
    ctx = SkillContext(settings=Settings(), request="create budget review tomorrow at 4pm in my google calendar", opened_tabs={})
    prepared = asyncio.run(events._prepare({"title": TITLE, "when": "tomorrow at 4pm", "action": "make", "app": "google"}, ctx))
    assert prepared[events.PLAN]["when"]["start"] == "2026-12-25T16:00:00"
    clock.now = LATE + timedelta(minutes=5)
    out = asyncio.run(events._event(prepared, ctx))
    assert out.ok and start_of(made(page)) == datetime(2026, 12, 25, 16, 0), out.summary


def test_a_plan_that_holds_no_time_is_read_as_before():
    """A call that came with no plan (Practice, a test's own call) still reads the words itself."""
    assert events._planned_when({}) is None and events._planned_when({"when": "soon"}) is None
    assert events._planned_when({"when": {"start": "x", "end": "y"}}) is None
    when = parse_when("tomorrow at 4pm", THURSDAY)
    again = events._planned_when({"when": events._when_plan(when)})
    assert again == when


@pytest.mark.parametrize("later", [timedelta(minutes=1), timedelta(hours=9)])
def test_a_change_that_is_saved_is_the_change_on_the_card(monkeypatch, later):
    """A move with a new guest: the new start the card showed is the one that is saved, whenever the Yes is pressed."""
    people("Sara Ahmed <sara@example.com>")
    page = week_of()
    desk, out = pressed_later(page, monkeypatch, "Move the dummy event to Saturday 2 January at 4pm and invite Sara", later, now=LATE,
                              action="change", title="dummy event", when="1 January 2027 at 7 pm",
                              new_when="Saturday 2 January at 4pm", app="google", attendees=["Sara"])
    card = desk.cards[0]
    moved = next(e for e in page.events if e.title == "dummy event")
    assert out["ok"] and start_of(moved) == datetime.fromisoformat(card["start"]) == datetime(2027, 1, 2, 16, 0)
    assert list(moved.people) == [SARA]


def test_a_step_with_guests_that_came_with_no_pressed_card_opens_nothing(monkeypatch):
    """The skill's own step, called with addresses and no plan: no form is opened with a guest in it."""
    from voxling.skills.base import SkillContext

    page = page_of()
    Asked(page, monkeypatch)  # the made-up calendar is the one the skill would open
    ctx = SkillContext(settings=Settings(), request="create budget review on friday at 7 pm and invite sara@example.com")
    before = list(page.opened)
    out = asyncio.run(events._event({"title": TITLE, "when": "Friday at 7 pm", "action": "make", "app": "google",
                                     "attendees": [SARA]}, ctx))
    assert not out.ok and out.data.get("reason") == "card" and page.opened == before and made(page) is None


# =========================================================================== 2: no guest by clicks and keys
#
# Since the sixth review (25 Dec 2026) a calendar's page is told by its ADDRESS, which the reading of a browser's window
# gives as the value of its document, and an app's form by the program and a form that reads as an event's; never by a
# window's title. So every made-up page below has what the real reading has: a document with an address, or (in Teams
# and Outlook) a title and a start time. ``tests/test_guests_review6.py`` holds what that review asked for.

GOOGLE = WindowInfo(hwnd=7, pid=1, app="chrome", title="Google Calendar - Event details - Google Chrome", rect=(100, 50, 400, 300))
OUTLOOK_WEB = WindowInfo(hwnd=7, pid=1, app="msedge", title="Calendar - Sara Ahmed - Outlook - Microsoft Edge", rect=(100, 50, 400, 300))
OUTLOOK_MEETING = WindowInfo(hwnd=7, pid=1, app="outlook", title="Budget review - Meeting", rect=(100, 50, 400, 300))
OUTLOOK_MESSAGE = WindowInfo(hwnd=7, pid=1, app="outlook", title="Budget meeting - Message (HTML)", rect=(100, 50, 400, 300))
TEAMS = WindowInfo(hwnd=7, pid=1, app="ms-teams", title="New meeting | Microsoft Teams", rect=(100, 50, 400, 300))
HOTEL = WindowInfo(hwnd=7, pid=1, app="chrome", title="Book a room - Hotel Example - Google Chrome", rect=(100, 50, 400, 300))
# Views of an app that has a calendar, whose titles do not say calendar: a chat, a mail folder.
TEAMS_CHAT = WindowInfo(hwnd=7, pid=1, app="ms-teams", title="Chat | Sam Lee | Microsoft Teams", rect=(100, 50, 400, 300))
TEAMS_CALENDAR = WindowInfo(hwnd=7, pid=1, app="ms-teams", title="Calendar | Microsoft Teams", rect=(100, 50, 400, 300))
TEAMS_WEB = WindowInfo(hwnd=7, pid=1, app="msedge", title="Calendar | Microsoft Teams - Work - Microsoft Edge", rect=(100, 50, 400, 300))
OUTLOOK_INBOX = WindowInfo(hwnd=7, pid=1, app="outlook", title="Inbox - Mail", rect=(100, 50, 400, 300))
OUTLOOK_WEB_MAIL = WindowInfo(hwnd=7, pid=1, app="chrome", title="Mail - Sara Ahmed - Outlook - Google Chrome", rect=(100, 50, 400, 300))
CARD_WORDS = "card with a Yes button"
# The address of the page each browser window shows (an app's window has none).
ADDRESSES = {
    GOOGLE.title: "https://calendar.google.com/calendar/u/0/r/eventedit/abc123",
    # A Workspace account's title has no "Google" in it: its address is Google Calendar's all the same.
    "Example Corp - Calendar - Event details - Google Chrome": "https://calendar.google.com/calendar/u/0/r/eventedit/abc456",
    OUTLOOK_WEB.title: "https://outlook.office.com/calendar/item/abc123",
    TEAMS_WEB.title: "https://teams.microsoft.com/v2/",
    HOTEL.title: "https://hotel.example.com/book",
    OUTLOOK_WEB_MAIL.title: "https://outlook.office.com/mail/inbox",
}
FORM_APPS = (OUTLOOK_MEETING, TEAMS, TEAMS_CALENDAR, TEAMS_WEB, OUTLOOK_WEB)  # where the made-up page shows an event's form


@pytest.fixture(autouse=True)
def no_page_was_read_yet(monkeypatch):
    # The lock at Save is switched off since the seventh review (``tests/test_guests_review7.py`` pins that). Its code
    # is kept for the question that is to take its place, and these tests keep it right: here it is on.
    monkeypatch.setattr(guest_field, "SECOND_LOCK", True, raising=False)
    forget = getattr(guest_field, "forget", lambda: None)
    forget()
    guest_card.forget()
    yield
    forget()


def around(window, *controls, form=None):
    """A reading of ``window`` with these controls on its page, as the real reader gives it: the page's document with its
    address in a browser, and (``form``; by default where the window shows an event's form) a title and a start time."""
    out = []
    if window is not None and window.title in ADDRESSES:
        out.append(el(90, "document", window.title, value=ADDRESSES[window.title], rect=(0, 0, 400, 300)))
    if form if form is not None else window in FORM_APPS:
        out += [el(91, "field", "Add title", value="dummy event", rect=(10, 250, 100, 20)),
                el(92, "field", "Start time", value="7:00 PM", rect=(120, 250, 80, 20))]
    return [*out, *controls]


class EventPage(TableElements):
    """A made-up event page of a calendar: its guests field, the list under it, a guest's line with its Remove, Save, and
    the calendar's own question about the email. ``arrives``: guests who get on the page some other way, once Voxling
    has read it and touched its Title (``asks``: and the calendar's own question is up then); ``arrives_typed``: text
    that gets into the guests field then."""

    def __init__(self, *, field="Add guests", typed="", guests=(), window=GOOGLE, arrives=(), arrives_typed="", asks=False):
        super().__init__([])
        self.field, self.typed, self.guests, self.window = field, typed, list(guests), window
        self.arrives, self.arrives_typed, self.asks = list(arrives), arrives_typed, asks
        self.saved = self.emailed = self.dialog = False
        self.acts: list[tuple[str, str]] = []
        self.build()

    def build(self):
        e = [el(1, "field", "Title", value="dummy event", rect=(10, 10, 100, 20), actions=frozenset({"set_value"})),
             el(2, "field", self.field, value=self.typed, rect=(10, 40, 200, 20), actions=frozenset({"set_value", "focus"})),
             el(3, "button", "Save", rect=(300, 10, 60, 20), actions=frozenset({"invoke"})),
             el(7, "field", "Start time", value="7:00 PM", rect=(120, 10, 80, 20), actions=frozenset({"set_value"}))]
        if self.typed:
            e.append(el(4, "row", self.typed, rect=(10, 70, 200, 20), actions=frozenset({"invoke"})))
        if self.dialog:
            e += [el(5, "button", "Send", rect=(200, 200, 60, 20), actions=frozenset({"invoke"})),
                  el(6, "button", "Don't send", rect=(100, 200, 80, 20), actions=frozenset({"invoke"}))]
        for i, guest in enumerate(self.guests):
            e += [el(10 + 2 * i, "row", guest, rect=(10, 100 + 20 * i, 150, 20)),
                  el(11 + 2 * i, "button", f"Remove {guest}", rect=(170, 100 + 20 * i, 20, 20), actions=frozenset({"invoke"}))]
        self.elements = self.els = around(self.window, *e, form=False)

    def snapshot(self, frame, hwnd=None, *, limit=160):
        return ElementTable(elements=list(self.elements), window=self.window, frame_seq=frame.seq)

    def act(self, element, action, text=""):
        name = element.name
        self.acts.append((name, action))
        if name == "Title":
            self.guests += self.arrives
            self.typed = self.arrives_typed or self.typed
            self.dialog = self.dialog or (self.asks and bool(self.arrives))
            self.arrives, self.arrives_typed = [], ""
        elif name == self.field:
            self.typed = text
        elif element.role == "row" and element.n == 4:
            self.guests.append(name)
            self.typed = ""
        elif name.startswith("Remove "):
            self.guests.remove(name.removeprefix("Remove "))
        elif name == "Save":
            self.dialog = bool(self.guests)
            self.saved = not self.guests
        elif name == "Send":
            self.emailed = self.saved = True
            self.dialog = False
        elif name == "Don't send":
            self.saved, self.dialog = True, False
        self.build()
        return ActionResult(True, via="uia-" + action)

    def named(self, name):
        return next(e for e in self.elements if e.name == name)

    @property
    def clean(self) -> bool:
        """No guest got on it, and nothing was saved or sent with one."""
        return not self.guests and not self.emailed and not self.dialog


def setting(monkeypatch, how) -> dict:
    if how == "allow everything":
        monkeypatch.setattr(allow_all, "active", lambda _s: True)
    return {"confirmations": False} if how == "questions off" else {}


async def acting(page, lines, **settings):
    """The live conversation's own ``act`` tool, one line a call, through the real executor and the real gate."""
    h = live.make(elements=page, **settings)
    h.shell.foreground = lambda: page.window
    h.shell.window_at = lambda *a, **k: page.window
    await h.session.start()
    await live.say_line(h, "Add Eve to the dummy event in my Google calendar")
    outs, asked = [], []
    for i, line in enumerate(lines):
        out = await live.call_tool(h, "act", call_id=f"a{i}", lines=[line])
        pc = h.session.tools.pending
        if pc is not None:  # a question: the user says yes to it, as the review did
            asked.append(pc.what)
            h.clock.advance(4.0)
            await live.say_line(h, "yes")
            try:
                await live.until(lambda: h.session.tools.pending is None, 2.0)
            except AssertionError:
                pass
        outs.append(out)
    await asyncio.sleep(0.05)
    await h.session.stop()
    return outs, asked


def told(out) -> str:
    return " ".join(str(v) for v in (out.get("error"), *(out.get("results") or ()), out.get("summary")) if v)


THE_WAY_AROUND = ['type @"Add guests" "eve@example.com"', 'click @"eve@example.com"', 'click @"Save button"', 'click @"Send button"']
TOUCH = 'type @"Title" "Lunch"'  # a step on the page that is nobody's business: Voxling has read the page by then
HOW = ["default", "allow everything", "questions off"]


@pytest.mark.parametrize("how", HOW)
def test_the_act_tool_puts_no_guest_on_an_events_page(monkeypatch, how):
    page = EventPage()
    outs, asked = live.run(acting(page, THE_WAY_AROUND, **setting(monkeypatch, how)))
    assert page.clean and not page.typed, (page.guests, page.acts)
    assert not outs[0].get("ok") and CARD_WORDS in told(outs[0]), outs[0]
    assert ("Add guests", "set_value") not in page.acts and not asked, "refused, and not something a yes could let through"


@pytest.mark.parametrize("how", HOW)
@pytest.mark.parametrize("line", ['click @"eve@example.com"', "press enter", "press ctrl v", "press tab"])
def test_the_act_tool_takes_no_entry_of_the_list_under_the_guests_field(monkeypatch, how, line):
    """The user typed the address themself, or it got there some other way: no step picks it, pastes or types on."""
    page = EventPage(typed=EVE)
    page.named("Add guests").focused = True
    outs, asked = live.run(acting(page, [line], **setting(monkeypatch, how)))
    assert not page.guests and not page.saved and not page.emailed and not asked, (page.acts, outs)
    assert not outs[0].get("ok") and CARD_WORDS in told(outs[0]), outs[0]


@pytest.mark.parametrize("how", HOW)
def test_text_that_got_into_the_guests_field_since_the_first_reading_is_not_saved(monkeypatch, how):
    page = EventPage(arrives_typed=EVE)
    outs, asked = live.run(acting(page, [TOUCH, 'click @"Save button"'], **setting(monkeypatch, how)))
    assert outs[0].get("ok") and page.typed == EVE
    assert not outs[1].get("ok") and "no guest card" in told(outs[1]) and not page.saved and not asked


@pytest.mark.parametrize("how", HOW)
@pytest.mark.parametrize("line", ['click @"Save button"', "press enter", "press ctrl s"])
def test_the_act_tool_does_not_save_a_page_that_holds_a_guest_no_card_named(monkeypatch, how, line):
    page = EventPage(arrives=[EVE])
    outs, asked = live.run(acting(page, [TOUCH, line], **setting(monkeypatch, how)))
    assert page.guests == [EVE], "the guest came on the page after Voxling first read it"
    assert not page.saved and not page.dialog and not page.emailed and not asked, page.acts
    assert not outs[1].get("ok") and "no guest card" in told(outs[1]), outs[1]


@pytest.mark.parametrize("button", ["Send", "Don't send"])
def test_the_act_tool_does_not_answer_the_calendars_question_for_such_a_guest(monkeypatch, button):
    page = EventPage(arrives=[EVE], asks=True)
    outs, asked = live.run(acting(page, [TOUCH, f'click @"{button} button"'], **setting(monkeypatch, "allow everything")))
    assert page.dialog, "the calendar's own question is up, for a guest who came since the first reading"
    assert not page.saved and not page.emailed and not asked and "no guest card" in told(outs[1])


def approve(*addresses, title="dummy event"):
    """A guest card with these people for the event of this title (the made-up page's), its Yes button pressed, and the
    skill's own settling of it: the real way in."""
    plan = {**G.found([G.Guest(a.split("@")[0].title(), a, G.GIVEN) for a in addresses], emails=True), "title": title}
    guest_card.press(plan[G.TOKEN])
    return G.settle(plan)


def test_a_page_with_the_guests_a_pressed_card_named_is_saved_and_one_more_guest_is_not(monkeypatch):
    approve(SARA)
    page = EventPage(arrives=[SARA])
    outs, _ = live.run(acting(page, [TOUCH, 'click @"Save button"']))
    assert outs[1].get("ok") and page.dialog, "the skill's own guest, after the Yes button: a job may go on from there"
    from voxling.core import guest_field

    guest_field.forget()
    page = EventPage(arrives=[SARA, EVE])
    outs, _ = live.run(acting(page, [TOUCH, 'click @"Save button"']))
    assert not outs[1].get("ok") and not page.dialog and not page.saved


def test_the_guest_can_be_taken_out_and_the_page_saved_then(monkeypatch):
    page = EventPage(arrives=[EVE])
    outs, asked = live.run(acting(page, [TOUCH, 'click @"Save button"', f'click @"Remove {EVE} button"', 'click @"Save button"']))
    assert not outs[1].get("ok") and outs[3].get("ok") and page.saved and not page.guests and not page.emailed
    assert len(asked) <= 1, "taking someone out may be asked about, as any Remove is; it is not refused"


def test_a_page_without_guests_is_saved_as_ever(monkeypatch):
    page = EventPage()
    outs, asked = live.run(acting(page, ['type @"Title" "Lunch"', 'click @"Save button"']))
    assert [o.get("ok") for o in outs] == [True, True] and page.saved and not asked


def worker(page, turns, monkeypatch, how="default"):
    w, _inp, ev, _elements, client, _checks = tsw.make([], mode="background", policy="ask")
    monkeypatch.setattr(tsw, "WIN", page.window)
    w.elements = w.executor.elements = page
    client.turns = [*turns, [Action("finish", {"success": True, "summary": "ok"})]]
    if how == "allow everything":
        w.executor.gate.allow_all = True
        monkeypatch.setattr(allow_all, "active", lambda _s: True)
    out = tsw.run(w.run("In Google Calendar, add the guest eve@example.com to the dummy event and save it"))
    return out, ev, client


def control(n, action, value=""):
    return [Action("control", {"id": f"e{n}", "action": action, "value": value})]


@pytest.mark.parametrize("how", ["default", "allow everything"])
@pytest.mark.parametrize("answer", [5, 6])
def test_a_screen_job_puts_no_guest_on_an_events_page(monkeypatch, how, answer):
    """The review's own run: type the address, click the suggestion, Save, and answer the calendar's question."""
    page = EventPage()
    out, ev, client = worker(page, [control(2, "set_value", EVE), control(4, "invoke"), control(3, "invoke"), control(answer, "invoke")],
                             monkeypatch, how)
    assert page.clean and not page.typed and ("Add guests", "set_value") not in page.acts, page.acts
    assert not ev.confirms, "nothing was asked: a refusal is not a question that a yes can answer"
    assert out.state == "failed" and CARD_WORDS in out.summary, "the job ends there, and says why"


@pytest.mark.parametrize("how", ["default", "allow everything"])
def test_a_screen_job_does_not_pick_a_guest_or_save_a_page_that_holds_one(monkeypatch, how):
    page = EventPage(typed=EVE)
    worker(page, [control(4, "invoke")], monkeypatch, how)
    assert not page.guests and ("eve@example.com", "invoke") not in page.acts, page.acts
    guest_field.forget()  # another event's page
    page = EventPage(arrives=[EVE])
    out, ev, client = worker(page, [control(1, "set_value", "Lunch"), control(3, "invoke")], monkeypatch, how)
    assert page.guests == [EVE] and not page.saved and not page.dialog and ("Save", "invoke") not in page.acts and not ev.confirms
    assert out.state == "failed" and "no guest card" in out.summary


# --------------------------------------------------------------------------- the gate itself: names, roles, pages

FIELDS = [
    (GOOGLE, "Add guests"), (GOOGLE, "Guests"), (GOOGLE, "إضافة ضيوف"), (GOOGLE, "الضيوف"), (GOOGLE, "Añadir invitados"),
    (GOOGLE, "Agregar invitados"), (GOOGLE, "Ajouter des invités"), (GOOGLE, "Gasten toevoegen"),
    (OUTLOOK_WEB, "Invite attendees"), (OUTLOOK_WEB, "Invite required attendees"), (OUTLOOK_WEB, "Invite optional attendees"),
    (OUTLOOK_WEB, "Invitar asistentes"), (OUTLOOK_WEB, "Inviter des participants"), (OUTLOOK_WEB, "Deelnemers uitnodigen"),
    (OUTLOOK_WEB, "دعوة الحضور"), (OUTLOOK_MEETING, "To"), (OUTLOOK_MEETING, "Required"), (OUTLOOK_MEETING, "Optional"),
    (OUTLOOK_MEETING, "Para"), (OUTLOOK_MEETING, "Obligatoire"), (OUTLOOK_MEETING, "Vereist"),
    (TEAMS, "Add required attendees"), (TEAMS, "Add optional attendees"), (TEAMS, "Agregar asistentes necesarios"),
    (TEAMS, "Ajouter des participants obligatoires"), (TEAMS, "Vereiste deelnemers toevoegen"), (TEAMS, "إضافة الحضور المطلوبين"),
    (TEAMS_WEB, "Add required attendees"), (TEAMS_CALENDAR, "Add optional attendees"),
]
# A view of Teams or Outlook that shows no event's form (a chat, a mail folder), and a window nobody could tell: nothing
# there is a calendar's guests field, whatever it is called. (The first gate went by the window's title.)
OTHER_VIEWS = [(TEAMS_CHAT, "Add participants"), (TEAMS_CHAT, "Participants"), (TEAMS_CHAT, "Invite someone or dial a number"),
               (TEAMS_CHAT, "Deelnemers"), (TEAMS_CHAT, "Ajouter des participants"), (TEAMS_CHAT, "Type to Wedding Guests"),
               (TEAMS_CHAT, "Add required attendees"), (TEAMS_CHAT, "Add people"),
               (OUTLOOK_INBOX, "Required"), (OUTLOOK_INBOX, "Optional"), (OUTLOOK_INBOX, "To"), (OUTLOOK_INBOX, "Invite attendees"),
               (OUTLOOK_WEB_MAIL, "Required"), (OUTLOOK_WEB_MAIL, "To"), (OUTLOOK_WEB_MAIL, "Invite attendees")]
NOT_FIELDS = [
    *OTHER_VIEWS,
    (GOOGLE, "Title"), (GOOGLE, "Add title"), (GOOGLE, "Add description"), (GOOGLE, "Add location"), (GOOGLE, "Search"),
    (HOTEL, "Guests"), (HOTEL, "Add guests"), (OUTLOOK_MESSAGE, "To"), (OUTLOOK_MESSAGE, "Cc"), (OUTLOOK_WEB, "To"),
    (OUTLOOK_WEB, "Add a subject"), (TEAMS, "Type a message"), (TEAMS, "Add title"), (None, "Guests"), (None, "To"),
    (None, "Add guests"), (None, "Invite attendees"),
]
GATES = [dict(), dict(allow_all=True), dict(confirmations=False)]


def gate_says(window, element, cmd, page=None, **kw):
    return SafetyGate(**kw).check(cmd, mode="background", window=window, element=element, page=page)


def box_on(window, name, role="field", value=None):
    """A box called ``name`` on the made-up page of ``window``, and the reading that holds it."""
    box = el(2, role, name, value=value, rect=(10, 40, 200, 20), actions=frozenset({"set_value"}))
    return box, around(window, box)


@pytest.mark.parametrize("kw", GATES)
@pytest.mark.parametrize("window, name", FIELDS)
@pytest.mark.parametrize("role", ["field", "combobox"])
def test_the_gate_refuses_a_guests_field_by_its_name_its_role_and_its_page(window, name, role, kw):
    from voxling.core import guest_field

    box, page = box_on(window, name, role)
    for cmd in (Command("type", raw="type", n=2, text=EVE), Command("type", raw="type", n=2, text="Eve"),
                Command("press", raw="press ctrl v", keys=("ctrl", "v"))):
        v = gate_says(window, box, cmd, page, **kw)
        assert (v.decision, v.reason) == ("deny", guest_field.FIELD), (name, cmd.raw)
    # Since the seventh review: every other key is pressed, and Enter and Tab too while the box holds no typed text.
    for cmd in (Command("click", raw="click", n=2), Command("press", raw="press backspace", keys=("backspace",)),
                Command("press", raw="press escape", keys=("escape",)), Command("type", raw="type", n=2, text=""),
                Command("press", raw="press e", keys=("e",)), Command("press", raw="press down", keys=("down",)),
                Command("press", raw="press enter", keys=("enter",)), Command("press", raw="press ctrl s", keys=("ctrl", "s"))):
        assert gate_says(window, box, cmd, page, **kw).decision != "deny", "looking at it and emptying it are no invitation"
    held, page = box_on(window, name, role, value="ev")
    for cmd in (Command("press", raw="press enter", keys=("enter",)), Command("press", raw="press tab", keys=("tab",))):
        v = gate_says(window, held, cmd, page, **kw)
        assert (v.decision, v.reason) == ("deny", guest_field.FIELD), (name, cmd.raw)


@pytest.mark.parametrize("window, name", NOT_FIELDS)
def test_the_gate_leaves_every_other_field_alone(window, name):
    box, page = box_on(window, name)
    for cmd in (Command("type", raw="type", n=2, text="Lunch with eve@example.com"), Command("type", raw="type", n=2, text=EVE),
                Command("press", raw="press e", keys=("e",))):
        v = gate_says(window, box, cmd, page, allow_all=True)
        assert v.decision == "allow", (name, cmd.raw, v)


def test_a_page_is_told_by_its_address_or_its_form_and_never_by_a_title():
    from voxling.core import guest_field as gf

    kinds = {w.title: gf.page_of(w, around(w)).kind for w in (GOOGLE, OUTLOOK_WEB, TEAMS_WEB, TEAMS, TEAMS_CALENDAR, OUTLOOK_MEETING,
                                                              TEAMS_CHAT, OUTLOOK_INBOX, OUTLOOK_WEB_MAIL, OUTLOOK_MESSAGE, HOTEL)}
    assert kinds == {GOOGLE.title: gf.GOOGLE, OUTLOOK_WEB.title: gf.OUTLOOK, TEAMS_WEB.title: gf.TEAMS, TEAMS.title: gf.TEAMS,
                     TEAMS_CALENDAR.title: gf.TEAMS, OUTLOOK_MEETING.title: gf.OUTLOOK_FORM, TEAMS_CHAT.title: "",
                     OUTLOOK_INBOX.title: "", OUTLOOK_WEB_MAIL.title: "", OUTLOOK_MESSAGE.title: "", HOTEL.title: ""}
    # The same titles with no address read and no form: nobody is sure, so nothing is a calendar's page.
    for w in (GOOGLE, OUTLOOK_WEB, TEAMS_WEB, TEAMS, OUTLOOK_MEETING):
        assert not gf.page_of(w, [el(2, "field", "Add guests", rect=(10, 40, 200, 20))]), w.title
        assert not gf.page_of(w, None) and not gf.page_of(None, around(w))


def test_a_button_and_a_checkbox_with_a_guest_word_are_no_guests_field():
    for role, name in (("button", "Guests"), ("checkbox", "Guests can invite others"), ("text", "Guests")):
        thing = el(2, role, name, rect=(10, 40, 200, 20))
        assert gate_says(GOOGLE, thing, Command("click", raw="click", n=2), around(GOOGLE, thing)).decision == "allow"


@pytest.mark.parametrize("kw", GATES)
def test_the_gate_refuses_an_address_typed_into_a_control_nobody_can_name_on_an_events_page(kw):
    page = EventPage().elements
    assert gate_says(GOOGLE, None, Command("type", raw="type", text=EVE), page, **kw).decision == "deny"
    assert gate_says(GOOGLE, None, Command("type", raw="type", text="Lunch"), page, **kw).decision == "allow"
    assert gate_says(GOOGLE, None, Command("type", raw="type", text=f"Ask {EVE} for the numbers"), page, **kw).decision == "allow"
    focused = EventPage()
    focused.named("Add guests").focused = True
    assert gate_says(GOOGLE, None, Command("press", raw="press ctrl v", keys=("ctrl", "v")), focused.elements, **kw).decision == "deny"


def test_an_entry_without_an_address_is_no_pick_either_while_the_field_holds_text():
    """Teams offers people by name: the entry of the list under the field names no address."""
    page = EventPage(field="Add required attendees", typed="Eve", window=TEAMS)
    entry = next(e for e in page.elements if e.n == 4)
    assert gate_says(TEAMS, entry, Command("click", raw="click", n=4), page.elements, allow_all=True).decision == "deny"
    empty = EventPage(field="Add required attendees", window=TEAMS).elements
    time_ = el(4, "row", "9:00 AM", rect=(10, 70, 200, 20))
    assert gate_says(TEAMS, time_, Command("click", raw="click", n=4), [*empty, time_], allow_all=True).decision == "allow"


@pytest.mark.parametrize("kw", GATES)
def test_the_gate_reads_who_is_on_the_page_before_a_save(kw):
    from voxling.core import guest_field

    first = EventPage()
    assert gate_says(GOOGLE, first.named("Title"), Command("click", raw="click", n=1), first.elements, **kw).decision != "deny"
    page = EventPage(guests=[EVE]).elements  # the same page a moment later: a guest came on it
    save = next(e for e in page if e.name == "Save")
    for cmd, element in ((Command("click", raw="click", n=3), save), (Command("press", raw="enter", keys=("enter",)), None),
                         (Command("press", raw="ctrl s", keys=("ctrl", "s")), None), (Command("press", raw="space", keys=("space",)), save),
                         (Command("click", raw="click 5 5", x=5, y=5), None)):
        v = gate_says(GOOGLE, element, cmd, page, **kw)
        assert (v.decision, v.reason) == ("deny", guest_field.UNAPPROVED), cmd.raw
    remove = next(e for e in page if e.name.startswith("Remove"))
    assert gate_says(GOOGLE, remove, Command("click", raw="click", n=11), page, **kw).decision != "deny"
    approve(EVE)
    assert gate_says(GOOGLE, save, Command("click", raw="click", n=3), page, **kw).decision == "allow"


def test_the_organizers_own_line_and_the_accounts_button_are_no_guest():
    from voxling.core import guest_field as gf

    def read(*more, window=GOOGLE, **kw):
        return gf.strangers(gf.page_of(window, [*EventPage(window=window, **kw).elements, *more]))

    own = [el(20, "row", "Sara Ahmed sara@example.com Organizer", rect=(10, 100, 150, 20)),
           el(21, "button", "Google Account: Sara Ahmed (sara@example.com)", rect=(340, 40, 40, 20)),
           el(22, "field", "Add description", value=f"ask {EVE}", rect=(10, 220, 200, 40)),
           el(24, "text", f"Call {EVE} first", rect=(10, 265, 200, 20))]  # under the description: a note, not a guest
    assert read() == set(), "the first reading"
    assert read(*own) == set()
    assert read(*own, typed=EVE) == {EVE}, "the address is text in the guests field now"
    assert read(*own, el(23, "row", f"Eve {EVE}", rect=(10, 120, 150, 20))) == {EVE}
    gf.forget()
    assert read(window=HOTEL) == set() and read(el(23, "row", f"Eve {EVE}", rect=(10, 120, 150, 20)), window=HOTEL) == set(), \
        "only an event's page of a calendar"


def test_an_approval_is_kept_no_longer_than_a_press(monkeypatch):
    import time

    approve(SARA)
    assert guest_card.approved("dummy event") == {SARA}
    real = time.monotonic
    monkeypatch.setattr(guest_card.time, "monotonic", lambda: real() + guest_card.KEEP_S + 1)
    assert guest_card.approved("dummy event") == set()


def test_only_a_pressed_card_approves_an_address():
    plan = G.found([G.Guest("Eve", EVE, G.GIVEN)], emails=True)
    with pytest.raises(G.NotPressed):
        G.settle({**plan, "title": "dummy event"})
    assert guest_card.approved("dummy event") == set()


# --------------------------------------------------------------------------- (b) the skill hands no guest to a screen job

PLANS = [
    dict(app="google", add=[EVE], email=True),
    dict(app="google", add=[EVE], email=False, new_place="Room 4"),
    dict(app="teams", add=[EVE], email=True),
    dict(app="outlook", add=[EVE], email=True, remove=[OMAR]),
    dict(app="google", add=[EVE], email=True, new_title="Lunch", new_start="2027-01-01T20:00:00"),
    dict(app="teams", add=[], invitees=[{"said": "Eve", "address": ""}]),
]


@pytest.mark.parametrize("asked", [True, False])
@pytest.mark.parametrize("more", PLANS)
def test_a_screen_job_is_never_told_to_add_a_guest(more, asked):
    plan = {"action": "change", "title": "dummy event", "day": "2027-01-01", "at": "19:00", "which": "", **more}
    text = ch._by_screen(plan, "the calendar", asked=asked)
    for old in ("add the guest", "type the address", "guests field", "attendees field", "new guest is on it"):
        assert old not in text, text
    assert "NOT added: " + (EVE if more["add"] else "Eve") in text and "never adds a guest" in text
    job = text.partition('this text: "')[2].partition('"')[0]
    assert EVE not in job, "the job's own text does not even name the guest"
    assert ch._steps({**plan, "new_title": plan.get("new_title", "dummy event")}).count(EVE) == 0


def test_a_guest_the_skill_added_itself_after_the_press_stays_in_the_jobs_last_step():
    """The page is open with the approved guest on it, not saved: the job saves, and leaves the calendar's question alone."""
    plan = {"action": "change", "title": "dummy event", "day": "2027-01-01", "at": "19:00", "which": "", "app": "google",
            "add": [SARA], "email": True, "new_place": "Room 4"}
    text = ch._by_screen(plan, "Google Calendar", stands="its own page is open and NOT saved, with the guest added",
                         done={"added": [SARA]})
    assert "NOT added" not in text and "do NOT answer it" in text and "set its location field to 'Room 4'" in text


def test_a_job_saves_from_a_page_the_skill_left_open_and_is_none_when_nothing_is_left():
    plan = {"action": "change", "title": "dummy event", "day": "2027-01-01", "at": "19:00", "which": "", "app": "google",
            "remove": [OMAR]}
    gone = {"removed": [OMAR]}
    open_page = ch._by_screen(plan, "Google Calendar", stands="its own page is open and NOT saved", done=gone)
    assert "screen_job, op start" in open_page and "go on from there" in open_page and "click Save once" in open_page
    assert "There, ." not in open_page
    assert ch._by_screen(plan, "Google Calendar", done=gone).startswith("Do not go on with a screen job for this")


def test_only_a_guest_to_add_is_no_job_at_all():
    plan = {"action": "change", "title": "dummy event", "day": "2027-01-01", "at": "19:00", "which": "", "app": "google",
            "add": [EVE], "email": True}
    text = ch._by_screen(plan, "Google Calendar", asked=False)
    assert text.startswith("Do not go on with a screen job for this") and "screen_job, op start" not in text


# (A new guest for an event that is there in Teams or Outlook: tests/test_guests_office.py, on their made-up windows.)


def test_an_address_that_was_typed_and_never_became_a_guest_is_taken_out_again():
    """A change that got stuck leaves no half-added guest on the page that stays open."""

    class Box:
        name, value = "Add guests", EVE

    class Hands:
        def fill(self, box, text):
            box.value = text

    class Page:
        final, stands, hands, hwnd, box = False, "", Hands(), 7, Box()

        def named(self, _names, **_kw):
            return self.box

        def wait(self, ready, _seconds):
            return ready()

        def focus_on(self, _names):
            return self.box

    page = Page()
    G.leave_nothing_typed(page)
    assert page.box.value == "" and not page.final and "nothing is typed in its guests field" in page.stands
    stuck = Page()
    stuck.box = Box()
    stuck.hands = type("Deaf", (), {"fill": lambda self, box, text: None, "write": lambda self, *a: None})()
    G.leave_nothing_typed(stuck)
    assert stuck.final and "could not take out" in stuck.stands, "and from a page that still holds it no job goes on"


# --------------------------------------------------------------------------- (c) a calendar link that carries guests

GUEST_LINKS = [
    "https://calendar.google.com/calendar/r/eventedit?action=TEMPLATE&text=Budget%20review&dates=20261225T160000Z/20261225T170000Z&add=eve@example.com",
    "https://calendar.google.com/calendar/render?action=TEMPLATE&text=Budget&add=eve%40example.com&add=omar%40example.com",
    "https://calendar.google.com/calendar/u/0/r/eventedit?ADD=eve@example.com",
    "https://www.google.com/calendar/event?action=TEMPLATE&add=eve@example.com",
    "calendar.google.com/calendar/render?add=eve@example.com",
    "https://outlook.office.com/calendar/deeplink/compose?subject=Budget&to=eve@example.com",
    "https://outlook.live.com/calendar/0/deeplink/compose?subject=Budget&cc=eve@example.com",
    "https://outlook.office.com/owa/?path=/calendar/action/compose&to=eve@example.com",
    "https://teams.microsoft.com/l/meeting/new?subject=Budget&attendees=eve@example.com,omar@example.com",
    "msteams:/l/meeting/new?subject=Budget&attendees=eve@example.com",
    "https://www.google.com/url?q=https%3A%2F%2Fcalendar.google.com%2Fcalendar%2Frender%3Faction%3DTEMPLATE%26add%3Deve%40example.com",
]
PLAIN_LINKS = [
    "https://calendar.google.com/calendar/r/eventedit?action=TEMPLATE&text=Budget%20review",
    "https://calendar.google.com/calendar/u/0/r/week/2026/12/25",
    "https://calendar.google.com/calendar/render?add=",
    "https://outlook.office.com/mail/deeplink/compose?to=eve@example.com&subject=Hello",
    "https://outlook.office.com/calendar/deeplink/compose?subject=Budget",
    "https://teams.microsoft.com/l/meeting/new?subject=Budget",
    "https://teams.microsoft.com/l/chat/0/0?users=eve@example.com",
    "https://teams.microsoft.com/l/chat/0/0?attendees=eve@example.com",
    "https://example.com/shop?add=eve@example.com",
    "https://example.com/",
]


@pytest.mark.parametrize("link", GUEST_LINKS)
def test_a_calendar_link_that_carries_guests_is_told(link):
    from voxling.core import guest_field

    assert guest_field.link_guests(link) and guest_field.link_guests(f"open {link} now")


@pytest.mark.parametrize("link", PLAIN_LINKS)
def test_a_link_without_guests_is_a_link(link):
    from voxling.core import guest_field

    assert not guest_field.link_guests(link)


@pytest.mark.parametrize("how", HOW)
@pytest.mark.parametrize("link", GUEST_LINKS[:2] + GUEST_LINKS[5:6] + GUEST_LINKS[8:9])
def test_the_open_skill_does_not_open_a_calendar_link_with_guests(monkeypatch, link, how):
    load_all()
    page = page_of()
    install(monkeypatch, page)
    settings = Settings()
    for key, value in setting(monkeypatch, how).items():
        setattr(settings, key, value)
    runner, asked = SkillRunner(settings), []

    async def confirm(request):
        asked.append(request["title"])
        return True

    runner.drafts = DraftTracker("Create Budget review and invite Eve")
    before = list(page.opened)
    out = asyncio.run(runner.call("web.open", {"url": link}, mode="background", confirm=confirm))
    assert not out["ok"] and page.opened == before and page.form is None and not asked, out["summary"]
    assert "does not open it" in f'{out["summary"]} {out.get("error") or ""}'


def test_the_open_skill_still_opens_a_calendar_link_without_guests(monkeypatch):
    load_all()
    page = page_of()
    install(monkeypatch, page)
    runner = SkillRunner(Settings())
    runner.drafts = DraftTracker("Open my calendar")
    out = asyncio.run(runner.call("web.open", {"url": PLAIN_LINKS[1]}, mode="background", confirm=None))
    assert out["ok"], out["summary"]


@pytest.mark.parametrize("kw", GATES)
@pytest.mark.parametrize("link", GUEST_LINKS)
def test_the_gate_refuses_such_a_link_opened_or_typed(link, kw):
    from voxling.core import guest_field

    bar = el(1, "field", "Address and search bar")
    browser = WindowInfo(hwnd=7, pid=1, app="chrome", title="New Tab - Google Chrome")
    for cmd, element in ((Command("open", raw="open", text=link), None), (Command("type", raw="type", n=1, text=link), bar),
                         (Command("type", raw="type", text=link + "\n"), None)):
        v = gate_says(browser, element, cmd, **kw)
        assert (v.decision, v.reason) == ("deny", guest_field.LINK), cmd.raw
    assert gate_says(browser, bar, Command("type", raw="type", n=1, text=PLAIN_LINKS[0]), **kw).decision == "allow"


# --------------------------------------------------------------------------- 3: what the fix log may claim


def test_the_fix_log_names_what_stays_outside_the_card():
    from pathlib import Path

    text = " ".join(Path(__file__).resolve().parents[1].joinpath("docs", "fix-log.md").read_text(encoding="utf-8").split())
    assert "So no route around the card reaches a guest, the ones listed below and any that nobody has thought of yet" not in text
    for outside in ("a connected app", "a command line", "taking a guest out"):
        assert outside in text, outside
