"""The fifth review of the guests-by-name work (25 Dec 2026), second commit: findings 4 to 7.

4. The answers people give to "press Yes on the card" ("ok I will", "I pressed it", "one second", "where is it?") each
   took the card away, and the model showed a new one. Now a card is taken away only by a plain no or by a line that
   asks for a change; every other line leaves it up.
5. The card: Enter in a box was a yes; the press held only the card's token, so text that changed after the press was
   taken; a spoken yes was answered "press Yes" while the button was disabled; and for Teams and Outlook the sentence
   said "to invite them" where the press only opens a form.
6. The guests on a new event's form were not read before Save: when the page had put another address there, that
   address was emailed.
7. Removals no test noticed: the expiry of a press, and the check that keeps a form without a card unsaved.

Every test here fails on 44cd95b, bar the controls that say so. Made-up names and addresses at example.com only;
stand-in pages, no real app.
"""
from __future__ import annotations

import asyncio
import logging
import time

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent

from tests import test_live_session as live
from tests.test_allow_all import qapp  # noqa: F401 - the offscreen app
from tests.test_guest_card_ui import ctx as ui_ctx, guest, question
from tests.test_guests import HOLD_S, OMAR, SARA, TITLE, fast, made, make, page_of, people  # noqa: F401
from tests.test_guests_live import _home, answers, nothing_with_guests  # noqa: F401
from tests.test_guests_review4 import BOTH, asked, notes, up, yes_button
from voxling.brain.live import tools as T
from voxling.brain.live.answers import answer_to_card
from voxling.core import card_answer as C
from voxling.core import guest_card
from voxling.skills import events
from voxling.skills import guests as G
from voxling.ui import guest_card as ui

CARD = {"kind": "guests", "token": "x", "emails": True,
        "guests": [{"said": "Sara", "name": "Sara Ahmed", "address": SARA}, {"said": "Omar", "name": "Omar Hassan", "address": OMAR}]}
LANGS = ("en", "es", "fr", "nl", "ar")
STRANGER = "stranger@example.com"

# =========================================================================== 4: what a line does to a card

# The review's own lines: each of them left the user without a card.
REVIEW = ['okay',
 'ok I will',
 "okay, I'll press it",
 'I pressed it',
 'I pressed yes',
 'pressing it now',
 "yes I'm pressing it",
 'where is it?',
 'which card?',
 "I can't see the card",
 'yes please',
 'yes do it',
 'yes, go for it',
 'yeah go on then',
 "yes, that's right",
 "yes that's correct",
 "yes, that's fine",
 'looks good',
 'yes send it',
 'send them',
 'yes, invite them please',
 'yes to all',
 'alright then',
 'got it',
 'hold on',
 'one second',
 'yes yes yes',
 'I said yes',
 'I already said yes',
 'vale, ya lo pulso',
 "d'accord, j'appuie",
 'ja, ik druk erop',
 'حاضر، هضغط',
 'ضغطت',
 'أيوه تمام',
 'نعم أرسلها']
