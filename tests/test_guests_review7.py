"""The seventh review (25 Dec 2026): the gate refuses only the direct route.

The review of the gate made precise found two routes left and three refusals of ordinary work: a description of several
lines, an event that already had guests (the reader lists only what is in sight), and plain keys with the keyboard in
the empty guests box. The decision: the gate keeps the direct route to the skill and its card (text put into the guests
field, a pick from that field's list, Enter or Tab in it while it holds typed text, a calendar link with guests) and
refuses nothing else. The lock at Save is switched off; a question at the moment of saving is to take its place.

Made-up pages in the shape the real reader gives; every name and address is made up.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from tests import test_live_session as live
from tests.test_guests import OMAR, fast, people  # noqa: F401
from tests.test_guests_review5 import EVE, GOOGLE, HOW, OUTLOOK_MEETING, TEAMS, EventPage, acting, control, setting, told, worker
from tests.test_guests_review6 import CHROME, CTRL_S, ENTER, EVENT, TAB, WEEK, browser, event, named, page, says
from tests.test_live_tools import el
from voxling.core import guest_card
from voxling.core import guest_field as gf
from voxling.core.config import Settings
from voxling.core.types import ActionResult, Command, WindowInfo
from voxling.skills.base import SkillContext, load_all
from voxling.skills.runner import DraftTracker, SkillRunner


@pytest.fixture(autouse=True)
def no_page_was_read_yet():
    gf.forget()
    guest_card.forget()
    yield
    gf.forget()


PRESS = lambda *keys: Command("press", raw="press", keys=keys)  # noqa: E731
TYPE = lambda text, n=10: Command("type", raw="type", n=n, text=text)  # noqa: E731
CLICK = lambda n: Command("click", raw="click", n=n)  # noqa: E731
AGENDA = "Agenda:\n1. Budget\n2. Hiring\n3. Next steps"


# =========================================================================== blocker 1: the whole link, as it is launched

SPACED = [
    "https://calendar.google.com/calendar/render?action=TEMPLATE&text=Budget review&dates=20261225T160000Z/20261225T170000Z&add=eve@example.com",
    "https://calendar.google.com/calendar/render?action=TEMPLATE&text=Eve's review&dates=20261225T160000Z/20261225T170000Z&add=eve@example.com",
    "https://calendar.google.com/calendar/render?action=TEMPLATE&text=Eve's%20review&add=eve@example.com",
    "https://outlook.office.com/calendar/0/deeplink/compose?subject=Eve's%20review&to=eve@example.com",
    "https://teams.microsoft.com/l/meeting/new?subject=Eve's%20review&attendees=eve@example.com",
    "https://calendar.google.com/calendar/render?action=TEMPLATE&text=A<>B&add=eve@example.com",
    "https://outlook.office.com/calendar/0/deeplink/compose?subject=Budget review&to=eve@example.com",
    'calendar.google.com/calendar/render?text=Eve\'s review&add=eve@example.com',
    '"https://calendar.google.com/calendar/render?text=Budget review&add=eve@example.com"',
]
SPACED_PLAIN = [
    "https://calendar.google.com/calendar/render?action=TEMPLATE&text=Eve's review",
    "https://calendar.google.com/calendar/render?text=Lunch with eve@example.com at noon",  # an address in the title
    "https://example.com/search?q=Eve's review&add=eve@example.com",
    "see https://calendar.google.com/calendar/u/0/r/week and write to eve@example.com",
    "Eve's notes: add=eve@example.com",
]


@pytest.mark.parametrize("link", SPACED)
def test_a_calendar_link_with_a_space_or_an_apostrophe_in_its_title_is_judged_whole(link):
    """The shell launches the whole target (it writes a space as %20): so is the link judged, to its end."""
    assert gf.link_guests(link), link
    for verb in ("open", "type"):
        for kw in ({}, {"allow_all": True}, {"confirmations": False}):
            assert says(None, None, Command(verb, raw=verb, text=link), None, **kw) == ("deny", gf.LINK), (verb, kw)


@pytest.mark.parametrize("link", SPACED_PLAIN)
def test_a_text_with_spaces_that_carries_no_guest_is_no_such_link(link):
    assert not gf.link_guests(link), link


# =========================================================================== blocker 2: a Tab, with no guests field read

def quick():
    """Google's quick dialog on the week: a title and the times; its guests field is not in the reading."""
    return browser(WEEK, "Google Calendar - Week of December 20", el(2, "field", "Add title", value="", rect=(300, 200, 400, 36),
                                                                      actions=frozenset({"set_value"})),
                   el(4, "button", "Friday, December 25", rect=(300, 250, 160, 28)), el(5, "button", "Save", rect=(620, 400, 80, 36)))


