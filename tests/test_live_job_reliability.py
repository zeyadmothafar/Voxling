"""Live jobs that stalled or ended halfway in real conversations (Voxling 0.4.0), with stand-ins.

1. "Create a folder called Test, put three text files in it, move it into Documents": the folder was made,
   the model said what it would do next and stopped; the one job reminder got no answer at all, and Voxling
   went back to listening with three reminders unused. The user had to ask again.
2. "Open the Excel file in my Downloads, summarise it, put the summary in Word": the model named a profile
   folder that does not exist, and "not found" sent it to list "Downloads" there, which asked for a yes. The user approved; the step's
   outcome went to the model as a note, which cut its turn short (the service withdrew a call it had just
   made); the turn after it was empty, the request check saw no approved step and said the model was
   waiting for the user, and the silence guard ended the conversation 20 s later, like a crash.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

from voxling.brain.live.base import LiveEvent
from voxling.skills.base import FunctionSkill, Risk, SkillResult
from tests.test_live_session import _AnnouncedDecider, _reminders, make, run, say_line, until


def _retries(h) -> list[str]:
    return [t for t in h.backend.texts if t.startswith("(Voxling: there was no answer to the last note")]


async def _call_skill(h, call_id, **args):
    h.backend.push(LiveEvent("tool_call", call_id=call_id, name="skill", args=args))
    await until(lambda: h.backend.result(call_id) is not None)
    return h.backend.result(call_id)


# --------------------------------------------------------------------------- failure 1: one unanswered reminder


def test_an_unanswered_job_reminder_is_sent_again_while_reminders_are_left(caplog):
    async def main():
        h = make(live_silence_end_s=20)
        judge = _AnnouncedDecider(0.9)  # the request is clearly not finished
        h.deps.decider = lambda: judge
        await h.session.start()
        request = "Put three text files with today's date in the Test folder, then move it into Documents"
        await say_line(h, request)
        h.backend.push(LiveEvent("transcript_out", text="I'm creating three text files.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: _reminders(h), timeout=2.0)
        # The model never answers: no words, no tool call. Each wait ends in the next reminder, not in
        # "No answer yet", and the silence guard does not count the waits as quiet.
        for n in range(1, 4):
            h.clock.advance(12.5)
            await h.session.tick()
            await until(lambda: len(_retries(h)) == n, timeout=2.0)
            assert h.session.running and not h.ev.notices
        assert "Test folder" in _retries(h)[0] and len(_reminders(h)) == 1
        assert h.ev.usages[-1]["silence_left_s"] is None
        # Every reminder used: back to listening, and the user is told.
        h.clock.advance(12.5)
        await h.session.tick()
        await asyncio.sleep(0.01)
        assert len(_retries(h)) == 3 and h.ev.notices[-1][0] == "warn"
        assert h.session.running
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())
    assert "reminding it again (4 of 4)" in caplog.text
    assert "Test folder" not in caplog.text  # the log never holds what the user asked


def test_a_reminder_that_is_answered_is_not_sent_again():
    async def main():
        h = make(live_silence_end_s=20)
        h.deps.decider = lambda: _AnnouncedDecider(0.9)
        await h.session.start()
        await say_line(h, "Make three files and move the folder")
        h.backend.push(LiveEvent("transcript_out", text="Making the files.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: _reminders(h), timeout=2.0)
        h.backend.push(LiveEvent("transcript_out", text="Done, all three are there.", final=True))
        await asyncio.sleep(0.01)
        h.clock.advance(12.5)
        await h.session.tick()
        await asyncio.sleep(0.01)
        assert not _retries(h)
        await h.session.stop()

    run(main())


def test_no_retry_for_the_first_reply_or_after_the_user_speaks():
    """The missing first answer keeps its single ask; a user who speaks takes over from the reminders."""
    async def main():
        h = make(live_silence_end_s=60)
        h.deps.decider = lambda: _AnnouncedDecider(0.9)
        await h.session.start()
        await say_line(h, "Make three files and move the folder")
        h.backend.push(LiveEvent("transcript_out", text="Making the files.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: _reminders(h), timeout=2.0)
        await say_line(h, "Never mind")
        h.clock.advance(12.5)
        await h.session.tick()
        h.clock.advance(12.5)
        await h.session.tick()
        await asyncio.sleep(0.01)
        assert not _retries(h)
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- failure 2: an approved step, then silence


class _Gate:
    def __init__(self):
        self.ran: list[dict] = []
        self.release = asyncio.Event()


def _registry(gate: _Gate, *, wait: bool = False) -> dict:
    async def listing(args, ctx):
        if wait:
            await gate.release.wait()
        gate.ran.append(dict(args))
        return SkillResult(True, '"Downloads" has 3 items (0 folders, 3 files).', data={"items": 3})

    skill = FunctionSkill(
        "files.list", "List a folder.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        listing, describe_fn=lambda a: "List the Downloads folder", read_only=True,
        risk_fn=lambda a, ctx: Risk("confirm", "It is in another user's folder.", "privacy"))
    return {skill.name: skill}


def test_an_approved_step_whose_note_cut_the_turn_short_still_moves_the_job_on():
    from voxling.brain.live.session import NUDGE_TEXT

    async def main():
        gate = _Gate()
        h = make(skills=_registry(gate), live_silence_end_s=20)
        judge = _AnnouncedDecider(0.1)  # like the real check: "it asked the user for permission"
        h.deps.decider = lambda: judge
        h.session.nudge_s = 0.05
        await h.session.start()
        await say_line(h, "Open the Excel file in my Downloads, summarise it and put the summary in Word")
        out = await _call_skill(h, "s1", name="files.list", args='{"path": "Downloads"}')
        assert "needs_confirmation" in out
        h.backend.push(LiveEvent("transcript_out", text="I need your permission to look in Downloads."))
        await until(lambda: h.ev.pill is not None and not h.ev.pill.done())
        h.ev.click(True)  # the user approves on the screen
        await until(lambda: any(t.startswith("[Voxling] The user said yes") for t in h.backend.texts))
        assert gate.ran
        # The note interrupted the model's turn: the service withdraws a call it had just made, and the
        # turn after the note says and does nothing.
        h.backend.push(LiveEvent("interrupted"))
        h.backend.push(LiveEvent("tool_cancel", ids=("t9",)))
        h.backend.push(LiveEvent("turn_complete"))
        h.backend.push(LiveEvent("turn_complete"))
        # The nudge, with the user's language after it ("(Keep speaking English, ...)" once English is heard)
        await until(lambda: any(t.startswith(NUDGE_TEXT) for t in h.backend.texts), timeout=2.0)
        assert sum(t.startswith(NUDGE_TEXT) for t in h.backend.texts) == 1
        # The approved step is one of the job's steps: the request check sees it.
        assert any("skill files.list: ok" in asked and "after the user's yes" in asked for asked in judge.asked)
        # Waiting for the model is not quiet: 25 s later the conversation is still open.
        for _ in range(5):
            h.clock.advance(5)
            await h.session.tick()
        await asyncio.sleep(0.01)
        assert h.session.running
        assert not any("quiet" in n[1] for n in h.ev.notices)
        await h.session.stop()

    run(main())


def test_a_withdrawn_confirm_call_does_not_lose_the_approved_steps_result():
    """The model called confirm after the user's spoken yes; the service withdrew that call while the step
    ran. The step's outcome still reaches the model (as a note) and the job."""
    async def main():
        gate = _Gate()
        h = make(skills=_registry(gate, wait=True), live_silence_end_s=60)
        h.session.nudge_s = 0.05
        await h.session.start()
        await say_line(h, "Summarise the workbook in my Downloads into a Word document")
        out = await _call_skill(h, "s1", name="files.list", args='{"path": "Downloads"}')
        cid = out["needs_confirmation"]["id"]
        await say_line(h, "yes, go ahead")
        h.backend.push(LiveEvent("tool_call", call_id="k1", name="confirm", args={"id": cid, "approved": True}))
        await until(lambda: "k1" in h.session._tool_tasks)
        await asyncio.sleep(0.02)
        h.backend.push(LiveEvent("tool_cancel", ids=("k1",)))
        await until(lambda: "k1" not in h.session._tool_tasks)
        gate.release.set()
        await until(lambda: gate.ran)
        await until(lambda: any(t.startswith("[Voxling] The user said yes") for t in h.backend.texts), timeout=2.0)
        assert h.backend.result("k1") is None  # a withdrawn call gets no answer
        assert any(s.startswith("skill files.list: ok") for s in h.session._job_steps)
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- a made-up profile folder