# Twenty more for each language: said while one looks for the card, presses it, or has pressed it.
STAY = {'en': ['ok',
        "sure, I'll do that",
        'alright, pressing',
        "I'm pressing it now",
        'done',
        'I did',
        'I clicked it',
        'clicked',
        'I hit yes',
        'let me find it',
        'ok give me a second',
        'hang on',
        'wait',
        'oh I see it',
        'found it',
        'there it is',
        'okay thanks',
        'will do',
        'right away',
        'let me read it first'],
 'es': ['vale',
        'sí, ya voy',
        'ahora lo pulso',
        'ya lo pulsé',
        'ya está',
        'listo',
        'hecho',
        'un momento',
        'espera',
        'vale, un segundo',
        'a ver',
        'ya la veo',
        'la encontré',
        'gracias',
        'vale, gracias',
        'de acuerdo, lo pulso',
        'sí, ahora mismo',
        'ya le di',
        'ok, voy',
        'claro, ya mismo'],
 'fr': ["d'accord",
        "oui, j'appuie",
        'je clique',
        "j'ai cliqué",
        "j'ai appuyé",
        "c'est fait",
        'voilà',
        'une seconde',
        'attends',
        'attendez un instant',
        'je regarde',
        'je la vois',
        'ah oui je la vois',
        'merci',
        "d'accord merci",
        'ok, tout de suite',
        'oui tout de suite',
        'bien sûr',
        "je m'en occupe",
        'ça y est'],
 'nl': ['oké',
        'ja, ik klik',
        'ik druk nu',
        'ik heb gedrukt',
        'ik heb geklikt',
        'gedaan',
        'klaar',
        'momentje',
        'wacht even',
        'even kijken',
        'ik zie hem',
        'ah ik zie het',
        'gevonden',
        'bedankt',
        'dank je',
        'oké bedankt',
        'ja, meteen',
        'komt goed',
        'doe ik',
        'ik ga drukken'],
 'ar': ['تمام',
        'حاضر',
        'ماشي',
        'أوكي',
        'طيب',
        'ضغطت خلاص',
        'خلاص',
        'هضغط دلوقتي',
        'بضغط',
        'لحظة',
        'ثانية واحدة',
        'استنى',
        'شفتها',
        'لقيتها',
        'شكرا',
        'تمام شكرا',
        'أيوه حاضر',
        'حالا',
        'على طول',
        'ضغطت على الزر']}
# Asked when the card is not found.
WHERE = {'en': ['where is it?',
        'which card?',
        "I can't see the card",
        "I don't see it",
        'where is the button',
        'there is no card',
        "it's not there",
        'how do I press it'],
 'es': ['¿dónde está?', 'no la veo', '¿cuál tarjeta?', 'no hay ninguna tarjeta'],
 'fr': ['elle est où ?', 'où est la carte ?', 'je ne la vois pas', 'y a pas de carte'],
 'nl': ['waar is die kaart', 'ik zie hem niet', 'welke knop?', 'er is geen kaart'],
 'ar': ['فين الكارت؟', 'مش شايف الكارت', 'أين البطاقة', 'وين الزر']}
# A line that asks for a change: who, when, or a word of change or of limit.
CHANGE = {'en': ['just Sara',
        'only Omar',
        'not Omar',
        'without Omar',
        'everyone except Omar',
        'add Kim too',
        'remove Omar',
        'change it to Monday',
        'make it 5 pm',
        'use omar.h@example.com instead',
        'tomorrow instead',
        'and Kim',
        'Yes, but move it to Monday',
        'the second one',
        'what is her address?',
        'Sara.',
        'yes, just her'],
 'es': ['solo Sara',
        'sin Omar',
        'quita a Omar',
        'añade a Kim',
        'mejor el lunes',
        'a las cinco',
        'cámbialo al martes',
        'todos menos Omar',
        'también Kim',
        'Sí, invítala.'],
 'fr': ['juste Sara',
        'sans Omar',
        'enlève Omar',
        'ajoute Kim',
        'plutôt lundi',
        'à 17 heures',
        "change l'heure",
        'tout le monde sauf Omar',
        'aussi Kim',
        'pas Omar'],
 'nl': ['alleen Sara',
        'zonder Omar',
        'verwijder Omar',
        'voeg Kim toe',
        'liever maandag',
        'om vijf uur',
        'verplaats het naar dinsdag',
        'iedereen behalve Omar',
        'ook Kim',
        'niet Omar'],
 'ar': ['سارة فقط',
        'بس سارة',
        'بدون عمر',
        'شيل عمر',
        'ضيف كيم',
        'خليها يوم الاثنين',
        'الساعة خمسة',
        'غير الوقت',
        'الكل ماعدا عمر',
        'نعم، اعزمها.']}
NO = ['No.', 'no thanks', 'non', 'nee', 'لا', 'cancel that', 'never mind', "don't send it"]


def reply(line: str, card: dict = CARD):
    """What the conversation makes of a line said to a guest card."""
    return answer_to_card([line], "", card)


def _each(table: dict) -> list:
    return [pytest.param(lang, line, id=f"{lang}-{i}") for lang, lines in table.items() for i, line in enumerate(lines)]


@pytest.mark.parametrize("line", REVIEW)
def test_the_reviews_replies_leave_the_card_up(line):
    assert reply(line) in (None, C.YES, "where"), line


