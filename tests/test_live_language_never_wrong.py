"""No turn in a language the user did not speak or ask for is ever played, however often the model slips.

On 22 Dec 2026 an English speaker asked for the Bitcoin price and got Arabic three times: two turns were cut off and
corrected, the limit for one request, and the third was played to its end. The second one also called a tool, and with
that the question was forgotten. The slip came from the instruction (a paragraph about Arabic dialects, which a searched
answer followed instead of the voice it heard); that is measured by scripts/language_probe.py. This file holds the net:

- the conversation above, over the real Gemini connection code against a local stand-in for the service: a note, the
  step's result with the question, then a new session with English pinned, and the English answer is the first thing heard;
- a model that never gets it right: a few tries, one line on the screen, no loop and nothing played;
- switches the user means, and answers they ask to hear in another language, still work.

Transcripts and made-up audio only: no microphone, no speaker, no network beyond this PC.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from voxling.brain.live import keep_language as keep
from voxling.brain.live.base import LiveEvent
from voxling.brain.live.prompt import asked_language, language_rule, refused_language

from tests.test_live_gemini import FakeGemini, _fast, b64, backend  # noqa: F401 - _fast is a fixture
from tests.test_live_session import make, run, say_line, until
from tests.test_live_wrong_language_answer import Judge, cut_by_the_service, finals, notes, settle, turn

QUESTION = "What is the price of Bitcoin right now?"
ANSWER = "Bitcoin is at about ninety thousand dollars right now."
ARABIC = ("سعر البيتكوين ", "دلوقتي حوالي ", "تسعين ألف دولار ", "وده أقل من امبارح.")
THAI = "ราคาบิตคอยน์ตอนนี้อยู่ที่ประมาณเก้าหมื่นดอลลาร์"
WRONG, RIGHT = b"\x07", b"\x01"
SWITCH = "[Voxling] The user may have changed to"  # how keep.switch_note starts


# --------------------------------------------------------------------------- the conversation of 22 Dec, over the wire


def _speech(tag: bytes, words: str) -> dict:
    return {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm;rate=24000",
                                                                       "data": b64(tag * 480)}}]},
                              "outputTranscription": {"text": words}}}


async def _says(s, tag, *pieces):
    for piece in pieces:
        await s.send(_speech(tag, piece))


async def _until_message(s, wanted):
    """The next message of the app's that ``wanted`` picks (audio, frames and the like are passed over)."""
    while True:
        found = wanted(await s.recv())
        if found:
            return found


def _text(msg):
    return (msg.get("realtimeInput") or {}).get("text")


async def _talk(srv, *, answers=None, live=None):
    """The real LiveSession on the real Gemini backend, with everything around it faked."""
    h = make(language="", ui_language="en")
    be = backend(srv, voice="Enceladus")
    h.session.d.backend = h.backend = be
    h.session._drift_grace_s = 0.03
    judge = Judge("nothing")
    h.session.d.decider = lambda: judge
    if live is not None:
        h.session.tools.call = live
    await h.session.start()
    return h


