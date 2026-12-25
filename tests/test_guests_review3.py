"""The third review of the guests-by-name work (24 Dec 2026): a spoken yes to a guest card is a line of one table.

Three rounds of weighing the words of an answer each left a hole: a yes with a pronoun for one person ("sí, invítala")
still invited everyone on the card. So nothing is weighed any more (``core.card_answer``): the whole line, folded, is a
line of a fixed table of plain yeses or it is no yes; a word that may be what a guest of the card is called beats the
table; and the yes counts only when it was begun after the card was shown and nothing more was said for a moment.

Everything here runs on stand-ins: the made-up Google Calendar page, the fake voice service and clock. Addresses are at
example.com and the names are made up.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace as Item

import pytest

from tests import test_live_session as live
from tests.test_allow_all import qapp  # noqa: F401 - the offscreen app
from tests.test_calendar_events import _runner, clock, launched, outlook  # noqa: F401 - fixtures
from tests.test_guest_card_ui import guest, question
from tests.test_guests import HOLD_S, INVITES, OMAR, SAID, SARA, change, fast, made, make, page_of, people, week_of  # noqa: F401
from tests.test_guests_live import ARGS, _home, answers, nothing_with_guests, skills, talking  # noqa: F401
from tests.test_guests_office import Asking
from tests.google_page import install
from tests.test_guests_review import SIX, SIX_SAID, asked_card, shut  # noqa: F401
from tests.test_job_latency import _brain
from tests.test_live_job_worker import ScriptModel
from tests.test_live_tools import call_skill
from voxling.brain import history
from voxling.brain import workflows as WF
from voxling.brain.live import answers as A
from voxling.brain.live import silent
from voxling.brain.live import tools as T
from voxling.brain.live.base import LiveEvent
from voxling.core import card_answer as C
from voxling.core import guest_card
from voxling.core import people as P
from voxling.skills import calendar_change as ch
from voxling.skills import events, runner as R
from voxling.skills import guests as G
from voxling.ui import guest_card as ui
from voxling.ui import i18n


@pytest.fixture(autouse=True)
def spoken_yes(monkeypatch):
    """These tests hold the table and the timing of a spoken yes. Since the fourth review (25 Dec 2026) a spoken yes
    approves no guest card (``core.card_answer.SPOKEN_YES`` is False: tests/test_guests_review4.py). They run with the
    switch on, so that the code which is kept for the day it may be turned on stays as this review left it."""
    from voxling.core import card_answer

    monkeypatch.setattr(card_answer, "SPOKEN_YES", True)


REQ = "Create an event called Budget review on Friday at 7 pm in my Google calendar and invite "
BOTH = ("Sara Ahmed <sara@example.com>", "Omar Hassan <omar@example.com>")
LANGS = ("en", "es", "fr", "nl", "ar")


def card_of(*guests: tuple[str, str, str], **more) -> dict:
    """A card of (what was said, the address, the name) each."""
    return {"kind": "guests", "guests": [{"said": s, "address": a, "source": "list" if n else "given", "name": n}
                                         for s, a, n in guests], **more}


S_, O_, K_ = ("Sara", SARA, "Sara Ahmed"), ("Omar", OMAR, "Omar Hassan"), ("Kim", "kim@example.com", "Kim Park")
ONE, TWO, THREE = card_of(S_), card_of(S_, O_), card_of(S_, O_, K_)


def to(card: dict, said) -> str | None:
    return A.answer_to_card(said, "", card)


def named(text: str) -> set[str]:
    """The addresses a question names."""
    from voxling.skills.google_calendar import addresses_in

    return addresses_in(text)


# =========================================================================== A: the table

# The lines the third review ran or classified (rev4/a3.py), as they stood in its report.
ONE_PERSON = [
    "Sí, invítala.", "sí, invítalo", "sí, invítale", "invítala", "sí, agrégala", "sí, añádelo", "sí, envíale", "Oui, lui.",
    "oui, invite-la", "oui, invite-le", "oui, invitez-la", "oui, ajoute-la", "oui, envoie-lui", "oui, la", "Ja, nodig hem uit.",
    "ja, hem", "ja, die", "ja, deze", "ja, stuur hem", "nodig hem uit", "ja, nodig haar uit", "نعم، اعزمها.", "نعم اعزمه",
    "نعم ادعه", "نعم ادعها", "نعم لها", "نعم له", "ايوه ده", "ايوه دي", "نعم هذا", "نعم هذه", "نعم ضيفها", "نعم ابعتلها",
    "نعم ارسل له", "اعزمها", "Yes, that one.", "yes, this one", "yes, invite her", "yes, invite him", "yes, her", "yes, him",
    "yes, the first one", "sí, ella", "sí, él", "oui, elle", "ja, haar", "نعم هي", "نعم هو"]
A_CHANGE = [
    "Move it.", "yes, move it", "rename it", "Rename it.", "replace them", "copy them", "forward it", "share it", "post it",
    "yes, save a draft", "Mail.", "Book.", "Copy.", "Share.", "Write.", "sí, muévelo", "oui, déplace-le", "ja, verplaats het",
    "نعم انقله", "delete it", "change it", "edit it", "update it", "reschedule it", "postpone it"]
REFUSED_BEFORE = [  # finding 12: a full yes that was taken for a change, or for no answer at all
    "yes, send it to them", "yes, send the invitations", "correct", "yes, correct", "all good", "just do it", "just send it",
    "both please", "sí, a ellos", "oui, eux", "ja, nodig hen uit", "نعم ادعهما", "right", "fine", "exactly", "perfect", "great",
    "All right.", "all right", "alright", "yes, all right", "yes", "Yes.", "yes please", "yeah go ahead", "sure, invite them",
    "ok send it", "do it", "نعم", "ايوه", "تمام", "oui", "d'accord", "sí", "vale", "ja", "doe maar", "yes, go for it",
    "yes, that's right", "that's right", "yes, thanks", "yep, both", "ok both", "send it to both", "invite both",
    "invite everyone", "sí, envíales la invitación", "نعم ابعت الدعوات"]


@pytest.mark.parametrize("said", ONE_PERSON)
def test_a_yes_with_a_word_for_one_person_is_no_yes(said):
    """Finding 1, the blocker: "Sí, invítala." was YES, and both guests were saved and emailed."""
    assert to(TWO, said) == A.CHANGED
    assert to(THREE, said) == A.CHANGED


@pytest.mark.parametrize("said", A_CHANGE)
def test_a_verb_that_asks_for_a_change_is_no_yes(said):
    """Finding 5: "Move it." counted as the card's own step, so the event was saved at the old time with both guests."""
    assert to(TWO, said) == A.CHANGED


@pytest.mark.parametrize("said", REFUSED_BEFORE)
def test_an_ordinary_yes_is_a_line_of_the_table(said):
    """Finding 12 (and "All right." of finding 6): these were refused, every round."""
    assert to(TWO, said) == A.YES


@pytest.mark.parametrize("lang", LANGS)
def test_no_line_of_the_table_holds_a_word_for_one_person_a_number_or_a_change(lang):
    """The table is written out, so this reads all of it: no line of any language, for any number of guests, holds a
    singular pronoun, "that one", "this one", a number or a verb of change (``card_answer.NEVER``)."""
    assert C.NEVER[lang].strip()
    for guests in (0, 1, 2, 3, 4, 5, 6, 7):
        assert list(C.unsafe(lang, guests)) == [], (lang, guests)


@pytest.mark.parametrize("lang", LANGS)
def test_what_is_a_line_of_the_table_is_a_yes_and_nothing_beside_it_is(lang):
    lines = sorted(C.lines(lang, 2))
    assert len(lines) > 1000 and len(set(lines)) == len(lines)
    for line in lines[::23]:
        assert to(TWO, line) == A.YES, line
        assert to(TWO, line + " sara") == A.CHANGED, line  # no word is stripped: a name after it is a change
        assert to(TWO, "omar " + line) == A.CHANGED, line
        assert to(TWO, line + "?") == A.CHANGED, line  # a question about the card is no yes to it
    never = [w.strip() for w in C.NEVER[lang].split(",") if w.strip()]
    for line in lines[::211]:
        for word in never:
            assert to(TWO, f"{line} {word}") == A.CHANGED, (line, word)


def test_a_line_is_a_yes_in_one_language_and_whole():
    for said in ("yes, allemaal", "sí, both", "oui, go ahead", "ja, invite them", "نعم, send it", "yes yes yes go ahead ok"):
        assert to(TWO, said) == A.CHANGED, said
    for said in ("YES!", "Yes...", "  yes ,  go ahead. ", "Sí.", "SI", "Oui !", "d’accord", "d'accord", "نَعَم", "أيوه", "ايوة"):
        assert to(TWO, said) == A.YES, said  # case, punctuation, accents and Arabic letter forms are folded


