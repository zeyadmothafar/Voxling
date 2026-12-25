"""The fourth review of the guests-by-name work (25 Dec 2026): a guest card is approved only by its own Yes button.

Four rounds of weighing what the user said each left a way to save an event with guests, and email real people, without
a real yes to all of them. So nothing spoken and nothing typed in the chat approves a guest card any more
(``core.card_answer.SPOKEN_YES`` is False): a plain yes leaves the card up and Voxling says once to press Yes on it. And
the skill itself takes guests only from a card whose Yes button was pressed (``core.guest_card.press``), so no route
around the card reaches a guest: not an ``act`` line, not the model's ``confirm``, not a workflow, not the job worker,
not Allow everything, not an approval from another card.

Everything here runs on stand-ins: the made-up Google Calendar page, the fake voice service and clock. Addresses are at
example.com and the names are made up.
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from tests import test_live_session as live
from tests.test_allow_all import qapp  # noqa: F401 - the offscreen app
from tests.test_brain_loop import make as classic
from tests.test_guest_card_ui import ctx as ui_ctx, guest, question
from tests.test_guests import HOLD_S, OMAR, SAID, SARA, fast, made, page_of, people  # noqa: F401
from tests.test_guests_live import ARGS, _home, answers, nothing_with_guests, skills, talking  # noqa: F401
from tests.google_page import install
from tests.test_job_latency import _brain
from tests.test_live_job_worker import ScriptModel
from tests.test_live_tools import call_skill
from voxling.brain import workflows as WF
from voxling.brain.live import prompt as live_prompt
from voxling.brain.live import tools as T
from voxling.core.config import Settings
from voxling.core import allow_all
from voxling.core import card_answer as C
from voxling.core import guest_card
from voxling.skills import events
from voxling.skills import guests as G
from voxling.skills.base import FunctionSkill, SkillResult
from voxling.skills.runner import STEP, DraftTracker, SkillRunner
from voxling.ui import guest_card as ui
from voxling.ui import i18n

REQ = "Create an event called Budget review on Friday at 7 pm in my Google calendar and invite "
BOTH = ("Sara Ahmed <sara@example.com>", "Omar Hassan <omar@example.com>")
TWO = {**ARGS, "attendees": ["Sara", "Omar"]}
LANGS = ("en", "es", "fr", "nl", "ar")
PRESS = "To invite them, press Yes on the card."
WHOLE_TABLE_S = 120.0  # the whole table of one language is said to a card in a few seconds: far longer is a failure


def press(card: dict | None) -> None:
    """The user presses Yes on this card (what ``ui.guest_card`` does at that press)."""
    mark = getattr(guest_card, "press", None)
    if card is not None and mark is not None:
        mark(str(card["token"]))


async def asked(monkeypatch, page, names=("Sara", "Omar"), **settings):
    """The voice conversation with a guest card up for these guests, on the made-up calendar and the real skill."""
    h = await talking(monkeypatch, page, **settings)
    await live.say_line(h, REQ + " and ".join(names))
    out = await call_skill(h, name=events.NAME, args=json.dumps({**ARGS, "attendees": list(names)}))
    assert h.session.tools.pending is not None and guest_card.of(h.session.tools.pending.request) is not None, out
    return h, out


def up(h, pc) -> bool:
    """The card of this question is still up, and nobody has answered it."""
    return h.session.tools.pending is pc and not pc.decision.done()


async def yes_button(h, page) -> None:
    """The user presses Yes on the card, and the event is saved with its guests."""
    await live.until(lambda: h.ev.pill is not None and not h.ev.pill.done(), 8.0)
    h.ev.click(True)
    await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)


def notes(h, words: str = PRESS) -> list[str]:
    return [t for t in h.backend.texts if words in t]


# =========================================================================== A: nothing said or typed approves a card


def test_spoken_approval_of_guests_is_off():
    """By decision, after four reviews. It may be turned on only when the findings its comment names are closed."""
    assert C.SPOKEN_YES is False


def phrases(lang: str) -> list[str]:
    """Each phrase of a language's table for a card of two, as it is written there: alone, after the first yes word,
    and the yes words with a polite word after them."""
    def column(text: str) -> list[str]:
        return [p.strip() for p in text.split(",") if p.strip()]

    t = C.TABLE[lang]
    yes, rest = column(t.yes), [*column(t.go), *column(t.everyone), *column(t.both)]
    return [*yes, *rest, *(f"{yes[0]}, {p}" for p in rest), *(f"{y} {column(t.polite)[0]}" for y in yes)]


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("timing", ["as the card came up", "a few seconds after it", "typed in the chat"])
def test_no_phrase_of_the_table_approves_a_card(monkeypatch, lang, timing):
    """Through the conversation and the real skill: every phrase of the table, said or typed, at each timing. The card
    stays up through all of them, nothing is saved, and then its Yes button saves the event with both guests."""
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        t = h.session.tools
        pc = t.pending
        if timing == "a few seconds after it":
            h.clock.advance(4.0)
        for line in phrases(lang):
            if timing == "typed in the chat":
                h.session._typed(line)
            else:
                await live.say_line(h, line)
            assert up(h, pc), f"{line!r} answered the card"
        await asyncio.sleep(HOLD_S * 8)
        still, nothing = up(h, pc), nothing_with_guests(page)
        await yes_button(h, page)
        await h.session.stop()
        return still, nothing

    still, nothing = live.run(main())
    assert still and nothing, "a line of the table approved a guest card"
    assert made(page).people == (SARA, OMAR) and page.invited == [SARA, OMAR] and page.emails == ["save"]


@pytest.mark.parametrize("lang", LANGS)
def test_no_line_of_the_whole_table_approves_a_card(monkeypatch, lang):
    """Every line the table makes for a card of two (thousands for each language), given to the conversation's own
    answer taking while the real skill's card is up."""
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        t = h.session.tools
        pc = t.pending
        h.clock.advance(4.0)
        count, begun = 0, time.monotonic()
        for line in C.lines(lang, 2):
            t.on_user_line(line)
            count += 1
            if not up(h, pc):
                return count, line, False
            if count % 250 == 0:
                # A bound (fifth review): with the answer check taken out of the conversation, each line began a wait
                # of its own and this loop seemed never to end. Whatever a line started gets a turn, and the clock is
                # looked at: a run that takes this long is a failure, not a hang.
                await asyncio.sleep(0)
                if not up(h, pc):
                    return count, line, False
                assert time.monotonic() - begun < WHOLE_TABLE_S, f"{count} lines took longer than {WHOLE_TABLE_S:.0f} s"
        await asyncio.sleep(HOLD_S * 8)
        nothing = up(h, pc) and nothing_with_guests(page)
        await h.session.stop()
        return count, "", nothing

    count, line, nothing = live.run(main())
    assert nothing, f"{line!r} answered the card"
    assert count > 1000


