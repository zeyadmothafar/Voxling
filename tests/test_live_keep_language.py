"""The spoken language stays put: only the user asking to be spoken to in another language changes it.

On 20 Dec the user spoke English the whole time (Voxling's display in Arabic, the speech language on Auto).
Voxling summarised an Excel file into Word and drafted a Gmail email, all in English. Then the user asked,
in English, for the email body in Arabic, and every line Voxling said after that was Arabic. English heard
with an Arabic display was never trusted, so no note or tool result held the model to English, and writing
Arabic pulled it into speaking Arabic. Now: English answers to English lines make the English trusted, a
line asking for text in another language goes to the model with a note at once, and a turn spoken in
another language gets one correction. "Talk to me in Arabic" still switches.

Transcripts only: no microphone, no speaker, no network.
"""
from __future__ import annotations

import asyncio
import logging

from voxling.brain.live import keep_language as keep
from voxling.brain.live.base import LiveEvent
from voxling.brain.live.prompt import asked_language, language_rule, named_languages, system_instruction

from tests.test_live_session import call_tool, make, run, say_line, until

EXCEL = "Open the Calculations Excel sheet in my Downloads folder and summarize it in a Word document."
DRAFT = "Save it on my desktop and then put it in a new Gmail draft and attach the document."
ARABIC_BODY = "I want the email draft to be in Arabic."
SPOKE_ARABIC = "سأقوم بترجمة رسالة البريد الإلكتروني إلى اللغة العربية الآن."
CONTENT_NOTE = "[Voxling] Write the text the user asked for in Arabic, but keep speaking English to the user."
DRIFT_NOTE = "[Voxling] You are speaking Arabic. Speak English to the user; only the text you write may be Arabic."


def _texts(h, prefix):
    return [t for t in h.backend.texts if t.startswith(prefix)]


async def _model_says(h, *pieces, end=True):
    for piece in pieces:
        h.backend.push(LiveEvent("transcript_out", text=piece))
    h.backend.push(LiveEvent("transcript_out", text="", final=True))
    if end:
        h.backend.push(LiveEvent("turn_complete"))
    whole = " ".join("".join(pieces).split())
    await until(lambda: any(c[0] == "voxling" and c[2] and whole[:20] in c[1] for c in h.ev.captions))


async def _english_conversation(h):
    """The first part of 20 Dec: two English requests, answered in English."""
    await say_line(h, EXCEL)
    await _model_says(h, "I've created a new Word document with the detailed summary.")
    await say_line(h, DRAFT)
    await _model_says(h, "I've saved the document to your Desktop and attached it to a new Gmail draft.")


def test_an_english_user_asking_for_an_arabic_email_gets_a_note_and_voxling_keeps_speaking_english():
    async def main():
        h = make(language="", ui_language="ar", arabic_dialect="match")
        await h.session.start()
        await say_line(h, EXCEL)
        assert h.session.reply_language() == "", "one English line with an Arabic display names nothing yet"
        await _model_says(h, "I've created a new Word document with the detailed summary.")
        await say_line(h, DRAFT)
        await _model_says(h, "I've saved the document to your Desktop and attached it to a new Gmail draft.")
        assert h.session.reply_language() == "English", "Voxling answered the user's English in English"

        await say_line(h, ARABIC_BODY)
        await until(lambda: _texts(h, "[Voxling] Write the text"))
        assert _texts(h, "[Voxling] Write the text") == [
            CONTENT_NOTE + " Writing Arabic text is not a request to speak Arabic."]
        assert h.session.reply_language() == "English", "text in Arabic is not a switch"

        # A tool result while the Arabic body is written says it too.
        out = await call_tool(h, "say", call_id="s1", text="The draft body is in Arabic now.")
        assert out["answer_in"].startswith("English: tell the user about this in English")
        assert out["answer_in"].endswith("Only the text you write is in Arabic; speak English to the user.")
        await h.session.stop()

    run(main())


def test_the_note_goes_out_while_the_line_is_still_coming_in_and_only_once():
    async def main():
        h = make(language="", ui_language="en")
        await h.session.start()
        await _english_conversation(h)
        h.backend.push(LiveEvent("transcript_in", text="I want the email body "))
        h.backend.push(LiveEvent("transcript_in", text="to be in Arabic"))
        await until(lambda: _texts(h, "[Voxling] Write the text"))
        assert not any(c[0] == "voxling" and "Arabic" in c[1] for c in h.ev.captions)
        h.backend.push(LiveEvent("transcript_in", text=" please.", final=True))
        await until(lambda: any(c == ("you", "I want the email body to be in Arabic please.", True)
                                for c in h.ev.captions))
        assert len(_texts(h, "[Voxling] Write the text")) == 1
        await h.session.stop()

    run(main())


