"""What the second review of 24 Dec 2026 found in guests by name, point by point (F1 to F11) and the history of jobs.

Beside the source as it was reviewed (commit 7ba0413), 95 of these 142 tests failed. The others are controls: lines the
old rule judged the same way, and the F11 tests, which hold parts that were right already and that no test noticed when
they were taken out (each of them fails when its part is taken out now, and so does a test for each part that is new).

The rule since then: nothing in a spoken answer is weighed as a guest's name. A yes to a guest card is a plain yes, or it
is no yes; any other line takes the card away, and only a new card can be approved.

Stand-ins only: the made-up Google Calendar page (``google_page.py``), a made-up Outlook and Teams, Qt's offscreen
platform, a people list and a history of jobs in a temporary folder. No real browser, calendar, account, window or file of
the user's. Every address is made up, at example.com.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import time
from types import SimpleNamespace as Item

import pytest
from PySide6.QtGui import QGuiApplication

from tests import test_live_session as live
from tests.google_page import install
from tests.test_allow_all import qapp  # noqa: F401 - the offscreen app
from tests.test_calendar_events import _runner, clock, launched, outlook  # noqa: F401 - fixtures
from tests.test_guest_card_ui import guest, question
from tests.test_guests import INVITES, OMAR, SAID, SARA, change, fast, made, make, page_of, people, states, week_of  # noqa: F401
from tests.test_guests_live import ARGS, _home, answers, nothing_with_guests, skills, talking  # noqa: F401
from tests.test_guests_office import Asking
from tests.test_guests_review import SIX, SIX_SAID, asked_card, no_outlook, shut  # noqa: F401
from tests.test_job_latency import _brain
from tests.test_live_job_worker import ScriptModel
from tests.test_live_tools import call_skill
from voxling.brain import history
from voxling.brain import workflows as WF
from voxling.brain.live import answers as A
from voxling.brain.live import session as S
from voxling.brain.live import silent
from voxling.brain.live import tools as T
from voxling.core import guest_card
from voxling.core import people as P
from voxling.core.config import Settings, runs_dir
from voxling.skills import calendar_change as ch
from voxling.skills import events, web
from voxling.skills import guests as G
from voxling.skills.base import SkillContext
from voxling.ui import guest_card as ui
from voxling.ui import i18n


@pytest.fixture(autouse=True)
def spoken_yes(monkeypatch):
    """These tests hold the table and the timing of a spoken yes. Since the fourth review (25 Dec 2026) a spoken yes
    approves no guest card (``core.card_answer.SPOKEN_YES`` is False: tests/test_guests_review4.py). They run with the
    switch on, so that the code which is kept for the day it may be turned on stays as this review left it."""
    from voxling.core import card_answer

    monkeypatch.setattr(card_answer, "SPOKEN_YES", True)


ME, X = "me@example.com", "stranger@example.com"
REQ = "Create an event called Budget review on Friday at 7 pm in my Google calendar and invite "
ASKED = 'Save "Budget review", Friday 25 December 2026, 19:00, and invite them. ' + INVITES


def card_of(*names: str) -> dict:
    """A card with these guests: a name from the people list, or an address that was given."""
    out = []
    for i, name in enumerate(names):
        if "@" in name:
            out.append({"said": name, "address": name, "source": "given", "name": ""})
        else:
            out.append({"said": name.split()[0], "address": f"guest{i}@example.com", "source": "list", "name": name})
    return {"kind": "guests", "guests": out}


TWO = card_of("Sara Ahmed", "Omar Hassan")
THREE = card_of("Will Turner", "May Lee", "Joy Stone")


def to(card: dict, said: str) -> str | None:
    return A.answer_to_card(said, ASKED, card, fresh=True)


# =========================================================================== F1: a line that is no answer left the card up


@pytest.mark.parametrize("said", ["Just Sara.", "Only Sara.", "Invite only Sara.", "Sara", "solo Sara", "seulement Sara",
                                  "alleen Sara", "سارة فقط", "the first one", "not Omar", "who is Omar?", "one second"])
def test_a_line_that_is_neither_a_plain_yes_nor_a_plain_no_takes_the_card_away(said):
    """They were "no answer", so the card stayed up and the next "Yes." saved and emailed both."""
    assert to(TWO, said) == A.CHANGED


@pytest.mark.parametrize("first, then", [("Just Sara.", "Yes."), ("Only Sara.", "Yes."), ("Invite only Sara.", "Go ahead.")])
def test_a_yes_after_such_a_line_finds_no_question_and_invites_nobody(monkeypatch, first, then):
    people("Sara Ahmed <sara@example.com>", "Omar Hassan <omar@example.com>")
    page = page_of()

    async def main():
        h = await talking(monkeypatch, page)
        await live.say_line(h, REQ + "Sara and Omar")
        await call_skill(h, name=events.NAME, args=json.dumps({**ARGS, "attendees": ["Sara", "Omar"]}))
        t = h.session.tools
        assert t.pending is not None and guest_card.of(t.pending.request) is not None
        await answers(h, first)
        await live.until(lambda: t.pending is None, 8.0)
        await live.until(lambda: any("not a plain yes" in x for x in h.backend.texts), 8.0)
        gone = nothing_with_guests(page)
        await answers(h, then)
        await asyncio.sleep(0.4)
        await h.session.stop()
        return h, gone

    h, gone = live.run(main())
    assert gone and nothing_with_guests(page) and not page.opened, (made(page), page.invited, page.emails)
    note = next(x for x in h.backend.texts if "not a plain yes" in x)
    # The voice is told the user's words, that the card is gone, and that only a new card can be approved.
    assert first.rstrip(".") in note and "the guest card was taken away and nobody was invited" in note
    assert "call the step again with exactly the guests they want now" in note


def test_a_line_that_may_have_been_said_as_the_card_came_up_takes_it_away_too(monkeypatch):
    """Within the first seconds it is not sure that a line was said after the question. Such a line was no answer to
    any question; a card it leaves up is one the next "yes" approves whole."""
    people("Sara Ahmed <sara@example.com>", "Omar Hassan <omar@example.com>")
    page = page_of()

    async def main():
        h = await talking(monkeypatch, page)
        await live.say_line(h, REQ + "Sara and Omar")
        await call_skill(h, name=events.NAME, args=json.dumps({**ARGS, "attendees": ["Sara", "Omar"]}))
        t = h.session.tools
        pc = t.pending
        h.session._speech_at = h.session._quiet_at = 0.0
        assert t._said_since(pc, "Just Sara.")[1] == "unknown"  # nothing says when they spoke
        await live.say_line(h, "Just Sara.", at_once=True)  # the clock has not moved
        await live.until(lambda: t.pending is None, 8.0)
        await answers(h, "Yes.")
        await asyncio.sleep(0.4)
        await h.session.stop()

    live.run(main())
    assert nothing_with_guests(page) and not page.opened


def test_the_request_itself_written_out_late_leaves_the_card_up(monkeypatch):
    """Control: the user had stopped speaking when the card came up, so the line is their request, and no answer."""
    people("Sara Ahmed <sara@example.com>", "Omar Hassan <omar@example.com>")
    page = page_of()

    async def main():
        h = await talking(monkeypatch, page)
        await call_skill(h, name=events.NAME, args=json.dumps({**ARGS, "attendees": ["Sara", "Omar"]}))
        t = h.session.tools
        pc = t.pending
        h.session._speech_at, h.session._quiet_at = pc.raised_at - 2.0, pc.raised_at - 1.0
        await live.say_line(h, REQ + "Sara and Omar")
        await asyncio.sleep(0.2)
        still = t.pending is pc and not pc.decision.done()
        await answers(h, "yes")
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()
        return still

    assert live.run(main()), "the card was taken away by the request's own words"
    assert made(page).people == (SARA, OMAR)


# =========================================================================== F2: a guest whose name is an answer word


@pytest.mark.parametrize("names, said", [
    (("Will Turner", "May Lee", "Joy Stone"), "yes, May"), (("Will Turner", "May Lee", "Joy Stone"), "yes, that will do"),
    (("Dale Cooper", "Omar Hassan"), "yes, Dale"), (("Dale Cooper", "Omar Hassan"), "yes, just Dale"),
    (("Dale Cooper", "Omar Hassan"), "sí, dale"), (("Lance Reed", "Omar Hassan"), "yes, Lance"),
    (("Page Turner", "Omar Hassan"), "yes, Page"), (("Vale Cooper", "Omar Hassan"), "sí, Vale"),
    (("Claro Diaz", "Omar Hassan"), "sí, Claro"), (("Prima Rossi", "Omar Hassan"), "ja, Prima"),
    (("علي حسن", "زين محمد"), "نعم، زين"), (("علي حسن", "طيب محمد"), "نعم، طيب"), (("علي حسن", "سماح محمد"), "نعم، سماح"),
    (("علي حسن", "هلا محمد"), "نعم، هلا"), (("علي حسن", "تمام محمد"), "نعم، تمام"), (("علي حسن", "ممتاز محمد"), "نعم، ممتاز"),
    (("علي حسن", "موافق محمد"), "نعم، موافق"),
])
def test_a_word_that_may_be_a_guests_name_is_never_part_of_a_plain_yes(names, said):
    """"May", "will", "dale", "vale", "claro", "prima", "زين", "تمام" are words of an answer too. On a card that has a
    guest so called they were dropped as such, and the yes went to everyone."""
    card = card_of(*names)
    assert to(card, said) == A.CHANGED
    assert to(card, "نعم" if "علي حسن" in names else "yes") == A.YES  # control: the plain yes still is one


@pytest.mark.parametrize("label, listed, attendees, words, said", [
    ("May", ["Will Turner <will@example.com>", "May Lee <may@example.com>", "Joy Stone <joy@example.com>"],
     ["Will", "May", "Joy"], "Will, May and Joy", "yes, May"),
    ("Dale", ["Dale Cooper <dale@example.com>", "Omar Hassan <omar@example.com>"], ["Dale", "Omar"], "Dale and Omar", "yes, Dale"),
    ("just Dale", ["Dale Cooper <dale@example.com>", "Omar Hassan <omar@example.com>"], ["Dale", "Omar"], "Dale and Omar",
     "yes, just Dale"),
    ("Zain", ["علي حسن <ali@example.com>", "زين محمد <zain@example.com>"], ["علي", "زين"], "علي وزين", "نعم، زين"),
    # F3: the mailbox is called like a word of the event's title.
    ("the title", ["Sara Ahmed <sara@example.com>"], ["Sara", "budget@example.com"], "Sara and budget@example.com",
     "yes, just Sara for the budget review"),
], ids=lambda v: v if isinstance(v, str) and len(v) < 12 else None)
def test_such_a_yes_spoken_to_the_card_saves_nothing(monkeypatch, label, listed, attendees, words, said):
    people(*listed)
    page = page_of()

    async def main():
        h = await talking(monkeypatch, page)
        await live.say_line(h, REQ + words)
        await call_skill(h, name=events.NAME, args=json.dumps({**ARGS, "attendees": attendees}))
        t = h.session.tools
        assert t.pending is not None
        await answers(h, said)
        await live.until(lambda: t.pending is None, 8.0)
        await asyncio.sleep(0.3)
        await h.session.stop()

    live.run(main())
    assert nothing_with_guests(page) and not page.opened, (label, made(page), page.invited)


# =========================================================================== F3: a word of the title or the time


@pytest.mark.parametrize("names, said", [
    (("Sara Ahmed", "budget@example.com"), "yes, just Sara for the budget review"),
    (("Sara Ahmed", "Frida Berg"), "yes, Sara, Friday is fine"),
    (("j@example.com", "k@example.com"), "yes, just J"),
    (("Sara Ahmed", "Omar Hassan"), "yes, at 7"), (("Sara Ahmed", "Omar Hassan"), "yes, for the budget review"),
    (("Sara Ahmed", "Omar Hassan"), "yes but make it 8 pm"), (("Sara Ahmed", "Omar Hassan"), "yes, except Omar"),
    (("Sara Ahmed", "Omar Hassan"), "yes, without Omar"), (("Sara Ahmed", "Omar Hassan"), "yes, only"),
    (("Sara Ahmed", "Omar Hassan"), "yes, just"), (("Sara Ahmed", "Omar Hassan"), "yes and Kim too"),
    (("Sara Ahmed", "Omar Hassan"), "yes, add kim@example.com"),
])
def test_anything_else_beside_a_yes_makes_it_no_yes(names, said):
    """A word of the title or the time counted as naming the other guest, so "just Sara for the budget review" invited
    the mailbox called budget too. No word is weighed now: whatever stands beside the yes, it is a change."""
    assert to(card_of(*names), said) == A.CHANGED


# =========================================================================== F4: a full yes was refused


@pytest.mark.parametrize("said", ["yes, both", "yes, both of them", "yes to both", "yes, everyone", "yes, all of them",
                                  "yes, them", "yes, invite them both", "yes, invite everyone", "yes, save it and invite them",
                                  "oui, les deux", "sí, los dos", "sí, a los dos", "ja, allebei", "نعم الاثنين", "نعم كلهم"])
def test_a_yes_to_all_of_them_in_its_fixed_forms_is_a_plain_yes(said):
    assert to(TWO, said) == A.YES


@pytest.mark.parametrize("said", ["yes, all three", "yes, the three of them", "oui, les trois", "sí, los tres", "ja, alle drie",
                                  "نعم الثلاثة", "yes, everyone", "yes, all of them"])
def test_all_three_is_a_yes_on_a_card_of_three(said):
    assert to(THREE, said) == A.YES


@pytest.mark.parametrize("card, said", [(THREE, "yes, both"), (THREE, "oui, les deux"), (TWO, "yes, all three"),
                                        (THREE, "yes, all four"), (TWO, "نعم الثلاثة")])
def test_a_count_that_is_not_the_cards_is_no_yes(card, said):
    """Who says "both" to three guests has two of them in mind."""
    assert to(card, said) == A.CHANGED


@pytest.mark.parametrize("said", ["yes, Sara and Omar", "yes, invite Sara and Omar", "نعم، سارة وعمر", "sí, Sara y Omar"])
def test_naming_every_guest_costs_one_more_question_and_invites_nobody_by_mistake(said):
    """Decided with the review: a name in the line is not weighed at all, also when every guest is named."""
    assert to(TWO, said) == A.CHANGED


@pytest.mark.parametrize("said, kind", [("no", A.NO), ("no thanks", A.NO), ("no, don't invite anyone", A.NO), ("لا", A.NO),
                                        ("non", A.NO), ("nee", A.NO), ("um", None), ("thanks", None),
                                        # Third review: "okay, so" is the start of something else, and no line of the
                                        # table; "both" and "everyone" alone are lines of it.
                                        ("okay, so", A.CHANGED), ("both", A.YES), ("everyone", A.YES)])
def test_a_plain_no_is_a_no_and_polite_words_alone_leave_the_card_up(said, kind):
    assert to(TWO, said) == kind


def test_names_decide_nothing_any_more():
    """Control for F11: the name matching of the first fix is gone, with its Arabic prefixes."""
    for gone in ("fewer_guests", "_said_names", "_marks", "_BEFORE_ARABIC", "_not_a_name"):
        assert not hasattr(A, gone), gone
    assert to(None, "yes, Sara") == A.answer_kind("yes, Sara", ASKED, fresh=True)  # an ordinary question: as before


def test_yes_both_spoken_to_the_card_invites_both(monkeypatch):
    people("Sara Ahmed <sara@example.com>")
    page = page_of()

    async def main():
        h = await talking(monkeypatch, page)
        await live.say_line(h, SAID)
        await call_skill(h, name=events.NAME, args=json.dumps(ARGS))
        await answers(h, "yes, both")
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()

    live.run(main())
    assert made(page).people == (SARA, OMAR) and page.invited == [SARA, OMAR]


# =========================================================================== (c): no loop, and what was typed is kept


def test_the_same_guests_again_are_asked_about_in_a_way_that_a_plain_yes_answers(monkeypatch):
    people("Sara Ahmed <sara@example.com>")
    page = page_of()

    async def main():
        h = await talking(monkeypatch, page)
        await live.say_line(h, SAID)
        first = await call_skill(h, name=events.NAME, args=json.dumps(ARGS))
        t = h.session.tools
        await answers(h, "yes, Sara and Omar")
        await live.until(lambda: t.pending is None, 8.0)
        gone = nothing_with_guests(page)
        again = await call_skill(h, "t2", name=events.NAME, args=json.dumps(ARGS))
        await answers(h, "yes")
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()
        return first["needs_confirmation"], again["needs_confirmation"], gone

    first, again, gone = live.run(main())
    same = str(i18n.tr(G.SAME_GUESTS, n=2))
    assert gone and same not in first["why"] and first["what"] == again["what"]
    assert again["why"].startswith(same) and INVITES in again["why"], again["why"]
    assert "yes" not in same.lower(), "the line never says that a yes can be said (fourth review)"
    assert made(page).people == (SARA, OMAR) and page.invited == [SARA, OMAR]


def test_another_list_is_not_called_the_same_and_the_sentence_is_said_once(monkeypatch):
    people("Sara Ahmed <sara@example.com>")
    guest_card.withdraw({"token": "", "guests": [G.Guest("Sara", SARA, "list", "Sara Ahmed").to_dict(),
                                                 G.Guest(OMAR, OMAR, "given").to_dict()]})
    plan = G.found([G.Guest("Sara", SARA, "list", "Sara Ahmed")], emails=True)
    assert "guest_again" not in plan and str(i18n.tr(G.SAME_GUESTS, n=1)) not in str(G.reason(plan))
    again = G.found([G.Guest("Sara", SARA, "list", "Sara Ahmed"), G.Guest(OMAR, OMAR, "given")], emails=True)
    assert "guest_again" not in again, "a card that was taken away counts for the next card only"


def test_what_was_typed_on_the_card_is_on_the_next_one_for_the_guest_who_is_on_both(monkeypatch):
    people("Sara Ahmed <sara@example.com>")
    page = page_of()
    zed = "zed@example.com"

    async def main():
        h = await talking(monkeypatch, page)
        await live.say_line(h, REQ + "Sara and Zed")
        await call_skill(h, name=events.NAME, args=json.dumps({**ARGS, "attendees": ["Sara", "Zed"]}))
        t = h.session.tools
        first = guest_card.of(t.pending.request)
        guest_card.put(first["token"], {1: zed})  # typed in the box of the guest who had no address
        await answers(h, "Just Zed.")
        await live.until(lambda: t.pending is None, 8.0)
        gone = nothing_with_guests(page)
        await call_skill(h, "t2", name=events.NAME, args=json.dumps({**ARGS, "attendees": ["Zed"]}))
        second = guest_card.of(t.pending.request)
        await answers(h, "yes")
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()
        return first, second, gone

    first, second, gone = live.run(main())
    assert gone and [g["said"] for g in first["guests"]] == ["Sara", "Zed"]
    # Third review: it is the guest's address on the new card, which its question names, and no text behind a box.
    assert [(g["said"], g["address"], g["source"], g.get("typed")) for g in second["guests"]] == [("Zed", zed, G.BEFORE, None)]
    assert made(page).people == (zed,) and page.invited == [zed]


def test_the_card_shows_what_was_typed_before_as_the_guests_address(qapp, monkeypatch):  # noqa: F811
    """Third review: what was typed on the card before is the address the question names, shown as that; a box that
    was filled behind a question naming another address is gone."""
    monkeypatch.setattr(ui, "ARM_MS", 0)
    c = asked_card(qapp)
    try:
        c.ask(question({**guest("Zed", "zed@example.com", "before"), "typed": "other@example.com"}))
        row, = c.rows
        assert row.address() == "zed@example.com" and not row.touched() and c.ready()
        assert row.source.text() == ui.SOURCES["before"] and c.answers() == {}
    finally:
        shut(c)


def test_the_voice_is_told_what_takes_a_card_away(monkeypatch):
    for n in (2, 6):
        assert T.GUESTS_PLAIN in T.guests_ask(n)
    assert "Only a plain yes" in T.GUESTS_PLAIN and "takes the card away" in T.GUESTS_PLAIN


# =========================================================================== F5: a guest question is never cut


def long_card(monkeypatch, page, history=False):
    model = ScriptModel([])
    args = {**ARGS, "attendees": SIX}

    async def main():
        install(monkeypatch, page)
        h, _judge = _brain(monkeypatch, model, skills(), history_enabled=history)
        await h.session.start()
        await live.say_line(h, SIX_SAID)
        await live.call_tool(h, "task", call_id="d1", op="delegate", text=SIX_SAID, skill=events.NAME, args=json.dumps(args))
        t = h.session.tools
        await live.until(lambda: t.pending is not None, 8.0)
        await live.until(lambda: any("needs the user's yes" in x for x in h.backend.texts), 8.0)
        pc, before = t.pending, len(h.backend.texts)
        h.session.nudge_s = 0.0
        await h.session._ask_if_unasked(pc, len(h.session._job_said))  # the model has not asked aloud
        reminder = h.backend.texts[before:]
        what, how = T.question_for_voice(pc, 4000)
        ends = silent.tell_text([], what, how)
        await answers(h, "yes")
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await asyncio.sleep(0.3)
        after = [x for x in h.backend.texts if "It is done." in x]
        await h.session.stop()
        return h, pc.what, reminder, ends, after

    return live.run(main())


def test_a_reminder_to_ask_passes_a_guest_question_on_whole(monkeypatch):
    people("Sara Ahmed <sara@example.com>")
    page = page_of()
    _h, what, reminder, ends, _after = long_card(monkeypatch, page)
    assert len(what) > 200 and len(reminder) == 1, reminder
    for text in (reminder[0], ends):
        for address in (SARA, *SIX[1:]):
            assert address in text, (address, text)
        assert "say that this has 6 guests" in text and T.GUESTS_PLAIN in text
    assert "in one short sentence" not in reminder[0] and "in a few words" not in reminder[0]
    asking = ends[ends.index("A step is waiting for their answer too, so ask them"):]  # after how the steps ended
    assert "in one short sentence" not in asking and SIX[-1] in asking


def test_an_ordinary_question_is_still_cut_and_asked_in_a_sentence():
    """Control: only a question with a guest card goes whole."""
    pc = Item(what="Send it " + "x" * 400, why="", request={"id": "c", "kind": "send"})
    what, how = T.question_for_voice(pc)
    assert len(what) == 200 and how == ""
    assert len(T.step_words(pc)) <= 161
    told = silent.tell_text([], "Send it " + "x" * 400)
    assert "x" * 193 not in told and "x" * 190 in told
    assert "in one short sentence" in S.ASK_TEXT and "{how}" in S.ASK_GUESTS_TEXT


def test_every_sender_of_the_reminder_takes_its_words_from_the_one_place():
    source = inspect.getsource(S.LiveSession)
    assert source.count("question_for_voice(") == 3 and ".what or \"\")[:200]" not in source
    assert source.count("ASK_GUESTS_TEXT.format(what=what, how=how)") == 2


def test_a_cards_step_is_named_whole_in_the_notes_about_it():
    card = {"kind": "guests", "token": "t", "guests": [guest(a, a, "given") for a in SIX[1:]]}
    what = "Save \"Budget review\", Friday 25 December 2026, 19:00, and invite " + ", ".join(SIX[1:])
    pc = Item(what=what, why="", request={"id": "c", "kind": "send", "card": card})
    assert SIX[-1] in T.step_words(pc) and len(T.step_words(pc)) > 160
    plain = Item(what=what, why="", request={"id": "c", "kind": "send"})  # control: any other step's words are cut
    assert SIX[-1] not in T.step_words(plain)


# =========================================================================== F6: no words known, and an address came


def test_with_no_words_known_an_address_that_came_with_the_call_is_not_the_users(monkeypatch):
    """It was kept with no word on where it came from, and a plain yes saved it."""
    unsaid, = G.resolve([SARA])
    assert not unsaid.address and unsaid.state == "which" and G.passed_only(unsaid)
    page = page_of()
    desk, out = make(page, monkeypatch, words="", attendees=[SARA])
    title, detail, _kind = desk.asked[0]
    assert f"{SARA} (you did not say this address)" in title and f"You did not say the address {SARA}" in detail
    assert not out["ok"] and made(page) is None and not page.invited and out["data"]["reason"] == "guest_address"


def test_the_voices_call_before_any_line_is_written_takes_no_address(monkeypatch):
    page = page_of()

    async def main():
        h = await talking(monkeypatch, page)
        await call_skill(h, name=events.NAME, args=json.dumps({**ARGS, "attendees": [SARA]}))
        card = guest_card.of(h.session.tools.pending.request)
        await live.say_line(h, REQ + "Sara")
        await answers(h, "yes")
        await asyncio.sleep(0.5)
        await h.session.stop()
        return card

    card = live.run(main())
    assert states(card) == [(SARA, "which", "", "")] and card["guests"][0]["options"][0]["source"] == "passed"
    assert nothing_with_guests(page)


def test_a_guest_is_still_taken_out_by_the_address_that_came(monkeypatch):
    """Control: taking out needs no card, and the address must be on the event already."""
    assert G.to_remove([SARA, "omar at example dot com"]) == ([SARA, OMAR], [])


# =========================================================================== F9: an address must not settle a name


def test_an_address_that_came_does_not_pick_the_person_for_a_name_that_fits_two():
    people("Sara Ahmed <sara.a@example.com>", "Sara Omar <sara.o@example.com>")
    which, = G.resolve(["sara.o@example.com"], lines=[REQ + "Sara"])
    assert which.state == "which" and not which.address and not G.passed_only(which)
    assert {o["address"] for o in which.options} == {"sara.a@example.com", "sara.o@example.com"}
    # Named in full by the user, she is taken; so is the only Sara of a list.
    full, = G.resolve(["sara.o@example.com"], lines=[REQ + "Sara Omar"])
    assert (full.address, full.source, full.name) == ("sara.o@example.com", "list", "Sara Omar")


def test_an_address_that_came_is_not_taken_for_a_name_the_user_did_not_say():
    """"Sam", and the call carried Samir Khan's address: Samir is in the list, and nobody said him."""
    people("Samir Khan <samir.khan@example.com>", "Sam Lee <sam.lee@example.com>")
    got, = G.resolve(["samir.khan@example.com"], lines=[REQ + "Sam"])
    assert not got.address and G.passed_only(got)
    assert got.options == [{"name": "Samir Khan", "address": "samir.khan@example.com", "source": "passed"}]