@pytest.mark.parametrize("hold", [0.0, 1.2])
def test_a_yes_approves_nothing_whatever_the_hold(monkeypatch, hold):
    """The hold of the third review is set to the real 1.2 s and to none (the guest tests shorten it)."""
    people(*BOTH)
    page = page_of()
    monkeypatch.setattr(T, "CARD_HOLD_S", hold)

    async def main():
        h, _ = await asked(monkeypatch, page)
        pc = h.session.tools.pending
        await answers(h, "Yes.")
        await asyncio.sleep(hold + 0.5)
        out = up(h, pc) and nothing_with_guests(page)
        await h.session.stop()
        return out

    assert live.run(main())


def test_a_yes_that_did_not_come_from_the_button_reaches_no_guest(monkeypatch):
    """The approval machinery itself is told yes for a card, as a hole in it would: the answer taking refuses it, and
    when the step is let through all the same, the skill takes no guest from a card whose button was not pressed."""
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        t = h.session.tools
        pc = t.pending
        t._decide(pc, True, "voice")
        refused = up(h, pc)
        pc.how = "voice"
        pc.decision.set_result(True)  # past every check of the conversation
        await live.until(lambda: t.pending is None, 8.0)
        await live.until(lambda: any("Yes button" in x for x in h.backend.texts), 8.0)
        await h.session.stop()
        return refused

    assert live.run(main()), "a yes that was not the button's was taken for a card"
    assert nothing_with_guests(page)


# =========================================================================== B: a yes keeps the card, and Voxling says so once


def test_a_yes_keeps_the_card_and_voxling_says_once_to_press_yes(monkeypatch):
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        pc = h.session.tools.pending
        await answers(h, "Yes.")
        await live.until(lambda: bool(notes(h)), 8.0)
        first = list(notes(h))
        await live.say_line(h, "yes, invite them")
        h.session._typed("ok")
        await asyncio.sleep(HOLD_S * 8)
        seen = (up(h, pc), nothing_with_guests(page), list(notes(h)))
        await yes_button(h, page)
        await h.session.stop()
        return first, seen

    first, (still, nothing, later) = live.run(main())
    assert len(first) == 1 and "language" in first[0], "one short sentence, in the user's language"
    assert still and nothing and later == first, "a second yes gets no second sentence: the card just stays"
    assert made(page).people == (SARA, OMAR)