def test_the_conversation_of_22_december_ends_with_the_english_answer_and_no_arabic_heard():
    seen: dict = {"texts": []}

    async def first(s):
        seen["setup"] = await s.accept()
        await s.send({"sessionResumptionUpdate": {"newHandle": "old", "resumable": True}})
        await s.send({"serverContent": {"inputTranscription": {"text": QUESTION}}})
        await _says(s, WRONG, *ARABIC)
        seen["note"] = await _until_message(s, _text)
        await s.send({"serverContent": {"interrupted": True}})
        await s.send({"serverContent": {"turnComplete": True}})
        # The second answer is Arabic too, and calls a tool that has nothing to do with the question.
        await _says(s, WRONG, *ARABIC[:3])
        await s.send({"toolCall": {"functionCalls": [{"id": "t1", "name": "task", "args": {"op": "delegate"}}]}})
        seen["result"] = await _until_message(s, lambda m: m.get("toolResponse"))
        await s.send({"serverContent": {"turnComplete": True}})
        await _says(s, WRONG, *ARABIC)  # and the third
        await s.hold()

    async def second(s):
        seen["again"] = await s.accept()
        while True:
            msg = await s.recv()
            if msg.get("clientContent"):
                seen["restored"] = msg["clientContent"]["turns"][0]["parts"][0]["text"]
            if _text(msg):
                seen["asked"] = _text(msg)
                break
        await _says(s, RIGHT, *(w + " " for w in ANSWER.split()))
        await s.send({"serverContent": {"turnComplete": True}})
        await s.hold()

    async def main():
        async def task(name, args):
            return {"ok": True, "summary": "The job was planned."}

        async with FakeGemini(first, second) as srv:
            h = await _talk(srv, live=task)
            await until(lambda: ANSWER in finals(h), timeout=6.0)
            await settle(h)
            states = [s for s, _ in h.ev.states]
            await h.session.stop()
            return h, states

    h, states = run(main())
    assert h.speaker.played and all(p.startswith(RIGHT) for p in h.speaker.played), "no Arabic was heard"
    assert finals(h) == [ANSWER], "... nor shown"
    assert not h.ev.notices, "and the user is not told about a dropped connection: there was none"
    assert "reconnecting" not in states
    # 1: a note with the question. 2: the step's result carries the question; it is not taken for the answer.
    assert f'They asked: "{QUESTION}". Answer that now in English' in seen["note"]
    said = seen["result"]["functionResponses"][0]["response"]["answer_in"]
    assert f'They asked: "{QUESTION}". If this result is what they asked for' in said
    # 3: a new session, English in its instruction and for its voice, that never saw the Arabic.
    setup, again = seen["setup"]["setup"], seen["again"]["setup"]
    assert "languageCode" not in setup["generationConfig"]["speechConfig"]
    assert again["generationConfig"]["speechConfig"]["languageCode"] == "en-US"
    assert again["generationConfig"]["speechConfig"]["voiceConfig"] == setup["generationConfig"]["speechConfig"]["voiceConfig"]
    assert again["sessionResumption"] == {}, "not the old session, though it could be resumed"
    text = again["systemInstruction"]["parts"][0]["text"]
    assert language_rule("en", follow=True) in text and language_rule("") not in text
    assert text.replace(language_rule("en", follow=True), "") == setup["systemInstruction"]["parts"][0]["text"].replace(
        language_rule(""), ""), "nothing else of the instruction changed"
    whole = json.dumps([again, seen["restored"], seen["asked"]], ensure_ascii=False)
    assert "البيتكوين" not in whole and QUESTION in seen["restored"]
    assert QUESTION in seen["asked"] and "in English" in seen["asked"] and "Never repeat a step" in seen["asked"]


def test_a_model_that_never_gets_it_right_is_never_heard_and_the_user_is_told_once():
    texts: list[str] = []

    async def arabic(s):
        await s.accept()
        if not texts:
            await s.send({"serverContent": {"inputTranscription": {"text": QUESTION}}})
            await _says(s, WRONG, *ARABIC)
        while True:
            texts.append(await _until_message(s, _text))
            await s.send({"serverContent": {"interrupted": True}})
            await s.send({"serverContent": {"turnComplete": True}})
            await _says(s, WRONG, *ARABIC)
            await s.send({"serverContent": {"turnComplete": True}})

    async def main():
        async with FakeGemini(arabic) as srv:
            h = await _talk(srv)
            await until(lambda: h.ev.notices, timeout=6.0)
            await asyncio.sleep(0.2)
            assert len(srv.sessions) == 2, "started again once"
            assert h.session._compute_state()[0] == "listening", "not left thinking"
            # The next question starts afresh, with every try again.
            await srv.sessions[-1].send({"serverContent": {"inputTranscription": {"text": "And what is the price of gold?"}}})
            await _says(srv.sessions[-1], WRONG, *ARABIC)
            await until(lambda: len(srv.sessions) == 3 and len(h.ev.notices) == 2, timeout=6.0)
            await h.session.stop()
            return h

    h = run(main())
    assert not h.speaker.played and not finals(h)
    assert len(texts) == 4, "a note and the question asked again, for each of the two requests"
    assert "wrong language" in h.ev.notices[0][1] and "Settings > Voice" in h.ev.notices[0][2]