def test_such_an_address_is_asked_about_and_a_yes_saves_nothing(monkeypatch):
    people("Samir Khan <samir.khan@example.com>", "Sam Lee <sam.lee@example.com>")
    page = page_of()
    desk, out = make(page, monkeypatch, words=REQ + "Sam", attendees=["samir.khan@example.com"])
    assert "you did not say this address" in desk.asked[0][0] and not out["ok"] and made(page) is None and not page.invited
    # Chosen on the card, it is the user's from the card, with the name the list has for it.
    page = page_of()
    desk, out = make(page, monkeypatch, words=REQ + "Sam", on_card={0: "samir.khan@example.com"}, attendees=["samir.khan@example.com"])
    assert out["ok"] and made(page).people == ("samir.khan@example.com",)


def test_one_person_is_not_on_the_card_twice_by_their_name_and_by_their_address():
    people("Sara Ahmed <sara@example.com>")
    got = G.resolve(["Sara", SARA], lines=[REQ + "Sara"])
    assert [(g.address, g.source) for g in got] == [(SARA, "list")]
    got = G.resolve([SARA, "Sara"], lines=[REQ + "Sara"])
    assert [(g.address, g.source) for g in got] == [(SARA, "list")]


def test_where_they_meet_is_not_a_mailbox_the_user_gave():
    """"Sara, we meet at zoom dot us" read as the address meet@zoom.us, so that one was "the address you gave"."""
    assert not G.in_words("meet@zoom.us", ["Invite Sara, we meet at zoom dot us"])
    got, = G.resolve(["meet@zoom.us"], lines=["Invite Sara, we meet at zoom dot us"])
    assert not got.address and G.passed_only(got)
    assert G.in_words(OMAR, ["invite sara and omar at example dot com"])  # control: an address that was said