@pytest.mark.parametrize("card, said, kind", [
    (TWO, "yes, both", A.YES), (TWO, "both", A.YES), (TWO, "oui, les deux", A.YES), (TWO, "sí, los dos", A.YES),
    (TWO, "ja, allebei", A.YES), (TWO, "نعم الاثنين", A.YES), (THREE, "yes, both", A.CHANGED), (ONE, "yes, both", A.CHANGED),
    (THREE, "oui, les deux", A.CHANGED), (THREE, "yes, all three", A.YES), (THREE, "sí, los tres", A.YES),
    (THREE, "نعم الثلاثة", A.YES), (TWO, "yes, all three", A.CHANGED), (THREE, "yes, all four", A.CHANGED),
    (TWO, "yes, invite all 2", A.CHANGED), (TWO, "yes, the 2 of them", A.CHANGED), (TWO, "yes, 2", A.CHANGED),
    (TWO, "yes, two", A.CHANGED), (THREE, "yes, everyone", A.YES), (ONE, "yes, all of them", A.YES)])
def test_both_counts_on_a_card_of_two_and_all_three_on_a_card_of_three(card, said, kind):
    """Who says "both" to three guests has two of them in mind; a bare number is never a yes."""
    assert to(card, said) == kind


@pytest.mark.parametrize("said", ["yes?", "okay?", "all of them?", "نعم؟", "¿sí?", "both?", "yes, go ahead?"])
def test_a_line_that_asks_is_never_a_yes(said):
    assert to(TWO, said) == A.CHANGED


@pytest.mark.parametrize("said, kind", [
    ("no", A.NO), ("No.", A.NO), ("no thanks", A.NO), ("no, thank you", A.NO), ("cancel it", A.NO), ("don't send it", A.NO),
    ("no, don't invite anyone", A.NO), ("لا", A.NO), ("non", A.NO), ("nee", A.NO), ("no, gracias", A.NO),
    ("no, just Sara", A.CHANGED), ("not Omar", A.CHANGED), ("no Omar", A.CHANGED), ("wait", A.CHANGED),
    ("um", None), ("thanks", None), ("please", None), ("", None), ("...", None)])
def test_a_plain_no_is_an_exact_list_too_and_polite_words_alone_leave_the_card_up(said, kind):
    assert to(TWO, said) == kind


@pytest.mark.parametrize("lines, kind", [
    (["Yes,", "just Sara."], A.CHANGED), (["Yes.", "Actually remove Omar."], A.CHANGED),
    (["Yes, invite", "only Sara."], A.CHANGED), (["Invite them", "except Omar."], A.CHANGED),
    (["Yes", "but not Omar"], A.CHANGED), (["Yes", "please"], A.YES), (["Yes", "go ahead"], A.YES),
    (["Yes.", "Yes."], A.YES), (["yes", "um"], A.YES), (["Yes.", "No."], A.NO), (["Yes", "no, don't"], A.NO),
    (["um"], None), (["um", "thanks"], None), (["Yes", "her"], A.CHANGED), (["Yes", "that one"], A.CHANGED)])
def test_lines_said_one_after_the_other_are_judged_as_one_answer(lines, kind):
    """Finding 2: the rest of the sentence came 0.2 s later as a line of its own, after the yes had acted."""
    assert to(TWO, lines) == kind


def test_the_old_grammar_is_gone():
    """No verb families, no stripping, no verbs built by rule: the parts that weighed an answer to a card are not there,
    and an answer to a card goes nowhere near the ones that weigh an answer to an ordinary question."""
    import inspect

    for gone in ("_EVERYONE", "_BOTH", "_HOW_MANY", "_COUNTED", "_INVITE", "_CARD_STEP", "_NOBODY", "_LIMITS", "_everyone",
                 "_names_a_guest"):
        assert not hasattr(A, gone), gone
    source = inspect.getsource(C)
    for word in ("answer_kind", "_VERBS", "_FAMILY", "_OBJECTS", "_FILLER", "import answers", "from voxling.brain"):
        assert word not in source, word
    seen = []
    real = A.answer_kind
    A.answer_kind = lambda *a, **k: seen.append(a) or real(*a, **k)
    try:
        assert to(TWO, "yes, invite them") == A.YES and to(TWO, "yes, her") == A.CHANGED and seen == []
    finally:
        A.answer_kind = real
    assert to(None, "yes, Sara") == A.answer_kind("yes, Sara", "", fresh=True)  # an ordinary question: as before


# =========================================================================== B: a name of the card beats the table


def with_(said: str, name: str, address: str = "") -> dict:
    return card_of((said, address or f"{said.lower()}@example.com", name), O_)


NAMES = [  # findings 6 and 9: (the card, a line of the table that may be this guest's name)
    (with_("Naeem", "Naeem Khan"), "نعم"), (with_("Okan", "Okan Demir"), "Okay."), (with_("Theo", "Theo Park"), "yes, invite them"),
    (with_("Theo", "Theo Park"), "yes, all of them"), (with_("Beth", "Beth Ray"), "yes, both"),
    (card_of(S_, ("Omar", "all@example.com", "Omar Hassan")), "yes, all of them"),
    (with_("Tom", "Tom Wright", "tom.wright@example.com"), "yes, right"),
    (with_("Tom", "Tom Wright", "tom.wright@example.com"), "yes, all right"), (with_("Kay", "Kay Lee"), "yes, okay"),
    (with_("Kay", "Kay Lee"), "okay"), (with_("Valentina", "Valentina Ruiz"), "vale"),
    (with_("Al", "Al Green"), "yes, all of them"), (with_("Al", "Al Green"), "all right"),
    (with_("Leslie", "Leslie Park"), "oui, les deux"), (with_("Clara", "Clara Diaz"), "claro"),
    (with_("Prima", "Prima Rossi"), "prima"), (with_("زين", "زين محمد", "z@example.com"), "زين"),
]


@pytest.mark.parametrize("card, said", NAMES)
def test_a_word_that_may_be_a_guests_name_is_no_yes_for_that_card(card, said):
    assert to(TWO, said) == A.YES, "control: it is a line of the table"
    assert to(card, said) == A.CHANGED and C.beaten(said, card)


@pytest.mark.parametrize("card, said", NAMES)
def test_such_a_card_names_a_phrase_that_does_not_collide_so_it_never_loops(card, said):
    safe = C.safe_yes(card)
    assert set(safe) == set(LANGS) and all(safe.values()), safe
    for lang, phrase in safe.items():
        assert to(card, phrase) == A.YES, (lang, phrase)
        assert phrase in [p.strip() for p in C.TABLE[lang].order.split(",")]


@pytest.mark.parametrize("card, said", [
    (with_("Tom", "Tom Lee"), "تمام"), (with_("Ali", "Ali Hassan"), "يلا"), (with_("Ali", "Ali Hassan"), "نعم"),
    (with_("Naeem", "Naeem Khan"), "ايوه"), (with_("Naeem", "Naeem Khan"), "yes"), (with_("Okan", "Okan Demir"), "yes"),
    (with_("Jan", "Jan de Vries"), "oui, les deux"), (with_("Jan", "Jan de Vries"), "definitely")])
def test_a_yes_word_that_is_nobodys_name_stays_a_yes(card, said):
    """Finding 6, the loop: "تمام" was refused for Tom Lee and "يلا" for Ali. Across scripts a word is a name only when
    it reads as the same sounds; within one script the rule is as strict as before."""
    assert to(card, said) == A.YES


def test_an_ordinary_card_is_not_special():
    for card in (ONE, TWO, THREE, with_("Tom", "Tom Lee"), with_("Ali", "Ali Hassan"), with_("Jan", "Jan de Vries"),
                 card_of(("سارة", SARA, "سارة أحمد"), ("عمر", OMAR, "عمر حسن"))):
        assert C.safe_yes(card) == {}, card


@pytest.mark.parametrize("card, said", [
    (card_of(S_, ("Omar", "all@example.com", "Omar Hassan")), "yes, all of them"),  # the part of the address before the @
    (card_of(S_, ("al.green@example.com", "al.green@example.com", "")), "yes, all"),  # ... split at its dots
    (card_of(S_, ("Theo", "", "")), "yes, invite them"),  # the word that was said, with no name and no address yet
    (card_of(S_, ("B", "b.ray@example.com", "Beth Ray")), "yes, both"),  # the name
    ({"kind": "guests", "guests": [{"said": "K", "address": "", "name": "", "options": [
        {"name": "Okan Demir", "address": "o.demir@example.com", "source": "list"}]}]}, "okay"),  # a person it could be
    ({"kind": "guests", "guests": [{"said": "K", "address": "", "name": "", "options": [
        {"name": "", "address": "okan@example.com", "source": "passed"}]}]}, "okay"),  # ... and that person's address
])
def test_every_way_a_guest_may_be_called_is_a_mark_of_the_card(card, said):
    assert to(card, said) == A.CHANGED and C.safe_yes(card)