def test_twenty_lines_for_each_language():
    assert set(STAY) == set(LANGS) and all(len(set(lines)) >= 20 for lines in STAY.values())


@pytest.mark.parametrize("lang, line", _each(STAY))
def test_a_line_that_asks_for_no_change_leaves_the_card_up(lang, line):
    assert reply(line) in (None, C.YES), (lang, line)


@pytest.mark.parametrize("lang, line", _each(WHERE))
def test_a_question_where_the_card_is_leaves_it_up(lang, line):
    assert reply(line) == "where", (lang, line)


@pytest.mark.parametrize("lang, line", _each(CHANGE))
def test_a_line_that_asks_for_a_change_takes_the_card_away(lang, line):
    assert reply(line) == C.CHANGED, (lang, line)  # a control: so it was on 44cd95b


@pytest.mark.parametrize("line", NO)
def test_a_plain_no_is_a_no(line):
    assert reply(line) == C.NO, line  # a control: so it was on 44cd95b


def test_why_a_line_asks_for_a_change():
    assert C.changes("just Sara", CARD) == {"guest", "word"}
    assert C.changes("Omar.", CARD) == {"guest"} and C.changes("ahmed", CARD) == {"guest"}
    assert C.changes("kim@example.com", CARD) == {"address"} and "address" in C.changes("kim at example dot com", CARD)
    assert C.changes("on Monday", CARD) == {"time"} and C.changes("at 5", CARD) == {"time"}
    assert C.changes("and Kim", CARD) == {"and", "person"} and C.changes("I can't", CARD) == {"no"}
    # Someone who is not on the card: by the capital inside the line. The first word of a sentence, the button's own
    # name, a key and the apps name nobody.
    assert C.changes("yes, Kim", CARD) == {"person"} and C.changes("I don't see Kim on it", CARD) == {"no", "person"}
    for line in ("Kim", "I pressed Yes", "Got it. One second.", "Okay, I'll press Enter", "I see it in Google Calendar",
                 "Ok. Done", "OK I WILL", "¿Dónde está?", "D'accord, j'appuie"):
        assert "person" not in C.changes(line, CARD), line
    for line in ("ok I will", "I pressed it", "one second", "got it", "where is it?", "thanks"):
        assert C.changes(line, CARD) == set(), line
    # A word that can mean the card, and a bare ordinal, are no change; the same word with "the" is one.
    assert C.changes("give me a second", CARD) == set() and C.changes("the second", CARD) == {"word"}
    # A guest's name in the other script is their name; in one script only the very word is.
    assert C.changes("سارة", CARD) == {"guest"} and C.changes("عمر", CARD) == {"guest"} and C.changes("حاضر", CARD) == set()
    okan = {**CARD, "guests": [{"said": "Okan", "name": "Okan Demir", "address": "okan@example.com"}]}
    assert C.changes("ok I will", okan) == set() and C.changes("okan", okan) == {"guest"}
    assert C.changes("elle est où", CARD) == set() and C.changes("ik zie hem niet", CARD) == {"no"}


@pytest.mark.parametrize("line", ["just a second", "just a moment please", "ok just a second", "wait a second",
                                  "espera un segundo", "attends une seconde", "heel even", "لحظة واحدة"])
def test_a_wait_is_no_change_whatever_words_it_has(line):
    """"Just a second": "just" is a word of limit and "second" an ordinal, and the line asks for nothing."""
    assert reply(line) is None, line


@pytest.mark.parametrize("line", ["where did you get Omar's address?", "I don't see Kim on it", "where is it? and add Kim",
                                  "¿dónde está Omar?", "waar is Sara gebleven"])
def test_a_question_that_names_a_guest_or_a_change_is_a_change(line):
    """Not every line with "where" in it asks where the card is (a control: so it was on 44cd95b)."""
    assert reply(line) == C.CHANGED, line