# =========================================================================== F7: a change, and the page wrote another address


def test_a_change_never_says_it_added_an_address_its_card_does_not_list(monkeypatch):
    """Approved one address, the page wrote another: the result said "added the guest" with the approved one."""
    page = week_of(rewrites={OMAR: "omar.k@example.com"})  # the page names no account and marks no organiser
    _desk, out = change(page, monkeypatch, f"Add {OMAR} to the dummy event", attendees=[OMAR])
    text = out["summary"]
    assert out["ok"] and out.get("verified") is None, out
    assert f"added the guest {OMAR}" not in text
    assert f"NOT listed on its card: {OMAR}" in text and "omar.k@example.com" in text
    assert f"Never say that {OMAR} was added" in text


def test_a_change_that_added_the_address_still_says_so(monkeypatch):
    """Control: the card lists it, and one more address that may be the user's own."""
    page = week_of(card_own=ME)
    _desk, out = change(page, monkeypatch, f"Add {OMAR} to the dummy event", attendees=[OMAR])
    assert out["ok"] and f"added the guest {OMAR}" in out["summary"] and ME in out["summary"], out


# =========================================================================== F8: who the organiser is


@pytest.mark.parametrize("lines", [
    ["2 guests", SARA, X, "Test User, Organizer"],  # a name with its mark, under a stranger's line
    ["2 guests", SARA, X, "Test User", "Organizer"],  # the mark on a line of its own
    [f"Guests: Test User (Organizer), {SARA}, {X}"],  # one text with the whole list
    [X, "Organizer briefing", "1 guest", SARA],  # the title has the word, under an address
    ["1 guest", SARA, f"Organizer of the trip: {X}"],  # a line of the description
    ["2 guests", SARA, X, "منظم الرحلة"],
], ids=["name-with-mark", "mark-alone", "one-text", "title", "description", "arabic"])
def test_a_stranger_is_never_the_organiser_by_a_mark_that_is_not_on_its_own_line(lines):
    got = G.compare([SARA], lines)
    assert not got.same and not got.organiser and X in got.others
    assert "the organiser's own address" not in G.told(got, [SARA]) and X in G.told(got, [SARA])