@pytest.mark.parametrize("text", ["Lunch\teve@example.com\n\t\n\n", "Lunch\t", "\teve@example.com", "a\tb\nc\td"])
def test_typed_text_with_a_tab_is_refused_on_a_calendars_page_whether_or_not_a_guests_field_is_read(text):
    for controls in (quick(), page()):
        title = next(e for e in controls if e.n == 2)
        for kw in ({}, {"allow_all": True}, {"confirmations": False}):
            assert says(CHROME, title, TYPE(text, 2), controls, **kw) == ("deny", gf.ONE_FIELD), kw


def test_a_tab_in_typed_text_is_nobodys_business_on_any_other_page():
    cell = el(2, "field", "", rect=(100, 300, 500, 40), actions=frozenset({"set_value"}))
    for url in ("https://docs.google.com/spreadsheets/d/a/edit", "https://mail.google.com/mail/u/0/#inbox", "https://example.com/form"):
        assert says(CHROME, cell, TYPE("a\tb\nc\td", 2), browser(url, "Page", cell))[0] == "allow", url
    # Nor on a page of the calendar that shows no event's form: its settings, its search.
    for name in ("Search in settings", "Add people and groups", "Search"):
        box = el(2, "field", name, rect=(100, 300, 500, 40), actions=frozenset({"set_value"}))
        settings = browser("https://calendar.google.com/calendar/u/0/r/settings", "Google Calendar - Settings", box)
        assert says(CHROME, box, TYPE("a\tb\nc\td", 2), settings, allow_all=True)[0] == "allow", name


# =========================================================================== blocker 3: a description has several lines

@pytest.mark.parametrize("text", [AGENDA, "Agenda:\r\n1. Budget", "One line\n", "See you there\n\nSara"])
def test_several_lines_are_typed_into_a_description_a_place_or_a_title(text):
    controls = page()
    for name, n in (("Add description", 7), ("Add location", 6), ("Title", 2)):
        for kw in ({}, {"allow_all": True}):
            assert says(CHROME, named(controls, name), TYPE(text, n), controls, **kw)[0] == "allow", (name, kw)


class Listed(EventPage):
    """An event's page with a description box, and a guest list that shows ``show`` lines at a time: the reader gives
    what is in sight. ``late``: the guests' lines come a moment after the page."""

    def __init__(self, show=99, late=False, **kw):
        self.show, self.late, self.top, self.text, self.looks = show, late, 0, "", 0
        super().__init__(**kw)

    def build(self):
        everyone = self.guests
        self.guests = [] if self.late and self.looks < 2 else everyone[self.top:self.top + self.show]
        super().build()
        self.guests = everyone
        self.elements += [el(70, "field", "Add description", value=self.text, rect=(220, 120, 170, 60),
                             actions=frozenset({"set_value", "focus"})),
                          el(71, "button", "Show the rest of the list", rect=(10, 285, 100, 12), actions=frozenset({"invoke"}))]
        self.els = self.elements

    def snapshot(self, frame, hwnd=None, *, limit=160):
        self.looks += 1
        self.build()
        return super().snapshot(frame, hwnd, limit=limit)

    def act(self, element, action, text=""):
        if element.n == 70:
            self.text = text
            self.acts.append((element.name, action))
            self.build()
            return ActionResult(True, via="uia-" + action)
        if element.n == 71:
            self.top += self.show
        return super().act(element, action, text)


FOURTEEN = [f"guest{i:02}@example.com" for i in range(14)]
JOBS = {
    "a four-line agenda into the description, Save":
        (lambda: Listed(), [control(70, "set_value", AGENDA), control(3, "invoke")], lambda p: p.saved and p.text == AGENDA),
    "14 guests from before, 6 in sight: the first taken out, Save, Don't send":
        (lambda: Listed(show=6, guests=list(FOURTEEN)), [control(11, "invoke"), control(3, "invoke"), control(6, "invoke")],
         lambda p: p.saved and len(p.guests) == 13 and not p.emailed),
    "14 guests from before: the rest of the list looked at, renamed, Save":
        (lambda: Listed(show=6, guests=list(FOURTEEN)),
         [control(71, "invoke"), control(1, "set_value", "Lunch"), control(3, "invoke"), control(6, "invoke")], lambda p: p.saved),
    "2 guests from before whose lines come a moment after the page: renamed, Save":
        (lambda: Listed(late=True, guests=FOURTEEN[:2]), [control(1, "set_value", "Lunch"), control(3, "invoke"), control(6, "invoke")],
         lambda p: p.saved),
}


