"""One ``request timing:`` log line per user request in a live conversation (``brain.live.timing``).

All fakes: a scripted backend, a fake clock, no microphone, no model, no screen. The line holds times,
counts and tool names only: never what the user said or typed, what Voxling said, file names or paths.
"""
from __future__ import annotations

import asyncio
import importlib.util
import re
from pathlib import Path

from voxling.brain.live.base import LiveEvent
from voxling.brain.live.timing import PREFIX, parse
from voxling.skills.base import FunctionSkill, SkillResult
from tests.test_live_session import _reminders, make, nobody_for_jobs, run, say_line, until

ROOT = Path(__file__).resolve().parents[1]
SECOND_OF_AUDIO = bytes(24_000 * 2)  # 24 kHz, 16-bit mono


class _Judge:
    """The decision model: says "unfinished" (yes) or not, in turn; each answer takes ``took`` seconds."""

    def __init__(self, clock, answers, took=0.0):
        self.clock, self.answers, self.took = clock, list(answers), took

    async def ask(self, jpeg, context, questions):
        from voxling.brain.decide import Answer

        self.clock.advance(self.took)
        yes = self.answers.pop(0) if self.answers else 0.1
        return {q.key: Answer("yes_no", yes=yes, confidence=max(yes, 1 - yes)) for q in questions}


def _skills(clock, took=0.0, text="Read C:\\Users\\someone\\Secret Plans.docx: 3 pages about the merger."):
    async def read(args, ctx):
        clock.advance(took)
        return SkillResult(True, text, data={"pages": 3})

    skill = FunctionSkill(
        "test.read", "Read a document.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        read, describe_fn=lambda a: "Read the document", read_only=True)
    return {skill.name: skill}


def _with(h, skills=None, took=0.0):
    """The harness with its own skills (the session is made again, so its tools see them)."""
    h.deps.skills = skills if skills is not None else _skills(h.clock, took=took)
    h.session = type(h.session)(h.deps)
    h.session.tools.confirm_grace_s = 0.05
    return h


async def _drain(h):
    """Let the event pump handle everything pushed so far (the fake clock does not move meanwhile)."""
    q = h.backend._queue
    await until(lambda: q is None or q.empty())
    for _ in range(5):
        await asyncio.sleep(0)
    await asyncio.sleep(0.01)


async def _push(h, *events):
    for ev in events:
        h.backend.push(ev)
    await _drain(h)


async def _call(h, call_id, tool="skill", **args):
    h.backend.push(LiveEvent("tool_call", call_id=call_id, name=tool, args=args))
    await until(lambda: h.backend.result(call_id) is not None)
    await _drain(h)
    return h.backend.result(call_id)


def _lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith(PREFIX)]


def _one(caplog, n=None) -> dict[str, str]:
    lines = _lines(caplog)
    if n is not None:
        assert len(lines) == n, lines
    return parse(lines[-1])


def test_a_normal_job_logs_one_line_with_its_times_and_counts(caplog):
    async def main():
        h = _with(make(live_silence_end_s=600), took=0.5)
        await h.session.start()
        await _push(h, LiveEvent("activity", active=True))
        h.clock.advance(1.0)
        await _push(h, LiveEvent("activity", active=False))  # the user stopped talking at 1001.0
        await say_line(h, "Read my plans and tell me what they say")
        h.clock.advance(1.2)
        await _push(h, LiveEvent("audio", audio=SECOND_OF_AUDIO))  # first audio at 1002.2, plays 1 s
        h.clock.advance(1.3)
        out = await _call(h, "s1", **{"name": "test.read", "args": {"path": "plans.docx"}})
        assert out.get("ok") is True  # the tool ran 1003.5 to 1004.0
        h.clock.advance(1.0)
        await _push(h, LiveEvent("transcript_out", text="They are about the merger.", final=True),
                    LiveEvent("turn_complete"))
        assert not _lines(caplog)  # the line is written when the request is over, not before
        h.clock.advance(30)  # quiet time after the job is not the job's
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())
    f = _one(caplog, 1)
    assert f["id"] == "1" and f["how"] == "voice" and f["end"] == "done"
    assert f["total_s"] == "4.00"
    assert f["first_audio_s"] == "1.20" and f["first_tool_s"] == "2.50"
    assert f["tools"] == "1" and f["failed"] == "0" and f["invalid"] == "0" and f["retries"] == "0"
    assert f["early_stops"] == "0" and f["reminders"] == "0" and f["unanswered"] == "0"
    assert f["tool_s"] == "0.50" and f["audio_s"] == "1.00" and f["model_s"] == "2.50" and f["user_s"] == "0.00"
    assert f["slowest"] == "test.read" and f["slowest_s"] == "0.50"