@pytest.mark.parametrize("names", [("Sara", "Omar"), ("Okan", "Sara"), ("Sara", "Omar", "Kim", "Lee", "Ben")])
def test_the_question_sends_the_user_to_the_button_and_names_no_words_to_say(monkeypatch, names):
    people(*BOTH, "Okan Demir <okan@example.com>", "Kim Park <kim@example.com>", "Lee Wong <lee@example.com>",
           "Ben Stone <ben@example.com>")
    page = page_of()

    async def main():
        h, out = await asked(monkeypatch, page, names=names)
        pc = h.session.tools.pending
        ask = out["needs_confirmation"]["ask"]
        again = " ".join(T.question_for_voice(pc))
        card = guest_card.of(pc.request)
        await h.session.stop()
        return ask, again, card

    ask, again, card = live.run(main())
    for text in (ask, again):
        assert "press Yes on the card" in text and "plain yes" not in text and "exact words" not in text, text
        assert "their yes covers" not in text
    assert "yes" not in card, "the card carries no words to say for a yes"


def test_the_card_never_says_that_a_yes_can_be_said(qapp):  # noqa: F811
    i18n.set_language("en")
    c = ui.GuestCard(ui_ctx())
    try:
        c.ask(question(guest("Sara", SARA, "list", "Sara Ahmed"), guest("Kim")))
        missing = c.hint.text()
        c.rows[1].box.setText("kim@example.com")
        c._changed()
        typed = c.hint.text()
        c.ask(question(guest("Sara", SARA, "list", "Sara Ahmed"), cid="c-2", token="t-2"))
        plain = c.hint.text()
    finally:
        c._answered = True
        c.close()
        guest_card.drop("t-1")
        guest_card.drop("t-2")
    assert "address" in missing
    for text in (typed, plain):
        assert text == "To invite them, press Yes." and "say" not in text.lower()


def test_no_string_of_the_app_says_that_a_guest_card_can_be_answered_aloud():
    from pathlib import Path

    strings = json.loads((Path(i18n.__file__).parent / "locales" / "strings.json").read_text(encoding="utf-8"))
    text = json.dumps(strings, ensure_ascii=False)
    assert "You can also say yes or no" not in text and 'Say only \\"yes\\"' not in text
    assert "To say yes to this card" not in text


def test_the_models_own_confirm_sends_the_user_to_the_button(monkeypatch):
    """The model heard the user's yes and calls ``confirm``: it is told at once that only the button invites, and
    nothing waits for a spoken yes that could never count."""
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page, confirm_grace_s=30.0)
        pc = h.session.tools.pending
        out = await asyncio.wait_for(live.call_tool(h, "confirm", call_id="c9", id=pc.id, approved=True), 5.0)
        seen = (up(h, pc), nothing_with_guests(page))
        await yes_button(h, page)
        await h.session.stop()
        return out, seen

    out, (still, nothing) = live.run(main())
    assert out["ok"] is False and "press Yes on the card" in out["error"] and still and nothing
    assert made(page).people == (SARA, OMAR)


def test_the_sentence_is_said_once_whether_the_yes_or_the_models_confirm_comes_first(monkeypatch):
    people(*BOTH)
    page = page_of()

    async def main(first: str):
        h, _ = await asked(monkeypatch, page, confirm_grace_s=30.0)
        pc = h.session.tools.pending
        out = {}
        if first == "the line":
            await answers(h, "Yes.")
            await live.until(lambda: bool(notes(h)), 8.0)
        out = await asyncio.wait_for(live.call_tool(h, "confirm", call_id="c9", id=pc.id, approved=True), 5.0)
        if first == "confirm":
            await answers(h, "Yes.")
            await asyncio.sleep(HOLD_S * 8)
        said = len(notes(h)) + (PRESS in out["error"])
        await h.session.stop()
        return said, up(h, pc) or True

    for first in ("the line", "confirm"):
        said, _ = live.run(main(first))
        assert said == 1, f"{first} first: the user was told {said} times"
        guest_card.forget()


# =========================================================================== C: a no, polite words, anything else


@pytest.mark.parametrize("said", ["No.", "no thanks", "non", "nee", "لا", "cancel that"])
def test_a_plain_no_takes_the_card_away_and_saves_nothing(monkeypatch, said):
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        t = h.session.tools
        await answers(h, said)
        await live.until(lambda: t.pending is None, 8.0)
        await live.until(lambda: any("Not done" in x for x in h.backend.texts), 8.0)
        await h.session.stop()

    live.run(main())
    assert nothing_with_guests(page)