# --------------------------------------------------------------------------- the net, turn by turn


def _session(*empty, renew=True, **settings):
    h = make(**{"language": "", "ui_language": "en", **settings})
    judge = Judge(*(empty or ("nothing",)))
    h.session.d.decider = lambda: judge
    h.session._drift_grace_s = 0.02
    h.renewed = []

    def start_again(system, language):
        h.renewed.append((system, language))
        h.backend.push(LiveEvent("reconnecting"))
        h.backend.push(LiveEvent("ready", fresh=True))
        return True

    if renew:
        h.backend.renew = start_again
    return h


async def _finished(h, *pieces, tag=RIGHT):
    before = len(finals(h))
    turn(h, *pieces, tag=tag)
    await until(lambda: len(finals(h)) > before)
    await settle(h)


@pytest.mark.parametrize("line, words, display", [
    (QUESTION, (THAI[:6], THAI[6:20], THAI[20:]), "en"),  # a script Voxling has no name for: it counted as fine
    ("What's the Bitcoin price?", ARABIC, "en"),  # too short to tell its language: nothing was watched
    ("Bitcoin price", (THAI[:6], THAI[6:]), "ar"),
    (QUESTION, ("تمام.",), "en"),  # a whole turn of one word was let go as too short
    ("What does this chart mean?", ARABIC, "en"),  # "mean" counted as a question about a language
    ("Teach me how to buy it with my card, please.", ARABIC, "en"),
])
def test_what_used_to_slip_past_the_net_is_not_heard(line, words, display):
    async def main():
        h = _session(ui_language=display)
        await h.session.start()
        await say_line(h, line)
        turn(h, *words, tag=WRONG)
        await until(lambda: notes(h))
        assert f'They asked: "{line}"' in notes(h)[0]
        turn(h, ANSWER)
        await until(lambda: ANSWER in finals(h))
        assert finals(h) == [ANSWER] and all(p.startswith(RIGHT) for p in h.speaker.played)
        await h.session.stop()

    run(main())


def test_a_turn_that_changes_language_halfway_stops_where_it_changes():
    async def main():
        h = _session()
        await h.session.start()
        await say_line(h, QUESTION)
        turn(h, "Let me look that up. ", end=False)
        turn(h, *ARABIC, tag=WRONG)
        await until(lambda: notes(h))
        assert h.speaker.played and all(p.startswith(RIGHT) for p in h.speaker.played)
        assert not any("البيتكوين" in c[1] for c in h.ev.captions)
        await h.session.stop()

    run(main())


def test_a_last_word_in_another_language_is_dropped_without_a_correction():
    async def main():
        h = _session()
        await h.session.start()
        await say_line(h, QUESTION)
        turn(h, ANSWER + " ", end=False)
        turn(h, "تمام؟", tag=WRONG)
        await until(lambda: finals(h))
        await settle(h)
        assert all(p.startswith(RIGHT) for p in h.speaker.played) and not notes(h)
        await h.session.stop()

    run(main())


def test_names_and_titles_inside_an_answer_are_read_out():
    async def main():
        h = _session()
        await h.session.start()
        await say_line(h, "What is the latest email about and who is it from?")
        await _finished(h, "It is from محمد عبدالله ", "about فاتورة الكهرباء لشهر نوفمبر, ", "and it is due on Friday.")
        assert not notes(h) and len(h.speaker.played) == 3
        await h.session.stop()

    run(main())