def test_the_question_of_such_a_card_names_the_words_that_count(monkeypatch):
    card = G.card({"_plan": {"title": "Budget review", "start": "2026-12-25T19:00:00", "app": "google", "email": True,
                             **G.found([G.Guest("Okan", "okan@example.com", "list", "Okan Demir"),
                                        G.Guest("Omar", OMAR, "list", "Omar Hassan")], emails=True, notice=(INVITES,))},
                   "app": "google", "title": "Budget review"})
    assert card["yes"] == {"en": "yes", "es": "sí", "fr": "oui", "nl": "ja", "ar": "نعم"}
    ask = T.guests_ask(2, card)
    for word in ('"yes" (en)', '"oui" (fr)', '"نعم" (ar)', "the Yes button on the card", "never taken for"):
        assert word in ask, (word, ask)
    plain = G.card({"_plan": {"title": "Budget review", "start": "2026-12-25T19:00:00", "app": "google", "email": True,
                              **G.found([G.Guest("Sara", SARA, "list", "Sara Ahmed")], emails=True, notice=(INVITES,))},
                    "app": "google", "title": "Budget review"})
    assert "yes" not in plain and T.yes_words(plain) == "" and "sounds like a way to say yes" not in T.guests_ask(1, plain)
    assert "press Yes on the card" in T.yes_words({"yes": {"en": ""}}) and T.GUESTS_PLAIN in ask


def test_the_card_itself_names_no_words_to_say(qapp, monkeypatch):  # noqa: F811
    """Until the fourth review the card showed the words that count as its yes. It shows its Yes button now, whatever
    words a card may carry (``card_answer.SPOKEN_YES``; tests/test_guests_review4.py)."""
    monkeypatch.setattr(ui, "ARM_MS", 0)
    c = asked_card(qapp)
    try:
        q = question(guest("Okan", "okan@example.com", "list", "Okan Demir"))
        for n, words in enumerate(({"en": "yes", "ar": "نعم"}, {"en": "", "ar": ""}, None)):
            q["card"].pop("yes", None)
            if words is not None:
                q["card"]["yes"] = words
            c.ask({**q, "id": f"c-{n}"})
            assert c.hint.text() == "To invite them, press Yes."
    finally:
        shut(c)


# =========================================================================== C: the blockers, through the live session


async def asked(monkeypatch, page, names=("Sara", "Omar"), said="", **settings):
    """The voice conversation with a guest card up for these guests, on the made-up calendar and the real skill."""
    h = await talking(monkeypatch, page, **settings)
    await live.say_line(h, said or REQ + " and ".join(names))
    out = await call_skill(h, name=events.NAME, args=json.dumps({**ARGS, "attendees": list(names)}))
    assert h.session.tools.pending is not None and guest_card.of(h.session.tools.pending.request) is not None, out
    return h, out


@pytest.mark.parametrize("said", ["Sí, invítala.", "Oui, lui.", "Oui, invite-la.", "Ja, nodig hem uit.", "نعم، اعزمها.", "نعم لها",
                                  "Yes, that one."])
def test_a_spoken_yes_that_means_one_guest_invites_nobody(monkeypatch, said):
    """Finding 1, run: each of these saved the event with both guests and emailed both."""
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        t = h.session.tools
        await answers(h, said)
        await live.until(lambda: t.pending is None, 8.0)
        await live.until(lambda: any("not a plain yes" in x for x in h.backend.texts), 8.0)
        gone = nothing_with_guests(page)
        await answers(h, "Yes.")  # ... and a yes after it finds no card
        await asyncio.sleep(HOLD_S * 6)
        await h.session.stop()
        return gone

    assert live.run(main())
    assert nothing_with_guests(page) and not page.opened, (made(page), page.invited, page.emails)


@pytest.mark.parametrize("gap", [0.0, 0.3])
@pytest.mark.parametrize("first, then", [("Yes,", "just Sara."), ("Yes.", "Actually remove Omar."), ("Yes, invite", "only Sara."),
                                         ("Invite them", "except Omar."), ("Yes", "but not Omar")])
def test_the_rest_of_the_sentence_is_heard_before_a_yes_acts(monkeypatch, first, then, gap):
    """Finding 2, run: two finished lines 0.0 to 0.3 s apart, and both guests were invited by the first."""
    monkeypatch.setattr(T, "CARD_HOLD_S", 0.8)
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        t = h.session.tools
        pc = t.pending
        await answers(h, first)
        held = list(pc.held)
        await asyncio.sleep(gap)
        early = pc.decision.done()
        await live.say_line(h, then)
        await live.until(lambda: t.pending is None, 8.0)
        await live.until(lambda: any("not a plain yes" in x for x in h.backend.texts), 8.0)
        await asyncio.sleep(1.0)  # longer than the hold: nothing comes of the first line any more
        await h.session.stop()
        return h, held, early

    h, held, early = live.run(main())
    assert held == [first] and not early, "the yes was held, and had not acted when the rest came"
    assert nothing_with_guests(page) and not page.opened, (made(page), page.invited, page.emails)
    note = next(x for x in h.backend.texts if "not a plain yes" in x)
    assert f"{first} {then}".rstrip(".") in note, note  # the voice is told the whole of it


def test_a_plain_yes_acts_after_the_hold_and_not_before(monkeypatch):
    monkeypatch.setattr(T, "CARD_HOLD_S", 0.6)
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        pc = h.session.tools.pending
        await answers(h, "Yes.")
        await asyncio.sleep(0.3)
        early = (pc.decision.done(), made(page), list(pc.held))
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()
        return early

    done, event, held = live.run(main())
    assert not done and event is None and held == ["Yes."]
    assert made(page).people == (SARA, OMAR) and page.invited == [SARA, OMAR]


@pytest.mark.parametrize("first, then", [("Yes,", "please."), ("Yes", "go ahead"), ("Yes.", "thanks"), ("Okay", "invite them")])
def test_a_yes_that_goes_on_as_a_yes_is_one(monkeypatch, first, then):
    monkeypatch.setattr(T, "CARD_HOLD_S", 0.5)
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        await answers(h, first)
        await asyncio.sleep(0.2)
        await live.say_line(h, then)
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()

    live.run(main())
    assert made(page).people == (SARA, OMAR)


def test_a_yes_is_not_taken_while_the_user_is_still_speaking(monkeypatch):
    """The hold ends only when they are quiet: words begun after the yes are on their way as a line."""
    monkeypatch.setattr(T, "CARD_HOLD_S", 0.2)
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        t, s = h.session.tools, h.session
        pc = t.pending
        await answers(h, "Yes,")
        h.clock.advance(0.3)
        s._speech_at = h.clock()  # the detector hears them begin to speak again, and no line of that is finished yet
        await asyncio.sleep(0.8)
        waiting = not pc.decision.done() and made(page) is None
        await live.say_line(h, "just Sara.")
        await live.until(lambda: t.pending is None, 8.0)
        await asyncio.sleep(0.5)
        await h.session.stop()
        return waiting

    assert live.run(main()), "the yes acted while the user was speaking"
    assert nothing_with_guests(page) and not page.opened


def test_a_yes_under_speech_that_does_not_end_is_not_taken_and_the_voice_asks_again(monkeypatch):
    monkeypatch.setattr(T, "CARD_HOLD_S", 0.1)
    monkeypatch.setattr(T, "CARD_HOLD_MAX_S", 0.4)
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        t, s = h.session.tools, h.session
        pc = t.pending
        await answers(h, "Yes")
        h.clock.advance(0.3)
        s._speech_at = h.clock()
        await live.until(lambda: any("does not count" in x for x in h.backend.texts), 8.0)
        still = t.pending is pc and not pc.decision.done() and pc.held == [] and pc.hold is None
        await h.session.stop()
        return still

    assert live.run(main())
    assert nothing_with_guests(page)


# =========================================================================== D: a yes said before the card was shown


def test_a_yes_with_no_word_on_when_it_was_said_does_not_count_and_the_voice_asks_once_more(monkeypatch):
    """Finding 3, run: "Yes." written out as the card came up, timing unknown, approved it."""
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        t = h.session.tools
        pc = t.pending
        await live.say_line(h, "Yes.")  # at once: the clock has not moved, and nothing heard them begin to speak
        await asyncio.sleep(HOLD_S * 6)
        first = (t.pending is pc and not pc.decision.done(), made(page), sum("does not count" in x for x in h.backend.texts))
        await live.say_line(h, "Yes.")
        await asyncio.sleep(HOLD_S * 6)
        second = (t.pending is pc and not pc.decision.done(), made(page), sum("does not count" in x for x in h.backend.texts))
        note = next(x for x in h.backend.texts if "does not count" in x)
        await answers(h, "Yes.")  # said to the card: now it counts
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()
        return first, second, note

    first, second, note = live.run(main())
    assert first == (True, None, 1) and second == (True, None, 1), "the card stays, and the voice is told once"
    assert SARA in note and OMAR in note and "press Yes on the card" in note and T.GUESTS_PLAIN in note
    assert made(page).people == (SARA, OMAR)


