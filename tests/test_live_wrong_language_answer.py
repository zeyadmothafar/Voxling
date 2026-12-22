"""A turn in the wrong language still ends with the user's answer.

On 22 Dec 2026, four and a half minutes into an English conversation (speech language on Auto, display in English),
the user asked what Voxling thinks about Bitcoin in 2027. The answer began in Arabic. The correction said only "carry
on in English", so the model answered the correction ("Understood, I will speak English with you from now on.") and
stopped; the request check took that for an answer, and "You didn't answer my question" got "please repeat it".

Now the wrong turn is cut off (its audio and captions), the correction carries the question, the turn after it is
checked for an answer and asked for once more if it has none, and "you didn't answer" brings the earlier question
back. The screen note that led to the slip says which language to keep.

Transcripts and fake audio only: no microphone, no speaker, no network.
"""
from __future__ import annotations

import asyncio

import pytest

from voxling.brain.decide import Answer
from voxling.brain.live import keep_language as keep
from voxling.brain.live.base import LiveEvent

from tests.test_live_session import make, run, say_line, until

QUESTION = ("Okay, based on the Bitcoin history, what do you think about the Bitcoin future for 2027, "
            "and based on this?")
SLIP = ("بناءً ", "على تحليلات ", "الخبراء،")
ACK = "Understood, I will speak English with you from now on."
ANSWER = "Historically it peaks the year after each halving, so 2027 could be a quieter year for it."
AR_QUESTION = "ايه رأيك في مستقبل البيتكوين دلوقتي عشان انا عايز افهم"  # Egyptian
AR_SLIP = ("Based on ", "the history of it, ", "what I think is that")
AR_ACK = "تمام، هتكلم معاك بالمصري من دلوقتي."
AR_ANSWER = "تاريخيا البيتكوين بيمشي في دورات كل أربع سنين، فممكن السنة دي تبقى هادية."
LINES = {  # a question, a start in another language, the answer in the user's own
    "es": ("¿Qué opinas de esto y cómo está el mercado para mí?", "I think that the market is what you want",
           "Creo que el mercado está tranquilo y que es una buena señal para los próximos meses."),
    "fr": ("Est-ce que tu penses que c'est une bonne idée pour moi ?", "Het is een goed idee en ik denk dat je het kunt",
           "Je pense que c'est une bonne idée pour les prochains mois."),
    "nl": ("Wat denk je van het plan en wat is dat voor mij?", "Je pense que c'est une bonne idée pour les mois",
           "Ik denk dat het een goed plan is en dat je het kunt doen."),
}


class Judge:
    """The decision model: "answered" follows whether the last words are an acknowledgement."""

    def __init__(self, *empty: str) -> None:
        self.empty, self.asked = empty, []

    async def ask(self, jpeg, context, questions):
        last = context.rsplit("Assistant's last words:", 1)[-1]
        self.asked.append([q.key for q in questions])
        out = {}
        for q in questions:
            yes = 0.05 if q.key != "answered" else 0.05 if any(e in last for e in self.empty) else 0.95
            out[q.key] = Answer("yes_no", yes=yes, confidence=0.95)
        return out


def _session(*empty, **settings):
    h = make(**{"language": "", "ui_language": "en", **settings})
    judge = Judge(*(empty or (ACK, AR_ACK)))
    h.session.d.decider = lambda: judge
    h.session._drift_grace_s = 0.02
    return h, judge


def notes(h, start="[Voxling] You are speaking"):
    return [t for t in h.backend.texts if t.startswith(start)]


def finals(h):
    return [c[1] for c in h.ev.captions if c[0] == "voxling" and c[2]]


def turn(h, *pieces, tag=b"\x01", end=True):
    """The model's turn as gemini-4-live sends it: each piece of words with its audio."""
    for piece in pieces:
        h.backend.push(LiveEvent("transcript_out", text=piece))
        h.backend.push(LiveEvent("audio", audio=tag * 480))
    if end:
        h.backend.push(LiveEvent("transcript_out", final=True))
        h.backend.push(LiveEvent("turn_complete"))


def cut_by_the_service(h):
    """Gemini stops the turn when the correction comes in, and ends it."""
    h.backend.push(LiveEvent("transcript_out", final=True))
    h.backend.push(LiveEvent("interrupted"))
    h.backend.push(LiveEvent("turn_complete"))