def test_no_answer_to_a_correction_is_not_a_long_silence():
    async def main():
        h = _session()
        await h.session.start()
        await say_line(h, QUESTION)
        turn(h, *ARABIC, tag=WRONG, end=False)
        await until(lambda: notes(h))
        cut_by_the_service(h)
        await settle(h)
        h.clock.advance(6.1)
        await h.session.tick()
        await until(lambda: h.renewed)
        assert h.renewed[0][1] == "en"
        await until(lambda: notes(h, "[Voxling] The user is still waiting"))
        h.clock.advance(6.1)  # nothing from the new session either
        await h.session.tick()
        await until(lambda: h.ev.notices)
        assert "wrong language" in h.ev.notices[0][1] and len(h.renewed) == 1
        h.clock.advance(30)
        await h.session.tick()
        await settle(h)
        assert len(h.ev.notices) == 1 and len(h.renewed) == 1
        await h.session.stop()

    run(main())


def test_a_right_answer_gives_every_try_back():
    async def main():
        h = _session()
        await h.session.start()
        await say_line(h, QUESTION)
        turn(h, *ARABIC, tag=WRONG)
        await until(lambda: notes(h))
        turn(h, ANSWER)
        await until(lambda: finals(h))
        turn(h, *ARABIC, tag=WRONG)  # a job's report, later in the same request
        await until(lambda: len(notes(h)) == 2)
        assert not h.renewed and "They asked" not in notes(h)[1]
        await h.session.stop()

    run(main())


def test_the_new_session_gets_the_picture_and_the_steps_done():
    async def main():
        h = _session()
        await h.session.start()
        await say_line(h, "Open the report and tell me what is in it.")
        h.session._job_steps.append("skill files.open: ok. opened the report")
        h.session._last_frame = object()
        turn(h, *ARABIC, tag=WRONG)
        await until(lambda: notes(h))
        turn(h, *ARABIC, tag=WRONG)
        await until(lambda: h.renewed)
        await until(lambda: notes(h, "[Voxling] The user has not heard how"))
        assert h.session._last_frame is None and h.session._last_frame_try == 0.0
        assert "opened the report" in h.session._restore_note()
        assert "Never repeat a step that was already done" in notes(h, "[Voxling] The user has not heard how")[0]
        assert not h.speaker.played and not h.ev.notices
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- switches the user means