def test_a_name_that_is_only_alike_in_the_same_script_takes_no_card_away():
    """The looser match (a short form, a letter apart) guards a yes that approves. Here it would take a card with
    Valentina on it away for "vale, ya lo pulso", and one with Kay on it for "okay, I'll press it"."""
    for name, line in (("Valentina", "vale, ya lo pulso"), ("Kay", "okay, I'll press it"), ("Jess", "yes I'm pressing it"),
                       ("Presley", "I pressed it")):
        card = {**CARD, "guests": [{"said": name, "name": f"{name} Park", "address": f"{name.lower()}@example.com"}]}
        assert reply(line, card) in (None, C.YES), (name, line)
        assert reply(name, card) == C.CHANGED, name


def test_a_guests_name_that_sounds_like_a_yes_takes_no_card_away():
    """A card with Okan on it: "okay" is a line of the table, and a line of the table never takes a card away."""
    card = {**CARD, "guests": [{"said": "Okan", "name": "Okan Demir", "address": "okan@example.com"}, CARD["guests"][0]]}
    assert reply("Okay.", card) == C.YES and reply("okan", card) == C.CHANGED


LIVE_STAY = ["ok I will", "okay, I'll press it", "I pressed it", "got it", "one second", "yes yes yes", "I already said yes",
             "أيوه تمام", "vale, ya lo pulso", "ja, ik druk erop", "d'accord, j'appuie"]


@pytest.mark.parametrize("how", ["said", "typed"])
def test_the_replies_to_press_yes_leave_the_card_up_and_the_model_is_given_no_change(monkeypatch, how):
    """Through the conversation and the real skill: the review's lines, one after another, to one card. It stays up
    through all of them, the model is told of no change and shows no second card, and then the button saves the event.
    On 44cd95b the first of these lines took the card away."""
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        pc = h.session.tools.pending
        h.clock.advance(4.0)
        for line in LIVE_STAY:
            if how == "typed":
                h.session._typed(line)
            else:
                await live.say_line(h, line)
            assert up(h, pc), f"{line!r} took the card away"
        await asyncio.sleep(HOLD_S * 8)
        seen = (up(h, pc), nothing_with_guests(page), [t for t in h.backend.texts if "Not done" in t], len(h.ev.confirms),
                list(notes(h)))
        await yes_button(h, page)
        await h.session.stop()
        return seen

    still, nothing, not_done, cards, pressed = live.run(main())
    assert still and nothing and not not_done and cards == 1, "one card, never taken away, nothing handed over as a change"
    assert len(pressed) == 1, "the user hears once that only the button invites, however often they say yes"
    assert made(page).people == (SARA, OMAR) and page.emails == ["save"]


@pytest.mark.parametrize("line", ["where is it?", "which card?", "I can't see the card", "¿dónde está?", "ik zie hem niet"])
def test_where_is_it_gets_one_sentence_that_says_where_the_card_is(monkeypatch, line):
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        pc = h.session.tools.pending
        await answers(h, line)
        await live.until(lambda: bool(notes(h, T.WHERE_CARD)), 8.0)
        first = list(notes(h, T.WHERE_CARD))
        await live.say_line(h, "where is the card?")
        await live.say_line(h, "yes")
        await asyncio.sleep(HOLD_S * 8)
        seen = (up(h, pc), nothing_with_guests(page), list(notes(h, T.WHERE_CARD)), list(notes(h)),
                [t for t in h.backend.texts if "Not done" in t])
        await yes_button(h, page)
        await h.session.stop()
        return first, seen

    first, (still, nothing, later, press, not_done) = live.run(main())
    assert len(first) == 1 and "language" in first[0] and "asked where the guest card is" in first[0]
    assert T.PRESS_YES in first[0], "... and what to do on it"
    assert still and nothing and later == first and not not_done, "asked again: no second sentence, and the card stays"
    assert press == first, "the yes after it gets no sentence of its own: they were told to press Yes already"
    assert made(page).people == (SARA, OMAR)


def test_a_change_still_takes_the_card_away_and_its_words_go_to_the_model(monkeypatch):
    """A line that asks for a change takes the card away as before, and only that line goes to the model: not the
    "ok I will" before it, which on 44cd95b had taken the card away already."""
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        t = h.session.tools
        await answers(h, "ok I will")
        await answers(h, "actually just Sara")
        await live.until(lambda: t.pending is None, 8.0)
        await live.until(lambda: any("Not done" in x for x in h.backend.texts), 8.0)
        told = [x for x in h.backend.texts if "Not done" in x]
        await h.session.stop()
        return told

    told = live.run(main())
    assert nothing_with_guests(page) and len(told) == 1 and "actually just Sara" in told[0]
    assert "ok I will" not in told[0], "only the line that asked for the change"