async def ask(h, line, typed):
    if typed:
        h.session._typed(line)
    else:
        await say_line(h, line)


async def settle(h):
    for _ in range(12):
        await asyncio.sleep(0.005)


WRONG, RIGHT = b"\x07", b"\x01"


@pytest.mark.parametrize("typed", [False, True])
@pytest.mark.parametrize("question, slip, answer, speak", [
    (QUESTION, SLIP, ANSWER, "English"), (AR_QUESTION, AR_SLIP, AR_ANSWER, "Egyptian Arabic")])
def test_a_wrong_start_is_not_heard_and_the_correction_carries_the_question(question, slip, answer, speak, typed):
    async def main():
        h, _ = _session()
        await h.session.start()
        await ask(h, question, typed)
        turn(h, *slip, " more of it", tag=WRONG, end=False)
        await until(lambda: notes(h))
        note = notes(h)[0]
        assert f'They asked: "{question}". Answer that now in {speak}, from the start.' in note
        assert "don't apologise and don't ask them to repeat" in note
        turn(h, " and more", tag=WRONG, end=False)  # still coming in while the correction travels
        cut_by_the_service(h)
        turn(h, answer)
        await until(lambda: finals(h))
        await settle(h)
        assert not any(p.startswith(WRONG) for p in h.speaker.played), "nothing of the wrong language is played"
        assert any(p.startswith(RIGHT) for p in h.speaker.played)
        assert finals(h) == [answer], "and nothing of it is shown"
        assert len(notes(h)) == 1 and not notes(h, "[Voxling] The user is still waiting")
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("code", sorted(LINES))
def test_the_other_languages_are_cut_off_and_answered_too(code):
    async def main():
        question, slip, answer = LINES[code]
        h, _ = _session()
        await h.session.start()
        await say_line(h, question)
        assert h.session._reply_code() == code
        turn(h, slip, end=False, tag=WRONG)
        await until(lambda: notes(h))
        assert question.replace('"', "'") in notes(h)[0]
        assert h.speaker.flushes, "what was queued stops at once"
        cut_by_the_service(h)
        turn(h, answer)
        await until(lambda: answer in finals(h))
        assert len(notes(h)) == 1
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("question, slip, ack, speak", [
    (QUESTION, SLIP, ACK, "English"), (AR_QUESTION, AR_SLIP, AR_ACK, "Egyptian Arabic")])
def test_an_acknowledgement_is_not_an_answer_and_the_answer_is_asked_for_once(question, slip, ack, speak):
    async def main():
        h, judge = _session()
        await h.session.start()
        await say_line(h, question)
        turn(h, *slip, end=False, tag=WRONG)
        await until(lambda: notes(h))
        cut_by_the_service(h)
        turn(h, ack)
        waiting = "[Voxling] The user is still waiting for the answer to: "
        await until(lambda: notes(h, waiting))
        assert notes(h, waiting)[0].startswith(f'{waiting}"{question}". Give the answer itself now in {speak}.')
        turn(h, ack)  # it only acknowledges again: no loop
        await until(lambda: len(judge.asked) == 2)
        await settle(h)
        assert len(notes(h, waiting)) == 1 and len(notes(h)) == 1
        assert judge.asked == [["unfinished", "answered"], ["unfinished"]]
        await h.session.stop()

    run(main())


def test_after_two_notes_the_user_is_told_and_no_wrong_turn_is_ever_played():
    """A service that can't start its session again (OpenAI Realtime, the cascade). Until 22 Dec the third wrong turn
    was played. With Gemini the session starts again after one note: test_live_language_never_wrong.py."""
    async def main():
        h, _ = _session()
        await h.session.start()
        await say_line(h, QUESTION)
        for n in (1, 2):
            turn(h, *SLIP, end=False, tag=WRONG)
            await until(lambda: len(notes(h)) == n)
            assert QUESTION in notes(h)[-1], "the second correction carries the question too"
            cut_by_the_service(h)
        for _ in range(4):
            turn(h, *SLIP, tag=WRONG)
            await asyncio.sleep(0.04)
        assert len(notes(h)) == 2, "no loop"
        assert not finals(h) and not h.speaker.played
        said = [n for n in h.ev.notices if "wrong language" in n[1]]
        assert len(said) == 1 and "Settings > Voice" in said[0][2], "told once, in words"
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("question, complaint", [
    (QUESTION, "You didn't answer my question."), (AR_QUESTION, "إنت مجاوبتش على سؤالي")])