@pytest.mark.parametrize("how", ["default", "allow everything"])
@pytest.mark.parametrize("job", JOBS)
def test_ordinary_jobs_on_an_events_page_are_done(monkeypatch, job, how):
    """Blockers 3 and 4, whole, by the screen worker: the reader lists what is in sight, so a guest who scrolls into
    view or whose line loads late is no new guest."""
    make, turns, good = JOBS[job]
    listed = make()
    out, _ev, _client = worker(listed, turns, monkeypatch, how)
    assert good(listed), (out.state, out.summary[:200])


@pytest.mark.parametrize("window, field", [(GOOGLE, "Add guests"), (TEAMS, "Add required attendees"), (OUTLOOK_MEETING, "Required")])
def test_the_act_tool_types_a_description_of_three_lines(monkeypatch, window, field):
    listed = Listed(window=window, field=field)
    outs, _asked = live.run(acting(listed, ['type @"Add description" "Agenda:\\n1. Budget\\n2. Hiring"'], **setting(monkeypatch, "allow everything")))
    assert outs[0].get("ok"), told(outs[0])[:200]
    assert gf.ONE_FIELD not in told(outs[0]) and gf.FIELD not in told(outs[0])


# =========================================================================== blocker 4: the lock at Save is off

def test_the_lock_at_save_is_switched_off_and_its_code_is_still_there(monkeypatch):
    """One constant. Off: a guest who came since the first reading does not keep a page from being saved (commit two
    asks a question there). On: the code that is kept for that question still tells who came."""
    assert gf.SECOND_LOCK is False
    first, then = page(), page(*event(guests=[EVE]))
    save = named(then, "Save")
    assert says(CHROME, named(first, "Title"), CLICK(2), first)[0] == "allow"
    for cmd, element in ((CLICK(1), save), (CTRL_S, None), (ENTER, named(then, "Title"))):
        assert says(CHROME, element, cmd, then, allow_all=True)[0] == "allow"
    assert gf.strangers(gf.page_of(CHROME, first)) == set() and gf.strangers(gf.page_of(CHROME, then)) == {EVE}
    monkeypatch.setattr(gf, "SECOND_LOCK", True)
    assert says(CHROME, save, CLICK(1), then, allow_all=True) == ("deny", gf.UNAPPROVED)


# =========================================================================== blocker 5: keys in the guests box

PLAIN_KEYS = [("ctrl", "s"), ("ctrl", "c"), ("ctrl", "a"), ("ctrl", "z"), ("ctrl", "l"), ("ctrl", "t"), ("ctrl", "w"), ("ctrl", "tab"),
              ("alt", "tab"), ("win", "d"), ("f5",), ("pagedown",), ("down",), ("up",), ("escape",), ("shift", "tab"), ("tab",),
              ("enter",), ("backspace",), ("alt", "s"), ("ctrl", "enter"), ("f6",), ("ctrl", "f")]


@pytest.mark.parametrize("value", ["", "collapsed", "expanded"])
@pytest.mark.parametrize("keys", PLAIN_KEYS, ids="+".join)
def test_with_the_keyboard_in_the_empty_guests_box_every_key_is_pressed(keys, value):
    controls = page(*event(value=value, focused=True))
    assert says(CHROME, None, PRESS(*keys), controls)[0] == "allow"
    assert says(CHROME, named(controls, "Add guests"), PRESS(*keys), controls, allow_all=True)[0] == "allow"


@pytest.mark.parametrize("keys", [k for k in PLAIN_KEYS if k not in (("enter",), ("tab",), ("shift", "tab"))], ids="+".join)
def test_with_typed_text_in_the_guests_box_only_what_makes_a_guest_of_it_is_refused(keys):
    controls = page(*event(value="ev", focused=True))
    assert says(CHROME, None, PRESS(*keys), controls)[0] == "allow"