@pytest.mark.parametrize("begun, stopped, later, counts", [
    (-0.5, -3.0, 1.0, False),  # begun half a second before the card came up, and still speaking as it did
    (-0.5, -3.0, 30.0, False),  # ... however late the line is written out
    (0.2, -3.0, 5.0, False),  # begun as the card came up: not said to it
    (1.0, -3.0, 1.5, True),  # begun after the card was shown: it counts, also when the line comes soon
    (-2.0, -1.0, 1.0, False),  # quiet as the card came up, no start heard since, and the line comes too soon
    (-2.0, -1.0, 4.0, True),  # ... and later than words said before the card can be written out
])
def test_a_yes_counts_only_when_it_was_begun_after_the_card_was_shown(monkeypatch, begun, stopped, later, counts):
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        t, s = h.session.tools, h.session
        pc = t.pending
        s._speech_at, s._quiet_at = pc.raised_at + begun, pc.raised_at + stopped
        h.clock.advance(later)
        await live.say_line(h, "Yes.")
        if counts:
            await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        else:
            await asyncio.sleep(HOLD_S * 6)
        out = (t.pending is pc and not pc.decision.done(), made(page) is not None)
        await h.session.stop()
        return out

    assert live.run(main()) == ((False, True) if counts else (True, False))


def test_a_yes_said_as_a_new_card_replaces_the_old_one_approves_neither(monkeypatch):
    """Finding 3, run: the card of Sara waited, the model called again with Sara and Omar, and "Yes." said as the second
    card came up invited both."""
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page, names=("Sara",))
        t = h.session.tools
        first = t.pending
        h.clock.advance(4.0)
        h.backend.push(LiveEvent("tool_call", call_id="t2", name="skill",
                                 args={"name": events.NAME, "args": json.dumps({**ARGS, "attendees": ["Sara", "Omar"]})}))
        await live.until(lambda: h.backend.result("t2") is not None, 8.0)
        second = t.pending
        await live.say_line(h, "Yes.")  # as the second card comes up
        await asyncio.sleep(HOLD_S * 8)
        out = (first, second, made(page), second is not None and not second.decision.done())
        await h.session.stop()
        return out

    first, second, event, waits = live.run(main())
    assert event is None and not page.invited and not page.emails, "a yes to a card nobody had seen invited someone"
    if second is not None and second is not first:
        assert waits and second.raised_at > first.raised_at  # a new card starts anew


@pytest.mark.parametrize("typed, after, saved", [("yes", 0.0, False), ("yes", 4.0, True), ("ok", 1.0, True),
                                                 ("just Sara", 4.0, False), ("yes sara", 4.0, False)])
def test_a_typed_answer_goes_by_the_same_table(monkeypatch, typed, after, saved):
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        h.clock.advance(after)
        h.session._typed(typed)
        if saved:
            await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        else:
            await asyncio.sleep(HOLD_S * 8)
        await h.session.stop()

    live.run(main())
    assert (made(page) is not None) == saved and (not saved or made(page).people == (SARA, OMAR))


def test_the_models_own_confirm_never_approves_a_card(monkeypatch):
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        h.clock.advance(4.0)
        h.backend.push(LiveEvent("tool_call", call_id="c1", name="confirm", args={"approved": True}))
        await asyncio.sleep(0.8)
        await h.session.stop()

    live.run(main())
    assert nothing_with_guests(page)


def test_a_verb_of_change_and_then_its_details_save_nothing(monkeypatch):
    """Finding 5, run: "Move it." then "To Monday at nine." saved the event at the old time and emailed both."""
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        t = h.session.tools
        await answers(h, "Move it.")
        await live.until(lambda: t.pending is None, 8.0)
        await live.say_line(h, "To Monday at nine.")
        await asyncio.sleep(HOLD_S * 8)
        await h.session.stop()

    live.run(main())
    assert nothing_with_guests(page) and not page.opened


# =========================================================================== E: what a yes invites is what its question names


def test_a_spoken_yes_invites_exactly_the_guests_its_question_names_and_its_card_shows(monkeypatch):
    """The invariant, on the plain way: the addresses in the question's text, on the card and in the saved event are one set."""
    people(*BOTH)
    page = page_of()

    async def main():
        h, out = await asked(monkeypatch, page, names=SIX, said=SIX_SAID)
        pc = h.session.tools.pending
        seen = (named(f"{pc.what} {pc.why}"), {g["address"] for g in guest_card.of(pc.request)["guests"]})
        await answers(h, "yes")
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()
        return seen

    asked_about, shown = live.run(main())
    assert asked_about == shown == set(made(page).people) == set(page.invited) and len(shown) == 6


def test_a_spoken_yes_after_typing_on_the_card_asks_again_and_names_what_was_typed(monkeypatch):
    """What is typed on a card after its question was asked is not what the question named: a spoken yes saves nothing,
    and the next question names the typed address. (The Yes button on the card takes what the card shows.)"""
    people("Sara Ahmed <sara@example.com>")
    page = page_of()
    zed = "zed@example.com"

    async def main():
        h, _ = await asked(monkeypatch, page, names=("Sara", "Zed"))
        t = h.session.tools
        first = t.pending
        guest_card.put(guest_card.of(first.request)["token"], {1: zed})  # typed in the box of the guest with no address
        await answers(h, "yes")
        await live.until(lambda: t.pending is None, 8.0)
        await live.until(lambda: any("had not named that address" in x for x in h.backend.texts), 8.0)
        gone = nothing_with_guests(page)
        again = await call_skill(h, "t2", name=events.NAME, args=json.dumps({**ARGS, "attendees": ["Sara", "Zed"]}))
        pc = t.pending
        seen = (named(f"{pc.what} {pc.why}"), {g["address"] for g in guest_card.of(pc.request)["guests"]}, pc.what)
        await answers(h, "yes")
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()
        return gone, again, seen

    gone, again, (asked_about, shown, what) = live.run(main())
    assert gone, "a yes to a question that did not name the typed address saved something"
    assert f"{zed} (you typed this on the card before)" in what
    assert asked_about == shown == set(made(page).people) == {SARA, zed}
    assert str(i18n.tr(G.SAME_GUESTS, n=2)) not in again["needs_confirmation"]["why"]  # its question names another address now


def test_the_yes_button_takes_what_the_card_shows(monkeypatch):
    """Control: pressed on the card, the yes counts with what was typed on it, at once and with no hold."""
    people("Sara Ahmed <sara@example.com>")
    page = page_of()
    zed = "zed@example.com"

    async def main():
        h, _ = await asked(monkeypatch, page, names=("Sara", "Zed"))
        guest_card.put(guest_card.of(h.session.tools.pending.request)["token"], {1: zed})
        h.ev.click(True)
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()

    live.run(main())
    assert made(page).people == (SARA, zed)


def test_what_is_typed_after_a_spoken_yes_was_taken_reaches_nobody():
    token = guest_card.new_token()
    guest_card.put(token, {0: "one@example.com"})
    assert guest_card.peek(token) == {0: "one@example.com"}
    guest_card.seal(token)
    guest_card.put(token, {0: "late@example.com"})  # typed while the step runs
    assert guest_card.peek(token) == {} and guest_card.take(token) == {}
    plan = {**G.found([G.Guest("Sara", SARA, "list", "Sara Ahmed")], emails=True)}
    guest_card.seal(plan[G.TOKEN])
    guest_card.put(plan[G.TOKEN], {0: "late@example.com"})
    people_, missing = G.settle(plan)
    assert [g.address for g in people_] == [SARA] and not missing


def test_a_mistyped_address_is_never_invited_by_a_yes_to_a_question_that_names_another(monkeypatch):
    """Finding 4, run: a mistyped address typed on card 1, then "No wait, use Sara's usual address"; card 2 asked about
    sara@example.com and "the same guests as before", and "Yes." saved the mistyped one from behind its box.

    Since the fourth review (its finding 12) a typed address that the user turned down in words is not carried at
    all: card 2 names the usual address, and that is what the yes invites."""
    people("Sara Ahmed <sara@example.com>")
    page = page_of()
    typo = "sarra@example.com"

    async def main():
        h, _ = await asked(monkeypatch, page, names=("Sara",))
        t = h.session.tools
        guest_card.put(guest_card.of(t.pending.request)["token"], {0: typo})
        await answers(h, "No wait, use Sara's usual address")
        await live.until(lambda: t.pending is None, 8.0)
        again = await call_skill(h, "t2", name=events.NAME, args=json.dumps({**ARGS, "attendees": ["Sara"]}))
        pc = t.pending
        card = guest_card.of(pc.request)
        seen = (named(f"{pc.what} {pc.why}"), {g["address"] for g in card["guests"]}, guest_card.peek(card["token"]),
                [g.get("typed") for g in card["guests"]], again["needs_confirmation"]["why"])
        await answers(h, "Yes.")
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()
        return seen

    asked_about, shown, behind, typed, why = live.run(main())
    assert behind == {} and typed == [None], "nothing stands behind a box of the new card"
    assert asked_about == shown == set(made(page).people) == set(page.invited)  # whichever it names, it is what is invited
    assert asked_about == {SARA} and typo not in why


def bound(event: str, job: str, *guests: G.Guest, typed: dict[int, str] | None = None) -> None:
    """A card of this event and request that an answer took away, with this typed on it."""
    plan = G.found(list(guests), emails=True, scope=(event, job))
    if typed:
        guest_card.put(plan[G.TOKEN], typed)
    guest_card.withdraw(G.card({"_plan": {**plan, "title": "T", "start": "2026-12-25T19:00:00"}, "title": "T"}))


