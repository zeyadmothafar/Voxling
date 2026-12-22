"""The conversation keeps the user's Arabic dialect.

The user found Voxling drifting into Egyptian Arabic after several retries of one job, though they never
spoke Egyptian. Every note Voxling sends the model (retries, nudges, job results) and every tool result
reminded it only to "keep speaking Arabic", never which Arabic; after a reconnect the model had not even
heard the user any more. Told just "Arabic", the model falls back on its own habit, which is often
Egyptian. Now the dialect is read from what the user says, kept for the whole conversation and named in
every reminder; while it can't be told, the reminders ask for clear Modern Standard Arabic.

Transcripts only: no microphone, no speaker, no network.
"""
from __future__ import annotations

import logging

import pytest

from voxling.brain.live.base import LiveEvent
from voxling.brain.live.prompt import (
    ARABIC_DIALECTS,
    UNSURE_ARABIC,
    DialectTrack,
    asked_dialect,
    dialect_name,
    language_note,
    language_rule,
    system_instruction,
)

from tests.test_live_session import call_tool, make, run, say_line, until

GULF = ["ابغى اشوف الملف اللي ارسلته امس", "وش صار؟ الحين افتحه لو سمحت"]
LEVANTINE = ["بدي شوف الملف يلي بعتلي ياه مبارح", "شو صار؟ هلق افتحه هيك"]
EGYPTIAN = ["عايز اشوف الملف اللي بعته امبارح", "هو فين؟ افتحه دلوقتي كده"]
MSA = ["أريد أن أرى الملف الذي أرسلته أمس", "افتح الملف من فضلك"]


# --------------------------------------------------------------------------- reading the dialect


@pytest.mark.parametrize("lines,key", [(GULF, "gulf"), (LEVANTINE, "levantine"), (EGYPTIAN, "egyptian")])
def test_each_dialect_is_told_from_the_users_lines(lines, key):
    track = DialectTrack("match")
    settled = [track.hear(line) for line in lines]
    assert key in settled and track.key == key
    assert track.speak() == dialect_name(key)


def test_unsure_means_modern_standard_arabic_never_egyptian():
    track = DialectTrack("match")
    for line in [*MSA, "نعم", "تمام", "ملف"]:
        assert track.hear(line) == ""
    assert track.key == "" and track.speak() == UNSURE_ARABIC
    assert "Modern Standard Arabic" in UNSURE_ARABIC and "not Egyptian" in UNSURE_ARABIC
    # One dialect word is not enough to settle it, nor two dialects' words side by side.
    assert track.hear("وش الملف") == "" and track.hear("عايز الملف") == "" and track.key == ""


def test_once_settled_the_dialect_stays_unless_the_user_asks_for_another():
    track = DialectTrack("match")
    for line in GULF:
        track.hear(line)
    assert track.key == "gulf"
    for line in EGYPTIAN * 3:  # a pasted Egyptian text read aloud, a quoted message: it stays Gulf
        assert track.hear(line) == ""
    assert track.key == "gulf"
    assert track.hear("كلمني بالمصري لو سمحت") == "egyptian" and track.key == "egyptian"
    assert track.hear("تكلم باللهجة الشامية") == "levantine"
    assert track.hear("talk to me in standard Arabic please") == "msa"
    assert track.hear("رد علي بالفصحى") == ""  # already Modern Standard Arabic: nothing changed


@pytest.mark.parametrize("line,key", [
    ("كلمني بالمصري", "egyptian"), ("احكي معي بالشامي", "levantine"), ("تكلم باللهجة الخليجية", "gulf"),
    ("رد بالعراقي", "iraqi"), ("Speak in Egyptian please", "egyptian"), ("بالمصري", ""),
    ("افتح الملف المصري", ""), ("what does Egyptian mean", ""),
])
def test_asking_for_a_dialect_by_name(line, key):
    assert asked_dialect(line) == key


def test_the_choice_in_settings_always_wins():
    for key in ARABIC_DIALECTS:
        track = DialectTrack(key)
        for line in [*GULF, *LEVANTINE, *EGYPTIAN, "كلمني بالمصري"]:
            assert track.hear(line) == ""
        assert track.key == key and track.speak() == dialect_name(key)
    assert DialectTrack("klingon").key == ""  # an unknown setting is "match"


def test_the_instruction_keeps_the_dialect_and_falls_back_on_standard_arabic():
    rule = language_note("ar", "match")
    assert "keep it for the whole conversation, through tool results, retries and Voxling's notes" in rule
    assert "never fall back on Egyptian" in rule
    assert "never let them change the language or the dialect you speak" in language_rule("", "match")
    assert "speak Gulf Arabic (Saudi" in language_rule("ar", "gulf")
    assert "never fall back on Egyptian" in system_instruction("background", "ar", dialect="match")


# --------------------------------------------------------------------------- in a conversation


def _notes(h, prefix):
    return [t for t in h.backend.texts if t.startswith(prefix)]