def test_arabic_and_back_to_english_is_followed_both_ways():
    """Since 20 Dec one Arabic line made every later English answer "wrong": it would have been corrected into Arabic."""
    async def main():
        h = _session()
        await h.session.start()
        await say_line(h, QUESTION)
        await _finished(h, ANSWER)
        await say_line(h, "طب وسعر الدهب عامل ايه دلوقتي عشان عايز اشتري")
        await _finished(h, "سعر الدهب دلوقتي حوالي أربعة آلاف دولار للأونصة.")
        assert h.session.reply_language() == "Arabic"
        await say_line(h, "Okay thanks, and what is the weather like in Riyadh?")
        await _finished(h, "It is about twenty degrees and it is sunny in Riyadh today.")
        assert h.session.reply_language() == "English" and not notes(h)
        turn(h, *ARABIC, tag=WRONG)
        await until(lambda: notes(h))
        assert "Speak English" in notes(h)[0]
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("first, answer, line, old, new, now", [
    (QUESTION, ANSWER, "طب وسعر الدهب عامل ايه دلوقتي عشان عايز اشتري",
     "I looked up the gold price and it is about four thousand dollars.",
     "سعر الدهب دلوقتي حوالي أربعة آلاف دولار للأونصة.", "Arabic"),
    ("طب وسعر الدهب عامل ايه دلوقتي عشان عايز اشتري", "سعر الدهب دلوقتي حوالي أربعة آلاف دولار للأونصة.",
     "Okay thanks, and what is the weather like in Riyadh?", "الجو في الرياض مشمس ودرجة الحرارة عشرين.",
     "It is about twenty degrees and it is sunny in Riyadh today.", "English"),
    (QUESTION, ANSWER, "¿Y cuál es el precio del oro para mi hoy, por favor?",
     "I looked up the gold price and it is about four thousand dollars.",
     "El precio del oro es de unos cuatro mil dólares y está para subir.", "Spanish"),
])
def test_the_first_answer_after_a_change_of_language_is_in_the_new_one(first, answer, line, old, new, now):
    """Live, 22 Dec: the first Arabic question after an English answer was answered in English in 3 of 5 runs."""
    async def main():
        h = _session()
        await h.session.start()
        await say_line(h, first)
        await _finished(h, answer)
        await say_line(h, line)
        turn(h, old, tag=WRONG)
        await until(lambda: notes(h, SWITCH))
        asked = notes(h, SWITCH)[-1]
        assert f"If they spoke {now}, speak {now}; if not, the language you heard" in asked and line[:20] in asked
        cut_by_the_service(h)
        await settle(h)
        await _finished(h, new)
        assert WRONG not in b"".join(h.speaker.played) and len(notes(h, SWITCH)) == 1 and not notes(h)
        assert h.session.reply_language() == now
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("line, then, now", [
    ("واتس ذا برايس اوف جولد", "Gold is at about four thousand dollars and it is up today.", "English"),
    ("افتح كروم", "تمام، فتحت لك المتصفح وهو جاهز الآن.", "Arabic"),
])
def test_an_arabic_answer_to_a_line_with_only_arabic_letters_is_asked_again_first(line, then, now):
    """Accented English can be written down in Arabic letters: an Arabic answer to it would be the slip itself."""
    async def main():
        h = _session()
        await h.session.start()
        await say_line(h, QUESTION)
        await _finished(h, ANSWER)
        await say_line(h, line)
        turn(h, "سعر الذهب الآن حوالي أربعة آلاف دولار.", tag=WRONG)
        await until(lambda: notes(h, SWITCH))
        cut_by_the_service(h)
        await settle(h)
        await _finished(h, then)
        assert WRONG not in b"".join(h.speaker.played) and len(notes(h, SWITCH)) == 1 and not notes(h)
        assert h.session.reply_language() == now
        await h.session.stop()

    run(main())


def test_a_model_that_stays_in_the_old_language_after_being_asked_once_is_heard():
    """It heard the voice and says the same twice: the line was written down wrong, and the user is not kept waiting."""
    async def main():
        h = _session()
        await h.session.start()
        await say_line(h, QUESTION)
        await _finished(h, ANSWER)
        await say_line(h, "طب وسعر الدهب عامل ايه دلوقتي عشان عايز اشتري")
        turn(h, "I looked up the gold price and it is about four thousand dollars.", tag=WRONG)
        await until(lambda: notes(h, SWITCH))
        cut_by_the_service(h)
        await settle(h)
        await _finished(h, "Gold is at about four thousand dollars and it is up today.")
        assert len(notes(h, SWITCH)) == 1 and not notes(h) and h.session.reply_language() == "English"
        assert finals(h)[-1].startswith("Gold is at")
        await h.session.stop()

    run(main())