ZED = G.Guest("Zed")


def test_what_was_typed_goes_to_the_next_card_of_the_same_event_and_request_only(monkeypatch):
    """Finding 4: the slot was one for the whole app and lasted 180 s, so it crossed from one event to another."""
    zed = "zed@example.com"

    def next_card(event, job, *guests):
        return G.of(G.found(list(guests), emails=True, scope=(event, job)))

    bound("e1", "make a review and invite zed", ZED, typed={0: zed})
    assert next_card("e2", "make a review and invite zed", ZED)[0].address == "", "another event took it"
    bound("e1", "make a review and invite zed", ZED, typed={0: zed})
    assert next_card("e1", "make a lunch and invite zed", ZED)[0].address == "", "another request took it"
    bound("e1", "make a review and invite zed", ZED, typed={0: zed})
    assert next_card("e1", "", ZED)[0].address == "" and next_card("", "make a review and invite zed", ZED)[0].address == ""
    bound("e1", "make a review and invite zed", ZED, typed={0: zed})
    got, = next_card("e1", "Make a review and invite  Zed just zed", ZED)  # the same request, with the answer after it
    assert (got.address, got.source) == (zed, G.BEFORE)
    assert next_card("e1", "make a review and invite zed", ZED)[0].address == "", "it counts for one card"
    bound("e1", "make a review and invite zed", ZED, typed={0: zed})
    monkeypatch.setattr(guest_card, "CARRY_S", -1.0)
    assert next_card("e1", "make a review and invite zed", ZED)[0].address == "", "it ends"


def test_a_card_that_is_bound_to_no_event_leaves_nothing_behind():
    plan = G.found([ZED], emails=True)  # no scope: nothing says which event it is for
    guest_card.put(plan[G.TOKEN], {0: "zed@example.com"})
    guest_card.withdraw({"token": plan[G.TOKEN], "guests": plan[G.KEY]})
    assert G.of(G.found([ZED], emails=True))[0].address == ""
    assert G.of(G.found([ZED], emails=True, scope=("e1", "job")))[0].address == ""


def test_typed_text_that_is_no_address_or_is_another_guests_is_dropped():
    sara = G.Guest("Sara", SARA, "list", "Sara Ahmed")
    bound("e1", "job", sara, ZED, typed={1: "not an address"})
    assert [g.address for g in G.of(G.found([sara, ZED], emails=True, scope=("e1", "job")))] == [SARA, ""]
    bound("e1", "job", sara, ZED, typed={1: SARA})
    plan = G.found([sara, ZED], emails=True, scope=("e1", "job"))
    assert [g.address for g in G.of(plan)] == [SARA, ""], "the same address twice"


def test_the_same_guests_are_the_same_by_their_addresses():
    sara, other = G.Guest("Sara", SARA, "list", "Sara Ahmed"), G.Guest("Sara", "sara.b@example.com", "list", "Sara Bell")
    bound("e1", "job", sara)
    assert "guest_again" not in G.found([other], emails=True, scope=("e1", "job")), "another Sara is not the same guest"
    bound("e1", "job", sara)
    assert G.found([sara], emails=True, scope=("e1", "job")).get("guest_again") is True


def test_the_scope_of_a_card_is_its_event_and_the_users_request():
    ctx = Item(request="Make a review on Friday and invite Zed")
    plan = {"app": "google", "title": "Budget review", "start": "2026-12-25T19:00:00"}
    event, job = G.scope(ctx, plan)
    assert job == ctx.request and event == G.scope(ctx, {**plan, "title": " budget  REVIEW "})[0]
    others = [{**plan, "title": "Lunch"}, {**plan, "start": "2026-12-26T19:00:00"}, {**plan, "app": "outlook"},
              {**plan, "action": "change"}]
    assert len({event, *(G.scope(ctx, p)[0] for p in others)}) == 5
    assert "Budget" not in event and "@" not in event  # a mark of the event, and not its words


# =========================================================================== F: when the card cannot be made


def test_when_the_card_cannot_be_made_nothing_with_guests_is_saved(monkeypatch):
    """Finding 11: the question was asked plain instead, and a plain question took "yes, just Sara" for a yes to both."""
    people(*BOTH)
    page = page_of()

    def broken(_args):
        raise RuntimeError("no card")

    monkeypatch.setattr(events._SKILL, "card", broken)
    desk, out = make(page, monkeypatch, words=REQ + "Sara and Omar", attendees=["Sara", "Omar"])
    assert desk.asked == [], "it was asked as a plain question"
    assert not out["ok"] and out["status"] == R.FAILED and nothing_with_guests(page) and not page.opened
    assert out["error"] == R.NO_GUEST_CARD and "could not be made" in out["summary"] and "nothing was saved" in out["summary"]


def test_the_same_through_the_voice(monkeypatch):
    people(*BOTH)
    page = page_of()

    def broken(_args):
        raise RuntimeError("no card")

    monkeypatch.setattr(events._SKILL, "card", broken)

    async def main():
        h = await talking(monkeypatch, page)
        await live.say_line(h, REQ + "Sara and Omar")
        out = await call_skill(h, name=events.NAME, args=json.dumps({**ARGS, "attendees": ["Sara", "Omar"]}))
        pending = h.session.tools.pending
        await answers(h, "yes, just Sara")
        await asyncio.sleep(HOLD_S * 8)
        await h.session.stop()
        return out, pending

    out, pending = live.run(main())
    assert pending is None and "needs_confirmation" not in out and not out.get("ok"), out
    assert nothing_with_guests(page) and not page.opened


# =========================================================================== G: the line that took a card away is the user's


def test_an_address_said_in_the_answer_to_a_card_is_one_the_user_gave(monkeypatch):
    """Finding 7, the loop: "Not Sara, invite bob at example dot com instead." and the next card said "bob@example.com
    (you did not say this address)", every round; "Yes." gave "Nothing was opened"."""
    people("Sara Ahmed <sara@example.com>")
    page = page_of()
    bob = "bob@example.com"

    async def main():
        h, _ = await asked(monkeypatch, page, names=("Sara",))
        t = h.session.tools
        await answers(h, "Not Sara, invite bob at example dot com instead.")
        await live.until(lambda: t.pending is None, 8.0)
        again = await call_skill(h, "t2", name=events.NAME, args=json.dumps({**ARGS, "attendees": [bob]}))
        card = guest_card.of(t.pending.request)
        await answers(h, "Yes.")
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()
        return again["needs_confirmation"], card

    asked_again, card = live.run(main())
    assert "you did not say this address" not in asked_again["what"] + asked_again["why"], asked_again
    assert [(g["address"], g["source"]) for g in card["guests"]] == [(bob, "given")]
    assert made(page).people == (bob,) and page.invited == [bob]


def test_an_address_nobody_said_is_still_not_the_users(monkeypatch):
    """Control: only what stands in the user's own line counts."""
    people("Sara Ahmed <sara@example.com>")
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page, names=("Sara",))
        t = h.session.tools
        await answers(h, "Not Sara, invite Bob instead.")
        await live.until(lambda: t.pending is None, 8.0)
        again = await call_skill(h, "t2", name=events.NAME, args=json.dumps({**ARGS, "attendees": ["bob@example.com"]}))
        await h.session.stop()
        return again["needs_confirmation"]

    asked_again = live.run(main())
    assert "you did not say this address" in asked_again["what"] + asked_again["why"]
    assert nothing_with_guests(page)


def test_the_draft_keeps_what_was_said_in_answer_to_a_card():
    drafts = R.DraftTracker("Make a review and invite Sara")
    before, request = list(drafts.lines), drafts.request
    drafts.said("Not Sara, invite bob at example dot com instead.")
    drafts.said("Not Sara, invite bob at example dot com instead.")
    assert drafts.lines == [*before, "not sara, invite bob at example dot com instead."] and drafts.request == request
    assert G.in_words("bob@example.com", drafts.lines) and not G.in_words("bob@example.com", before)
    drafts.said("   ")
    assert len(drafts.lines) == len(before) + 1


def test_the_line_under_a_card_asked_again_never_says_that_a_yes_can_be_said():
    """Finding 7: 'Say only "yes" to go on with all of them' was put on a card that a yes could not approve. Since the
    fourth review no card says it: only the Yes button approves one."""
    sara, omar = G.Guest("Sara", SARA, "list", "Sara Ahmed"), G.Guest("Omar", OMAR, "list", "Omar Hassan")
    okan = G.Guest("Okan", "okan@example.com", "list", "Okan Demir")

    def again(*guests):
        bound("e1", "job", *guests)
        plan = G.found(list(guests), emails=True, scope=("e1", "job"))
        assert plan.get("guest_again") is True
        return str(G.reason(plan))

    for text in (again(sara, omar), again(sara, ZED), again(okan, omar)):
        assert str(i18n.tr(G.SAME_GUESTS, n=2)) in text and "yes" not in text.lower()