def test_a_title_with_the_word_does_not_make_the_users_own_address_a_stranger():
    """"Organizers sync": the card was taken to mark its organiser, so the user's own unmarked address was "NOT approved"."""
    got = G.compare([SARA], ["Organizers sync", "2 guests", SARA, ME])
    assert not got.differs and got.unsure == [ME] and "NOT approved" not in G.told(got, [SARA])


def test_the_mark_counts_on_the_line_of_the_one_address_it_stands_with():
    got = G.compare([SARA], ["2 guests", SARA, f"{ME}, Organizer"])
    assert got.same and got.organiser == [ME]
    got = G.compare([SARA], ["2 guests", SARA, f"{ME} (المنظِّم)"])
    assert got.same and got.organiser == [ME]
    assert not G.compare([SARA], ["2 guests", SARA, f"{ME}, {X}, Organizer"]).organiser  # two addresses: nobody's mark


def test_the_events_own_title_and_description_are_no_rows_of_its_guest_list():
    lines = [f"Organizer: {X}", "2 guests", SARA, X, f"ask {OMAR} about the room"]
    got = G.compare([SARA, OMAR], lines, beside=(f"Organizer: {X}", f"ask {OMAR} about the room"))
    # Third review: the approved address that stands only in the description is not confirmed either way.
    assert not got.organiser and got.in_doubt == [OMAR] and not got.missing and got.listed == [SARA] and X in got.others
    assert not got.same and "is the one the user approved" not in G.told(got, [SARA, OMAR])
    loose = G.compare([SARA, OMAR], lines)  # control: without them, the description's address counted as a guest's row
    assert loose.listed == [SARA, OMAR]