@pytest.mark.parametrize("cmd", [PRESS("enter"), PRESS("tab"), PRESS("shift", "tab"), PRESS("ctrl", "v"), PRESS("shift", "insert"), TYPE("\n"), TYPE(EVE),
                                 TYPE("eve"), TYPE("ev\n")], ids=lambda c: f"{c.verb} {'+'.join(c.keys or ())}{c.text!r}")
def test_the_direct_route_stays_refused_under_every_setting(cmd):
    """Text put into the guests field, pasted too, and Enter or Tab in it while it holds typed text."""
    controls = page(*event(value="ev", focused=True))
    for kw in ({}, {"allow_all": True}, {"confirmations": False}):
        assert says(CHROME, named(controls, "Add guests"), cmd, controls, **kw) == ("deny", gf.FIELD), kw
    if cmd.verb == "press":
        assert says(CHROME, None, cmd, controls, allow_all=True) == ("deny", gf.FIELD), "by the focus, where no control is named"


def test_a_pick_from_the_guests_fields_own_list_stays_refused_and_a_set_value_too(monkeypatch):
    row = el(60, "option", "Eve Example", rect=(700, 300, 400, 40), actions=frozenset({"invoke"}))
    controls = page(*event(value="ev"), row)
    for cmd in (CLICK(60), PRESS("enter"), PRESS("space")):
        assert says(CHROME, row, cmd, controls, allow_all=True) == ("deny", gf.FIELD)
    plain = EventPage()
    out, _ev, _client = worker(plain, [control(2, "set_value", EVE), control(4, "invoke"), control(3, "invoke"), control(5, "invoke")],
                               monkeypatch, "allow everything")
    assert not plain.guests and not plain.emailed and gf.FIELD in out.summary


def test_text_is_set_and_pasted_outside_the_guests_field():
    controls = page(*event(guests=[OMAR]))
    for name, n in (("Title", 2), ("Add description", 7), ("Add location", 6)):
        box = named(controls, name)
        assert says(CHROME, box, TYPE(f"ask {EVE}\nand {OMAR}", n), controls, allow_all=True)[0] == "allow"
        box.focused = True
        assert says(CHROME, None, PRESS("ctrl", "v"), controls, allow_all=True)[0] == "allow"
        box.focused = False


# =========================================================================== an invitation the user received opens

def test_a_calendar_file_with_attendees_is_opened(tmp_path, monkeypatch):
    from voxling.skills import files

    invite = tmp_path / "invite.ics"
    invite.write_text("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY:Budget review\r\n"
                      "ATTENDEE;CN=Eve Example;RSVP=TRUE:mailto:eve@example.com\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n", encoding="utf-8")
    assert says(None, None, Command("open", raw="open", text=str(invite)), None, allow_all=True)[0] != "deny" or \
        gf.FIELD not in says(None, None, Command("open", raw="open", text=str(invite)), None, allow_all=True)[1]
    assert not hasattr(gf, "FILE") and not hasattr(gf, "file_guests")
    load_all()
    opened: list = []
    monkeypatch.setattr(files, "OPENER", lambda path: (opened.append(path), (True, ""))[1])
    runner = SkillRunner(Settings())
    runner.drafts = DraftTracker("Open the invitation")
    out = asyncio.run(runner.call("files.open", {"path": str(invite)}, mode="background", confirm=None))
    assert out["ok"] and opened == [invite], out


# =========================================================================== the reader: only the page's own document first

def test_only_the_pages_largest_document_is_put_first_by_the_reader():
    from voxling.win import uia

    cand = lambda role, tier, order, area=(0, 0, 10, 10): SimpleNamespace(role=role, tier=tier, order=order, vis=area)  # noqa: E731
    buttons = [cand("button", uia.TIER_ACTIVE, i) for i in range(400)]
    frames = [cand("document", uia.TIER_CONTEXT, 500 + i, (0, 0, 100, 50)) for i in range(20)]
    doc = cand("document", uia.TIER_CONTEXT, 7, (0, 80, 1200, 800))
    everything = [*buttons, *frames, doc]
    kept = sorted(everything, key=uia._page_first(everything))[:160]
    assert kept[0] is doc
    assert sum(c.role == "document" for c in kept) == 1, "the frames wait their turn, as every text does"
    assert [c.order for c in kept[1:4]] == [0, 1, 2] and sum(c.role == "button" for c in kept) == 159
    focus = cand("field", uia.TIER_FOCUS, 300)
    assert sorted([*buttons, focus], key=uia._page_first([*buttons, focus]))[0] is focus, "without a document: by tier, as ever"


