"""An English speaker stays in English.

The user, speaking English with Voxling's display in English and the speech language on Auto, asked for an
Excel file to be summarised into a new Word document. Voxling's first line was English; after the Word step
its next two lines were Arabic. A line heard as English named no language (the service sometimes writes
Arabic speech down as English), so nothing in Voxling's notes, tool results or reconnects held the model to
English, and the native-audio model drifted, likely on the user's accent. Now a line heard as English names
English when that is safe: the display is English and no line of the conversation was heard in Arabic
script. The opposite case still holds: an Arabic speaker transcribed as English stays in Arabic.

Transcripts only: no microphone, no speaker, no network.
"""
from __future__ import annotations

from voxling.brain.live.base import LiveEvent
from voxling.brain.live.prompt import language_rule, system_instruction

from tests.test_live_session import call_tool, make, run, say_line, until

ASKED = "Open the Excel file in my Downloads, summarise it, and put it in a new Word document."
ARABIC = "افتح ملف الاكسل اللي في التنزيلات لو سمحت"  # "open the Excel file in Downloads, please"
ACCENT = "An accent is not a language: answer someone speaking English with an accent in English."


def _notes(h, prefix):
    return [t for t in h.backend.texts if t.startswith(prefix)]


def test_english_heard_with_an_english_display_is_kept_through_notes_results_and_a_reconnect():
    async def main():
        h = make(language="", ui_language="en", arabic_dialect="match")
        contexts: list[str] = []

        async def send_context(text):
            contexts.append(text)

        h.backend.send_context = send_context
        await h.session.start()
        await say_line(h, ASKED)
        assert h.session.reply_language() == "English"

        out = await call_tool(h, "say", call_id="s1", text="The Word document is ready.")
        assert out["answer_in"].startswith("English: tell the user about this in English")
        assert "Arabic" not in out["answer_in"] and "dialect" not in out["answer_in"]

        h.session.note("[Voxling] The job finished: made the Word document.")
        await until(lambda: _notes(h, "[Voxling] The job finished"))
        assert _notes(h, "[Voxling] The job finished")[0].endswith(
            "(Keep speaking English, or the language the user switched to.)")

        h.session.context_ok = lambda: True
        h.backend.push(LiveEvent("reconnecting"))
        h.backend.push(LiveEvent("ready"))
        await until(lambda: any("connection was restored" in c for c in contexts))
        assert contexts[-1] == "[Voxling] The connection was restored. Keep speaking English, as before."
        await h.session.stop()

    run(main())


def test_english_heard_with_an_arabic_or_other_display_names_nothing_as_before():
    async def main():
        for display in ("ar", "fr"):
            h = make(language="", ui_language=display)
            await h.session.start()
            await say_line(h, ASKED)
            assert h.session.reply_language() == "", display
            out = await call_tool(h, "say", call_id="s", text="done")
            assert "answer_in" not in out, display
            h.session.note("[Voxling] The job finished.")
            await until(lambda: _notes(h, "[Voxling] The job finished"))
            assert "Keep speaking" not in _notes(h, "[Voxling] The job finished")[0], display
            await h.session.stop()

    run(main())


def test_an_arabic_line_then_an_english_one_names_neither_until_voxlings_answer_tells():
    """The service once wrote Arabic speech down as English, and an Arabic speaker may really go on in English. The
    model hears the voice itself: until its answer tells, it is asked for the language it just heard."""
    async def main():
        for display in ("en", "ar"):
            h = make(language="", ui_language=display, arabic_dialect="match")
            await h.session.start()
            await say_line(h, ARABIC)
            assert h.session.reply_language() == "Arabic"
            await say_line(h, "Can you open it and give me a summary of the table please?")
            assert h.session.reply_language() == "", display
            out = await call_tool(h, "say", call_id="s", text="The table has 12 rows.")
            assert out["answer_in"] == "Speak the language the user just spoke to you, whatever language this is in."
            h.session.note("[Voxling] Still working.")
            await until(lambda: _notes(h, "[Voxling] Still working"))
            assert _notes(h, "[Voxling] Still working")[0].endswith("(Speak the language the user just spoke to you.)")
            # Voxling heard Arabic and answers in it: the English line was the service's transcript.
            h.backend.push(LiveEvent("transcript_out", text="الجدول فيه اتناشر صف وكلهم عن المبيعات."))
            h.backend.push(LiveEvent("transcript_out", final=True))
            h.backend.push(LiveEvent("turn_complete"))
            await until(lambda: h.session.reply_language() == "Arabic")
            h.session.note("[Voxling] The job finished.")
            await until(lambda: _notes(h, "[Voxling] The job finished"))
            note = _notes(h, "[Voxling] The job finished")[0]
            assert "Arabic" in note and "Keep speaking English" not in note, display
            await h.session.stop()

    run(main())