@pytest.mark.parametrize("said", ["please", "thank you", "um", "hmm", "euh", "يعني"])
def test_polite_words_and_fillers_alone_leave_the_card_up_and_say_nothing(monkeypatch, said):
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        pc = h.session.tools.pending
        await answers(h, said)
        await asyncio.sleep(HOLD_S * 8)
        out = up(h, pc) and nothing_with_guests(page) and not notes(h)
        await h.session.stop()
        return out

    assert live.run(main())


@pytest.mark.parametrize("said", ["just Sara", "Sara.", "Yes, that one.", "Sí, invítala.",
                                  "Yes, but move it to Monday", "نعم، اعزمها.", "what is her address?"])
def test_a_line_that_asks_for_a_change_takes_the_card_away_and_the_words_go_to_the_model(monkeypatch, said):
    # Until the fifth review any line that was no yes, no and no polite word took the card away ("yeah go on then"
    # was in this list). Now only a line that asks for a change does: ``tests/test_guests_review5b.py``.
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        t = h.session.tools
        await answers(h, said)
        await live.until(lambda: t.pending is None, 8.0)
        await live.until(lambda: any("Not done" in x for x in h.backend.texts), 8.0)
        await asyncio.sleep(HOLD_S * 8)
        told = [x for x in h.backend.texts if "Not done" in x]
        lines = list(t.skills.drafts.lines)
        await h.session.stop()
        return told, lines

    told, lines = live.run(main())
    assert nothing_with_guests(page)
    assert len(told) == 1 and said.replace('"', "'") in told[0], "the model has the user's words"
    # ... and the way on when they only meant yes: the same card again, and its button.
    assert "press Yes on the card" in told[0] and "plain yes" not in told[0]
    assert any(said.casefold() in line.casefold() for line in lines), "the line is part of what the user said"


@pytest.mark.parametrize("names, said", [(("Okan", "Sara"), "Okay."), (("Ben", "Sara"), "Yes."), (("Jess", "Sara"), "yes"),
                                         (("Naeem", "Sara"), "نعم")])
def test_a_yes_stays_a_yes_when_it_sounds_like_a_guests_name(monkeypatch, names, said):
    """The name rule is dropped from the answer: it guarded a spoken yes, and there is none. A yes that sounds like a
    guest's name is a yes like any other: the card stays, and Voxling says to press Yes."""
    people(*BOTH, "Okan Demir <okan@example.com>", "Ben Stone <ben@example.com>", "Jess Hall <jess@example.com>",
           "Naeem Khan <naeem@example.com>")
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page, names=names)
        pc = h.session.tools.pending
        await answers(h, said)
        await live.until(lambda: bool(notes(h)), 8.0)
        out = up(h, pc) and nothing_with_guests(page)
        await h.session.stop()
        return out

    assert live.run(main())


def test_a_filler_that_is_a_guests_name_and_then_a_yes_invite_nobody(monkeypatch):
    """Finding 1, run: "Ben." (a French filler, and a guest) left the card up, and the "Yes." after it invited both."""
    people("Ben Stone <ben@example.com>", "Sara Ahmed <sara@example.com>")
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page, names=("Ben", "Sara"))
        pc = h.session.tools.pending
        await answers(h, "Ben.")
        await live.say_line(h, "Yes.")
        await asyncio.sleep(HOLD_S * 8)
        out = nothing_with_guests(page) and (h.session.tools.pending is None or up(h, pc))
        await h.session.stop()
        return out

    assert live.run(main())


# =========================================================================== D: every route to a step with guests


def test_route_the_voices_own_skill_call(monkeypatch):
    """``LiveTools.skill`` -> ``SkillRunner.call`` -> the card: a yes said to it saves nothing, its button saves."""
    people(*BOTH)
    page = page_of()

    async def main():
        h, out = await asked(monkeypatch, page)
        pc = h.session.tools.pending
        await answers(h, "yes, invite them")
        await asyncio.sleep(HOLD_S * 8)
        before = up(h, pc) and nothing_with_guests(page)
        await yes_button(h, page)
        await h.session.stop()
        return before, out["needs_confirmation"]["what"]

    before, what = live.run(main())
    assert before and SARA in what and OMAR in what
    assert made(page).people == (SARA, OMAR) and page.emails == ["save"]