def test_you_did_not_answer_brings_the_earlier_question_back(question, complaint):
    async def main():
        again = "Could you repeat the question? / ممكن تعيد السؤال؟"
        h, judge = _session("repeat")
        await h.session.start()
        await say_line(h, question)
        turn(h, ACK if question == QUESTION else AR_ACK)
        await until(lambda: judge.asked)
        await say_line(h, complaint)
        assert h.session._job_request == question
        turn(h, again if question == QUESTION else "ممكن تعيد السؤال من فضلك؟ repeat")
        await until(lambda: notes(h, "[Voxling] The user is still waiting"))
        assert question in notes(h, "[Voxling] The user is still waiting")[0]
        await h.session.stop()

    run(main())


def test_a_complaint_after_a_job_never_runs_the_job_again():
    async def main():
        h, _ = _session()
        await h.session.start()
        await say_line(h, "Make a deck about Bitcoin and tell me what is in it.")
        h.session._job_steps.append("skill office.ppt_new: ok, verified. done")
        await say_line(h, "You didn't answer my question.")
        assert h.session._job_request == "You didn't answer my question." and not h.session._owed
        await h.session.stop()

    run(main())


def test_a_report_in_the_wrong_language_is_said_again_without_the_request():
    """A job's report has no new line of the user's before it: quoting the request could start the job again."""
    async def main():
        h, _ = _session()
        await h.session.start()
        await say_line(h, "Make a deck about Bitcoin and tell me what is in it.")
        turn(h, "I'm on it, and it is what you asked for.")
        await until(lambda: finals(h))
        await settle(h)
        turn(h, *SLIP, end=False, tag=WRONG)
        await until(lambda: notes(h))
        assert "deck" not in notes(h)[0] and "They asked" not in notes(h)[0]
        assert "say it again in English, from the start" in notes(h)[0]
        assert "Never repeat a step that was already done." in notes(h)[0]
        await h.session.stop()

    run(main())


def test_a_tool_call_right_after_the_slip_is_not_withdrawn():
    """21 Dec 2026: the call came 2 ms after the Arabic words, and the correction made the service cancel it."""
    async def main():
        h, _ = _session()
        h.session._drift_grace_s = 0.1
        gate = asyncio.Event()

        async def slow(name, args):
            await gate.wait()
            return {"ok": True}

        h.session.tools.call = slow
        await h.session.start()
        await say_line(h, "Create an event for tomorrow at 4 and tell me what you did.")
        turn(h, *SLIP, end=False, tag=WRONG)
        h.backend.push(h.backend.tool_call("c1", "say", text="x"))
        await until(lambda: h.session._drift_note)
        assert not notes(h), "no note of its own"
        gate.set()
        await until(lambda: h.backend.result("c1") is not None)
        said = h.backend.result("c1")["answer_in"]
        assert said.startswith("[Voxling] You are speaking Arabic. Speak English")
        # The step may or may not be what they asked for (on 22 Dec it was not, and the question was forgotten).
        assert 'They asked: "Create an event for tomorrow at 4 and tell me what you did."' in said
        assert "If this result is what they asked for, tell them" in said
        assert "Never repeat a step that was already done." in said
        turn(h, "I created the event for you, and it is in the calendar.")
        await until(lambda: any(p.startswith(RIGHT) for p in h.speaker.played))
        assert not any(p.startswith(WRONG) for p in h.speaker.played)
        await h.session.stop()

    run(main())


def test_the_user_going_on_stops_the_correction():
    async def main():
        h, _ = _session()
        h.session._drift_grace_s = 0.05
        await h.session.start()
        await say_line(h, QUESTION)
        turn(h, *SLIP, end=False, tag=WRONG)
        await until(lambda: h.session._drift_notes)
        await say_line(h, "Never mind, what is the time?")
        await asyncio.sleep(0.1)
        assert not notes(h)
        await h.session.stop()

    run(main())