def test_the_voice_is_told_why_a_line_of_the_table_took_the_card_away(monkeypatch):
    """Finding 6, the loop, run: "نعم" on a card with Naeem. The card goes; the voice learns which words count; they do."""
    people("Naeem Khan <naeem@example.com>", "Omar Hassan <omar@example.com>")
    page = page_of()

    async def main():
        h, first = await asked(monkeypatch, page, names=("Naeem", "Omar"))
        t = h.session.tools
        await answers(h, "نعم")
        await live.until(lambda: t.pending is None, 8.0)
        await live.until(lambda: any("may be the name of a guest" in x for x in h.backend.texts), 8.0)
        gone = nothing_with_guests(page)
        again = await call_skill(h, "t2", name=events.NAME, args=json.dumps({**ARGS, "attendees": ["Naeem", "Omar"]}))
        await answers(h, "موافق")
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()
        return h, first["needs_confirmation"], again["needs_confirmation"], gone

    h, first, again, gone = live.run(main())
    assert gone and '"موافق" (ar)' in first["ask"] and '"yes" (en)' in first["ask"]
    note = next(x for x in h.backend.texts if "may be the name of a guest" in x)
    assert "its question names the exact words that count for this card" in note
    assert str(i18n.tr(G.SAME_GUESTS, n=2)) in again["why"]
    assert set(made(page).people) == {"naeem@example.com", OMAR}


@pytest.mark.parametrize("names, said", [
    (("Sara", "Omar"), "All right."), (("Tom", "Omar"), "تمام"), (("Ali", "Omar"), "يلا"), (("Okan", "Omar"), "yes"),
    (("Theo", "Omar"), "yes"), (("Beth", "Omar"), "yes")])
def test_an_ordinary_yes_is_taken_at_the_first_round(monkeypatch, names, said):
    """Finding 6, the loop, run: each of these was refused every round."""
    people(*BOTH, "Tom Lee <tom@example.com>", "Ali Hassan <ali@example.com>", "Okan Demir <okan@example.com>",
           "Theo Park <theo@example.com>", "Beth Ray <beth@example.com>")
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page, names=names)
        await answers(h, said)
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()

    live.run(main())
    assert len(made(page).people) == 2 and OMAR in made(page).people


# =========================================================================== H: the saved card against what was approved

X = "stranger@example.com"


def test_a_stranger_whose_address_is_also_a_line_of_the_description_is_not_passed_over():
    """Finding 8: every card line equal to a line of the description was dropped, the stranger's own row with it."""
    lines = ["Budget review", "Guests", SARA, X, "Questions to:", X]
    got = G.compare([SARA], lines, own="me@example.com", beside=("Budget review", f"Questions to:\n{X}", ""))
    assert got.strangers == [X] and got.differs and not got.same
    told = G.told(got, [SARA])
    assert "NOT approved by the user: " + X in told and "is the one the user approved" not in told
    title = G.compare([SARA], [X, "Guests", SARA, X], own="me@example.com", beside=(X, "", ""))  # the title is an address
    assert title.strangers == [X] and not title.same


def test_an_approved_guest_whose_address_is_a_line_of_the_description_is_listed():
    """The reverse of finding 8: such a guest was "NOT listed on its card"."""
    got = G.compare([SARA], ["Review", "1 guest", SARA, "Ask:", SARA], own="me@example.com", beside=("Review", f"Ask:\n{SARA}", ""))
    assert got.same and got.listed == [SARA] and "is the one the user approved" in G.told(got, [SARA])


def test_an_address_that_stands_only_in_a_line_of_the_events_own_text_is_not_confirmed_either_way():
    """With an address on the card that nobody approved, the answer is never "the one the user approved"."""
    got = G.compare([SARA], ["Review", "1 guest", SARA, "Questions to:", X], own="me@example.com",
                    beside=("Review", f"Questions to:\n{X}", ""))
    assert got.in_text == [X] and not got.same and not got.differs and got.listed == [SARA]
    told = G.told(got, [SARA])
    assert "could not confirm its guest list" in told and X in told and "is the one the user approved" not in told
    alone = G.compare([SARA], ["Review", SARA], own="me@example.com", beside=("Review", SARA, ""))
    assert alone.in_doubt == [SARA] and not alone.same and not alone.missing and not alone.listed
    told = G.told(alone, [SARA])
    assert "could not confirm its guest list" in told and "is the one the user approved" not in told and "NOT listed" not in told


def test_a_line_of_the_events_own_text_without_an_address_is_still_no_row_and_marks_no_organiser():
    got = G.compare([SARA], ["2 guests wanted", SARA], own="", beside=("Review", "2 guests wanted"))
    assert got.same
    none = G.compare([SARA], ["2 guests wanted"], own="", beside=("Review", "2 guests wanted"))
    assert none.missing == [SARA] and not none.guests_shown and none.differs  # the description shows no guests
    marked = G.compare([SARA], [f"Organizer: {X}", "2 guests", SARA, X], beside=(f"Organizer: {X}",))
    assert not marked.organiser and X in marked.others  # a title that reads like the mark makes nobody the organiser


def test_a_change_holds_the_card_against_the_events_own_text_too(monkeypatch):
    """The new description of a changed event is no row of its guest list: with "3 guests" as its text, a card that
    shows no guest at all was taken to show some."""
    seen = {}
    real = G.compare

    def kept(approved, lines, **kw):
        seen.update(kw)
        return real(approved, lines, **kw)

    monkeypatch.setattr(G, "compare", kept)
    people("Sara Ahmed <sara@example.com>")
    page = week_of()
    _desk, out = change(page, monkeypatch, "Add Sara to the dummy event and write 3 guests in its description",
                        attendees=["Sara"], details="3 guests")
    assert out["ok"], out
    assert seen["beside"][0] == "dummy event" and "3 guests" in seen["beside"], seen


# =========================================================================== I: the history of jobs


def test_a_workflows_own_run_keeps_the_users_step_as_they_wrote_it(tmp_path, monkeypatch):
    """Finding 10 (a): "... and invite ***@example.com" was kept of the user's own step, a workflow saved from that run
    kept the masked address, and it was then taken for an address that was given."""
    guest_card.remember(["kim@example.com"])
    said = "Put a review in my calendar on Friday at 7 pm and invite kim@example.com"
    log = history.RunLog("Weekly review", "background", "workflow")
    log.event("step", raw=f"1. {said}", ok=False, error="could not invite kim@example.com")
    log.event("say", text="I invited kim@example.com.")
    log.close("done", "All 1 steps are done.")
    rows = history.read_run(log.path)
    step = next(r for r in rows if r["kind"] == "step")
    assert step["raw"] == f"1. {said}" and step["error"] == "could not invite ***@example.com"
    assert next(r for r in rows if r["kind"] == "say")["text"] == "I invited ***@example.com."
    made_of_it = WF.steps_from_run(rows, "Weekly review")
    assert [(s.kind, s.text) for s in made_of_it] == [("request", said)]
    other = history.RunLog("Invite Kim", "background", "test")  # control: any other job's step is Voxling's own row
    other.event("step", raw=f"type {said}", ok=True)
    other.close("done", "")
    assert "kim@example.com" not in json.dumps(history.read_run(other.path))


def test_a_masked_address_is_nobodys_wherever_it_comes_from(qapp, monkeypatch):  # noqa: F811
    masked = "***@example.com"
    assert guest_card.kept_out(masked) and not P.is_address(masked) and P.box_address(masked) == ""
    for values in ([masked], [f"Kim <{masked}>"], [{"name": "Kim", "address": masked}]):
        for g in G.resolve(values, store=P.PeopleStore(), lines=[f"invite {masked} to it"]):
            assert not g.address and g.state != G.OK, (values, g)
    assert G.to_remove([masked], store=P.PeopleStore()) == ([], [masked])
    old = [{"kind": "start", "title": "Weekly review", "provider": "workflow"},
           {"kind": "step", "raw": f"1. Make a review and invite {masked}", "ok": True},
           {"kind": "step", "raw": "2. Open the notes", "ok": True}]
    assert [s.text for s in WF.steps_from_run(old, "Weekly review")] == ["Open the notes"]  # left out, never kept
    monkeypatch.setattr(ui, "ARM_MS", 0)
    c = asked_card(qapp)
    try:
        c.ask(question(guest("Kim")))
        c.rows[0].box.setText(masked)
        assert not c.ready() and not c.rows[0].ok()
    finally:
        shut(c)


@pytest.mark.parametrize("said", [
    "I will invite sara at example dot com and Omar.", "I invited Sara at example dot com to it.",
    "s a r a @ example.com is on it", "sara @example.com, sara@ example.com", "sara\u200b@example.com is in",
    "sara%40example.com", "sara\uff20example.com", "mailto:sara@example.com", "Sara Ahmed <SARA@EXAMPLE.COM>'s invitation"])
