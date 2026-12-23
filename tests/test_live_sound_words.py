"""Which transcripts are only a sound ("Achoo!", "[coughs]", "ههههه") and which are words, in five languages."""
from __future__ import annotations

import pytest

from voxling.brain.live.overheard import may_become_a_sound, only_a_sound, strange_line

SOUNDS = [
    "", " ", "...", "…", "[cough]", "(coughs)", "*sneezes*", "<noise>", "[laughter] [cough]", "[سعال]", "[toux]", "[tos]",
    "[hoest]", "Achoo!", "Achoo! Achoo!", "ah-choo", "Aaachoo.", "Hachoo!", "Atchou.", "Atchoum !", "Achís", "¡Achís! ¡achís!",
    "¡Achú!", "Hatsjoe!", "Hatsjie", "Hatschi", "هاتشو", "آتشو!", "اتشوو", "Ahem.", "Ahem, ahem", "Ejem", "Cof cof", "Kuch kuch", "إحم", "احم احم", "كح كح", "Haha", "Ha ha ha!", "Hahahaha.", "Hehe", "Hihihi",
    "Jajaja", "jejeje", "ههههه", "هاهاها", "Ah.", "Aaah", "Ugh", "Pff", "Phew.", "Bless you.", "Bless you!", "Gesundheit",
    "يرحمك الله", "À tes souhaits !", "Gezondheid!", "Achoo! Bless you.", "Achoo! Excuse me.", "Achoo, sorry", "هاتشو الحمد لله",
    "Atchoum ! Pardon.", "Hatsjoe, sorry", "¡Achís! Perdón.", "Achoo! Haha.",
]
WORDS = [
    "Stop.", "stop stop", "Wait.", "No.", "no no no", "OK", "Okay, okay.", "Yes", "Shh.", "Shhh!", "ش", "هش", "Chut !", "Hey", "Hi",
    "Hi hi", "Now.", "Oui.", "Ja.", "Ja ja", "Nee", "Sí", "لا", "لا لا", "استنى", "خلاص", "بس", "أيوه", "كمل", "Para.", "Arrête.",
    "Wacht.", "Excuse me.", "Sorry, what?", "Pardon ?", "Haha, that's funny, tell me more", "Achoo! What's the weather?",
    "هاتشو إيه الأخبار", "[cough] stop", "Can you continue?", "Ach, laat maar", "Ha! Stop it", "Hush", "Shoo", "Chat", "Ahmed",
    "أحمد", "He", "Ah no", "Oh stop", "Jesus", "la", "to",
]
HUMS = ["Hum hum", "Mhm.", "Mm-hmm", "Uh-huh.", "uhhuh", "Aha.", "Ajá", "Hmm", "Mmm.", "Uh", "Um...", "Euh", "Eh", "Oh!", "Oh", "آه", "اه", "همم", "امم",
        "الحمد لله"]


@pytest.mark.parametrize("line", SOUNDS)
def test_a_sound_is_never_an_answer(line):
    assert only_a_sound(line) and only_a_sound(line, question=True), line


@pytest.mark.parametrize("line", WORDS)
def test_words_are_words(line):
    assert not only_a_sound(line) and not only_a_sound(line, over=True), line


@pytest.mark.parametrize("line", HUMS)
def test_a_hum_is_an_answer_only_to_a_question(line):
    assert only_a_sound(line) and not only_a_sound(line, question=True), line


@pytest.mark.parametrize("line", ["Chou", "Chou.", "تشاو.", "تشو", "Choo!", "It's you.", "A choo.", "At chew!", "Let's you.", "Chiu",
                                  "That's you.", "Is you."])
def test_what_a_sneeze_was_heard_as_counts_only_over_voxlings_voice(line):
    """gemini-4-live wrote "Chou", "تشاو." and "It's you." for sneezes (23 Dec 2026); in the quiet "تشاو" may be a goodbye."""
    assert only_a_sound(line, over=True) and not only_a_sound(line), line


@pytest.mark.parametrize("line", ["Thank you.", "Got you", "And you?", "Love you", "You", "See you", "Hey you", "What about you?", "Shoo!"])
def test_words_that_end_like_a_sneeze_are_words(line):
    assert not only_a_sound(line, over=True), line


@pytest.mark.parametrize("line", ["アチュー", "アチュー！", "ハクション", "はくしょん！", "에취!", "Апчхи!", "阿嚏", "Atchim!", "¡Achús!", "Apsik!", "Etciù!"])
def test_a_sneeze_in_a_language_the_service_made_up(line):
    assert only_a_sound(line), line


@pytest.mark.parametrize("line, known, strange", [
    ("O que é isso?", {"en"}, True), ("¿Dónde estuvo?", {"en", "ar"}, True), ("あなたですか", {"en"}, True), ("Was ist das?", {"nl"}, True),
    ("¿Dónde estuvo?", {"es"}, False), ("¿Dónde estuvo?", {"en", "es"}, False), ("What is that?", {"en"}, False),
    ("¡Para!", {"en"}, False), ("¡No, espera!", {"ar"}, False), ("¿What?", {"en"}, False), ("Stop", {"ar"}, False), ("Estana.", {"ar"}, False),
    ("استنى", {"ar"}, False), ("Wacht even", {"en"}, False), ("Wat is dit nou weer voor een ding?", {"en"}, False), ("...", {"en"}, False)])
def test_a_few_words_in_a_language_the_user_has_not_spoken(line, known, strange):
    assert strange_line(line, known) is strange


def test_jaja_is_a_laugh_in_spanish_and_an_answer_in_dutch():
    assert only_a_sound("Jaja") and not only_a_sound("Jaja", language="nl")
    assert only_a_sound("Jajaja", language="es") and not only_a_sound("ja ja ja", language="nl")


@pytest.mark.parametrize("piece,may", [("A", True), ("Ach", True), ("Hah", True), ("هات", True), ("[cou", True), ("Bless", True),
                                       ("Stop", False), ("Can you", False), ("What", False), ("A question", False),
                                       ("لا", False)])
def test_the_first_letters_of_a_line_may_still_become_a_sound(piece, may):
    assert may_become_a_sound(piece) is may