def test_english_speech_written_down_in_arabic_once_is_not_corrected_into_arabic():
    async def main():
        h = _session()
        await h.session.start()
        await say_line(h, QUESTION)
        await _finished(h, ANSWER)
        await say_line(h, "واتس ذا برايس اوف جولد")  # "what's the price of gold", as the service wrote it
        h.session.note("[Voxling] The step is done.")
        await until(lambda: notes(h, "[Voxling] The step"))
        assert "Arabic" not in notes(h, "[Voxling] The step")[0], "one line does not turn the conversation to Arabic"
        await _finished(h, "Gold is at about four thousand dollars and it is up today.")
        assert not notes(h) and h.session.reply_language() == "English"
        # Two Arabic lines in a row are the user's own: from then on English is the slip.
        await say_line(h, "انا عايز اعرف سعر الفضة كمان لو سمحت")
        assert h.session.reply_language() == "Arabic"
        turn(h, "The price of silver is about sixty dollars and it is up.", tag=WRONG)
        await until(lambda: notes(h))
        assert "You are speaking English" in notes(h)[0] and "Arabic" in notes(h)[0]
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("line, reply", [
    ("Speak Arabic with me please", "أكيد، هتكلم معاك بالعربي من دلوقتي."),
    ("كلمني بالعربي", "أكيد، هتكلم معاك بالعربي من دلوقتي."),
    ("Tell me a joke in Arabic", "مرة واحد راح للدكتور قال له أنا بنسى كل حاجة."),
    ("How do you say thank you in Arabic?", "شكرا جزيلا لك."),
    ("Translate good morning to French", "Bonjour, et passez une bonne journée avec vous."),
    ("Read the first line out loud", "مرحبا بكم في موقعنا الرسمي على الإنترنت."),
    ("Háblame en español por favor", "Claro, desde ahora hablo en español con usted para lo que necesite."),
])
def test_what_the_user_asks_to_hear_is_heard(line, reply):
    async def main():
        h = _session()
        await h.session.start()
        await say_line(h, QUESTION)
        await _finished(h, ANSWER)
        await say_line(h, line)
        await _finished(h, reply)
        assert not notes(h) and h.speaker.played
        await h.session.stop()

    run(main())


def test_text_to_write_in_arabic_is_not_a_wish_to_hear_it():
    async def main():
        h = _session()
        await h.session.start()
        await say_line(h, "Write an email to Sara in Arabic and tell me what it says.")
        turn(h, *ARABIC, tag=WRONG)
        await until(lambda: notes(h))
        assert not h.speaker.played
        await h.session.stop()

    run(main())


def test_a_speaker_of_each_language_hears_their_own_and_nothing_else():
    lines = {
        "es": ("¿Cuál es el precio de Bitcoin y qué está pasando con el mercado?",
               ("El precio ", "de Bitcoin está ", "en noventa mil dólares y es una buena noticia para el mercado.")),
        "fr": ("Quel est le prix du Bitcoin et est-ce que c'est une bonne idée ?",
               ("Le prix ", "du Bitcoin est ", "de quatre-vingt-dix mille dollars et c'est une bonne nouvelle.")),
        "nl": ("Wat is de prijs van Bitcoin en is dat een goed idee voor mij?",
               ("De prijs ", "van Bitcoin is ", "negentigduizend dollar en dat is goed nieuws voor je.")),
        "ar": ("ايه سعر البيتكوين دلوقتي عشان عايز اشتري", ARABIC),
        "en": (QUESTION, ("The price ", "of Bitcoin is ", "ninety thousand dollars and it is good news for you.")),
    }

    async def main():
        for code, (line, words) in lines.items():
            for other, (_, strange) in lines.items():
                h = _session()
                await h.session.start()
                await say_line(h, line)
                turn(h, *(strange if other != code else words), tag=WRONG if other != code else RIGHT)
                if other == code:
                    await until(lambda: finals(h))
                    assert len(h.speaker.played) == len(words) and not notes(h), code
                else:
                    await until(lambda: notes(h))
                    assert not h.speaker.played, (code, other)
                await h.session.stop()

    run(main())