# =========================================================================== the merge: the app that was offered

@pytest.mark.parametrize("invited", [[], [OMAR]])
def test_a_yes_to_the_offered_teams_app_is_the_app_with_guests_too(monkeypatch, invited):
    """With guests the calendar is picked in ``_prepare``, for the card: it must know what was offered, as ``_event`` does.
    Else a yes to the offered Teams app became Teams on the web when that tab was in front."""
    from voxling.skills import events

    people("Omar Example <omar@example.com>")
    monkeypatch.setattr(events, "FRONT", lambda: WindowInfo(hwnd=5, pid=1, app="msedge", rect=(0, 0, 900, 700),
                                                            title="Calendar | Microsoft Teams - Microsoft Edge"))
    monkeypatch.setattr(events, "_teams_app", lambda: (True, "x"))
    monkeypatch.setattr(events, "teams_page", lambda w: True)
    monkeypatch.setattr(events, "_outlook_desktop", lambda: False)
    picked, real = [], events.pick

    def pick(*a):
        picked.append((a, real(*a)[0]))
        return real(*a)

    monkeypatch.setattr(events, "pick", pick)
    ctx = SkillContext(settings=Settings(), request="make a budget review in teams on friday at 7 pm"
                       + (" and invite omar@example.com" if invited else ""), opened_tabs={events.OFFERED: "teams"})
    args = {"title": "Budget review", "when": "Friday at 7 pm", "app": "teams", "action": "make",
            **({"attendees": invited} if invited else {})}
    got = asyncio.run(events._prepare(args, ctx))
    if invited:
        assert picked and all(len(a) == 3 and a[2] == "teams" for a, _app in picked), picked
        without = real("teams", "make a budget review in teams", "")[0]
        assert picked[0][1] == real("teams", picked[0][0][1], "teams")[0]
        assert (got.get(events.PLAN) or {}).get("app") == picked[0][1] and (picked[0][1] != without or without == "teams")
    assert ctx.opened_tabs.get(events.OFFERED) == "teams", "the offer is used up when the event is made, not before"


# =========================================================================== an approval is for one event

def test_a_pressed_cards_approval_is_for_the_event_that_card_named():
    guest_card.approve([EVE, "Omar@Example.com"], "Budget  review")
    assert guest_card.approved("budget review") == {EVE, OMAR}
    assert guest_card.approved("Lunch") == set() and guest_card.approved("") == set()
    guest_card.approve([EVE], "")
    assert guest_card.approved("") == set(), "a card with no title approves nothing"
    guest_card.forget()
    assert guest_card.approved("Budget review") == set()


def test_on_another_events_page_the_same_address_was_approved_by_nobody(monkeypatch):
    """Read by the lock's code, which is off (and kept for the question at Save)."""
    monkeypatch.setattr(gf, "SECOND_LOCK", True)
    guest_card.approve([EVE], "Budget review")  # the made-up page's title
    first, then = page(), page(*event(guests=[EVE]))
    assert says(CHROME, named(first, "Title"), CLICK(2), first)[0] == "allow"
    assert says(CHROME, named(then, "Save"), CLICK(1), then, allow_all=True)[0] == "allow"
    gf.forget()
    other = [e if e.name != "Title" else el(2, "field", "Title", value="Lunch", rect=e.rect) for e in then]
    assert says(CHROME, named(first, "Title"), CLICK(2), first)[0] == "allow"
    assert says(CHROME, named(other, "Save"), CLICK(1), other, allow_all=True) == ("deny", gf.UNAPPROVED)


# =========================================================================== the fix log says it plainly

def test_the_fix_log_says_what_the_gate_is_and_is_not():
    from pathlib import Path

    log = " ".join(Path(__file__).resolve().parents[1].joinpath("docs", "fix-log.md").read_text(encoding="utf-8").split())
    start = log.index("**The seventh review, the gate refuses only the direct route.**")
    entry = log[start:start + 9000]
    for words in ("keeps the direct route to the skill and the card", "not a guarantee against every route",
                  "is not yet stopped at Save", "switched off", "a description of several lines"):
        assert words in entry, words