def test_route_an_act_line_that_names_the_skill(monkeypatch):
    """Finding 5, run: through ``act`` with a ``do`` line the voice's question was the line's own label, which named
    nobody and said "without sending anything", and "Yes." saved the event and emailed both. Now the question is the
    runner's own, with every guest by the whole address; a yes saves nothing; the card's button saves."""
    people(*BOTH)
    page = page_of()

    async def main():
        h = await talking(monkeypatch, page)
        await live.say_line(h, REQ + "Sara and Omar")
        out = await live.call_tool(h, "act", lines=["do " + events.NAME + " " + json.dumps(TWO)])
        t = h.session.tools
        await live.until(lambda: t.pending is not None, 8.0)
        pc = t.pending
        card = guest_card.of(pc.request)
        voice = " ".join(T.question_for_voice(pc))
        await answers(h, "Yes.")
        await asyncio.sleep(HOLD_S * 8)
        before = up(h, pc) and nothing_with_guests(page)
        await yes_button(h, page)
        await h.session.stop()
        return out, pc, card, voice, before

    out, pc, card, voice, before = live.run(main())
    assert card is not None and [g["address"] for g in card["guests"]] == [SARA, OMAR]
    for text in (pc.what, str(pc.request.get("title")), voice, json.dumps(out)):
        assert SARA in text and OMAR in text, text
        assert "without sending anything" not in text
    assert before, "a yes said to an act line's question invited someone"
    assert made(page).people == (SARA, OMAR) and page.invited == [SARA, OMAR]


def test_route_the_job_workers_own_step(monkeypatch):
    """A hand-over that names the skill: the worker's first step is the event, and it stops at the card."""
    people(*BOTH)
    page = page_of()
    model = ScriptModel([])

    async def main():
        install(monkeypatch, page)
        h, _judge = _brain(monkeypatch, model, skills())
        await h.session.start()
        said = REQ + "Sara and Omar"
        await live.say_line(h, said)
        await live.call_tool(h, "task", call_id="d1", op="delegate", text=said, skill=events.NAME, args=json.dumps(TWO))
        t = h.session.tools
        await live.until(lambda: t.pending is not None and guest_card.of(t.pending.request) is not None, 8.0)
        await live.until(lambda: any("needs the user's yes" in x for x in h.backend.texts), 8.0)
        told = [x for x in h.backend.texts if "needs the user's yes" in x]
        pc = t.pending
        await answers(h, "yes, invite them")
        await asyncio.sleep(HOLD_S * 8)
        before = up(h, pc) and nothing_with_guests(page)
        await yes_button(h, page)
        await asyncio.sleep(0.1)
        await h.session.stop()
        return before, told

    before, told = live.run(main())
    assert before, "a yes said to the worker's step invited someone"
    assert made(page).people == (SARA, OMAR) and page.invited == [SARA, OMAR]
    # The voice is sent to the button, and is not told to confirm a yes that it heard.
    assert len(told) == 1 and SARA in told[0] and OMAR in told[0] and "press Yes on the card" in told[0]
    assert "approved true" not in told[0] and "After a yes" not in told[0]


def test_route_a_step_of_a_screen_job(monkeypatch):
    """A question that nobody parks (``_ask_in_place``): a screen job's own, answered right where it is asked."""
    people(*BOTH)
    page = page_of()

    async def main():
        h = await talking(monkeypatch, page)
        await live.say_line(h, REQ + "Sara and Omar")
        t = h.session.tools
        t.skills.drafts = DraftTracker(REQ + "Sara and Omar")
        token = T.IN_SCREEN.set(True)
        try:
            step = asyncio.ensure_future(t.skills.call(events.NAME, dict(TWO), mode="background", confirm=t._raise_confirm))
        finally:
            T.IN_SCREEN.reset(token)
        await live.until(lambda: t.pending is not None and guest_card.of(t.pending.request) is not None, 8.0)
        pc = t.pending
        await live.until(lambda: any("screen job stopped at a guest card" in x for x in h.backend.texts), 8.0)
        told = [x for x in h.backend.texts if "screen job" in x]
        await answers(h, "Yes.")
        await asyncio.sleep(HOLD_S * 8)
        before = up(h, pc) and nothing_with_guests(page)
        await live.until(lambda: h.ev.pill is not None and not h.ev.pill.done(), 8.0)
        h.ev.click(True)
        out = await asyncio.wait_for(step, 8.0)
        await h.session.stop()
        return before, out, told

    before, out, told = live.run(main())
    assert before, "a yes said to a screen job's question invited someone"
    assert out["ok"] and made(page).people == (SARA, OMAR)
    # Its question is whole (a screen job's is cut at 160 characters), and it sends the user to the button.
    assert len(told) == 1 and SARA in told[0] and OMAR in told[0] and "press Yes on the card" in told[0]
    assert "waiting for the user's yes" not in told[0]


