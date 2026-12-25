"""The guest card on the voice's own paths (``brain.live.tools``), as they are after 24 Dec 2026.

That day's changes to questions and consent sit under the card: a step the voice names in its hand-over starts at once
(``NAMED_SKILLS`` has office.calendar_event), a yes kept from a dropped connection answers no question raised since,
and a step that has no way to ask is not done. Each is tried here with the real calendar skill on the made-up Google
page: the card still comes once, with every whole address, and nothing with a guest is saved without the user's own yes.

All fakes: no model, no Google, no browser, no microphone. Every address is made up, at example.com.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from tests import test_live_session as live
from tests.google_page import install
from tests.test_guests import (  # noqa: F401 - ``fast`` is this file's clock, short waits and people list too
    AT, INVITES, OMAR, SAID, SARA, TITLE, WHEN, fast, made, page_of, people, states)
from tests.test_job_latency import _brain
from tests.test_live_job_worker import ScriptModel
from tests.test_live_tools import call_skill
from voxling.brain.live.answers import CHANGED, NO, YES, answer_kind
from voxling.brain.live.base import LiveEvent
from voxling.brain.live.tools import NAMED_SKILLS
from voxling.core import guest_card
from voxling.core.config import Settings
from voxling.skills import events
from voxling.skills.base import FunctionSkill, SkillResult, load_all
from voxling.skills.runner import QUIET, STEP, DraftTracker, SkillRunner

ARGS = {"title": TITLE, "when": WHEN, "app": "google", "action": "make", "attendees": ["Sara", "omar@example.com"]}
QUESTION = f'Save "Budget review", {AT}, and invite Sara Ahmed ({SARA}), {OMAR}'


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))  # whatever a conversation writes goes to a folder of this test


def skills() -> dict:
    load_all()
    return {events.NAME: events._SKILL}


async def talking(monkeypatch, page, **settings):
    """A voice conversation with the made-up calendar behind the real event skill."""
    install(monkeypatch, page)
    h = live.make(skills=skills(), **settings)
    await h.session.start()
    return h


def card_of(h) -> dict:
    cards = [guest_card.of(r) for r in h.ev.confirms]
    assert len(cards) == 1 and cards[0] is not None, "one question, and it is the guest card"
    return cards[0]


def nothing_with_guests(page) -> bool:
    return made(page) is None and not page.invited and not page.emails


async def presses_yes(h) -> None:
    """The user presses Yes on the card: since the fourth review (25 Dec 2026) the one thing that approves a guest card
    (``core.card_answer.SPOKEN_YES``; the recorder leaves the card's own mark, as ``ui.guest_card`` does)."""
    await live.until(lambda: h.ev.pill is not None and not h.ev.pill.done(), 8.0)
    h.ev.click(True)


async def answers(h, words: str) -> None:
    """The user answers a few seconds after the question went up, as people do: the line is then surely an answer
    to it, and not the request itself written out late (``LiveTools._said_since``)."""
    h.clock.advance(4.0)
    await live.say_line(h, words)


# =========================================================================== the voice calls the skill itself


def test_the_voice_asks_once_with_the_card_and_its_yes_button_saves_what_it_listed(monkeypatch):
    people("Sara Ahmed <sara@example.com>")
    page = page_of()

    async def main():
        h = await talking(monkeypatch, page)
        await live.say_line(h, SAID)
        out = await call_skill(h, name=events.NAME, args=json.dumps(ARGS))
        asked = out["needs_confirmation"]
        before = nothing_with_guests(page)
        await presses_yes(h)
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await live.until(lambda: any("guest list is the one the user approved" in t for t in h.backend.texts), 8.0)
        await h.session.stop()
        return h, asked, before

    h, asked, before = live.run(main())
    # The voice has the whole question to say: every guest by the whole address, and that an invitation is emailed.
    assert asked["what"] == QUESTION and asked["why"] == INVITES
    card = card_of(h)
    assert states(card) == [("Sara", "ok", SARA, "list"), (OMAR, "ok", OMAR, "given")] and card["emails"] is True
    assert before, "nothing with a guest before the yes"
    assert made(page).people == (SARA, OMAR) and page.invited == [SARA, OMAR] and page.emails == ["save"]


def test_a_spoken_no_saves_nothing_with_guests(monkeypatch):
    people("Sara Ahmed <sara@example.com>")
    page = page_of()

    async def main():
        h = await talking(monkeypatch, page)
        await live.say_line(h, SAID)
        await call_skill(h, name=events.NAME, args=json.dumps(ARGS))
        await answers(h, "no, don't invite anyone")
        await live.until(lambda: any("Not done" in t and "said no" in t for t in h.backend.texts))
        await h.session.stop()
        return h

    h = live.run(main())
    card = card_of(h)
    assert nothing_with_guests(page) and not page.opened
    assert guest_card.take(card["token"]) == {}, "what the card held goes with the no"


def test_the_card_waits_for_typing_where_a_plain_question_has_given_up(monkeypatch):
    """A plain question waits ``confirm_timeout_s``; the card has a box to type an address in, and waits two minutes."""
    page = page_of()

    async def main():
        h = await talking(monkeypatch, page, confirm_timeout_s=0.05)
        await live.say_line(h, "Create an event called Budget review on Friday at 7 pm and invite Dana")
        out = await call_skill(h, name=events.NAME, args=json.dumps({**ARGS, "attendees": ["Dana"]}))
        await asyncio.sleep(0.4)  # eight times what a plain question waits
        t = h.session.tools
        open_still = t.pending is not None and not t.pending.decision.done()
        card = card_of(h)
        guest_card.put(card["token"], {0: "dana@example.com"})  # typed into the box on the card
        await live.until(lambda: h.ev.pill is not None)
        h.ev.click(True)  # and Invite pressed on it
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()
        return out, open_still, card

    out, open_still, card = live.run(main())
    assert "needs_confirmation" in out and open_still, "the card must still be open"
    assert states(card) == [("Dana", "unknown", "", "")]
    assert made(page).people == ("dana@example.com",) and page.invited == ["dana@example.com"]


def test_a_yes_kept_from_a_dropped_connection_does_not_invite_anyone(monkeypatch):
    """The user said "yes" to the room while the voice connection was away; the card went up meanwhile. The kept
    audio is written out once the connection is back. They had not seen or heard the card: it is no answer to it."""
    people("Sara Ahmed <sara@example.com>")
    page = page_of()

    async def main():
        h = await talking(monkeypatch, page)
        t = h.session.tools
        await live.say_line(h, SAID)
        h.clock.advance(2.0)
        h.backend.push(LiveEvent("reconnecting"))
        await live.until(lambda: h.session._reconnecting)
        h.clock.advance(3.0)
        out = await h.session.run_step("skill", {"name": events.NAME, "args": json.dumps(ARGS)})
        assert "needs_confirmation" in out and t.pending is not None
        h.clock.advance(5.0)
        h.backend.kept_s = 8.0
        h.backend.push(LiveEvent("ready", fresh=True))
        await live.until(lambda: not h.session._reconnecting)
        h.clock.advance(0.5)
        await live.say_line(h, "yes")
        await asyncio.sleep(0.2)
        waiting = t.pending is not None and not t.pending.decision.done()
        kept = nothing_with_guests(page)
        # Their own yes, once the card could be seen and the question heard, is the answer: its Yes button.
        h.clock.advance(20.0)
        await presses_yes(h)
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()
        return waiting, kept

    waiting, kept = live.run(main())
    assert waiting and kept, "the kept yes must not answer the guest card"
    assert made(page).people == (SARA, OMAR)


@pytest.mark.parametrize("said, means", [
    ("yes", YES), ("yes, invite them", YES), ("yes, invite Sara and Omar", YES), ("yes, save it", YES), ("go ahead", YES),
    ("send it", YES),  # the invitation is what is sent
    ("no", NO), ("no, don't invite anyone", NO), ("not Omar", NO),
    # A yes with a change in it invites nobody as the card stood: the question goes, and the voice is told the words.
    ("yes, but only Sara", CHANGED), ("yes, invite Sara only", CHANGED), ("yes and add kim@example.com", CHANGED),
    ("yes, but without the invitation", CHANGED), ("ok one second", CHANGED),
    # No answer at all: the card stays up. "Invite them" with no yes in it is not taken for one yet (``answers``
    # knows "send it" as the verb of this question's family, and not "invite").
    ("who is Omar", None), ("what time is it", None), ("invite them", None),
])
def test_what_the_user_says_to_the_card(said, means):
    assert answer_kind(said, f"{QUESTION} {INVITES}", fresh=True) == means


@pytest.mark.parametrize("said", ["yes, but only Sara", "yes and add kim@example.com", "not Omar"])
def test_a_yes_with_a_change_in_it_invites_nobody(monkeypatch, said):
    people("Sara Ahmed <sara@example.com>")
    page = page_of()

    async def main():
        h = await talking(monkeypatch, page)
        await live.say_line(h, SAID)
        await call_skill(h, name=events.NAME, args=json.dumps(ARGS))
        await answers(h, said)
        await live.until(lambda: h.session.tools.pending is None, 8.0)
        await asyncio.sleep(0.2)
        await h.session.stop()
        return h

    h = live.run(main())
    assert nothing_with_guests(page) and not page.opened
    told = [t for t in h.backend.texts if "Not done" in t]
    assert told, "the voice is told that nothing was done"
    if not said.startswith("not"):  # a no is told as a no; a yes with a change in it by the user's own words
        assert any(said in t for t in told), "the voice is told what the user said instead of a plain yes"


# =========================================================================== the voice hands the request over


def test_a_new_event_with_guests_may_be_named_and_a_change_of_guests_may_not(monkeypatch):
    """Only a call that makes something new starts by name. Guests added to or taken out of an event that is there
    are a change: the worker's model plans it, as before."""
    assert events.NAME in NAMED_SKILLS
    page = page_of()

    async def main():
        install(monkeypatch, page)
        h, _judge = _brain(monkeypatch, ScriptModel([]), skills())
        await h.session.start()
        await live.say_line(h, SAID)
        t = h.session.tools
        new = t._named_step({"skill": events.NAME, "args": json.dumps(ARGS)})
        change = t._named_step({"skill": events.NAME, "args": json.dumps({**ARGS, "action": "change"})})
        await h.session.stop()
        return new, change

    new, change = live.run(main())
    assert new == (events.NAME, ARGS) and change is None
    assert nothing_with_guests(page) and not page.opened, "judging a step opens nothing and looks nobody up"


def test_a_hand_over_that_names_the_event_with_guests_still_stops_at_the_card(monkeypatch):
    """The voice names office.calendar_event for the whole request, so it starts with no reply from the worker's
    model. Starting at once is not saving at once: the names are resolved, the card comes, and the job waits."""
    people("Sara Ahmed <sara@example.com>")
    page = page_of()
    model = ScriptModel([])  # the worker's model is never asked before the card

    async def main():
        install(monkeypatch, page)
        h, _judge = _brain(monkeypatch, model, skills())
        await h.session.start()
        await live.say_line(h, SAID)
        out = await live.call_tool(h, "task", call_id="d1", op="delegate", text=SAID, skill=events.NAME,
                                   args=json.dumps(ARGS))
        await live.until(lambda: bool(h.ev.confirms), 8.0)
        t = h.session.tools
        await live.until(lambda: t.pending is not None, 8.0)
        await live.until(lambda: any("needs the user's yes" in x for x in h.backend.texts), 8.0)
        told = [x for x in h.backend.texts if "needs the user's yes" in x]
        before = nothing_with_guests(page)
        asked_model = list(model.seen)
        await presses_yes(h)
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await asyncio.sleep(0.1)
        await h.session.stop()
        return h, out, before, asked_model, told

    h, out, before, asked_model, told = live.run(main())
    assert out["started"] is True and asked_model == [], "the named step ran before any reply of the worker's model"
    assert len(told) == 1 and QUESTION in told[0], "the voice has the question to ask, with every whole address"
    card = card_of(h)
    assert states(card) == [("Sara", "ok", SARA, "list"), (OMAR, "ok", OMAR, "given")]
    assert before, "nothing with a guest before the yes"
    assert made(page).people == (SARA, OMAR) and page.invited == [SARA, OMAR]


def test_a_hand_over_that_names_the_event_and_gets_a_no_saves_nothing(monkeypatch):
    people("Sara Ahmed <sara@example.com>")
    page = page_of()
    model = ScriptModel([])

    async def main():
        install(monkeypatch, page)
        h, _judge = _brain(monkeypatch, model, skills())
        await h.session.start()
        await live.say_line(h, SAID)
        await live.call_tool(h, "task", call_id="d1", op="delegate", text=SAID, skill=events.NAME, args=json.dumps(ARGS))
        await live.until(lambda: h.session.tools.pending is not None and h.ev.pill is not None, 8.0)
        h.ev.click(False)  # "Don't invite" on the card
        await live.until(lambda: h.session.tools.pending is None, 8.0)
        await asyncio.sleep(0.2)
        await h.session.stop()
        return h

    h = live.run(main())
    card_of(h)
    assert nothing_with_guests(page)


# =========================================================================== a step with no way to ask


def test_a_step_that_can_not_ask_saves_nothing_with_guests(monkeypatch):
    """A whole-job skill may prepare after its call has returned (``runner.QUIET``): its steps have no way to ask.
    An event with guests is then not made at all, rather than made without the card."""
    people("Sara Ahmed <sara@example.com>")
    page = page_of()
    install(monkeypatch, page)
    asked: list = []
    step: dict = {}

    async def whole_job(args, ctx):
        token = QUIET.set(True)
        try:
            step["out"] = await STEP.get()(events.NAME, dict(ARGS))
        finally:
            QUIET.reset(token)
        return SkillResult(True, "Looked.")

    whole = FunctionSkill("test.whole_job", "A whole job that makes an event as one of its steps.",
                          {"type": "object", "properties": {}}, whole_job)
    runner = SkillRunner(Settings(), registry={**skills(), whole.name: whole})
    runner.drafts = DraftTracker(SAID)

    async def confirm(request):
        asked.append(request)
        return True

    asyncio.run(runner.call(whole.name, {}, mode="background", confirm=confirm))
    out = step["out"]
    assert out["ok"] is False and out["status"] == "declined", out
    assert "no way to ask" in out["summary"] and asked == []
    assert nothing_with_guests(page)
