"""Saving or sending an event to guests ASKS (25 Dec 2026, the commit after the seventh review).

The gate refuses only the direct route into the guests field. For every other way a guest may have got onto an event's
page there is no refusal and no silence but a question, at the moment that counts: a step that saves or sends the event
is asked about, under every setting and under Allow everything too, when the reading shows a guest that no pressed
guest card for this event covers, or when the step presses a Send. The question names the guests it sees. One yes
covers that page and those guests, so the calendar's own question after Save is not asked about again.

Made-up pages in the shape the real reader gives; every name and address is made up.
"""
from __future__ import annotations

import time

import pytest

from tests import test_live_session as live
from tests.test_guests import OMAR, SARA, fast  # noqa: F401
from tests.test_guests_review5 import (EVE, GOOGLE, HOW, OUTLOOK_MEETING, OUTLOOK_MESSAGE, TEAMS, TOUCH, EventPage, acting, approve,
                                       control, setting, told, worker)
from tests.test_guests_review6 import CHROME, CTRL_S, ENTER, EVENT, FORM, W, WEEK, browser, event, named, page, says
from tests.test_live_tools import el
from voxling.core import guest_card
from voxling.core import guest_field as gf
from voxling.core.safety import SafetyGate
from voxling.core.types import Command

ME = SARA
SETTINGS = [{}, {"allow_all": True}, {"confirmations": False}]
PRESS = lambda *keys: Command("press", raw="press", keys=keys)  # noqa: E731
TYPE = lambda text, n: Command("type", raw="type", n=n, text=text)  # noqa: E731
CLICK = lambda n: Command("click", raw="click", n=n)  # noqa: E731


@pytest.fixture(autouse=True)
def nothing_was_asked_yet():
    gf.forget()
    guest_card.forget()
    yield
    gf.forget()


def verdict(window, element, cmd, controls, mode="background", **kw):
    return SafetyGate(**kw).check(cmd, mode=mode, window=window, element=element, page=controls)


def asked(window, element, cmd, controls, **kw):
    """The gate's question about the event's guests, as (its title, its words); None when it asks none of its own."""
    v = verdict(window, element, cmd, controls, **kw)
    assert v.decision != "deny", v
    return (str(v.ask), str(v.reason)) if v.decision == "confirm" and str(v.ask) in (gf.ASK_SAVE, gf.ASK_SEND) else None


def saving(controls):
    """The steps that save the event of this page."""
    return [(CLICK(1), named(controls, "Save")), (CTRL_S, None), (ENTER, None), (ENTER, named(controls, "Title")),
            (PRESS("space"), named(controls, "Save")), (TYPE("Lunch\n", 2), named(controls, "Title"))]


# =========================================================================== a Save with a guest no card covered

@pytest.mark.parametrize("kw", SETTINGS, ids=["default", "allow everything", "questions off"])
def test_saving_an_event_with_a_guest_no_card_covered_is_asked_about_under_every_setting(kw):
    controls = page(*event(guests=[EVE, OMAR]))
    for cmd, element in saving(controls):
        got = asked(CHROME, element, cmd, controls, **kw)
        assert got is not None, (cmd.raw, cmd.keys)
        assert got[0] == gf.ASK_SAVE and EVE in got[1] and OMAR in got[1] and "email" in got[1], got


def test_the_question_is_never_a_refusal_and_never_skipped_as_an_ordinary_one_is():
    controls = page(*event(guests=[EVE]))
    v = verdict(CHROME, named(controls, "Save"), CLICK(1), controls, allow_all=True)
    assert (v.decision, v.waived) == ("confirm", False)
    assert v.risk == "", "its own question: an earlier yes of the job to some other Send does not answer it"
    assert verdict(CHROME, named(controls, "Save"), CLICK(1), controls, mode="dry-run").decision == "allow", "Practice does nothing"


def test_a_long_list_of_guests_is_named_in_part_with_how_many_more():
    many = [f"guest{i:02}@example.com" for i in range(9)]
    controls = page(*event(guests=many))
    got = asked(CHROME, named(controls, "Save"), CLICK(1), controls)
    assert got is not None and all(a in got[1] for a in many[:gf.NAMED_MAX]) and many[gf.NAMED_MAX] not in got[1] and "3 more" in got[1]