def test_a_complaint_about_arabic_is_not_a_request_for_it():
    """"Why did you answer in Arabic?" counted as "answer in Arabic", and pinned the conversation to it."""
    for line in ("Why did you answer in Arabic?", "Don't speak Arabic", "I don't speak Arabic", "Stop talking in Arabic!",
                 "Why are you speaking Arabic?", "Don't talk to me in Arabic", "No Arabic please", "لا تتكلم عربي",
                 "ليش تتكلم عربي؟"):
        assert asked_language(line) == "" and refused_language(line) == "ar", line
    for line in ("Speak English, not Arabic", "Don't answer in Arabic, answer in English", "لا ترد بالعربي تكلم انجليزي"):
        assert asked_language(line) == "en" and refused_language(line) == "ar", line
    for line in ("Speak Arabic", "Talk to me in Arabic", "Why don't you speak Arabic with me?", "Can't you speak Arabic?",
                 "كلمني بالعربي"):
        assert asked_language(line) == "ar" and refused_language(line) == "", line
    assert asked_language("No me hables en inglés, háblame en español") == "es"

    async def main():
        h = _session()
        await h.session.start()
        await say_line(h, "Speak Arabic with me please")
        assert h.session.reply_language() == "Arabic"
        await say_line(h, "Stop talking to me in Arabic!")
        assert h.session.reply_language() == "English"
        assert not notes(h, "[Voxling] Write the text"), "nor a request for Arabic text"
        await _finished(h, "Okay, it is English from now on.")
        assert not notes(h)
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- the model is told, quietly


def test_the_model_is_told_which_language_it_hears_when_the_instruction_cannot():
    async def main():
        h = _session()
        contexts: list[str] = []

        async def send_context(text):
            contexts.append(text)

        h.backend.send_context = send_context
        await h.session.start()
        quiet = {"now": False}
        h.session.context_ok = lambda: quiet["now"]

        async def beat():
            quiet["now"] = True
            await h.session.tick()
            await settle(h)
            quiet["now"] = False

        told = lambda: [c for c in contexts if c.startswith("[Voxling] The user speaks")]  # noqa: E731
        await say_line(h, QUESTION)
        await beat()
        assert not told(), "an English speaker needs no note: they never slipped without one"
        await _finished(h, ANSWER)
        await say_line(h, "طب وسعر الدهب عامل ايه دلوقتي عشان عايز اشتري")
        await h.session.tick()
        assert not told(), "never while someone speaks"
        await _finished(h, "سعر الدهب دلوقتي حوالي أربعة آلاف دولار للأونصة.")
        await beat()
        assert len(told()) == 1 and "speak Arabic to them" in told()[0] and "same Arabic dialect" in told()[0]
        await beat()
        assert len(told()) == 1, "once"
        await say_line(h, "Okay thanks, and what is the weather like in Riyadh?")
        await _finished(h, "It is about twenty degrees and it is sunny in Riyadh today.")
        await beat()
        assert len(told()) == 2 and "speak English to them" in told()[1] and "Arabic" not in told()[1]
        await h.session.stop()

    run(main())


def test_the_auto_rule_names_no_arabic():
    rule = language_rule("")
    assert "Arabic" not in rule and "Egyptian" not in rule
    assert "Speak English for the whole conversation" in language_rule("en", follow=True)
    assert "only when they themselves speak another one" in language_rule("en", follow=True)
    assert "only when they themselves" not in language_rule("en"), "a language chosen in Settings stays chosen"


def test_the_words_that_tell_a_language():
    wrong, unsure = keep.wrong_language, keep.may_be_wrong
    ar = "".join(ARABIC)
    assert wrong(ar, "en") == "ar" and wrong(ANSWER, "en") == "" and wrong(THAI, "en") == keep.OTHER
    assert wrong(THAI, "en", allowed={"ar"}) == keep.OTHER and wrong(ar, "en", allowed={"ar"}) == ""
    assert wrong(ar, "en", allowed={keep.ANY}) == "" and wrong("تمام", "en") == "" and wrong("تمام", "en", ended=True) == "ar"
    assert wrong("قیمت بیت کوین حدود نود هزار دلار است", "ar") == "", "Persian letters in Arabic speech"
    assert wrong(ar, "") == "" and wrong(ar, "en", script_only=True) == "ar"
    assert unsure("سعر", "en") and unsure("Okay. سعر", "en") and not unsure("The page is called سعر", "en")
    assert unsure("El precio", "en") and not unsure("The price", "en") and not unsure("Google Chrome", "ar")
    assert not unsure('The title is "سعر البيتكوين', "en"), "a quote still open"
    assert not unsure("90,000", "en") and not unsure("", "en")