def test_a_file_in_a_profile_that_does_not_exist_says_how_to_name_the_users_own_folder(tmp_path, monkeypatch):
    """The model opened "C:\\Users\\<a name it guessed>\\Downloads\\Calculations.xlsx"; "Search for it with
    files.find" sent it to search and list that folder, which asked the user first. Now the error names the
    real way to the file, and a profile that exists keeps the plain message."""
    from voxling.skills import files
    from voxling.skills.base import REGISTRY
    from voxling.skills.runner import SkillRunner

    for name in ("Desktop", "Documents", "Downloads"):
        (tmp_path / name).mkdir()
    (tmp_path / "Downloads" / "Calculations.xlsx").write_bytes(b"x")
    opened = []
    monkeypatch.setattr(files, "OPENER", lambda path: (opened.append(Path(path)), (True, "Opened"))[1])
    runner = SkillRunner(SimpleNamespace(), home=tmp_path, registry=REGISTRY)
    drive = os.environ.get("SystemDrive", "C:")
    guessed = f"{drive}\\Users\\NoSuchVoxlingUser\\Downloads\\Calculations.xlsx"
    out = asyncio.run(runner.call("files.open", {"path": guessed}, mode="background"))
    assert not out["ok"] and not opened
    assert 'there is no user folder' in out["error"] and '"Downloads\\Calculations.xlsx"' in out["error"]
    out = asyncio.run(runner.call("files.open", {"path": "Downloads\\Calculations.xlsx"}, mode="background"))
    assert out["ok"] and opened == [(tmp_path / "Downloads" / "Calculations.xlsx").resolve()]
    real = Path(os.environ.get("USERPROFILE") or Path.home()) / "Downloads" / "no-such-voxling-file.xlsx"
    out = asyncio.run(runner.call("files.open", {"path": str(real)}, mode="background"))
    assert not out["ok"] and "there is no user folder" not in out.get("error", "")