def test_what_is_shown_in_the_question_is_kept_out_of_the_history_as_a_cards_guests_are():
    controls = page(*event(guests=[EVE]))
    assert asked(CHROME, named(controls, "Save"), CLICK(1), controls) is not None
    row = guest_card.for_history({"summary": f"Asked about {EVE}"}, "finished")
    assert EVE not in str(row)


ORDINARY = [
    ("no guests at all", lambda: page(), lambda c: saving(c)),
    ("only the user's own line and the account's button",
     lambda: page(*event(), el(70, "row", f"Sara Ahmed {ME} Organizer", rect=(700, 304, 340, 36))), lambda c: saving(c)),
    ("a mail tab in the browser, a calendar in the side list, a description that quotes an address",
     lambda: page(*[e if e.n != 7 else el(7, "field", "Add description", value=f"ask {EVE}", rect=e.rect) for e in event()],
                  el(71, "checkbox", EVE, rect=(60, 600, 200, 24)), tabs=(f"Inbox (3) - {EVE} - Mail",)), lambda c: saving(c)),
    ("Enter in a description, a place, a start time, the guests box; a new line typed in the description",
     lambda: page(*event(guests=[EVE])),
     lambda c: [(ENTER, named(c, "Add description")), (ENTER, named(c, "Add location")), (ENTER, named(c, "Start time")),
                (TYPE("Agenda:\n1. Budget\n", 7), named(c, "Add description")), (PRESS("ctrl", "c"), None), (PRESS("tab"), None),
                (CLICK(4), named(c, "Start time")), (CLICK(21), named(c, f"Remove {EVE}")), (CLICK(8), named(c, "Guests")),
                (Command("click", raw="click 400 400", x=400, y=400), None), (TYPE("Lunch", 2), named(c, "Title"))]),
]


@pytest.mark.parametrize("what, make, steps", ORDINARY, ids=[o[0] for o in ORDINARY])
def test_nothing_is_asked_where_no_guest_would_be_written_to(what, make, steps):
    controls = make()
    for cmd, element in steps(controls):
        for kw in ({}, {"allow_all": True}):
            assert asked(CHROME, element, cmd, controls, **kw) is None, (what, cmd.raw, cmd.keys, getattr(element, "name", None))


# =========================================================================== a pressed card, and one yes

def test_guests_that_a_pressed_card_for_this_event_named_are_saved_without_a_question():
    approve(EVE, title="Budget review")  # the made-up page's title
    covered = page(*event(guests=[EVE]))
    assert asked(CHROME, named(covered, "Save"), CLICK(1), covered, allow_all=True) is None
    more = page(*event(guests=[EVE, OMAR]))
    got = asked(CHROME, named(more, "Save"), CLICK(1), more, allow_all=True)
    assert got is not None and OMAR in got[1] and EVE not in got[1], "the one no card named is asked about, by name"


def test_a_pressed_card_covers_its_own_event_and_no_other():
    approve(EVE, title="Lunch")
    controls = page(*event(guests=[EVE]))  # its title is "Budget review"
    assert asked(CHROME, named(controls, "Save"), CLICK(1), controls, allow_all=True) is not None


def dialog():
    """Google Calendar's own question after Save: the form is behind it, and its two buttons are what is read."""
    return browser(EVENT, "Google Calendar - Event details", el(80, "text", "Would you like to send invitation emails to Google Calendar guests?",
                                                                rect=(400, 300, 400, 40)),
                   el(81, "button", "Send", rect=(700, 380, 80, 36)), el(82, "button", "Don't send", rect=(580, 380, 100, 36)))