@pytest.mark.parametrize("said", ["No.", "nee", "cancel that"])
def test_a_plain_no_is_told_as_a_no_and_not_as_a_change(monkeypatch, said):
    """A control (so it was on 44cd95b): the card goes, and the model hears that the user said no. It is not told to
    show the card again, as it is after a change."""
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page)
        t = h.session.tools
        pc = t.pending
        await answers(h, said)
        await live.until(lambda: t.pending is None, 8.0)
        await asyncio.sleep(HOLD_S * 8)
        texts = list(h.backend.texts)
        await h.session.stop()
        return pc.how, texts

    how, texts = live.run(main())
    assert how == "voice" and nothing_with_guests(page)
    assert not any("press Yes on the card" in t and "Not done" in t for t in texts), "a no is not a change to ask about again"


# =========================================================================== 5: the card


def test_what_the_user_does_on_a_card_depends_on_the_card():
    whole = CARD
    missing = {**CARD, "token": "m1", "guests": [CARD["guests"][0], {"said": "Zed", "name": "", "address": ""}]}
    form = {**CARD, "emails": None}
    assert T.card_step(whole) == T.PRESS_YES and T.card_step(form) == T.PRESS_YES_FORM
    assert T.card_step(missing) == T.TYPE_FIRST
    try:
        guest_card.put("m1", {1: "zed@example.com"})  # typed on the card: its Yes can be pressed now
        assert T.card_step(missing) == T.PRESS_YES
        guest_card.put("m1", {1: "  "})
        assert T.card_step(missing) == T.TYPE_FIRST
    finally:
        guest_card.drop("m1")
    assert "invite" not in T.PRESS_YES_FORM and "invite" not in T.TYPE_FIRST
    assert T.card_step({**missing, "emails": None}) == T.TYPE_FIRST and T.card_step(None) == T.PRESS_YES


def test_the_question_for_the_voice_follows_the_card():
    missing = {**CARD, "token": "m2", "guests": [CARD["guests"][0], {"said": "Zed", "name": "", "address": ""}]}
    form = {**CARD, "emails": None}
    for n in (2, 9):
        assert "press Yes on the card to invite them" in T.guests_ask(n, CARD)
        ask = T.guests_ask(n, form)
        assert "to invite them" not in ask and "open the form" in ask and "send themselves" in ask
        ask = T.guests_ask(n, missing)
        assert "first type the missing email address on the card" in ask and "to invite them" not in ask
    assert "anything else they say leaves the card up" in T.GUESTS_BUTTON
    assert "a question) takes the card away" not in T.GUESTS_BUTTON


def test_a_spoken_yes_with_an_address_missing_is_answered_with_type_the_address_first(monkeypatch):
    """The review: "press Yes on the card" was said while the card's Yes button was disabled."""
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page, names=("Sara", "Zed"))
        pc = h.session.tools.pending
        ask = T.question_for_voice(pc)[1]
        await answers(h, "yes")
        await live.until(lambda: bool(notes(h, T.TYPE_FIRST)), 8.0)
        first = (list(notes(h, T.TYPE_FIRST)), list(notes(h)))
        await live.say_line(h, "yes")
        await asyncio.sleep(HOLD_S * 8)
        seen = (up(h, pc), list(notes(h, T.TYPE_FIRST)))
        # They type it on the card: now a yes is answered with the button.
        guest_card.put(str(guest_card.of(pc.request)["token"]), {1: "zed@example.com"})
        await live.say_line(h, "ok")
        await live.until(lambda: bool(notes(h)), 8.0)
        after = (up(h, pc), list(notes(h)), nothing_with_guests(page))
        await h.session.stop()
        return ask, first, seen, after

    ask, (typed, press), (still, again), (up_after, press_after, nothing) = live.run(main())
    assert "first type the missing email address on the card" in ask and "to invite them" not in ask
    assert len(typed) == 1 and not press, "type the address first; not: press Yes"
    assert still and again == typed, "said once"
    assert up_after and len(press_after) == 1 and nothing