# --------------------------------------------------------------------------- failure 3: silence before an approval


def _asks(h) -> list[str]:
    return [t for t in h.backend.texts if t.startswith("(Voxling: a step is waiting for the user's answer")]


def test_room_noise_on_the_local_detector_does_not_hold_back_the_reply_watch(caplog):
    """The presentation request: after the user finished, nothing happened for 40 s and no watchdog fired, until
    the user asked "what's happening?". The local speech detector saying "speaking" (with no words heard) held
    every reminder back. After a finished line it counts for LINE_NOISE_S at most: Voxling ends the turn
    itself after LINE_GAP_S, and reminds the model TURN_END_REPLY_S later if no reply has begun."""
    from voxling.brain.live.session import REPLY_TEXT

    async def main():
        h = make(live_silence_end_s=20)
        await h.session.start()
        await say_line(h, "Make a five slide presentation with a generated picture on every slide")
        h.deps.detector.speaking = True  # a fan or a TV: the detector hears sound, the service hears no words
        for _ in range(4):
            h.clock.advance(1)
            await h.session.tick()
        await asyncio.sleep(0.01)
        assert h.backend.audio_ends == 1, "the turn was ended after LINE_GAP_S"
        assert not h.backend.texts, "the reminder waits for the service's answer to the turn's end"
        h.clock.advance(1)
        await h.session.tick()
        await until(lambda: REPLY_TEXT in h.backend.texts, timeout=2.0)
        assert h.session.running
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())
    assert "ended the turn" in caplog.text and "presentation" not in caplog.text


def test_words_still_arriving_keep_the_reply_watch_waiting():
    from voxling.brain.live.session import REPLY_TEXT

    async def main():
        h = make(live_silence_end_s=60)
        await h.session.start()
        await say_line(h, "Make a presentation")
        h.deps.detector.speaking = True
        for i in range(10):
            h.clock.advance(2)
            h.session._handle(LiveEvent("transcript_in", text=f" more words {i}"))  # the user is still talking
            await h.session.tick()
        await asyncio.sleep(0.01)
        assert REPLY_TEXT not in h.backend.texts
        await h.session.stop()

    run(main())


def test_a_step_that_needs_a_yes_is_shown_on_the_orb_and_asked_aloud():
    async def main():
        gate = _Gate()
        h = make(skills=_registry(gate), live_silence_end_s=60)
        h.session.nudge_s = 0.05
        await h.session.start()
        await say_line(h, "Make five slides with a generated picture on every slide")
        out = await _call_skill(h, "s1", name="files.list", args='{"path": "Downloads"}')
        nc = out["needs_confirmation"]
        assert "Ask the user aloud now" in nc["ask"]
        await until(lambda: h.ev.states and h.ev.states[-1] == ("listening", nc["what"]))
        # The model talks about something else and never asks: Voxling tells it to ask, once.
        h.backend.push(LiveEvent("transcript_out", text="I'm fixing the image request.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: _asks(h), timeout=2.0)
        await asyncio.sleep(0.15)
        assert len(_asks(h)) == 1 and nc["what"] in _asks(h)[0]
        h.ev.click(True)
        await until(lambda: gate.ran)
        await until(lambda: h.ev.states[-1][1] != nc["what"])
        await h.session.stop()

    run(main())


def test_no_extra_ask_when_the_model_asked_or_the_user_answered():
    async def main():
        for case in ("asked", "asked_ar", "answered"):
            gate = _Gate()
            h = make(skills=_registry(gate), live_silence_end_s=60)
            h.session.nudge_s = 0.05
            await h.session.start()
            await say_line(h, "Make five slides with pictures")
            await _call_skill(h, "s1", name="files.list", args='{"path": "Downloads"}')
            if case == "asked":
                h.backend.push(LiveEvent("transcript_out", text="It may use paid credit. Shall I go ahead?", final=True))
            elif case == "asked_ar":
                h.backend.push(LiveEvent("transcript_out", text="هل أبدأ؟", final=True))
            else:
                await until(lambda: h.ev.pill is not None and not h.ev.pill.done())
                h.ev.click(True)
            await asyncio.sleep(0.2)
            assert not _asks(h), case
            await h.session.stop()

    run(main())