def test_an_early_stop_and_its_reminder_are_counted_and_timed(caplog):
    async def main():
        h = _with(make(live_silence_end_s=600))
        judge = _Judge(h.clock, [0.9, 0.1], took=0.5)  # unfinished, then finished; each check takes 0.5 s
        h.deps.decider = lambda: judge
        await h.session.start()
        await say_line(h, "Make three files and move the folder")  # no speech signals: timed from the words
        h.clock.advance(1.0)
        await _push(h, LiveEvent("audio", audio=bytes(4_800)),  # 0.1 s of audio
                    LiveEvent("transcript_out", text="I'm creating the files.", final=True),
                    LiveEvent("turn_complete"))
        await until(lambda: _reminders(h), timeout=2.0)  # the check took 0.5 s, then the reminder went
        await _drain(h)
        h.clock.advance(2.0)
        await _call(h, "s1", **{"name": "test.read", "args": {"path": "x"}})  # the reminder is answered
        h.clock.advance(0.5)
        await _push(h, LiveEvent("transcript_out", text="All done.", final=True), LiveEvent("turn_complete"))
        await asyncio.sleep(0.05)
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())
    f = _one(caplog, 1)
    assert f["early_stops"] == "1" and f["reminders"] == "1" and f["unanswered"] == "0"
    assert f["stall_s"] == "0.50"  # from the model's last word to the reminder
    assert f["remind_wait_s"] == "2.00"  # from the reminder to the model's answer
    assert f["first_audio_s"] == "1.00" and f["first_tool_s"] == "3.50"
    assert f["total_s"] == "4.00"


def test_a_reminder_nobody_answers_is_counted_as_unanswered(caplog):
    async def main():
        h = make(live_silence_end_s=600)
        nobody_for_jobs(h)
        h.deps.decider = lambda: _Judge(h.clock, [0.9, 0.9, 0.9, 0.9, 0.9])
        await h.session.start()
        await say_line(h, "Put three text files in the Test folder")
        await _push(h, LiveEvent("transcript_out", text="Creating them.", final=True), LiveEvent("turn_complete"))
        await until(lambda: _reminders(h), timeout=2.0)
        h.clock.advance(12.5)  # no answer: Voxling reminds it again
        await h.session.tick()
        await until(lambda: any(t.startswith("(Voxling: there was no answer") for t in h.backend.texts))
        await _drain(h)
        h.clock.advance(3.0)
        await h.session.stop()  # the user ends the conversation while it waits

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())
    f = _one(caplog, 1)
    assert f["reminders"] == "2" and f["unanswered"] == "2"
    assert f["end"] == "interrupted"
    assert f["remind_wait_s"] == "15.50"
    assert f["total_s"] == "15.50"


def test_a_request_voxling_gives_up_on_ends_when_it_went_back_to_listening(caplog):
    async def main():
        h = make(live_silence_end_s=600)
        nobody_for_jobs(h)
        await h.session.start()
        await say_line(h, "Open my calendar")
        h.clock.advance(6.0)  # nothing at all came back: Voxling asks the model for an answer
        await h.session.tick()
        await until(lambda: any(t.startswith("(Voxling: no reply reached the user") for t in h.backend.texts))
        h.clock.advance(12.5)  # still nothing: back to listening, and the user is told
        await h.session.tick()
        await until(lambda: h.ev.notices and h.ev.notices[-1][0] == "warn")
        h.clock.advance(30)
        await say_line(h, "Hello?")
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())
    first = parse(_lines(caplog)[0])
    assert first["end"] == "gave_up" and first["total_s"] == "18.50"
    assert first["reminders"] == "1" and first["unanswered"] == "1"
    assert first["stall_s"] == "6.00" and first["remind_wait_s"] == "12.50"
    assert first["first_audio_s"] == "-" and first["first_tool_s"] == "-" and first["model_s"] == "18.50"