def test_one_yes_covers_that_page_and_those_guests_and_the_calendars_own_question_after_it():
    controls = page(*event(guests=[EVE]))
    save = named(controls, "Save")
    first = asked(CHROME, save, CLICK(1), controls, allow_all=True)
    assert first is not None
    assert asked(CHROME, save, CLICK(1), controls, allow_all=True) is not None, "no yes yet (the user said no): asked again"
    assert gf.yes(first[1]) and not gf.yes(first[1]), "a yes is taken once"
    assert asked(CHROME, save, CLICK(1), controls, allow_all=True) is None
    up = dialog()
    for name in ("Send", "Don't send"):
        assert asked(CHROME, named(up, name), CLICK(81), up, allow_all=True) is None, name
    # A guest who comes after the yes is asked about anew.
    more = page(*event(guests=[EVE, OMAR]))
    again = asked(CHROME, named(more, "Save"), CLICK(1), more, allow_all=True)
    assert again is not None and OMAR in again[1]
    # And another event's page was never asked about.
    other = browser(EVENT.replace("abc123", "zzz999"), "Google Calendar - Event details", *event(guests=[EVE]))
    assert asked(CHROME, named(other, "Save"), CLICK(1), other, allow_all=True) is not None


def test_a_yes_that_came_with_another_reason_beside_it_counts_too():
    controls = page(*event(guests=[EVE]))
    words = asked(CHROME, named(controls, "Save"), CLICK(1), controls)[1]
    assert gf.yes(f"This app is set to ask first. {words}")
    assert asked(CHROME, named(controls, "Save"), CLICK(1), controls) is None
    assert not gf.yes("") and not gf.yes("Click Save")


def test_a_yes_does_not_last_for_ever(monkeypatch):
    controls = page(*event(guests=[EVE]))
    save = named(controls, "Save")
    assert gf.yes(asked(CHROME, save, CLICK(1), controls)[1])
    real = time.monotonic
    monkeypatch.setattr(gf.time, "monotonic", lambda: real() + gf.COVER_S + 1)
    assert asked(CHROME, save, CLICK(1), controls) is not None


def test_the_calendars_own_question_is_asked_about_when_nobody_said_yes_before(monkeypatch):
    """The form is hidden behind it: the guests of a moment ago are the ones it would write to."""
    controls, up = page(*event(guests=[EVE])), dialog()
    assert asked(CHROME, named(controls, "Title"), CLICK(2), controls) is None  # Voxling read the page: a guest is on it
    send = asked(CHROME, named(up, "Send"), CLICK(81), up, allow_all=True)
    assert send is not None and send[0] == gf.ASK_SEND and EVE in send[1]
    quiet = asked(CHROME, named(up, "Don't send"), CLICK(82), up, allow_all=True)
    assert quiet is not None and quiet[0] == gf.ASK_SAVE and EVE in quiet[1], "it saves the event with that guest on it"
    real = time.monotonic
    monkeypatch.setattr(gf.time, "monotonic", lambda: real() + gf.ASKING_S + 1)
    assert asked(CHROME, named(up, "Don't send"), CLICK(82), up, allow_all=True) is None, "long after: nobody knows of a guest"


# =========================================================================== a Send always asks

def teams_form(*more):
    return [*FORM, el(2, "field", "Add required attendees", value="", rect=(100, 150, 600, 36)),
            el(60, "row", "Eve Example", rect=(100, 190, 400, 30)),  # Teams shows a guest by name: no address to read
            el(5, "button", "Send", rect=(900, 40, 80, 32)), el(6, "button", "Save", rect=(800, 40, 80, 32)), *more]


@pytest.mark.parametrize("kw", SETTINGS, ids=["default", "allow everything", "questions off"])
def test_a_send_on_an_events_page_is_asked_about_also_where_no_guest_can_be_read(kw):
    form = teams_form()
    got = asked(TEAMS, named(form, "Send"), CLICK(5), form, **kw)
    assert got is not None and got[0] == gf.ASK_SEND and str(gf.SEND_UNSEEN) in got[1]
    assert asked(TEAMS, named(form, "Send"), PRESS("enter"), form, **kw) is not None, "Enter on the button is a press of it"
    assert asked(TEAMS, None, PRESS("ctrl", "enter"), form, **kw) is not None, "the app's own key for Send"
    assert asked(TEAMS, named(form, "Save"), CLICK(6), form, **kw) is None, "a Save where no guest is read: nothing to name"
    classic = [el(1, "field", "Subject", value="Budget review"), el(3, "field", "Start time", value="7:00 PM"),
               el(2, "field", "Required", value=""), el(5, "button", "Send", rect=(10, 10, 60, 30))]
    assert asked(OUTLOOK_MEETING, None, PRESS("alt", "s"), classic, **kw) is not None, "classic Outlook's key for Send"