def test_a_drift_into_arabic_is_caught_and_corrected_once(caplog):
    async def main():
        h = make(language="", ui_language="ar")
        await h.session.start()
        await _english_conversation(h)
        await say_line(h, ARABIC_BODY)
        # The model's answer comes in pieces, all Arabic: one correction, at once.
        for piece in ("سأقوم ", "بترجمة رسالة ", "البريد الإلكتروني ", "إلى اللغة العربية."):
            h.backend.push(LiveEvent("transcript_out", text=piece))
        await until(lambda: _texts(h, "[Voxling] You are speaking"))
        h.backend.push(LiveEvent("transcript_out", text=" لقد قمت بتحديث المسودة."))  # the rest of it: no second one
        h.backend.push(LiveEvent("turn_complete"))
        await _model_says(h, "I've updated the draft for you.")
        assert len(_texts(h, "[Voxling] You are speaking")) == 1
        assert _texts(h, "[Voxling] You are speaking")[0].startswith(
            DRIFT_NOTE + f' Your answer was cut off and the user did not hear it. They asked: "{ARABIC_BODY}".')
        assert not any(c[0] == "voxling" and "سأقوم" in c[1] for c in h.ev.captions), "the Arabic is not shown"
        # The next request starts again, and the line timing counts it.
        await say_line(h, "Thanks, that's all.")
        await h.session.stop()

    with caplog.at_level(logging.INFO, logger="voxling.live"):
        run(main())
    fixes = [r.getMessage() for r in caplog.records if "corrected it" in r.getMessage()]
    assert fixes == ["live: Voxling spoke Arabic, not English; corrected it (1 of 2)"]
    timing = [r.getMessage() for r in caplog.records if r.getMessage().startswith("request timing:")]
    assert any("lang_fixes=1" in line for line in timing)
    assert all("lang_fixes=" in line for line in timing)


def test_a_correction_while_a_step_runs_goes_with_its_result():
    async def main():
        h = make(language="", ui_language="en")
        await h.session.start()
        await _english_conversation(h)
        step = h.session._tool_tasks["s1"] = asyncio.get_running_loop().create_future()  # a step is running
        h.backend.push(LiveEvent("transcript_out", text=SPOKE_ARABIC))
        await until(lambda: h.session._lang_pending)
        assert not _texts(h, "[Voxling] You are speaking")
        step.set_result(None)
        out = await call_tool(h, "say", call_id="s2", text="done")
        assert out["answer_in"].startswith(DRIFT_NOTE)
        await h.session.stop()

    run(main())


def test_names_quotes_file_names_and_a_language_question_are_not_drift():
    async def main():
        h = make(language="", ui_language="en")
        await h.session.start()
        await _english_conversation(h)
        await _model_says(h, "I saved it as تقرير_المبيعات.docx in «المستندات».")
        await _model_says(h, "Done: مرحبا.")
        await say_line(h, "How do you say thank you very much in Arabic?")
        await _model_says(h, "شكرا جزيلا لك يا صديقي العزيز، وهذه طريقة مهذبة جدا.")
        assert not _texts(h, "[Voxling] You are speaking")
        await h.session.stop()

    run(main())


def test_talk_to_me_in_arabic_still_switches():
    async def main():
        for line in ("Talk to me in Arabic from now on.", "كلمني بالعربي"):
            h = make(language="", ui_language="en")
            await h.session.start()
            await _english_conversation(h)
            await say_line(h, line)
            assert h.session.reply_language() == "Arabic", line
            assert not _texts(h, "[Voxling] Write the text"), line
            await _model_says(h, SPOKE_ARABIC)
            await say_line(h, "Open the draft please.")  # still said in English: Arabic stays
            assert h.session.reply_language() == "Arabic", line
            await _model_says(h, SPOKE_ARABIC)
            assert not _texts(h, "[Voxling] You are speaking"), line
            await h.session.stop()

    run(main())