class Call:
    """One call of the real skill through the runner, with a stand-in for whoever answers its question."""

    def __init__(self, monkeypatch, page, **settings):
        install(monkeypatch, page)
        s = Settings()
        for key, value in settings.items():
            setattr(s, key, value)
        self.runner = SkillRunner(s, registry=skills())
        self.asked: list[dict] = []

    def go(self, *, button: bool, answer: bool = True, args: dict | None = None, said: str = "", confirm="ask") -> dict:
        async def ask(request):
            self.asked.append(request)
            if button and answer:
                press(guest_card.of(request))
            return answer

        self.runner.drafts = DraftTracker(said or REQ + "Sara and Omar")
        return asyncio.run(self.runner.call(events.NAME, dict(args or TWO), mode="background",
                                            confirm=ask if confirm == "ask" else confirm))


def refused_for_the_button(out: dict) -> bool:
    return out["ok"] is False and "Yes button" in out["summary"] and "invited" in out["summary"]


def test_route_any_yes_that_is_not_the_cards_button(monkeypatch):
    """Whatever stands behind ``confirm`` (the classic brain's executor, a workflow, a chain, the bench): an answer of
    yes that did not come from the card's own button saves nothing, and the result says why."""
    people(*BOTH)
    page = page_of()
    call = Call(monkeypatch, page)
    out = call.go(button=False)
    assert len(call.asked) == 1 and guest_card.of(call.asked[0]) is not None, "the card was asked for"
    assert refused_for_the_button(out) and nothing_with_guests(page), out
    assert not page.opened, "not even the form was opened"
    out = call.go(button=True)
    assert out["ok"] and made(page).people == (SARA, OMAR) and page.emails == ["save"]


@pytest.mark.parametrize("how", ["allow everything", "ask before risky actions off"])
def test_route_allow_everything_and_no_questions(monkeypatch, how):
    people(*BOTH)
    page = page_of()
    if how == "allow everything":
        monkeypatch.setattr(allow_all, "active", lambda _settings: True)
        call = Call(monkeypatch, page)
    else:
        call = Call(monkeypatch, page, confirmations=False)
    out = call.go(button=False)
    assert len(call.asked) == 1 and guest_card.of(call.asked[0]) is not None, "the card comes all the same"
    assert refused_for_the_button(out) and nothing_with_guests(page)
    out = call.go(button=True)
    assert out["ok"] and made(page).people == (SARA, OMAR)


def test_route_a_step_with_no_way_to_ask(monkeypatch):
    people(*BOTH)
    page = page_of()
    out = Call(monkeypatch, page).go(button=False, confirm=None)
    assert out["ok"] is False and nothing_with_guests(page) and not page.opened


def test_route_a_step_of_a_whole_job_skill(monkeypatch):
    """A chain's step (``runner.STEP``) asks through the same question, and needs the same button."""
    people(*BOTH)
    page = page_of()
    install(monkeypatch, page)
    steps: list[dict] = []

    async def whole_job(args, ctx):
        steps.append(await STEP.get()(events.NAME, dict(TWO)))
        return SkillResult(True, "Looked.")

    whole = FunctionSkill("test.whole_job", "A whole job that makes an event as one of its steps.",
                          {"type": "object", "properties": {}}, whole_job)
    runner = SkillRunner(Settings(), registry={**skills(), whole.name: whole})
    asked_: list = []

    def call(button: bool) -> None:
        async def confirm(request):
            asked_.append(guest_card.of(request))
            if button:
                press(guest_card.of(request))
            return True

        runner.drafts = DraftTracker(REQ + "Sara and Omar")
        asyncio.run(runner.call(whole.name, {}, mode="background", confirm=confirm))

    call(button=False)
    assert asked_ and asked_[0] is not None and refused_for_the_button(steps[0]) and nothing_with_guests(page)
    call(button=True)
    assert steps[1]["ok"] and made(page).people == (SARA, OMAR)


class Clicks:
    """The classic brain's events, which answer every question with yes; ``button``: as the card's Yes button does."""

    def __init__(self, ev, button: bool):
        self.cards: list = []

        async def confirm(request):
            ev.confirms.append(request)
            self.cards.append(guest_card.of(request))
            if button:
                press(guest_card.of(request))
            return True

        ev.confirm = confirm


@pytest.mark.parametrize("button", [False, True])
def test_route_a_step_of_a_workflow(monkeypatch, button):
    """A workflow's own run: its ``do`` line goes through the classic brain's executor (``Executor._skill``) to the
    runner and the card. An answer of yes without the card's button saves nothing and the step fails."""
    people(*BOTH)
    page = page_of()
    install(monkeypatch, page)
    brain, *_rest, ev, _planner, _ = classic([['done "x"']], skills=skills())
    clicks = Clicks(ev, button)
    wf = WF.make_workflow("Review", WF.steps_from_text(["do " + events.NAME + " " + json.dumps(TWO)]))
    out = asyncio.run(WF.WorkflowRun(wf, brain=brain, events=ev, settings=brain.d.settings, mode="background").run())
    assert clicks.cards and clicks.cards[0] is not None, "the workflow's step got the guest card"
    if button:
        assert out.state == "done" and made(page).people == (SARA, OMAR)
    else:
        assert out.state == "failed" and nothing_with_guests(page)
        assert "Yes button" in " ".join(str(r.detail) for r in out.steps)