def test_an_address_in_the_events_own_title_is_not_its_guests_row(monkeypatch):
    """The card shows the title too. An approved address written there stood for the guest's row, so a guest the page
    had replaced was "listed"."""
    title = f"Call {OMAR}"
    page = page_of(rewrites={OMAR: "omar.k@example.com"}, rewrite_when="save", account=ME)  # swapped only as it is saved
    said = f"Create an event called {title} on Friday at 7 pm in my Google calendar and invite {OMAR}"
    _desk, out = make(page, monkeypatch, words=said, title=title, attendees=[OMAR])
    assert next(e for e in page.events if e.title == title).people == ("omar.k@example.com",)
    # Third review: a line that holds an address is never set aside, so the title's is told as not confirmed.
    assert not out["ok"] and "NOT approved by the user: omar.k@example.com" in out["summary"], out["summary"]
    assert f"holds {OMAR} only in a line that reads as the event's own title" in out["summary"], out["summary"]
    assert "is the one the user approved" not in out["summary"]


def test_the_account_is_read_only_from_the_account_control():
    account = Item(role="button", name=f"Google Account: Test User  \n({ME})")
    assert G.account_of([account]) == ME
    for other in (Item(role="button", name="omar@google.example.com"), Item(role="link", name="team@googlegroups.example.com"),
                  Item(role="link", name=f"Share to Google Chat with {X}"),
                  Item(role="button", name=f"Remove {X} from Google Calendar event"),
                  Item(role="link", name=f"Email guests via Google: {X}"), Item(role="text", name=f"Google Account: {X}")):
        assert G.account_of([other]) == "", other.name
        assert G.account_of([account, other]) == ME, other.name
    for name in (f"Cuenta de Google: Test User ({ME})", f"Compte Google : Test User ({ME})", f"Google-account: Test User ({ME})",
                 f"حساب Google: Test User ({ME})"):
        assert G.account_of([Item(role="button", name=name)]) == ME, name
    assert G.account_of([account, Item(role="button", name=f"Google Account: Other ({X})")]) == ""  # two: nobody's