def test_an_ordinary_reply_is_played_piece_by_piece_with_no_wait():
    async def main():
        for language, question, words in (("en", QUESTION, ("Okay, ", "«بيتكوين» is ", "a coin")),
                                          ("ar", AR_QUESTION, ("Google Chrome ", "مفتوح دلوقتي ", "قدامك"))):
            h, _ = _session()
            await h.session.start()
            await say_line(h, question)
            assert h.session._reply_code() == language
            # The first audio waits for the first words, which come with it (48 of 49 turns in the same message).
            h.backend.push(LiveEvent("audio", audio=bytes(480)))
            await settle(h)
            assert not h.speaker.played
            h.backend.push(LiveEvent("transcript_out", text=words[0]))
            await until(lambda: len(h.speaker.played) == 1)
            for n, piece in enumerate(words[1:], 2):  # from there on the audio never waits
                h.backend.push(LiveEvent("audio", audio=bytes(480)))
                await until(lambda: len(h.speaker.played) == n)
                h.backend.push(LiveEvent("transcript_out", text=piece))
                await settle(h)
            assert h.session.hold_waits == [0.0] and not notes(h)
            await h.session.stop()

    run(main())


def test_switches_content_and_titles_still_work():
    async def main():
        h, _ = _session()
        await h.session.start()
        await say_line(h, QUESTION)
        turn(h, 'The video is called "توقعات البيتكوين وتحليلات الخبراء" and it is about this.')
        await until(lambda: len(finals(h)) == 1)
        await say_line(h, "افتح الملف ده وقولي ايه اللي فيه دلوقتي")  # the user really goes on in Arabic
        turn(h, "حاضر، بفتح الملف وبقولك على اللي فيه.")
        await until(lambda: len(finals(h)) == 2)
        await say_line(h, "Talk to me in French please")
        turn(h, "D'accord, je parle français avec vous maintenant.")
        await until(lambda: len(finals(h)) == 3)
        assert not notes(h) and not h.speaker.flushes
        await h.session.stop()

    run(main())


def test_screen_notes_say_which_language_to_keep():
    async def main():
        h, _ = _session()
        await h.session.start()
        assert h.session.screen_language() == keep.SCREEN_NOTE, "nobody has spoken yet"
        await say_line(h, QUESTION)
        assert h.session.screen_language() == " (Keep speaking English, or the language the user switched to.)"
        await say_line(h, AR_QUESTION)
        assert "Keep speaking Egyptian Arabic" in h.session.screen_language()
        await h.session.stop()

    run(main())


def test_a_window_noted_during_the_conversation_ends_with_the_language_too():
    from tests.test_live_screen import EXCEL, made

    async def main():
        h = made(language="", ui_language="en")
        await h.session.start()
        assert h.backend.contexts[0].endswith(keep.SCREEN_NOTE)
        await say_line(h, QUESTION)
        h.session.context_ok = lambda: True
        h.shell.window = EXCEL
        await h.session.tools.watch_screen(False)
        assert len(h.backend.contexts) == 2
        assert h.backend.contexts[1].endswith(" (Keep speaking English, or the language the user switched to.)")
        await h.session.stop()

    run(main())


def test_a_done_claim_in_a_turn_already_cut_off_brings_no_second_note():
    async def main():
        h, _ = _session()
        await h.session.start()
        await say_line(h, QUESTION)
        h.session._claim_state = "failed"
        turn(h, *SLIP, " تم الحفظ بنجاح.", end=False, tag=WRONG)
        await until(lambda: notes(h))
        await settle(h)
        assert len(h.backend.texts) == 1 and not h.session._job_said and not h.speaker.played
        await h.session.stop()

    run(main())


def test_a_done_claim_in_the_wrong_language_gets_the_claims_correction_only():
    async def main():
        h, _ = _session()
        await h.session.start()
        await say_line(h, QUESTION)
        h.session._claim_state = "failed"
        turn(h, "تم الحفظ بنجاح يا صديقي العزيز.", end=False, tag=WRONG)
        await until(lambda: h.backend.texts)
        await settle(h)
        assert len(h.backend.texts) == 1 and not h.speaker.played
        assert "That step failed" in h.backend.texts[0] and "Keep speaking English" in h.backend.texts[0]
        await h.session.stop()

    run(main())


def test_a_done_claim_after_a_cut_off_turn_is_still_caught():
    async def main():
        h, _ = _session()
        await h.session.start()
        await say_line(h, QUESTION)
        h.session._claim_state = "failed"
        turn(h, *SLIP, " تم الحفظ بنجاح.", tag=WRONG)
        await until(lambda: notes(h))
        await settle(h)
        turn(h, "It is saved.", end=False)
        await until(lambda: any("That step failed" in t for t in h.backend.texts))
        assert not h.speaker.played
        await h.session.stop()

    run(main())