def test_route_an_unattended_run_that_answers_every_question_with_yes(monkeypatch):
    """The bench's events say yes to everything: an event with guests is not made by them."""
    from voxling.bench.run import BenchEvents

    people(*BOTH)
    page = page_of()
    call = Call(monkeypatch, page)
    out = call.go(button=False, confirm=BenchEvents().confirm)
    assert refused_for_the_button(out) and nothing_with_guests(page)


def test_route_an_approval_played_again(monkeypatch):
    """One press approves one card, once: not the next card, not another event's, and not a plan the call brought."""
    people(*BOTH, "Eve Stone <eve@example.com>")
    page = page_of()
    call = Call(monkeypatch, page)
    assert call.go(button=True)["ok"] and made(page).people == (SARA, OMAR)
    first = guest_card.of(call.asked[0])
    # The first card's press, played again for a second event: its own card was not pressed.
    press(first)
    other = {**TWO, "title": "Budget lunch", "attendees": ["Sara", "Eve"]}
    out = call.go(button=False, args=other, said=REQ.replace("Budget review", "Budget lunch") + "Sara and Eve")
    assert refused_for_the_button(out) and page.invited == [SARA, OMAR], out
    # A plan that came with the call, with guests of its own and the token of a card that was pressed.
    forged = {G.KEY: [G.Guest("Eve", "eve@example.com", G.GIVEN).to_dict()], G.TOKEN: first["token"], "title": "Budget lunch"}
    press(first)
    out = call.go(button=False, args={**other, "_plan": forged},
                  said=REQ.replace("Budget review", "Budget lunch") + "Sara and Eve")
    assert out["ok"] is False and "eve@example.com" not in page.invited


def test_route_the_models_confirm_for_a_card_that_was_answered(monkeypatch):
    """``confirm`` for a question that ended with a no gives that answer back, and starts nothing."""
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        t = h.session.tools
        pc = t.pending
        await live.until(lambda: h.ev.pill is not None, 8.0)
        h.ev.click(False)
        await live.until(lambda: t.pending is None, 8.0)
        out = await live.call_tool(h, "confirm", call_id="c9", id=pc.id, approved=True)
        await asyncio.sleep(HOLD_S * 8)
        await h.session.stop()
        return out

    out = live.run(main())
    assert out["ok"] is False and nothing_with_guests(page)


def test_only_the_cards_yes_button_leaves_the_mark(qapp):  # noqa: F811
    """``ui.guest_card``: the press of Yes marks the card as approved (``guest_card.press``); "Don't invite", a card
    that is taken away, and a Yes that is not ready yet leave no mark."""
    def card(token, *guests):
        c = ui.GuestCard(ui_ctx())
        c.ask(question(*guests, cid="c-" + token, token=token))
        c._armed = True
        c._update()
        return c

    sara = guest("Sara", SARA, "list", "Sara Ahmed")
    made_: list = []
    try:
        yes, no, away, unready = card("p1", sara), card("p2", sara), card("p3", sara), card("p4", sara, guest("Kim"))
        made_ += [yes, no, away, unready]
        yes._answer(True)
        no._answer(False)
        away.resolved("c-p3")
        unready._answer(True)
        got = [guest_card.pressed(t) for t in ("p1", "p2", "p3", "p4")]
        again = guest_card.pressed("p1")
    finally:
        for c in made_:
            c._answered = True
            c.close()
        for t in ("p1", "p2", "p3", "p4"):
            guest_card.drop(t)
    assert got == [True, False, False, False] and again is False, "one press, for one card, used once"


def test_a_press_goes_with_its_card():
    """A card that is taken away or dropped is not approved by a press that was made on it."""
    card = {"kind": "guests", "token": "w1", "guests": [guest("Sara", SARA, "list", "Sara Ahmed")]}
    guest_card.press("w1")
    guest_card.withdraw(card, "just Sara")
    guest_card.press("w2")
    guest_card.drop("w2")
    guest_card.press("")
    assert [guest_card.pressed(t) for t in ("w1", "w2", "", "never")] == [False, False, False, False]