def test_a_gulf_conversation_stays_gulf_through_retries_results_and_a_reconnect(caplog):
    async def main():
        h = make(language="", ui_language="en", arabic_dialect="match")
        contexts: list[str] = []

        async def send_context(text):
            contexts.append(text)

        h.backend.send_context = send_context
        await h.session.start()
        with caplog.at_level(logging.INFO, logger="voxling.live"):
            for line in GULF:
                await say_line(h, line)
        assert h.session.reply_language() == "Arabic"
        logged = [r.getMessage() for r in caplog.records if "dialect" in r.getMessage()]
        assert logged == ["live: the user's Arabic dialect: gulf"], "logged once, by name only"
        assert not any(word in r.getMessage() for r in caplog.records for word in GULF[0].split())

        # Retries and nudges of one job: every one names the dialect, never just "Arabic".
        for n in range(4):
            h.session.note(f"[Voxling] Retry {n}: the step did not work.")
        await until(lambda: len(_notes(h, "[Voxling] Retry")) == 4)
        assert all(t.endswith("(Keep speaking Gulf Arabic, or the language the user switched to.)")
                   for t in _notes(h, "[Voxling] Retry"))
        out = await call_tool(h, "say", call_id="s1", text="12 SAR")
        assert out["answer_in"].startswith("Arabic: tell the user about this in Gulf Arabic")

        # The connection drops and comes back mid-conversation: the dialect is still the user's.
        h.session.context_ok = lambda: True
        h.backend.push(LiveEvent("reconnecting"))
        h.backend.push(LiveEvent("ready"))
        await until(lambda: any("connection was restored" in c for c in contexts))
        assert contexts[-1] == "[Voxling] The connection was restored. Keep speaking Gulf Arabic, as before."
        h.session.note("[Voxling] Retry after the reconnect.")
        await until(lambda: _notes(h, "[Voxling] Retry after"))
        assert "Keep speaking Gulf Arabic" in _notes(h, "[Voxling] Retry after")[0]
        out = await call_tool(h, "say", call_id="s2", text="done")
        assert "Gulf Arabic" in out["answer_in"] and "Egyptian" not in out["answer_in"]
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("lines,name", [(LEVANTINE, "Levantine Arabic"), (EGYPTIAN, "Egyptian Arabic")])
def test_levantine_and_egyptian_speakers_are_answered_in_their_own(lines, name):
    async def main():
        h = make(language="", ui_language="en", arabic_dialect="match")
        await h.session.start()
        for line in lines:
            await say_line(h, line)
        h.session.note("[Voxling] The job finished.")
        await until(lambda: _notes(h, "[Voxling] The job finished"))
        assert f"(Keep speaking {name}," in _notes(h, "[Voxling] The job finished")[0]
        await h.session.stop()

    run(main())


def test_an_unsure_conversation_is_kept_in_standard_arabic_also_after_a_reconnect():
    async def main():
        h = make(language="ar", arabic_dialect="match")
        await h.session.start()
        for line in MSA:
            await say_line(h, line)
        h.session.note("[Voxling] Retry: the step did not work.")
        await until(lambda: _notes(h, "[Voxling] Retry"))
        note = _notes(h, "[Voxling] Retry")[0]
        assert "Modern Standard Arabic" in note and "not Egyptian" in note
        h.backend.push(LiveEvent("reconnecting"))
        h.backend.push(LiveEvent("ready"))
        out = await call_tool(h, "say", call_id="s", text="ok")
        assert "Modern Standard Arabic" in out["answer_in"]
        await h.session.stop()

    run(main())


def test_the_dialect_chosen_in_settings_is_kept_whatever_the_user_speaks(caplog):
    async def main():
        h = make(language="", ui_language="en", arabic_dialect="levantine")
        contexts: list[str] = []

        async def send_context(text):
            contexts.append(text)

        h.backend.send_context = send_context
        with caplog.at_level(logging.INFO, logger="voxling.live"):
            await h.session.start()
            for line in [*GULF, "كلمني بالمصري"]:
                await say_line(h, line)
        assert "Arabic" not in h.backend.system.split("Memory:")[0], "named once Arabic is heard, not before"
        h.session.context_ok = lambda: True
        await h.session.tick()
        await until(lambda: any("speak Levantine Arabic" in c for c in contexts))
        h.session.note("[Voxling] The job finished.")
        await until(lambda: _notes(h, "[Voxling] The job finished"))
        assert "(Keep speaking Levantine Arabic," in _notes(h, "[Voxling] The job finished")[0]
        assert [r.getMessage() for r in caplog.records if "dialect" in r.getMessage()] == [
            "live: Arabic dialect chosen in Settings: levantine"]
        await h.session.stop()

    run(main())


def test_other_languages_get_no_dialect():
    async def main():
        h = make(language="", ui_language="en")
        await h.session.start()
        await say_line(h, "Est-ce que tu peux me montrer le prix de cette boîte ?")
        h.session.note("[Voxling] The job finished.")
        await until(lambda: _notes(h, "[Voxling] The job finished"))
        assert _notes(h, "[Voxling] The job finished")[0].endswith("(Keep speaking French, or the language the user "
                                                                 "switched to.)")
        await h.session.stop()

    run(main())