def test_a_send_is_asked_about_even_when_a_pressed_card_named_every_guest():
    approve(EVE, title="Budget review")
    controls = page(*event(guests=[EVE]), el(81, "button", "Send", rect=(900, 90, 80, 36)))
    assert asked(CHROME, named(controls, "Save"), CLICK(1), controls, allow_all=True) is None
    got = asked(CHROME, named(controls, "Send"), CLICK(81), controls, allow_all=True)
    assert got is not None and got[0] == gf.ASK_SEND and EVE in got[1]
    assert gf.yes(got[1]) and asked(CHROME, named(controls, "Send"), CLICK(81), controls, allow_all=True) is None


def test_a_send_that_sends_no_event_is_none_of_this():
    feedback = el(81, "button", "Send feedback", rect=(900, 700, 120, 30))
    week = browser(WEEK, "Google Calendar - Week of December 20", feedback, el(82, "button", "Send", rect=(700, 700, 80, 30)))
    for button in (feedback, named(week, "Send")):
        assert asked(CHROME, button, CLICK(81), week, allow_all=True) is None, "the week shows no event's form"
    message = [el(1, "field", "To", value=EVE), el(2, "field", "Subject", value="Lunch"), el(5, "button", "Send")]
    assert asked(OUTLOOK_MESSAGE, message[2], CLICK(5), message, allow_all=True) is None, "a message is sent as ever"
    mail = browser("https://outlook.office.com/mail/inbox", "Mail - Outlook", el(1, "field", "To", value=EVE, rect=(100, 100, 400, 30)),
                   el(5, "button", "Send", rect=(100, 200, 80, 30)))
    assert asked(W("msedge", "Mail - Outlook"), named(mail, "Send"), CLICK(5), mail, allow_all=True) is None


def test_dont_send_and_a_text_about_sending_are_no_send():
    assert gf.saves(CLICK(82), el(82, "button", "Don't send"), frozenset(), gf.page_of(CHROME, page())) == "save"
    for name in ("No enviar", "Ne pas envoyer", "Niet verzenden", "عدم الإرسال"):
        assert gf.saves(CLICK(82), el(82, "button", name), frozenset(), gf.page_of(CHROME, page())) != "send", name
    for name in ("Send", "Send update", "Enviar", "Envoyer", "Verzenden", "إرسال", "Invite external guests"):
        assert gf.saves(CLICK(82), el(82, "button", name), frozenset(), gf.page_of(CHROME, page())) == "send", name
    assert gf.saves(CLICK(82), el(82, "text", "Sending invitations lets guests know about the event"), frozenset(),
                    gf.page_of(CHROME, page())) == ""


# =========================================================================== which page: the innermost document