def test_a_sealed_card_counts_only_where_a_spoken_yes_may_approve(monkeypatch):
    """``guest_card.seal`` is what a spoken yes left on a card. With the switch off it approves nothing."""
    guest_card.seal("s1")
    assert guest_card.pressed("s1") is False
    monkeypatch.setattr(C, "SPOKEN_YES", True)
    assert guest_card.pressed("s1") is True


def test_the_words_that_turn_down_what_was_typed():
    for line in ("No.", "no wait", "Not that one", "that's wrong", "Don't use that", "the other address", "non", "pas celle-là",
                 "nee", "dat is fout", "no, esa no", "está mal", "لا", "هذا غلط", "مش هذا"):
        assert C.rejects(line), line
    for line in ("", "and add Omar too", "make it an hour later", "Sara's work address", "y añade a Omar", "ajoute Omar",
                 "en Omar ook", "وأضف عمر"):
        assert not C.rejects(line), line
    assert all(w == C.fold(w) and " " not in w for w in C.WRONG)


def test_the_skill_takes_guests_only_from_a_card_whose_button_was_pressed():
    plan = G.found([G.Guest("Sara", SARA, G.GIVEN)], emails=True)
    with pytest.raises(G.NotPressed):
        G.settle(plan)
    guest_card.put(plan[G.TOKEN], {0: "sara.ahmed@example.com"})
    with pytest.raises(G.NotPressed):
        G.settle(plan)
    assert guest_card.peek(plan[G.TOKEN]) == {}, "what was typed on a card that was not approved goes with it"
    guest_card.put(plan[G.TOKEN], {0: "sara.ahmed@example.com"})
    guest_card.press(plan[G.TOKEN])
    people_, missing = G.settle(plan)
    assert [g.address for g in people_] == ["sara.ahmed@example.com"] and not missing
    with pytest.raises(G.NotPressed):
        G.settle(plan)


def test_a_change_that_adds_a_guest_needs_the_button_too(monkeypatch):
    from tests.test_guests import week_of

    people(*BOTH)
    page = week_of()
    install(monkeypatch, page)
    runner = SkillRunner(Settings(), registry=skills())
    cards: list = []

    def go(button: bool) -> dict:
        async def confirm(request):
            cards.append(guest_card.of(request))
            if button:
                press(guest_card.of(request))
            return True

        runner.drafts = DraftTracker("Add Omar to the dummy event")
        return asyncio.run(runner.call(events.NAME, {"action": "change", "title": "dummy event", "app": "google",
                                                     "when": "1 January 2027 at 7 pm", "attendees": ["Omar"]},
                                       mode="background", confirm=confirm))

    out = go(button=False)
    assert cards and cards[0] is not None and refused_for_the_button(out), out
    assert page.events[1].people == () and not page.invited
    out = go(button=True)
    assert out["ok"] and page.events[1].people == (OMAR,) and page.invited == [OMAR], out


# =========================================================================== E: what was typed, after a no in words


@pytest.mark.parametrize("said, carried", [
    ("No wait, use Sara's usual address", False), ("that address is wrong", False), ("not that one", False),
    ("non, l'autre adresse", False), ("nee, dat is fout", False), ("لا، هذا غلط", False), ("no, eso está mal", False),
    ("and add Omar too", True), ("make it an hour later", True),
])
def test_an_address_the_user_rejected_in_words_is_not_carried_to_the_next_card(monkeypatch, said, carried):
    """Finding 12: sarra@ typed on card 1, then "No wait, use Sara's usual address", and card 2 named the typed one
    once more. What was typed is not carried when the line that took the card away says no or that something is wrong."""
    people(*BOTH)
    page = page_of()
    typo = "sarra@example.com"

    async def main():
        h, _ = await asked(monkeypatch, page, names=("Sara",))
        t = h.session.tools
        guest_card.put(guest_card.of(t.pending.request)["token"], {0: typo})
        await answers(h, said)
        await live.until(lambda: t.pending is None, 8.0)
        await call_skill(h, "t2", name=events.NAME, args=json.dumps({**ARGS, "attendees": ["Sara"]}))
        pc = t.pending
        card = guest_card.of(pc.request)
        seen = ([g["address"] for g in card["guests"]], f"{pc.what} {pc.why}")
        await h.session.stop()
        return seen

    shown, text = live.run(main())
    assert shown == ([typo] if carried else [SARA])
    assert (typo in text) == carried


# =========================================================================== F: what the voice is told for good


def test_the_live_instruction_sends_the_user_to_the_button():
    text = live_prompt.__dict__.get("SKILLS_RULES") or ""
    whole = "\n".join(str(v) for v in vars(live_prompt).values() if isinstance(v, str))
    assert "press Yes on" in whole and "guest card" in whole, text