def test_an_address_in_another_form_is_masked_in_what_voxling_said(said):
    """Finding 10 (b): said in words, spaced out, or with its sign written another way, it stood whole in the history."""
    guest_card.remember([SARA])
    log = history.RunLog("Invite Sara", "background", "test")
    log.event("say", text=said)
    log.close("done", said)
    kept = json.dumps(history.read_run(log.path), ensure_ascii=False).casefold()
    squeezed = "".join(c for c in kept if not c.isspace() and c not in "\u200b")
    for whole in ("sara@example.com", "saraatexampledotcom", "sara%40example.com", "sara\uff20example.com"):
        assert whole not in squeezed, (whole, kept)
    assert "***@example.com" in kept


def test_only_an_address_that_a_calendar_step_had_is_masked_in_such_a_row():
    guest_card.remember([SARA])
    assert guest_card.mask("She is at home dot com today, and bob at example dot com is not on it.") == \
        "She is at home dot com today, and bob at example dot com is not on it."
    assert guest_card.mask("the meeting is at nine") == "the meeting is at nine"
    row = guest_card.for_history({"skill": events.NAME, "summary": "Invited bob at example dot com."}, "receipt")
    assert "bob at example" not in row["summary"] and "***@example.com" in row["summary"]  # a calendar step's row: every one


# =========================================================================== J: parts that no test noticed being removed


def six_card(monkeypatch, page):
    return asked(monkeypatch, page, names=SIX, said=SIX_SAID)


def test_a_cards_step_is_named_whole_where_its_end_is_told(monkeypatch):
    """``_settle_step``: the end of a step is told with its guests, never cut at 160 characters."""
    people("Sara Ahmed <sara@example.com>")
    page = page_of()

    async def main():
        install(monkeypatch, page)
        h, _judge = _brain(monkeypatch, ScriptModel([]), skills())  # the job is handed over: its end is written down
        await h.session.start()
        await live.say_line(h, SIX_SAID)
        await live.call_tool(h, "task", call_id="d1", op="delegate", text=SIX_SAID, skill=events.NAME,
                             args=json.dumps({**ARGS, "attendees": SIX}))
        t = h.session.tools
        await live.until(lambda: t.pending is not None, 8.0)
        await answers(h, "no")
        await live.until(lambda: t.pending is None and bool(t.job_last), 8.0)
        last = t.job_last
        await h.session.stop()
        return last

    last = live.run(main())
    assert SIX[-1] in last and "was not done" in last, last


def test_a_cards_step_is_named_whole_in_the_note_that_it_started(monkeypatch):
    """``_narrate``: the note that a long step started names every guest of its card."""
    card = {"kind": "guests", "token": "t", "guests": [guest(a, a, "given") for a in SIX[1:]]}
    what = 'Save "Budget review", Friday 25 December 2026, 19:00, and invite ' + ", ".join(SIX[1:])
    pc = Item(what=what, why="", request={"id": "c", "kind": "send", "card": card}, how="voice", skill=events.NAME,
              args="{}", model_waiting=False)
    said = []

    async def main():
        h = live.make(skills=skills())
        t = h.session.tools
        t.long_step_first_s = 0.0
        job = asyncio.get_running_loop().create_future()

        async def note(text, _stop):
            said.append(text())
            job.set_result(None)
            return True

        monkeypatch.setattr(t, "_progress_note", note)
        await t._narrate(pc, job)

    live.run(main())
    assert len(said) == 1 and SIX[-1] in said[0] and len(what) > 160, said


def test_a_cards_step_is_named_whole_in_the_answer_that_it_is_running(monkeypatch):
    """``confirm``: "The user said yes to: ..." names every guest when the step is still running."""
    monkeypatch.setattr(T, "CONFIRM_RESULT_OTHER_S", 0.0)
    people("Sara Ahmed <sara@example.com>")
    page = page_of(slow=3)

    async def main():
        h, _ = await six_card(monkeypatch, page)
        t = h.session.tools
        t.confirm_result_s, t.confirm_grace_s = 0.0, 3.0  # the model's call waits for the answer, and not for the step
        h.clock.advance(4.0)
        h.backend.push(LiveEvent("tool_call", call_id="c1", name="confirm", args={"id": t.pending.id, "approved": True}))
        await asyncio.sleep(0.2)
        h.ev.click(True)
        await live.until(lambda: h.backend.result("c1") is not None, 8.0)
        out = h.backend.result("c1")
        await live.until(lambda: made(page) is not None, 12.0)
        await h.session.stop()
        return out

    out = live.run(main())
    assert out.get("running") and SIX[-1] in out["note"] and "The user said yes to:" in out["note"], out


def test_the_second_reminder_to_tell_how_a_step_ended_passes_a_guest_question_on_whole(monkeypatch):
    """``LiveSession._watch_ends``: it sends the waiting question with how its guests are to be said, never 200 characters."""
    people("Sara Ahmed <sara@example.com>")
    page = page_of()

    async def main():
        h, _ = await six_card(monkeypatch, page)
        s = h.session
        s._ends = [silent.StepEnd("Delete the note", silent.CONFIRMED)]
        s._ends_asked, s._ends_heard, s._empty_at = False, False, h.clock()
        s._ends_at = h.clock() - 600.0
        before = len(h.backend.texts)
        h.clock.advance(600.0)
        s._watch_ends(h.clock())
        await live.until(lambda: len(h.backend.texts) > before, 8.0)
        sent = h.backend.texts[before:]
        await h.session.stop()
        return sent

    sent = live.run(main())
    text = next(x for x in sent if "A step is waiting for their answer too" in x)
    assert SIX[-1] in text and "say that this has 6 guests" in text and T.GUESTS_PLAIN in text


def test_an_address_that_came_with_the_call_and_was_then_said_is_one_guest():
    """``resolve``: the address offered for a name that came with the call goes when the user's own words give it."""
    store = people("Sara Ahmed <sara@example.com>")
    alone, = G.resolve([SARA], store=store, lines=["invite someone from the team"])
    assert G.passed_only(alone), "control: the address alone is only offered"
    got = G.resolve([SARA, "Sara"], store=store, lines=["invite someone from the team"])
    assert [(g.address, g.source) for g in got] == [(SARA, "list")], got


def test_a_result_names_the_guests_also_when_no_card_approved_them():
    assert G.named([SARA, OMAR], False) == f"Its guests: {SARA}, {OMAR}." and G.named([], False) == ""
    assert G.named([SARA], True) == G.with_whom([SARA])


@pytest.mark.parametrize("where", ["resolve", "found", "settle", "compare"])
def test_every_place_that_learns_an_address_keeps_it_out_of_the_history(where):
    """``guest_card.remember`` at its four places: an option's address, a card's, one typed on a card, one on a saved card."""
    guest_card.forget()
    secret = "kim.park@example.com"
    if where == "resolve":
        store = people("Kim Park <kim.park@example.com>", "Kim Stone <kim.stone@example.com>")
        got, = G.resolve(["Kim"], store=store, lines=["invite Kim"])
        assert got.state == G.WHICH and not got.address
    elif where == "found":
        G.found([G.Guest("Kim", secret, "list", "Kim Park")], emails=True)
    elif where == "settle":
        plan = G.found([G.Guest("Kim")], emails=True)
        guest_card.put(plan[G.TOKEN], {0: secret})
        guest_card.press(plan[G.TOKEN])  # the card's Yes button
        assert [g.address for g in G.settle(plan)[0]] == [secret]
    else:
        G.compare([SARA], ["2 guests", SARA, secret])
    assert guest_card.mask(f"It lists {secret}.") == "It lists ***@example.com."


def test_an_address_chosen_on_the_card_keeps_the_name_of_the_person_it_is():
    """``settle``: an address that came with the call and that the user chose on the card is theirs from the card, with
    the name of the person in the people list whose address it is."""
    store = people("Sara Ahmed <sara@example.com>")
    got, = G.resolve([SARA], store=store, lines=["invite someone"])
    assert G.passed_only(got) and got.options[0]["name"] == "Sara Ahmed"
    plan = G.found([got], emails=True)
    guest_card.put(plan[G.TOKEN], {0: SARA})
    guest_card.press(plan[G.TOKEN])
    chosen, = G.settle(plan)[0]
    assert (chosen.address, chosen.source, chosen.name) == (SARA, G.TYPED, "Sara Ahmed")


def test_the_addresses_kept_to_mask_are_a_bounded_list(monkeypatch):
    monkeypatch.setattr(guest_card, "MAX_KNOWN", 3)
    guest_card.forget()
    guest_card.remember(f"g{i}@example.com" for i in range(5))
    assert guest_card.mask("g0@example.com g1@example.com") == "g0@example.com g1@example.com"  # the oldest went first
    assert guest_card.mask("g2@example.com g4@example.com") == "***@example.com ***@example.com"