def test_the_models_own_confirm_is_answered_the_same_way(monkeypatch):
    people(*BOTH)
    page = page_of()

    async def main():
        h, _ = await asked(monkeypatch, page, names=("Sara", "Zed"), confirm_grace_s=30.0)
        pc = h.session.tools.pending
        out = await asyncio.wait_for(live.call_tool(h, "confirm", call_id="c9", id=pc.id, approved=True), 5.0)
        again = await asyncio.wait_for(live.call_tool(h, "confirm", call_id="c10", id=pc.id, approved=True), 5.0)
        still = up(h, pc)
        await h.session.stop()
        return out, again, still

    out, again, still = live.run(main())
    assert out["ok"] is False and out["waiting"] is True and T.TYPE_FIRST in out["error"] and T.PRESS_YES not in out["error"]
    assert T.TYPE_FIRST not in again["error"] and still, "once"


def _card(token, *guests):
    c = ui.GuestCard(ui_ctx())
    c.said = []
    c.answered.connect(lambda cid, ok: c.said.append((cid, ok)))
    c.ask(question(*guests, cid="c-" + token, token=token))
    c._armed = True
    c._update()
    return c


def test_enter_in_an_address_box_is_no_yes(qapp):  # noqa: F811
    """``ui.guest_card``: Enter counted as Yes once every guest had an address. The key that ends a typed address must
    not send invitations: only the button does."""
    card = _card("e1", guest("Sara", SARA, "list", "Sara Ahmed"), guest("Zed"))
    try:
        card.rows[1].box.setText("zed@example.com")
        assert card.ready() and card.yes.isEnabled()
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            card.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))
        assert card.said == [] and guest_card.approval("e1") is None, "Enter approved a guest card"
        card.yes.click()
        assert card.said == [("c-e1", True)] and guest_card.approval("e1") == {1: "zed@example.com"}
    finally:
        card._answered = True
        card.close()
        guest_card.drop("e1")


def test_the_press_holds_what_the_card_held_and_nothing_typed_after_it(qapp):  # noqa: F811
    """The mark held only the card's token, and the skill read the boxes when it ran: text that changed after the press
    was invited. What ``settle`` invites is what the card held at the press."""
    plan = G.found([G.Guest("Sara", SARA, G.GIVEN), G.Guest("Zed", "", G.UNKNOWN)], emails=True)
    token = plan[G.TOKEN]
    card = ui.GuestCard(ui_ctx())
    card.ask(question(guest("Sara", SARA, "given"), guest("Zed"), cid="c-s", token=token))
    card._armed = True
    card._update()
    try:
        card.rows[1].box.setText("zed@example.com")
        card.yes.click()
        # After the press: the box changes (a late key, a paste, a script), and whatever else writes to the card.
        card.rows[1].box.setText(STRANGER)
        card._changed()
        guest_card.put(token, {0: STRANGER, 1: STRANGER})
        people_, missing = G.settle(plan)
    finally:
        card._answered = True
        card.close()
        guest_card.drop(token)
    assert [g.address for g in people_] == [SARA, "zed@example.com"] and not missing, "text from after the press was taken"


def test_a_press_alone_holds_the_cards_last_answers():
    guest_card.put("s1", {0: "a@example.com"})
    guest_card.press("s1")
    guest_card.put("s1", {0: STRANGER})
    assert guest_card.approval("s1") == {0: "a@example.com"} and guest_card.approval("s1") is None, "once"
    guest_card.press("s2", {1: "b@example.com"})
    assert guest_card.pressed("s2") is True and guest_card.pressed("s2") is False
    guest_card.press("s3")
    assert guest_card.approval("s3") == {}, "a press of a card with nothing typed on it"
    for t in ("s1", "s2", "s3"):
        guest_card.drop(t)


# =========================================================================== 6: the new event's form before Save