def test_a_request_the_user_talks_over_ends_interrupted_and_the_next_one_starts(caplog):
    async def main():
        h = make(live_silence_end_s=600)
        await h.session.start()
        await say_line(h, "Write a long poem about the sea")
        h.clock.advance(0.8)
        await _push(h, LiveEvent("audio", audio=SECOND_OF_AUDIO * 5))  # 5 s queued; the turn is still open
        h.clock.advance(2.0)
        await _push(h, LiveEvent("interrupted"))  # the user spoke over it: playback stops
        await say_line(h, "Actually, make it short")
        h.clock.advance(0.6)
        await _push(h, LiveEvent("audio", audio=SECOND_OF_AUDIO), LiveEvent("turn_complete"))
        h.clock.advance(5)
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())
    lines = _lines(caplog)
    assert len(lines) == 2
    first, second = parse(lines[0]), parse(lines[1])
    assert first["id"] == "1" and first["end"] == "interrupted"
    assert first["first_audio_s"] == "0.80"
    assert first["audio_s"] == "2.00"  # cut when the user spoke, not the 5 s that was queued
    assert first["total_s"] == "2.80"
    assert second["id"] == "2" and second["end"] == "done" and second["first_audio_s"] == "0.60"
    assert second["total_s"] == "1.60"


def test_esc_twice_ends_the_request_as_stopped(caplog):
    async def main():
        h = make(live_silence_end_s=600)
        release = asyncio.Event()

        async def slow(args, ctx):
            await release.wait()
            return SkillResult(True, "done")

        skill = FunctionSkill("test.wait", "Wait.", {"type": "object", "properties": {}}, slow,
                              describe_fn=lambda a: "Wait", read_only=True)
        _with(h, {skill.name: skill})
        await h.session.start()
        await say_line(h, "Do the long thing")
        h.clock.advance(1.0)
        h.backend.push(LiveEvent("tool_call", call_id="w1", name="skill", args={"name": "test.wait", "args": {}}))
        await until(lambda: h.session._busy)
        h.clock.advance(4.0)
        h.session.stop_actions()
        await _drain(h)
        h.clock.advance(10)
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())
    f = _one(caplog, 1)
    assert f["end"] == "stopped" and f["total_s"] == "5.00" and f["tool_s"] == "4.00"


def test_a_line_with_no_final_transcript_is_timed_from_the_speech_detector(caplog):
    """Gemini often sends no final marker: the line ends when the answer starts. The local speech
    detector said when the user stopped, and the request is timed from then."""
    async def main():
        h = make(live_silence_end_s=600)
        await h.session.start()
        chunk = b"\x01\x00" * 320
        h.deps.detector.next = ["start"]
        h.mic.feed(chunk)
        await until(lambda: h.deps.detector.speaking)
        h.clock.advance(1.0)
        h.deps.detector.next = ["end"]
        h.mic.feed(chunk)
        await until(lambda: not h.deps.detector.speaking)  # the user stopped at 1001.0
        await _drain(h)
        h.clock.advance(0.3)
        await _push(h, LiveEvent("transcript_in", text="open notepad"))  # no final marker
        h.clock.advance(0.7)
        await _push(h, LiveEvent("audio", audio=SECOND_OF_AUDIO), LiveEvent("turn_complete"))
        h.clock.advance(5)
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())
    f = _one(caplog, 1)
    assert f["how"] == "voice" and f["first_audio_s"] == "1.00" and f["total_s"] == "2.00"


def test_a_typed_request_is_timed_from_when_it_arrived(caplog):
    async def main():
        h = make(live_silence_end_s=600)
        await h.session.start()
        h.session.send_text("open notepad and type my address")
        await _drain(h)
        h.clock.advance(0.9)
        await _push(h, LiveEvent("audio", audio=SECOND_OF_AUDIO), LiveEvent("turn_complete"))
        h.clock.advance(5)  # the second of audio plays out
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())
    f = _one(caplog, 1)
    assert f["how"] == "typed" and f["first_audio_s"] == "0.90" and f["total_s"] == "1.90"


def test_a_wrong_tool_call_counts_as_invalid_and_its_retry_is_timed(caplog):
    async def main():
        h = _with(make(live_silence_end_s=600))
        await h.session.start()
        await say_line(h, "Read my plans")
        h.clock.advance(1.0)
        bad = await _call(h, "b1", tool="read_my_file", path="C:\\Users\\someone\\plans.docx")
        assert "error" in bad
        h.clock.advance(2.9)
        await _call(h, "s1", **{"name": "test.read", "args": {"path": "plans.docx"}})
        await _push(h, LiveEvent("turn_complete"))
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())
    f = _one(caplog, 1)
    assert f["tools"] == "2" and f["invalid"] == "1" and f["failed"] == "0"
    assert f["retries"] == "1" and f["retry_s"] == "2.90"