def test_classic_outlook_names_the_guests_by_the_whole_address(outlook, launched, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(P, "store_path", lambda: tmp_path / "people.json")
    P.PeopleStore().add(P.Person("Sara Ahmed", SARA))
    desk = Asking(_runner(tmp_path))
    out = desk.call(f"Set up a review next Monday 10 to 11 and invite Sara and {OMAR}", title="Review",
                    when="next Monday 10 to 11", attendees=["Sara", OMAR])
    assert out["ok"] and "NOT sent" in out["summary"] and G.with_whom([SARA, OMAR]) in out["summary"], out["summary"]


# Teams on the web with guests: ``tests/test_guests_teams_web.py`` (since the Teams events work on main it is read
# back by the skill, on main's own stand-in page).
@pytest.mark.parametrize("app, words", [("outlook_web", "never open the calendar or the form again")])
def test_a_web_form_with_guests_names_them_by_the_whole_address(app, words, clock, launched, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(P, "store_path", lambda: tmp_path / "people.json")
    P.PeopleStore().add(P.Person("Sara Ahmed", SARA))
    desk = Asking(_runner(tmp_path))
    out = desk.call(f"Schedule a review next Monday at 10 and invite Sara and {OMAR}", title="Review", when="next Monday 10am",
                    app=app, attendees=["Sara", OMAR])
    assert out["ok"] and words in out["summary"] and G.with_whom([SARA, OMAR]) in out["summary"], out["summary"]


# =========================================================================== more of J: the new parts, each held by a test


def test_a_yes_goes_on_as_a_yes_after_the_user_spoke_on(monkeypatch):
    """The hold waits for the line they are still saying, and judges it with the yes: "Yes," ... "go ahead." is one."""
    monkeypatch.setattr(T, "CARD_HOLD_S", 0.2)
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        s = h.session
        pc = s.tools.pending
        await answers(h, "Yes,")
        h.clock.advance(0.3)
        s._speech_at = h.clock()  # they speak on
        await asyncio.sleep(0.7)
        waiting = not pc.decision.done() and pc.held == ["Yes,"]
        await live.say_line(h, "go ahead.")
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()
        return waiting, [x for x in h.backend.texts if "does not count" in x]

    waiting, notes = live.run(main())
    assert waiting and notes == [] and made(page).people == (SARA, OMAR)


def test_a_spoken_yes_seals_the_card_and_the_button_does_not(monkeypatch):
    sealed = []
    real = guest_card.seal
    monkeypatch.setattr(guest_card, "seal", lambda token: sealed.append(token) or real(token))
    people(*BOTH)

    def run(spoken: bool):
        page = page_of()

        async def main():
            h, _ = await asked(monkeypatch, page)
            token = guest_card.of(h.session.tools.pending.request)["token"]
            if spoken:
                await answers(h, "yes")
            else:
                h.ev.click(True)
            await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
            await h.session.stop()
            return token

        return live.run(main())

    token = run(True)
    assert sealed == [token]
    run(False)
    assert sealed == [token], "the Yes button takes what the card holds: nothing is sealed"


def test_the_models_own_confirm_waits_for_a_yes_that_is_held(monkeypatch):
    """The model heard the yes and calls confirm while Voxling still holds it: it gets the step's end, not "not heard"."""
    monkeypatch.setattr(T, "CARD_HOLD_S", 0.6)
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        t = h.session.tools
        pc = t.pending
        await answers(h, "yes")
        h.backend.push(LiveEvent("tool_call", call_id="c1", name="confirm", args={"id": pc.id, "approved": True}))
        await live.until(lambda: h.backend.result("c1") is not None, 12.0)
        out = h.backend.result("c1")
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()
        return out

    out = live.run(main())
    assert not out.get("waiting") and out.get("ok"), out
    assert made(page).people == (SARA, OMAR)


def test_a_yes_too_early_on_a_card_with_such_a_name_is_told_with_the_words_that_count(monkeypatch):
    people("Okan Demir <okan@example.com>", "Omar Hassan <omar@example.com>")
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page, names=("Okan", "Omar"))
        await live.say_line(h, "yes")  # at once
        await live.until(lambda: any("does not count" in x for x in h.backend.texts), 8.0)
        note = next(x for x in h.backend.texts if "does not count" in x)
        await h.session.stop()
        return note

    note = live.run(main())
    assert '"yes" (en)' in note and "the Yes button on the card" in note and nothing_with_guests(page)


@pytest.mark.parametrize("card, said, kind", [
    (card_of(S_, ("B", "beth22@example.com", "")), "yes, both", A.CHANGED),  # digits are no part of what they are called
    (card_of(S_, ("الطيب", "t.saleh@example.com", "الطيب صالح")), "طيب", A.CHANGED),  # "الطيب" is called "طيب" too
    (card_of(S_, ("Jan", "jan@example.com", "Jan de Vries")), "definitely", A.YES),  # "de" is what nobody is called
    (card_of(S_, ("Al", "a.green@example.com", "Al Green")), "all good", A.CHANGED),  # ... but "Al" is
    (card_of(S_, ("K", "k@example.com", "K")), "okay", A.YES),  # one letter is no name
])
def test_what_counts_as_a_word_a_guest_is_called_by(card, said, kind):
    assert to(card, said) == kind


def test_a_title_that_holds_an_address_does_not_make_a_card_show_guests():
    """A line of the event's own text shows no guests: with the other approved guest missing, the list is not the one."""
    got = G.compare([SARA, OMAR], [f"Call {OMAR}"], own="me@example.com", beside=(f"Call {OMAR}", "", ""))
    assert got.missing == [SARA] and got.in_doubt == [OMAR] and not got.guests_shown and got.differs


def withdrawn_then_asked(runner, words: str, typed: dict[int, str], **args) -> dict:
    """Through the runner: the card of a step is answered with something else than a yes after this was typed on it
    (as the live session does it), and the step is asked for again with the same words. The second card."""
    cards = []

    async def confirm(request):
        card = guest_card.of(request)
        cards.append(card)
        if len(cards) == 1:
            guest_card.put(card["token"], typed)
            guest_card.withdraw(card)
        return False

    for _ in range(2):
        runner.drafts = R.DraftTracker(words)
        asyncio.run(runner.call(events.NAME, args, mode="background", confirm=confirm))
    assert len(cards) == 2 and all(cards), cards
    return cards[1]


def test_what_was_typed_goes_on_for_a_meeting_in_outlook_too(outlook, launched, tmp_path, monkeypatch):  # noqa: F811
    """The card of a meeting that Voxling only opens (Outlook, Teams) is bound to its event and request like any other."""
    monkeypatch.setattr(P, "store_path", lambda: tmp_path / "people.json")
    card = withdrawn_then_asked(_runner(tmp_path), "Set up a review next Monday 10 to 11 and invite Zed", {0: "zed@example.com"},
                                title="Review", when="next Monday 10 to 11", attendees=["Zed"])
    assert [(g["address"], g["source"]) for g in card["guests"]] == [("zed@example.com", G.BEFORE)] and card["emails"] is None
    assert not outlook.items


def test_what_was_typed_goes_on_for_a_guest_added_to_an_event_that_is_there(monkeypatch):
    from tests.test_guests import Asked

    page = week_of()
    desk = Asked(page, monkeypatch)
    card = withdrawn_then_asked(desk.runner, "Add Zed to the dummy event", {0: "zed@example.com"}, title="dummy event",
                                action="change", when="1 January 2027 at 7 pm", attendees=["Zed"])
    assert [(g["address"], g["source"]) for g in card["guests"]] == [("zed@example.com", G.BEFORE)] and card["new"] is False
    assert page.events[1].people == ()


def test_the_quiet_moment_begins_anew_when_the_user_stops_speaking(monkeypatch):
    """The yes waits for a whole quiet moment after their last sound, not for one counted from the yes itself: the line
    of what they went on to say may be written out later than that."""
    monkeypatch.setattr(T, "CARD_HOLD_S", 0.5)
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        s = h.session
        pc = s.tools.pending
        await answers(h, "Yes")
        s._in_line = "ju"  # words of theirs are being written out
        await asyncio.sleep(0.7)
        during = pc.decision.done()
        s._in_line = ""  # ... and they came to nothing
        await asyncio.sleep(0.25)
        soon = pc.decision.done()
        await live.until(lambda: made(page) is not None and bool(page.emails), 8.0)
        await h.session.stop()
        return during, soon

    assert live.run(main()) == (False, False), "the yes acted before a whole quiet moment had passed"
    assert made(page).people == (SARA, OMAR)


def test_a_wait_that_breaks_approves_nothing(monkeypatch):
    people(*BOTH)
    page = page_of()

    def broken(_token):
        raise RuntimeError("no")

    async def main():
        h, _ = await asked(monkeypatch, page)
        pc = h.session.tools.pending
        monkeypatch.setattr(guest_card, "peek", broken)
        await answers(h, "yes")
        await asyncio.sleep(HOLD_S * 8)
        out = (pc.decision.done(), pc.hold, pc.held)
        await h.session.stop()
        return out

    assert live.run(main()) == (False, None, []) and nothing_with_guests(page)


def test_the_cards_hint_depends_on_whether_an_invitation_is_emailed(qapp, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ui, "ARM_MS", 0)
    c = asked_card(qapp)
    try:
        sara = guest("Sara", SARA, "list", "Sara Ahmed")
        c.ask(question(sara, emails=True))
        invite = c.hint.text()
        c.ask(question(sara, cid="c-2", emails=None))
        assert (invite, c.hint.text()) == ("To invite them, press Yes.", "To go on, press Yes.")
    finally:
        shut(c)