# =========================================================================== F10: the notes


def test_a_teams_result_names_the_guests_by_the_whole_address(monkeypatch, clock, launched, tmp_path):  # noqa: F811
    monkeypatch.setattr(P, "store_path", lambda: tmp_path / "people.json")
    P.PeopleStore().add(P.Person("Sara Ahmed", SARA))
    monkeypatch.setattr(events, "TEAMS_FORM", lambda *a: (True, "the form's title reads 'Review', its start time 10:00"))
    desk = Asking(_runner(tmp_path))
    out = desk.call("Schedule a review in Teams next Monday at 10 and invite Sara", title="Review", when="next Monday 10am",
                    app="teams", attendees=["Sara"])
    assert out["ok"] and "with 1 attendee(s)" in out["summary"] and SARA in out["summary"], out["summary"]
    assert G.with_whom([SARA]) in out["summary"]


def test_the_way_from_outlook_to_teams_says_why_and_names_the_address_from_the_card(outlook, launched, clock, tmp_path, no_outlook):  # noqa: F811
    desk = Asking(_runner(tmp_path))
    desk.on_card = {0: "sara.new@example.com"}
    out = desk.call("Put a review in my calendar next Monday 10 to 11 and invite Sara", title="Review",
                    when="next Monday 10 to 11", attendees=["Sara"])
    text = out["summary"]
    assert out["ok"] and "sara.new@example.com" in text and SARA not in text, text
    assert "classic Outlook is set up on this PC" not in text and events.OUTLOOK_FAILED in text