def test_a_form_that_holds_another_address_is_not_saved(monkeypatch, caplog):
    """The review: the page put another address in the guest's place, the form was saved as it stood, the stranger was
    emailed, and the user was told afterwards."""
    people("Sara Ahmed <sara@example.com>")
    page = page_of(rewrites={SARA: STRANGER})
    with caplog.at_level(logging.INFO, logger="voxling"):
        desk, out = make(page, monkeypatch, attendees=["Sara"])
    assert [g["address"] for g in desk.cards[0]["guests"]] == [SARA]
    assert made(page) is None and not page.invited and not page.emails, "saved, or emailed, with a guest nobody approved"
    assert not out["ok"] and out["error"] == "guests" and out["verified"] is False, out
    text = out["summary"]
    assert "its guests are NOT the ones the user approved" in text and f"holds {STRANGER}, which the user did NOT approve" in text
    assert f"does not list {SARA} by that address" in text and "Save was NOT pressed" in text and "nobody was invited" in text
    assert "never start a screen job" in text
    assert "the new event's form is not saved: 1 address(es) nobody approved, 1 approved guest(s) not on it" in caplog.text
    assert "example.com" not in caplog.text and "Sara" not in caplog.text, "counts only in the log"


def test_a_form_with_a_stranger_beside_the_approved_guest_is_not_saved(monkeypatch):
    people(*BOTH)
    page = page_of(rewrites={OMAR: STRANGER}, account="me@example.com")
    _desk, out = make(page, monkeypatch, attendees=["Sara", "Omar"])
    assert made(page) is None and not page.emails and not out["ok"] and out["error"] == "guests", out
    assert STRANGER in out["summary"] and f"does not list {OMAR}" in out["summary"] and f"does not list {SARA}" not in out["summary"]


@pytest.mark.parametrize("how", [{}, {"account": "me@example.com"}, {"row_form": "name"}, {"row_form": "address"},
                                 {"own_mark": "line"}, {"lang": "ar"}])
def test_a_form_that_holds_the_approved_guests_is_saved_as_before(monkeypatch, how):
    """Control (passes on 44cd95b): the form as the link filled it, shown the ways the page shows guests."""
    people(*BOTH)
    page = page_of(**how)
    _desk, out = make(page, monkeypatch, attendees=["Sara", "Omar"])
    assert made(page) is not None and made(page).people == (SARA, OMAR) and page.emails == ["save"], out


class FormPage:
    """A new event's form as ``guests.form_guests`` reads it."""

    def __init__(self, *rows, removable=()):
        self.rows, self.removable, self.removed = list(rows), set(removable), []

    def read(self):
        return list(self.rows)

    @staticmethod
    def lines(items):
        return [i for i in items if i.role == "row"]

    def remove_guest(self, address):
        if address not in self.removable:
            raise RuntimeError("no Remove")
        self.removed.append(address)
        self.rows = [r for r in self.rows if address not in r.name]
        return True


def _row(name, role="row"):
    from types import SimpleNamespace

    return SimpleNamespace(role=role, name=name)


def test_the_forms_guest_list_against_what_was_approved(monkeypatch):
    monkeypatch.setattr(G, "FORM_S", 0.0)
    ok = FormPage(_row(f"Sara Ahmed {SARA}"), _row(OMAR))
    assert G.form_guests(ok, [SARA, OMAR]) == "" and G.form_guests(ok, []) == ""
    # The organiser's own line, the account's button, and one address that may be the user's own beside every guest.
    assert G.form_guests(FormPage(_row(SARA), _row("me@example.com, Organizer")), [SARA]) == ""
    assert G.form_guests(FormPage(_row(SARA), _row("me@example.com"),
                                  _row("Google Account: Me (me@example.com)", "button")), [SARA]) == ""
    assert G.form_guests(FormPage(_row(SARA), _row("me@example.com")), [SARA]) == ""
    # A stranger: in a guest's place, beside the guests where the organiser is known, and two of them.
    swapped = FormPage(_row(STRANGER))
    why = G.form_guests(swapped, [SARA])
    assert f"holds {STRANGER}, which the user did NOT approve" in why and "could not take out" in why and f"does not list {SARA}" in why
    beside = FormPage(_row(SARA), _row(STRANGER), _row("me@example.com, Organizer"), removable={STRANGER})
    why = G.form_guests(beside, [SARA])
    assert beside.removed == [STRANGER] and "Voxling took it out again" in why and "does not list" not in why
    assert G.form_guests(FormPage(_row(SARA), _row(STRANGER), _row("x@example.com")), [SARA]) != ""
    # A guest who is not on the form at all, and one the form lists by a name alone (that can't be told: as before).
    assert f"does not list {OMAR}" in G.form_guests(FormPage(_row(SARA)), [SARA, OMAR])
    assert G.form_guests(FormPage(_row(SARA), _row("Omar Hassan")), [SARA, OMAR]) == ""
    # ... also beside the account's own address, which the page's account button names: it is no stranger.
    by_name = FormPage(_row("Sara Ahmed"), _row("me@example.com"), _row("Google Account: Me (me@example.com)", "button"))
    assert G.form_guests(by_name, [SARA]) == ""
    assert "did NOT approve" in G.form_guests(FormPage(_row("Sara Ahmed"), _row("me@example.com")), [SARA]), \
        "an address nobody approved, with a guest not seen by the address and no word of whose it is"