def test_no_text_names_or_paths_reach_the_line(caplog):
    secret_words = ["Secret", "Plans", "merger", "someone", "Users", "docx", "address", "poem", "notepad",
                    "plans", "C:", "\\", "/"]

    async def main():
        h = _with(make(live_silence_end_s=600))
        await h.session.start()
        await say_line(h, "Read C:\\Users\\someone\\Secret Plans.docx and email my address to the merger team")
        await _call(h, "s1", **{"name": "test.read", "args": {"path": "C:\\Users\\someone\\Secret Plans.docx"}})
        await _call(h, "b1", tool="C:\\Users\\someone\\poem", path="/home/someone/plans")
        await _push(h, LiveEvent("transcript_out", text="Your Secret Plans are about the merger.", final=True),
                    LiveEvent("turn_complete"))
        h.session.send_text("now type my address into notepad")
        await _drain(h)
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())
    lines = _lines(caplog)
    assert len(lines) == 2
    for line in lines:
        for word in secret_words:
            assert word not in line, (word, line)
        # Only key=value pairs with plain values: numbers, "-", or fixed lower-case names.
        for pair in line[len(PREFIX):].split():
            assert re.fullmatch(r"[a-z_]+=[a-z0-9_.\-]+", pair), pair


def test_the_line_survives_private_mode_formatting():
    """Private mode keeps a log line's fixed wording and numbers: the timing line is all fixed wording."""
    import logging

    from voxling.core.private import PrivateLogFormatter

    record = logging.LogRecord("voxling.live", logging.INFO, __file__, 1,
                               f"{PREFIX} id=1 how=voice end=done total_s=1.00", None, None)
    assert PREFIX in PrivateLogFormatter("%(message)s").format(record)


# --------------------------------------------------------------------------- scripts/request_times.py


def _script():
    spec = importlib.util.spec_from_file_location("request_times", ROOT / "scripts" / "request_times.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_the_script_prints_medians_and_90th_percentiles_overall_and_per_day(tmp_path, capsys):
    log = tmp_path / "voxling.log"
    rows = []
    for i, total in enumerate([2.0, 4.0, 6.0, 8.0, 10.0]):
        rows.append(f"2026-12-18 10:0{i}:00,000 INFO voxling.live: {PREFIX} id={i + 1} how=voice end=done "
                    f"total_s={total:.2f} first_audio_s=1.00 first_tool_s=- tools={i} failed=0")
    rows.append(f"2026-12-19 09:00:00,000 INFO voxling.live: {PREFIX} id=1 how=typed end=stopped total_s=20.00 "
                f"first_audio_s=3.00 first_tool_s=5.00 tools=7 failed=2")
    rows.append("2026-12-19 09:00:01,000 INFO voxling.live: live tool act: 0.50 s, ok")  # not a timing line
    rows.append("2026-12-19 09:00:02,000 INFO voxling.live: the user said total_s=999")  # not one either
    log.write_text("\n".join(rows) + "\n", encoding="utf-8")
    mod = _script()
    assert mod.main([str(log)]) == 0
    out = capsys.readouterr().out
    assert "6 requests" in out
    # Over all six totals (2, 4, 6, 8, 10, 20): median 7.00, 90th percentile 20.00 (nearest rank: the 6th).
    assert re.search(r"total_s\s+6\s+7\.00\s+20\.00", out), out
    assert "2026-12-18" in out and "2026-12-19" in out
    assert re.search(r"2026-12-18.*\n(?:.*\n)*?\s+total_s\s+5\s+6\.00\s+10\.00", out), out
    assert "end: done 5, stopped 1" in out
    assert "999" not in out


def test_the_script_reads_rotated_logs_and_says_when_there_is_nothing(tmp_path, capsys):
    mod = _script()
    log = tmp_path / "voxling.log"
    log.write_text("2026-12-19 09:00:01,000 INFO voxling.live: live tool act: 0.50 s, ok\n", encoding="utf-8")
    assert mod.main([str(log)]) == 0
    assert "No request timing lines" in capsys.readouterr().out
    (tmp_path / "voxling.log.1").write_text(
        f"2026-12-17 09:00:00,000 INFO voxling.live: {PREFIX} id=1 how=voice end=done total_s=3.00\n",
        encoding="utf-8")
    assert mod.main([str(log)]) == 0
    assert "1 requests" in capsys.readouterr().out