def test_a_person_can_not_be_chosen_in_the_first_moment_of_a_card(qapp, monkeypatch):  # noqa: F811
    """"Yes" was held for a moment, and the people to choose from were not: a click on its way elsewhere chose one."""
    monkeypatch.setattr(ui, "ARM_MS", 250)
    c = asked_card(qapp)
    options = [{"name": "Sara Ahmed", "address": SARA, "source": "list"}, {"name": "Sara Khan", "address": "s.khan@example.com",
                                                                        "source": "list"}]
    try:
        c.ask(question(guest("Sara", options=options)))
        qapp.processEvents()
        choice = c.rows[0].choices[0]
        assert not choice.isEnabled()
        choice.click()
        assert c.rows[0].address() == "" and c.answers() == {}
        end = time.monotonic() + 3.0
        while not choice.isEnabled() and time.monotonic() < end:
            qapp.processEvents()
            time.sleep(0.01)
        choice.click()
        assert c.rows[0].address() == SARA
    finally:
        shut(c)


def test_whatever_the_people_file_holds_that_is_no_person_is_still_there_after_a_change(tmp_path):
    """A string and a number among the entries were dropped at the next save."""
    path = tmp_path / "people.json"
    odd = ["Kim Park <kim@example.com>", 7, {"name": "", "address": "nobody"}]
    path.write_text(json.dumps({"version": 1, "people": [*odd, {"name": "Sara Ahmed", "address": SARA, "id": "1"}]}),
                    encoding="utf-8")
    store = P.PeopleStore(path)
    assert [(p.name, p.address) for p in store.all()] == [("Sara Ahmed", SARA)]
    store.add(P.Person("Omar Hassan", OMAR))
    now = json.loads(path.read_text(encoding="utf-8"))
    assert now["unread"] == odd and [p["address"] for p in now["people"]] == [SARA, OMAR]
    store.add(P.Person("Lee Park", "lee@example.com"))  # ... and after the next one
    assert json.loads(path.read_text(encoding="utf-8"))["unread"] == odd


def test_a_sign_inside_a_name_does_not_make_two_guests_of_it():
    assert G.split(["R&D team", "AT&T", "R & D"]) == [("R&D team", ""), ("AT&T", ""), ("R & D", "")]
    assert G.split(["Sara & Omar", "Kim/Lee", "Jo & Sam"]) == [("Sara", ""), ("Omar", ""), ("Kim", ""), ("Lee", ""),
                                                             ("Jo", ""), ("Sam", "")]


def lookups(monkeypatch) -> list:
    seen: list = []
    real = G.lookup

    async def lookup(found, args, ctx, **kw):
        seen.append(kw.get("browser"))
        return await real(found, args, ctx, **kw)

    monkeypatch.setattr(G, "lookup", lookup)
    return seen


def test_a_change_looks_a_name_up_in_the_browser_it_works_in(monkeypatch):
    page = week_of()
    seen = lookups(monkeypatch)
    change(page, monkeypatch, "Add Zed to the dummy event", False, attendees=["Zed"])
    assert len(seen) == 1 and seen[0], seen
    from voxling.skills import browsers

    assert str(getattr(seen[0], "key", seen[0])).lower() in {b.key for b in browsers.installed()}


def test_the_fix_log_and_the_code_agree_on_taking_a_guest_out(monkeypatch):
    """Taking a guest out asks nothing: nobody is invited by it and no email goes. (The fix log said that it asks.)"""
    page = week_of(SARA)
    desk, out = change(page, monkeypatch, "Take sara@example.com out of the dummy event", remove_guests=[SARA])
    assert desk.asked == [] and out["ok"] and page.events[1].people == (), out
    plan = {"action": "change", "remove": [SARA], "title": "dummy event"}
    assert ch.risk({"action": "change", ch.PLAN: plan}, SkillContext(settings=Settings(), request="")).level == "safe"


# =========================================================================== F11: parts whose removal no test noticed


def test_a_change_knows_an_address_the_user_said_from_one_they_did_not(monkeypatch):
    """``_more`` passes the user's own lines on: without them every address is one "you did not say"."""
    page = week_of()
    desk, out = change(page, monkeypatch, f"Add {OMAR} to the dummy event", attendees=[OMAR])
    assert states(desk.cards[0]) == [(OMAR, "ok", OMAR, "given")] and out["ok"] and page.events[1].people == (OMAR,)
    page = week_of()
    desk, out = change(page, monkeypatch, "Add Omar to the dummy event", attendees=[OMAR])
    assert states(desk.cards[0]) == [(OMAR, "which", "", "")] and not out["ok"] and page.events[1].people == ()


def test_after_a_yes_the_voice_hears_the_whole_result_of_a_long_guest_list(monkeypatch):
    """Cut at 600 characters, the result of six guests ended before what the voice is to tell the user."""
    people("Sara Ahmed <sara@example.com>")
    page = page_of()
    _h, _what, _reminder, _ends, after = long_card(monkeypatch, page)
    assert after, "the note after the yes"
    note = after[-1]
    assert SIX[-1] in note and "The invitation went to its 6 guest(s)" in note and "Tell the user the exact day and times" in note


def test_a_card_with_a_very_long_notice_gives_the_list_less_room_and_keeps_its_buttons_in_sight(qapp, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ui, "ARM_MS", 0)
    area = QGuiApplication.primaryScreen().availableGeometry()
    c = asked_card(qapp)
    options = [{"name": f"Sara Person{i}", "address": f"sara{i}@example.com", "source": "list"} for i in range(6)]
    try:
        c.ask(question(*[guest("Sara", options=options) for _ in range(6)], notice=(INVITES, G.TAB_LEFT) * 7))
        qapp.processEvents()
        foot = c.yes.mapToGlobal(c.yes.rect().bottomLeft()).y()
        assert foot <= area.y() + area.height() and c.height() <= area.height() + 2 * c.M, (foot, c.height(), area.height())
        assert 60 <= c.area.height() < min(ui.MAX_LIST_H, area.height() - ui.AROUND_LIST_H)  # the list gave the room
    finally:
        shut(c)