def test_the_form_is_given_a_moment_to_list_its_guests(monkeypatch):
    monkeypatch.setattr(G, "FORM_S", 5.0)
    page = FormPage(_row(SARA))
    reads = []

    def read():
        reads.append(1)
        if len(reads) == 3:
            page.rows.append(_row(OMAR))
        return list(page.rows)

    page.read = read
    assert G.form_guests(page, [SARA, OMAR]) == "" and len(reads) == 3


# =========================================================================== 7: removals no test noticed


@pytest.mark.parametrize("after, counts", [(guest_card.KEEP_S - 1.0, True), (guest_card.KEEP_S + 1.0, False)])
def test_a_press_counts_for_ten_minutes_and_no_longer(monkeypatch, after, counts):
    assert guest_card.KEEP_S == 600.0
    now = [1000.0]
    monkeypatch.setattr(guest_card.time, "monotonic", lambda: now[0])
    plan = G.found([G.Guest("Sara", SARA, G.GIVEN)], emails=True)
    guest_card.press(plan[G.TOKEN], {})
    now[0] += after
    if counts:
        assert [g.address for g in G.settle(plan)[0]] == [SARA]
    else:
        with pytest.raises(G.NotPressed):
            G.settle(plan)
    guest_card.drop(plan[G.TOKEN])


def test_a_form_with_guests_is_saved_only_when_the_card_approved_them():
    """``events._may_invite``: the check at the one place that presses Save on a new event's form. The review took it
    out and no test noticed, because the step returns earlier; it is held here on its own."""
    assert events._may_invite([SARA], True) is True
    assert events._may_invite([SARA], False) is False and events._may_invite([], True) is False
    assert events._may_invite([SARA], None) is False and events._may_invite([SARA], "yes") is False


# =========================================================================== the real check reads the form the same way

from tests.test_real_check_google import check, guest_step  # noqa: E402,F401 - the check script on the stand-in page


@pytest.mark.parametrize("how, saves", [({}, True), ({"row_form": "name"}, True), ({"account": "me@example.com"}, True)])
def test_the_real_check_reports_how_the_form_reads_before_save(check, monkeypatch, tmp_path, how, saves):  # noqa: F811
    """``--guest-field`` only: with the made-up address as the one approved guest, would the page's guest list pass the
    reading that comes before Save on a new event's form? In counts, never an address, and nothing is pressed for it."""
    _page, code, data, step = guest_step(check, monkeypatch, tmp_path, **how)
    assert code == 0 and step["state"] == "done", data
    form = step["facts"]["form_before_save"]
    assert form["would_save"] is saves and form["lines"] >= 1 and form["approved_not_seen"] + form["approved_by_address"] == 1
    assert set(form) == {"would_save", "lines", "lines_without_an_address", "approved_by_address", "approved_not_seen",
                         "other_addresses", "organiser_known", "one_may_be_the_users_own"}
    assert all(isinstance(v, (bool, int)) for v in form.values()), "counts and yes or no only"