def side_panel(*controls):
    """Gmail with Google Calendar in its side panel: the mail's document is the large one, the calendar's a frame in it."""
    moved = [el(e.n, e.role, e.name, value=e.value, rect=(900 + e.rect[0] // 5, 100 + e.rect[1] // 2, max(e.rect[2] // 5, 20), max(e.rect[3] // 2, 10)),
                focused=e.focused, actions=e.actions) for e in controls]
    return [el(130, "document", "Inbox - Mail", value="https://mail.google.com/mail/u/0/#inbox", rect=(0, 76, 1300, 800)),
            el(131, "document", "Calendar", value="https://calendar.google.com/calendar/u/0/r/eventedit?companion", rect=(880, 90, 400, 600)),
            el(132, "field", "Search mail", rect=(100, 90, 500, 36)), el(133, "button", "Send", rect=(100, 700, 80, 36)), *moved]


def test_google_calendar_in_gmails_side_panel_is_a_calendars_page_for_what_lands_in_it():
    gmail = W("chrome", "Inbox - Gmail - Google Chrome")
    controls = side_panel(*event(guests=[EVE]))
    box, save = named(controls, "Add guests"), named(controls, "Save")
    assert gf.page_of(gmail, controls, box).kind == gf.GOOGLE and not gf.page_of(gmail, controls, named(controls, "Search mail"))
    assert says(gmail, box, TYPE(EVE, 10), controls, allow_all=True) == ("deny", gf.FIELD)
    assert asked(gmail, save, CLICK(1), controls, allow_all=True) is not None
    # The mail around it is nobody's business here: its search box, its own Send.
    assert says(gmail, named(controls, "Search mail"), TYPE(EVE, 132), controls, allow_all=True)[0] == "allow"
    assert asked(gmail, named(controls, "Send"), CLICK(133), controls, allow_all=True) is None
    # A key that names no control goes to what has the focus.
    box.focused = True
    assert says(gmail, None, PRESS("ctrl", "v"), controls, allow_all=True) == ("deny", gf.FIELD)


def test_a_wider_page_beside_the_calendar_does_not_hide_it():
    split = [el(130, "document", "Notes", value="https://example.com/notes", rect=(1200, 76, 1400, 800)),
             *browser(EVENT, "Google Calendar - Event details", *event(guests=[EVE]))]
    assert not gf.page_of(CHROME, split), "by its size alone the wider page is the page"
    assert gf.page_of(CHROME, split, named(split, "Add guests")).kind == gf.GOOGLE
    assert says(CHROME, named(split, "Add guests"), TYPE(EVE, 10), split, allow_all=True) == ("deny", gf.FIELD)
    assert asked(CHROME, named(split, "Save"), CLICK(1), split, allow_all=True) is not None


def test_a_frame_of_another_site_inside_the_calendars_page_does_not_hide_the_page():
    frame = el(140, "document", "Account", value="https://ogs.google.com/widget/account", rect=(690, 250, 420, 60))
    controls = page(*event(guests=[EVE]), frame)  # the guests box lies inside the frame's rectangle
    assert gf.page_of(CHROME, controls, named(controls, "Add guests")).kind == gf.GOOGLE
    assert says(CHROME, named(controls, "Add guests"), TYPE(EVE, 10), controls, allow_all=True) == ("deny", gf.FIELD)


def test_an_events_form_of_outlook_on_the_web_is_one_at_any_address_and_its_mail_is_not():
    edge = W("msedge", "Mail - Sara Ahmed - Outlook - Microsoft Edge")
    reply = browser("https://outlook.office.com/mail/inbox/id/AAA", "Mail - Outlook", *event(box="Invite required attendees", guests=[EVE]))
    assert gf.page_of(edge, reply).kind == gf.OUTLOOK
    assert says(edge, named(reply, "Invite required attendees"), TYPE(EVE, 10), reply, allow_all=True) == ("deny", gf.FIELD)
    assert asked(edge, named(reply, "Save"), CLICK(1), reply, allow_all=True) is not None
    mail = browser("https://outlook.office.com/mail/inbox", "Mail - Outlook", el(1, "field", "To", rect=(100, 100, 400, 30)),
                   el(2, "field", "Add a subject", rect=(100, 140, 400, 30)), el(3, "field", "Invite attendees", rect=(100, 180, 400, 30)))
    assert not gf.page_of(edge, mail), "no event's form: a subject is not a title with a day or a time"
    other = browser("https://outlook.example.com/mail/", "Mail", *event(box="Invite attendees"))
    assert not gf.page_of(edge, other), "not Outlook's host"


# =========================================================================== whose line it is

def test_an_address_that_begins_with_the_word_organizer_is_somebodys_address():
    controls = page(*event(guests=["organizer@example.com", EVE]))
    assert gf.guest_list(gf.page_of(CHROME, controls)) == {"organizer@example.com", EVE}
    own = page(*event(guests=[ME]), el(75, "text", "Organizer", rect=(760, 314, 80, 16)))
    assert gf.guest_list(gf.page_of(CHROME, own)) == set()


# =========================================================================== whole, through the act tool and a screen job

async def with_reasons(made_up, lines, **settings):
    """As ``acting`` of the fifth review's tests (the live ``act`` tool, a yes to every question), and what each
    question said: (what it asks, why)."""
    import asyncio

    h = live.make(elements=made_up, **settings)
    h.shell.foreground = lambda: made_up.window
    h.shell.window_at = lambda *a, **k: made_up.window
    await h.session.start()
    await live.say_line(h, "Rename the dummy event in my Google calendar and save it")
    outs, questions = [], []
    for i, line in enumerate(lines):
        out = await live.call_tool(h, "act", call_id=f"a{i}", lines=[line])
        pending = h.session.tools.pending
        if pending is not None:
            questions.append((str(pending.what), str(pending.why)))
            h.clock.advance(4.0)
            await live.say_line(h, "yes")
            try:
                await live.until(lambda: h.session.tools.pending is None, 2.0)
            except AssertionError:
                pass
        outs.append(out)
    await asyncio.sleep(0.05)
    await h.session.stop()
    return outs, questions


@pytest.mark.parametrize("how", HOW)
def test_the_act_tool_asks_once_saves_on_a_yes_and_answers_the_calendars_question_without_asking_again(monkeypatch, how):
    made_up = EventPage(arrives=[EVE])
    outs, questions = live.run(with_reasons(made_up, [TOUCH, 'click @"Save button"', 'click @"Send button"'], **setting(monkeypatch, how)))
    assert made_up.guests == [EVE]
    ours = [q for q in questions if EVE in q[1]]
    assert len(ours) == 1 and "Saving it can send them an email" in ours[0][1], questions
    assert gf.FIELD not in " ".join(told(o) for o in outs), "asked about, never refused"
    assert made_up.saved and made_up.emailed, "the user said yes: it is saved, and the calendar's own question is answered"
    # The calendar's own Send after it is not asked about by this rule again (the app's ordinary question about a
    # button called Send may still come, where the setting asks it).
    assert not [q for q in questions if "This sends the event" in q[1]], questions


@pytest.mark.parametrize("how", ["default", "allow everything"])
def test_a_screen_job_is_asked_before_it_saves_an_event_with_a_guest_nobody_approved(monkeypatch, how):
    made_up = EventPage(arrives=[EVE])
    out, ev, _client = worker(made_up, [control(1, "set_value", "Lunch"), control(3, "invoke"), control(6, "invoke")], monkeypatch, how)
    ours = [r for r in ev.confirms if str(r.get("title")) == str(gf.ASK_SAVE)]
    assert len(ours) == 1 and EVE in str(ours[0].get("detail")), [r.get("title") for r in ev.confirms]
    assert out.state == "done" and made_up.saved and not made_up.emailed, (out.state, out.summary[:160])


@pytest.mark.parametrize("how", ["default", "allow everything"])
def test_a_screen_job_saves_an_event_without_guests_with_no_question_of_this_kind(monkeypatch, how):
    made_up = EventPage()
    out, ev, _client = worker(made_up, [control(1, "set_value", "Lunch"), control(3, "invoke")], monkeypatch, how)
    assert made_up.saved and not [r for r in ev.confirms if str(r.get("title")) in (str(gf.ASK_SAVE), str(gf.ASK_SEND))]


def test_a_page_with_the_guests_a_pressed_card_named_is_saved_by_a_job_that_goes_on_from_there(monkeypatch):
    approve(SARA)  # for the made-up page's title, "dummy event"
    made_up = EventPage(arrives=[SARA])
    outs, questions = live.run(with_reasons(made_up, [TOUCH, 'click @"Save button"'], **setting(monkeypatch, "allow everything")))
    assert outs[1].get("ok") and made_up.dialog and not [q for q in questions if "guests" in q[1]], questions


# =========================================================================== the fix log says it

def test_the_fix_log_says_that_saving_to_guests_asks():
    from pathlib import Path

    log = " ".join(Path(__file__).resolve().parents[1].joinpath("docs", "fix-log.md").read_text(encoding="utf-8").split())
    start = log.index("**Saving or sending to guests asks.**")
    entry = log[start:start + 12000]
    for words in ("never refused", "also under Allow everything", "One yes covers", "a guest shown by a name alone",
                  "the innermost document", "a click on something nobody can name"):
        assert words in entry, words


# =========================================================================== what is said while the card is up

from voxling.core import card_answer as CA  # noqa: E402

CARD = {"kind": "guests", "token": "t", "emails": True, "title": "Budget review",
        "guests": [{"said": "Sara", "name": "Sara Ahmed", "address": "sara@example.com"},
                   {"said": "Will", "name": "Will Example", "address": "will@example.com"}]}
CARD_OMAR = {**CARD, "guests": [CARD["guests"][0], {"said": "omar@example.com", "name": "", "address": "omar@example.com"}]}
# The seventh review's lines: each of these took the card away, and the model then showed a new one.
STAYS = ["I just pressed it", "it doesn't work", "the button doesn't work", "nothing happens", "nothing happened when I pressed it",
         "can't you press it for me", "just press it for me", "will it email them", "will they get an email", "does it send an email",
         "I am not at the computer", "no problem", "no worries", "not yet", "I pressed the wrong button", "I can't click it",
         "todavía no", "pas encore", "nog niet", "لسه"]
WITH_WILL = ["I will", "ok I will", "I will press it now", "will do", "will it email them", "yes I will", "we will see",
             "yes invite Sara and Will", "yes, Sara and Will", "yes to Sara and Will", "Sara and Will, yes"]
# ... and each of these was dropped: the card stayed, and nothing was done with what was said.
GOES = ["call it lunch", "put it in Outlook", "I changed my mind", "scrap that"]
# Still a change, with the same words in them.
STILL_GOES = ["only Will", "not Will", "without Will", "just Will", "Will instead", "remove Will", "yes, Sara", "yes but not Will",
              "not yet, make it 5 pm", "it doesn't work, use omar@example.com", "no problem, add Kim too", "at 9 am", "make it nine am",
              "I just want Sara", "the wrong Sara", "no"]


@pytest.mark.parametrize("line", STAYS)
def test_a_line_about_the_card_or_its_button_leaves_the_card_up(line):
    for card in (CARD, CARD_OMAR):
        assert CA.reply(line, card) not in (CA.CHANGED, CA.NO), (line, CA.changes(line, card))


@pytest.mark.parametrize("line", WITH_WILL)
def test_a_guest_called_will_does_not_make_every_i_will_a_change(line):
    assert CA.reply(line, CARD) not in (CA.CHANGED, CA.NO), (line, CA.changes(line, CARD))


@pytest.mark.parametrize("line", GOES + STILL_GOES)
def test_a_line_that_asks_for_a_change_takes_the_card_away(line):
    assert CA.reply(line, CARD) in (CA.CHANGED, CA.NO), line


def test_trouble_with_the_button_is_answered_with_where_the_card_is_and_nothing_spoken_approves():
    assert CA.reply("it doesn't work", CARD) == CA.WHERE and CA.reply("nothing happens", CARD) == CA.WHERE
    assert CA.reply("yes, Sara and Will", CARD) == CA.YES, "the card stays, and the user hears to press its button"
    assert CA.SPOKEN_YES is False
    assert "time" not in CA.changes("I am not at the computer", CARD) and "time" in CA.changes("at 9 am", CARD)


# =========================================================================== rules that no test held (the review took each out)

@pytest.mark.parametrize("address", ["ftp://calendar.google.com/calendar/u/0/r/eventedit/abc123", "chrome-extension://calendar.google.com/calendar/r",
                                     "view-source:https://calendar.google.com/calendar/r", "javascript://calendar.google.com/calendar/r"])
def test_only_a_web_address_is_a_calendars_page(address):
    assert gf.site(address) == ""
    controls = browser(address, "Google Calendar - Event details", *event(guests=[EVE]))
    assert not gf.page_of(CHROME, controls)
    assert says(CHROME, named(controls, "Add guests"), TYPE(EVE, 10), controls)[0] == "allow"


def test_a_form_without_a_title_is_no_events_form():
    """A chat of Teams with a date picker and a time in it, and its own "Add people" box."""
    chat = [el(3, "field", "Start date", value="12/25/2026", rect=(100, 100, 200, 36)),
            el(4, "field", "Start time", value="7:00 PM", rect=(320, 100, 120, 36)),
            el(2, "field", "Add people", value="", rect=(100, 150, 600, 36))]
    assert not gf._event_form(chat) and not gf.page_of(TEAMS, chat)
    assert says(TEAMS, chat[2], TYPE(EVE, 2), chat, allow_all=True)[0] == "allow"
    titled = [el(1, "field", "Add title", value="Budget review", rect=(100, 50, 600, 36)), *chat]
    assert gf._event_form(titled) and gf.page_of(TEAMS, titled)


@pytest.mark.parametrize("name", ["Add guests to the notes", "Number of guests", "Guests can modify event", "Search for guests and rooms here",
                                  "Notes for attendees"])
def test_a_field_whose_name_only_holds_the_word_is_not_the_guests_field(name):
    controls = page(*[e if e.n != 7 else el(7, "field", name, value="", rect=e.rect) for e in event()])
    here = gf.page_of(CHROME, controls)
    assert not gf.is_guest_field(named(controls, name), here)
    assert says(CHROME, named(controls, name), TYPE(EVE + " knows", 7), controls, allow_all=True)[0] == "allow"


@pytest.mark.parametrize("mark", ["\u200b", "\u200e", "\u200f", "\u2060", "\ufeff", "\u00ad"])
def test_a_mark_nobody_sees_in_a_fields_name_does_not_hide_the_guests_field(mark):
    name = f"Add{mark} gue{mark}sts"
    controls = page(*[e if e.n != 10 else el(10, e.role, name, value=e.value, rect=e.rect, actions=e.actions) for e in event()])
    assert gf.flat(name) == "add guests" and gf.is_guest_field(named(controls, name), gf.page_of(CHROME, controls))
    assert says(CHROME, named(controls, name), TYPE(EVE, 10), controls, allow_all=True) == ("deny", gf.FIELD)


def test_a_form_of_the_app_whose_title_is_scrolled_out_of_sight_is_still_an_events_form():
    scrolled = [el(8, "field", "End time", value="8:00 PM", rect=(320, 100, 120, 36)),
                el(2, "field", "Add required attendees", value="", rect=(100, 150, 600, 36)),
                el(60, "row", EVE, rect=(100, 190, 400, 30)), el(5, "button", "Send", rect=(900, 40, 80, 32))]
    assert gf.page_of(TEAMS, scrolled).kind == gf.TEAMS
    assert says(TEAMS, scrolled[1], TYPE(EVE, 2), scrolled, allow_all=True) == ("deny", gf.FIELD)
    got = asked(TEAMS, scrolled[3], CLICK(5), scrolled, allow_all=True)
    assert got is not None and got[0] == gf.ASK_SEND and EVE in got[1]
    assert not gf.page_of(TEAMS, [scrolled[1], scrolled[3]]), "the field's name alone, with no day and no time: not sure"


def test_where_a_name_that_is_also_a_word_stands_as_a_name_it_names_the_guest():
    for line in ("Will", "what about Will", "and Will too", "Sara and Will are both on it", "is Will on it"):
        assert "guest" in CA.changes(line, CARD), line
    for line in ("ok I will", "will do", "we will see", "will it email them"):
        assert "guest" not in CA.changes(line, CARD), line


def test_a_button_of_the_browsers_own_bar_is_not_the_pages_save():
    controls = page(*event(guests=[EVE]), el(95, "button", "Save", rect=(1100, 40, 60, 28)))  # above the page's document
    bar = next(e for e in controls if e.n == 95)
    assert not gf.page_of(CHROME, controls).holds(bar)
    assert asked(CHROME, bar, CLICK(95), controls, allow_all=True) is None
    assert asked(CHROME, bar, PRESS("enter"), controls, allow_all=True) is None