def test_a_new_events_look_up_is_made_in_the_browser_the_event_is_made_in(monkeypatch):
    page = page_of()
    seen = lookups(monkeypatch)
    picked: list = []
    real = web.pick_browser

    def pick(args, ctx, url, skill):
        choice = real(args, ctx, url, skill)
        picked.append(choice.browser)
        return choice

    monkeypatch.setattr(web, "pick_browser", pick)
    make(page, monkeypatch, words=REQ + "Zed", answer=False, attendees=["Zed"])
    assert seen and picked and picked[0] is not None and seen[0] is picked[0], (seen, picked)


def test_an_unsaid_address_chosen_on_the_card_is_from_the_card_and_never_called_passed():
    token = guest_card.new_token()
    plan = {G.KEY: [G.Guest("Sara", options=[{"name": "", "address": SARA, "source": "passed"}]).to_dict()], G.TOKEN: token}
    guest_card.put(token, {0: SARA})
    guest_card.press(token)  # the card's Yes button
    settled, missing = G.settle(plan)
    assert not missing and [(g.address, g.source, g.name) for g in settled] == [(SARA, "typed", "")]
    # ... while someone of the list who was chosen there is from the list.
    token = guest_card.new_token()
    plan = {G.KEY: [G.Guest("Sara", options=[{"name": "Sara Ahmed", "address": SARA, "source": "list"}]).to_dict()], G.TOKEN: token}
    guest_card.put(token, {0: SARA})
    guest_card.press(token)
    settled, _missing = G.settle(plan)
    assert [(g.address, g.source, g.name) for g in settled] == [(SARA, "list", "Sara Ahmed")]


# =========================================================================== the history of jobs


def rows() -> list[dict]:
    return [json.loads(line) for f in sorted(runs_dir().glob("*.jsonl")) for line in f.read_text("utf-8").splitlines()]


def test_the_history_of_a_job_keeps_no_guests_address_beyond_what_the_user_said(monkeypatch):
    """Results name every approved address, so the history held them: also one from the people list, which the user
    never said. Now it holds the part after the @ only, in Voxling's own rows."""
    people("Sara Ahmed <sara@example.com>")
    page = page_of()

    async def main():
        h = await talking(monkeypatch, page, history_enabled=True)
        await live.say_line(h, SAID)
        await call_skill(h, name=events.NAME, args=json.dumps(ARGS))
        await answers(h, "yes")
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await live.until(lambda: any("It is done." in t for t in h.backend.texts), 8.0)
        await h.session.stop()

    live.run(main())
    assert made(page).people == (SARA, OMAR)
    kept = rows()
    assert kept and any(r["kind"] == "end" for r in kept)
    text = json.dumps(kept, ensure_ascii=False)
    assert "sara@" not in text, "an address from the people list is in the history"
    assert f"{guest_card.MASK}@example.com" in text
    # The user's own request and lines are theirs: stored as they said them, also the address in them.
    own = [r for r in kept if r["kind"] in guest_card.OWN_WORDS]
    assert own and all(guest_card.MASK not in json.dumps(r) for r in own) and any(OMAR in json.dumps(r) for r in own)
    assert all(OMAR not in json.dumps(r) for r in kept if r["kind"] not in guest_card.OWN_WORDS)


def test_a_row_of_a_calendar_step_keeps_no_address_and_other_rows_keep_theirs(tmp_path):
    assert guest_card.CALENDAR_SKILL == events.NAME
    log = history.RunLog("Invite Kim to the review", "background", "test")
    log.event("step", raw=f'do {events.NAME} {{"title": "Review", "attendees": ["kim@example.com"]}}', ok=True,
              detail="Saved. Its guests: kim@example.com, lee.park@example.co.uk.")
    log.event("step", raw='do mail.send {"to": "dana@example.com"}', ok=True, detail="Sent to dana@example.com.")
    log.event("say", text="I invited kim@example.com.")  # not remembered from a card: only a calendar row masks every one
    guest_card.remember(["noor@example.com"])
    log.event("say", text="Noor (noor@example.com) is invited; dana@example.com got your email.")
    log.event("heard", text="and tell noor@example.com")
    log.close("done", "Invited noor@example.com.")
    step, mail, said, later, heard, end = [r for r in history.read_run(log.path) if r["kind"] != "start"]
    assert "kim@" not in json.dumps(step) and "lee.park@" not in json.dumps(step)
    assert "***@example.com" in step["raw"] and "***@example.co.uk" in step["detail"]
    assert mail["raw"] == 'do mail.send {"to": "dana@example.com"}' and "dana@example.com" in mail["detail"]
    assert said["text"] == "I invited kim@example.com."
    assert later["text"] == "Noor (***@example.com) is invited; dana@example.com got your email."
    assert heard["text"] == "and tell noor@example.com" and end["summary"] == "Invited ***@example.com."


def test_a_job_whose_calendar_step_lost_an_address_is_saved_as_the_users_own_request():
    """A workflow made from a finished job is its skill calls. A call with a masked address can not be made again, so the
    user's own request is kept in its place, and worked out anew."""
    said = "Put a review in my calendar on Friday at 7 pm and invite kim@example.com"
    kept = [{"kind": "start", "title": said}, {"kind": "heard", "text": said},
            {"kind": "step", "ok": True, "raw": f'do {events.NAME} {{"title": "Review", "attendees": ["***@example.com"]}}'}]
    steps = WF.steps_from_run(kept, said)
    assert [s.kind for s in steps] == ["request"] and steps[0].text == said
    plain = [{**kept[0]}, kept[1], {"kind": "step", "ok": True, "raw": f'do {events.NAME} {{"title": "Review"}}'}]
    assert [s.kind for s in WF.steps_from_run(plain, said)] == ["skill"]  # control: a call that is whole is kept as a call


def test_history_goes_on_when_the_masking_fails(monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError("no")

    monkeypatch.setattr(guest_card, "for_history", broken)
    log = history.RunLog("x", "background", "test")
    log.event("say", text="still written")
    assert [r["text"] for r in history.read_run(log.path) if r["kind"] == "say"] == ["still written"]