def test_with_an_english_display_another_language_heard_is_still_followed_then_english_again():
    async def main():
        h = make(language="", ui_language="en")
        await h.session.start()
        await say_line(h, "Est-ce que tu peux me montrer le prix de cette boîte ?")
        assert h.session.reply_language() == "French"
        await say_line(h, "Can you show me the price of this box please?")
        assert h.session.reply_language() == "English", "no Arabic was heard: the English line is the user's"
        await h.session.stop()

    run(main())


def test_the_auto_rule_says_an_accent_is_not_a_language():
    assert ACCENT in language_rule("", "match")
    assert "Never switch language on your own" in language_rule("", "match")
    assert ACCENT in system_instruction("background", "")
    # A language chosen in Settings is pinned by name already: its rule is unchanged.
    assert ACCENT not in language_rule("en") and ACCENT not in language_rule("ar")


def test_a_language_chosen_in_settings_is_unchanged():
    async def main():
        h = make(language="en", ui_language="en")
        await h.session.start()
        assert "Speak English for the whole conversation" in h.backend.system
        await say_line(h, ASKED)
        assert h.session.reply_language() == "English"
        out = await call_tool(h, "say", call_id="s", text="done")
        assert "answer_in" not in out, "English from Settings is pinned by the instruction, as before"
        h.session.note("[Voxling] The job finished.")
        await until(lambda: _notes(h, "[Voxling] The job finished"))
        assert "Keep speaking" not in _notes(h, "[Voxling] The job finished")[0]
        await h.session.stop()

        h = make(language="ar", ui_language="en")
        await h.session.start()
        await say_line(h, ASKED)
        assert h.session.reply_language() == "Arabic"
        out = await call_tool(h, "say", call_id="s", text="done")
        assert out["answer_in"].startswith("Arabic")
        await h.session.stop()

    run(main())


def test_short_lines_that_tell_no_language_keep_english():
    async def main():
        h = make(language="", ui_language="en")
        await h.session.start()
        await say_line(h, "Find number of my PDF files in downloads folder")
        assert h.session.reply_language() == "English"
        for line in ("what's happening", "hello?", "ok", "Voxling"):
            await say_line(h, line)
            assert h.session.reply_language() == "English", line
        out = await call_tool(h, "say", call_id="s", text="You have 14 PDF files in Downloads.")
        assert out["answer_in"].startswith("English:")
        await h.session.stop()

    run(main())


def test_every_reminder_with_no_reply_says_english():
    """A request heard in English, then silence: the "no reply" reminder, the nudge after a tool result and the
    retry all hold the model to English. After one with nothing in it, the user was answered in Arabic."""
    from voxling.brain.live.session import NUDGE_TEXT, REPLY_TEXT

    keep = "(Keep speaking English, or the language the user switched to.)"

    async def main():
        h = make(language="", ui_language="en", live_silence_end_s=20)
        await h.session.start()
        h.session._handle(LiveEvent("transcript_in", text="Find number of my PDF files in downloads folder",
                                    final=True))
        h.clock.advance(6.1)
        await h.session.tick()
        await until(lambda: any(t.startswith(REPLY_TEXT) for t in h.backend.texts))
        assert next(t for t in h.backend.texts if t.startswith(REPLY_TEXT)) == f"{REPLY_TEXT} {keep}"

        await say_line(h, "what's happening")  # tells no language: English stays
        h.session.nudge_s = 0.05
        out = await call_tool(h, "look", call_id="t1")
        assert out["answer_in"].startswith("English:")
        await until(lambda: any(t.startswith(NUDGE_TEXT) for t in h.backend.texts), timeout=2.0)
        assert next(t for t in h.backend.texts if t.startswith(NUDGE_TEXT)) == f"{NUDGE_TEXT} {keep}"

        h.session.note("[Voxling] Retry: the step did not work.")
        await until(lambda: _notes(h, "[Voxling] Retry"))
        assert _notes(h, "[Voxling] Retry")[0].endswith(keep)
        await h.session.stop()

    run(main())


def test_the_retry_texts_carry_the_english_reminder():
    """RETRY_TEXT and UNFINISHED_TEXT are sent with the same reminder (their senders add _language_reminder)."""
    import inspect

    from voxling.brain.live import session as live

    source = inspect.getsource(live.LiveSession)
    for name in ("REPLY_TEXT", "RETRY_TEXT", "UNFINISHED_TEXT", "NOT_DONE_TEXT", "OUT_OF_VIEW_TEXT", "UNCONFIRMED_TEXT", "ASK_TEXT",
                 "NEXT_TEXT", "STRONG_TEXT"):
        # Sent at once (``_send_text_safe(NAME...``), or built first (``text = NAME.format(...)``) and sent below.
        sent = [line for line in source.splitlines()
                if f"_send_text_safe({name}" in line or f"= {name}.format(" in line or f"({name}.format(" in line]
        assert sent, name
        for line in sent:
            at = source.index(line)
            near = source[at:at + 700]
            assert "_send_text_safe(" in near and "self._language_reminder()" in near, name