def test_which_lines_say_a_question_was_not_answered():
    for line in ("You didn't answer my question.", "You still haven't answered", "Hey, you never answered that",
                 "please answer my question", "You didn’t answer my last question", "ما جاوبتش على سؤالي",
                 "إنت مجاوبتش على سؤالي", "ما جاوبتني", "لم تجب على سؤالي", "ما رديت على سؤالي", "مردتش عليا",
                 "جاوب على سؤالي", "No respondiste mi pregunta", "no me has contestado", "Vous n'avez pas répondu",
                 "Tu n'as pas répondu à ma question", "t'as pas répondu", "Je hebt mijn vraag niet beantwoord",
                 "je hebt niet geantwoord op mijn vraag", "Je hebt geen antwoord gegeven"):
        assert keep.says_unanswered(line), line
    for line in ("You didn't answer Dana's email", "he didn't answer my question", "Answer the email from Sam",
                 "Reply to my question on Teams", "ما رديت على الايميل", "ما رد على الايميل", "Il n'a pas répondu",
                 "Tu n'as pas répondu à l'email de Paul", "No has contestado el correo de Ana",
                 "Je hebt niet geantwoord op de e-mail", "Hij heeft niet geantwoord", ""):
        assert not keep.says_unanswered(line), line


def test_the_first_words_tell_another_script():
    for said, code, other in (("بناءً", "en", True), ("Okay, based on", "en", False), ("Okay, based on", "ar", True),
                              ("Google Chrome", "ar", False), ("بص", "ar", False), ("", "en", False)):
        assert keep.other_script(said, code) is other, said


def test_openai_stops_making_the_wrong_answer_and_forgets_it():
    from tests.test_live_openai import FakeService, Recorder, audio_delta, backend, response, said

    async def main():
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", [])
        await be.send_text(QUESTION)
        await until(lambda: "response.create" in svc.ws.types())
        created, *_ = response("r1")
        svc.ws.push(created, *({**m, "response_id": "r1"} for m in (said("".join(SLIP), "a1"), audio_delta("a1"))))
        await rec.wait(lambda r: r.of("audio"))
        be.cut_reply()
        await be.send_text("[Voxling] the correction")
        await until(lambda: svc.ws.of("response.cancel"))
        svc.ws.push({**audio_delta("a1"), "response_id": "r1"}, {**said("more", "a1"), "response_id": "r1"})
        assert svc.ws.types().count("response.create") == 1, "the correction waits for the end of the cut answer"
        svc.ws.push({"type": "response.done", "response": {"id": "r1", "status": "cancelled"}})
        await until(lambda: svc.ws.types().count("response.create") == 2)
        be.cut_reply()  # nothing runs: nothing more to stop
        await be.close()
        return svc, rec

    svc, rec = run(main())
    assert svc.ws.of("response.cancel")[0]["response_id"] == "r1" and len(svc.ws.of("response.cancel")) == 1
    cut = svc.ws.of("conversation.item.truncate")
    assert [(c["item_id"], c["audio_end_ms"]) for c in cut] == [("a1", 0)]
    assert len(rec.of("audio")) == 1 and "turn_complete" in rec.kinds()


def test_a_chat_model_conversation_stops_the_wrong_answer_and_gives_the_right_one():
    from tests.test_live_cascade import (FakeHearing, FakeVoice, ScriptChat, ScriptDetector, claude_backend,
                                         speak_line, talk_harness)

    async def main():
        chat = ScriptChat(["".join(SLIP) + " وهذا كل شيء. ثم نكمل الكلام هنا.", ANSWER])
        voice, detector = FakeVoice(), ScriptDetector()
        h = talk_harness(claude_backend(chat, FakeHearing([QUESTION]), voice, detector), language="", ui_language="en")
        h.session._drift_grace_s = 0.02
        await h.session.start()
        await speak_line(h, detector)
        await until(lambda: ANSWER in finals(h))
        assert QUESTION in chat.calls[1][-1].text and "You are speaking Arabic" in chat.calls[1][-1].text
        assert len(chat.calls) == 2 and finals(h) == [ANSWER]
        await h.session.stop("user")

    run(main())