def test_an_arabic_user_asking_for_an_english_document_stays_arabic_in_their_dialect():
    async def main():
        h = make(language="", ui_language="en", arabic_dialect="match")
        await h.session.start()
        await say_line(h, "ابغي تفتح ملف الاكسل الحين لو سمحت")  # Gulf: ابغي, الحين
        assert h.session.reply_language() == "Arabic"
        await say_line(h, "اكتب لي مستند وورد بالانجليزي عن المبيعات")
        await until(lambda: _texts(h, "[Voxling] Write the text"))
        assert _texts(h, "[Voxling] Write the text")[0].startswith(
            "[Voxling] Write the text the user asked for in English, but keep speaking Gulf Arabic to the user.")
        h.backend.push(LiveEvent("transcript_out", text="I will write the sales document in English for you now."))
        await until(lambda: _texts(h, "[Voxling] You are speaking"))
        assert _texts(h, "[Voxling] You are speaking")[0].startswith(
            "[Voxling] You are speaking English. Speak Gulf Arabic to the user; only the text you write may be English.")
        out = await call_tool(h, "say", call_id="s3", text="Document ready.")
        assert "Gulf Arabic" in out["answer_in"] and "Only the text you write is in English" in out["answer_in"]
        await h.session.stop()

    run(main())


def test_a_language_chosen_in_settings_is_held_too():
    async def main():
        h = make(language="en", ui_language="ar")
        await h.session.start()
        await say_line(h, ARABIC_BODY)
        await until(lambda: _texts(h, "[Voxling] Write the text"))
        h.backend.push(LiveEvent("transcript_out", text=SPOKE_ARABIC))
        await until(lambda: _texts(h, "[Voxling] You are speaking"))
        await h.session.stop()

    run(main())


def test_with_no_language_known_yet_nothing_is_corrected():
    async def main():
        h = make(language="", ui_language="ar")
        await h.session.start()
        await say_line(h, ARABIC_BODY)  # one English line, Arabic display: not trusted yet
        await until(lambda: _texts(h, "[Voxling] Write the text"))
        assert "keep speaking the language the user speaks to you" in _texts(h, "[Voxling] Write the text")[0]
        await _model_says(h, SPOKE_ARABIC)
        assert not _texts(h, "[Voxling] You are speaking")
        await h.session.stop()

    run(main())


def test_the_rule_says_writing_another_language_is_not_a_switch_everywhere():
    content = "is never a request to change the language you speak"
    for language in ("", "en", "ar"):
        for fallback in ("", "en", "ar"):
            assert content in language_rule(language, "match", fallback)
    assert content in system_instruction("background", "", fallback="ar")


def test_the_cascade_gets_the_rule_and_the_note_joins_the_users_line():
    from voxling.brain.live.cascade import CascadeBackend

    async def main():
        b = CascadeBackend.__new__(CascadeBackend)
        b._open, b._pending = True, []
        await b.send_note("[Voxling] note")
        assert [m.text for m in b._pending] == ["[Voxling] note"] and not getattr(b, "_want", False)

    asyncio.run(main())
    assert "is never a request to change the language you speak" in system_instruction("background", "")


def test_what_names_a_language_and_what_asks_to_switch():
    assert named_languages(ARABIC_BODY) == ["ar"]
    assert named_languages("ترجم هذا للفرنسية") == ["fr"]
    assert named_languages("write it in Gulf Arabic") == ["ar"]
    assert named_languages("the Egyptian market report") == []
    assert named_languages("المصري اليوم") == []
    for line, code in (("talk to me in Arabic", "ar"), ("كلمني بالعربي", "ar"), ("reply in Arabic", "ar"),
                       ("Can you speak English please", "en"), ("switch to Arabic", "ar"), ("كلمني بالمصري", "ar"),
                       ("خلينا نتكلم انجليزي", "en"), ("Talk to me in Egyptian", "ar"), ("let's talk in French", "fr")):
        assert asked_language(line) == code, line
    for line in (ARABIC_BODY, "Translate this to French", "reply to this email in Arabic",
                 "switch the keyboard to Arabic", "اكتب الإيميل بالإنجليزي", "رد على الايميل بالانجليزي"):
        assert asked_language(line) == "", line
    assert keep.language_question("How do you say thanks in Arabic?")
    assert keep.language_question("شو يعني هالكلمة بالانجليزي")
    assert not keep.language_question(ARABIC_BODY)
