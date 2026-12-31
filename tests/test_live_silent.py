"""The live model answers a request with nothing at all: Voxling carries on by itself (``brain/live/silent.py``).

A scripted silent model: the backend ends its turns with nothing in them, or never begins one, as the service did on
22 Dec 2026. The job worker's model replays scripted replies. No model, no network, no window.
"""
from __future__ import annotations

import asyncio

import pytest

from voxling.brain.decide import Answer
from voxling.brain.live import job_worker, silent
from voxling.brain.live.asked import Line
from voxling.brain.live.base import LiveEvent
from voxling.brain.live.session import REPLY_TEXT
from voxling.skills.base import FunctionSkill, Risk, SkillResult
from tests.test_brain_loop import ScriptProvider
from tests.test_live_job_worker import ScriptModel, call
from tests.test_live_session import _reminders, call_tool, make, run, say_line, until

ZIP = "files.zip"
WORDS = "Zip my Reports folder"
FINISHED = "Reports.zip is on the desktop."
FIRST_SIGN_S = 8.0  # the longest a user may wait for the first sign of work after a request met with silence


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))


class Decider:
    """The decision model: what the words call for, and yes or no to everything else."""

    name, last_ms = "scripted", 0.0

    def __init__(self, wanted: str = silent.WORK, sure: float = 0.95, yes: float = 0.95, unfinished: float = 0.95):
        self.wanted, self.sure, self.yes, self.unfinished = wanted, sure, yes, unfinished
        self.asked: list[str] = []
        self.gate: asyncio.Event | None = None  # set: every question waits for it

    async def ask(self, jpeg, context, questions):
        self.asked += [q.key for q in questions]
        if self.gate is not None:
            await self.gate.wait()
        out = {}
        for q in questions:
            if q.key == "wanted":
                rest = (1 - self.sure) / 2
                odds = {k: self.sure if k == self.wanted else rest for k in q.options}
                out[q.key] = Answer("choice", choice=self.wanted, probabilities=odds, confidence=self.sure)
            else:
                yes = self.unfinished if q.key == "unfinished" else self.yes
                out[q.key] = Answer("yes_no", yes=yes, confidence=max(yes, 1 - yes))
        return out


class HeldModel(ScriptModel):
    """The worker's model waits before each reply until the test lets it go on."""

    def __init__(self, replies):
        super().__init__(replies)
        self.gate = asyncio.Event()

    async def next(self, system, tools, contents):
        reply = await super().next(system, tools, contents)
        await self.gate.wait()
        return reply


def _zip_skill(calls: list, *, risk: Risk | None = None) -> FunctionSkill:
    async def do(args, ctx):
        calls.append(dict(args))
        return SkillResult(True, "Made Reports.zip.", verified=True)

    return FunctionSkill(ZIP, "Zip a folder.", {"type": "object", "properties": {"path": {"type": "string"}}}, do,
                         describe_fn=lambda a: "Zip the Reports folder",
                         risk_fn=(lambda a, ctx: risk) if risk is not None else None)


def talk_to(monkeypatch, model: ScriptModel, calls: list, *, decider: Decider | None = None, risk: Risk | None = None,
            written: str = "It is ready.", quick: bool = True, **settings):
    """A conversation as the user has it: a job worker for ``task``, a decision model, a fast model that writes."""
    h = make(skills={ZIP: _zip_skill(calls, risk=risk)}, live_job_worker=True, live_silence_end_s=300, **settings)
    h.deps.secrets = {"gemini": "key"}
    h.backend.quick_replies = quick
    h.judge = decider or Decider()
    h.deps.decider = lambda: h.judge
    h.writer = ScriptProvider([[written]])
    h.deps.make_provider = lambda spec: h.writer
    monkeypatch.setattr(job_worker, "GeminiWorkerModel", lambda key, name, **kw: model)
    h.empty, noted = 0, h.session._empty_turn

    def counted(now):
        noted(now)
        h.empty += 1

    h.session._empty_turn = counted
    return h


def does_the_zip() -> ScriptModel:
    return ScriptModel([[call(ZIP, path="Reports")], [call(job_worker.FINISH, ok=True, summary=FINISHED)]])


def notes(h) -> int:
    """How often the model was asked for the missing reply (a word about the language may follow the note)."""
    return sum(t.startswith(REPLY_TEXT) for t in h.backend.texts)


async def empty_turn(h) -> None:
    """The service ends the turn with nothing in it: no sound, no words, no tool call."""
    n = h.empty
    h.backend.push(LiveEvent("turn_complete"))
    await until(lambda: h.empty > n)


async def tick(h, seconds: float = 0.0) -> None:
    h.clock.advance(seconds)
    await h.session.tick()
    await asyncio.sleep(0.01)


async def silent_request(h, words: str = WORDS) -> None:
    """The user asks; the model ends its turn with nothing in it, and answers the one note the same way."""
    await say_line(h, words)
    await empty_turn(h)
    await tick(h, 2.1)
    await until(lambda: notes(h) == 1)
    await empty_turn(h)
    await tick(h, 0.2)


async def zips(h, call_id: str) -> dict:
    """The voice calls the skill itself."""
    h.backend.push(LiveEvent("tool_call", call_id=call_id, name="skill", args={"name": ZIP, "args": {"path": "Reports"}}))
    await until(lambda: h.backend.result(call_id) is not None)
    return h.backend.result(call_id)


def jobs_started(h) -> bool:
    return bool(h.session.tools.job_text)


async def job_over(h) -> None:
    await until(lambda: jobs_started(h) and not h.session.tools.job_running)


# --------------------------------------------------------------------------- a request for work


@pytest.mark.parametrize("words", [WORDS, "Maximise it.", "رجّعه زي ما كان."])
def test_a_silent_action_request_is_done_once_and_its_end_is_shown(monkeypatch, words):
    calls: list = []
    model = does_the_zip()

    async def main():
        h = talk_to(monkeypatch, model, calls, written=FINISHED)
        await h.session.start()
        began = h.clock()
        await silent_request(h, words)
        await until(lambda: jobs_started(h))
        assert h.clock() - began < FIRST_SIGN_S
        await job_over(h)
        await until(lambda: any(FINISHED in t for t in h.backend.texts))  # the model is told, to say it
        assert calls == [{"path": "Reports"}] and h.ev.said == []
        assert "the request is in the user's own words" in model.seen[0][0]["parts"][0]["text"]
        assert model.seen[0][0]["parts"][0]["text"].endswith(words)
        # It says nothing about the end either: that is shown above the orb, and it is asked once to say it.
        await empty_turn(h)
        await tick(h, 0.2)
        await until(lambda: h.ev.said == [FINISHED])
        await until(lambda: any(t.startswith("(Voxling: the user got no spoken answer") for t in h.backend.texts))
        for _ in range(8):  # and that is all: no second job, no second note, no warning
            await empty_turn(h)
            await tick(h, 5.0)
        assert len(calls) == 1 and h.ev.said == [FINISHED] and not h.ev.notices
        assert notes(h) == 1
        await h.session.stop()

    run(main())


def test_a_model_that_never_even_ends_its_turn_is_not_waited_for_longer(monkeypatch):
    calls: list = []

    async def main():
        h = talk_to(monkeypatch, does_the_zip(), calls)
        await h.session.start()
        began = h.clock()
        await say_line(h, WORDS)
        while not jobs_started(h) and h.clock() - began < 30:
            await tick(h, 0.25)
        assert h.clock() - began < FIRST_SIGN_S and notes(h) == 1
        await job_over(h)
        assert len(calls) == 1
        await h.session.stop()

    run(main())


def test_a_chat_model_on_this_pc_that_thinks_for_long_is_not_overtaken(monkeypatch):
    """The short waits are measured on Gemini Live. An engine made of parts may need many seconds for its first word:
    it keeps the waits it had, and only then does Voxling carry on."""
    async def main():
        h = talk_to(monkeypatch, does_the_zip(), [], quick=False)
        await h.session.start()
        began = h.clock()
        await say_line(h, WORDS)
        while not notes(h):
            await tick(h, 0.5)
        assert h.clock() - began >= 6.0
        while not jobs_started(h) and h.clock() - began < 60:
            await tick(h, 0.5)
        assert 18.0 <= h.clock() - began < 21.0
        await h.session.stop()

    run(main())


def test_the_end_of_an_interrupted_turn_is_not_an_empty_answer(monkeypatch):
    async def main():
        h = talk_to(monkeypatch, does_the_zip(), [])
        await h.session.start()
        h.backend.push(LiveEvent("transcript_out", text="There are three"))
        h.backend.push(LiveEvent("interrupted"))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: not h.session._interrupted)
        assert h.empty == 0
        await h.session.stop()

    run(main())


def test_an_answer_that_only_comes_late_starts_nothing(monkeypatch):
    """Slow is not silent: 95 in 100 of the user's requests were answered within 1.4 s, the slowest after 3.6."""
    calls: list = []

    async def main():
        h = talk_to(monkeypatch, does_the_zip(), calls)
        await h.session.start()
        await say_line(h, WORDS)
        for _ in range(11):  # 2.75 s without a sign of life
            await tick(h, 0.25)
        assert not notes(h)
        h.backend.push(LiveEvent("transcript_out", text="Zipping it now."))
        await tick(h, 3.0)
        await tick(h, 3.0)
        assert not jobs_started(h) and not calls and not notes(h)
        await h.session.stop()

    run(main())


def test_an_empty_end_of_the_turn_before_the_note_is_not_the_answer_to_it(monkeypatch):
    """The note went out before the model had ended its turn: the end that comes then belongs to the words, not to the
    note, which still gets its time to be answered."""
    async def main():
        h = talk_to(monkeypatch, does_the_zip(), [])
        await h.session.start()
        await say_line(h, WORDS)
        await tick(h, 3.1)
        await until(lambda: notes(h))
        await empty_turn(h)
        await tick(h, 1.0)
        assert h.session._taking_over is None and not jobs_started(h)
        await empty_turn(h)  # this one is
        await tick(h, 0.1)
        await until(lambda: jobs_started(h))
        await h.session.stop()

    run(main())


def test_the_planner_does_the_job_when_there_is_no_job_worker(monkeypatch):
    async def main():
        h = talk_to(monkeypatch, does_the_zip(), [])
        h.s.live_job_worker = h.s.live_job_brain = False
        await h.session.start()
        await silent_request(h)
        await until(lambda: h.brain.runs)
        request, mode = h.brain.runs[0]
        assert request.startswith(WORDS) and "never repeat one that worked" not in request and mode == "background"
        h.brain.finish()
        await job_over(h)
        await tick(h, 5.0)
        assert len(h.brain.runs) == 1
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- a question, and words for nobody


def test_a_silent_question_is_answered_in_writing_and_starts_no_job(monkeypatch):
    calls: list = []

    async def main():
        h = talk_to(monkeypatch, does_the_zip(), calls, decider=Decider(silent.ANSWER), written="Canberra.")
        await h.session.start()
        began = h.clock()
        await silent_request(h, "What is the capital of Australia?")
        await until(lambda: h.ev.said == ["Canberra."])
        assert h.clock() - began < FIRST_SIGN_S
        assert not jobs_started(h) and not calls and not h.brain.runs
        asked = h.writer.messages[-1]
        assert "What is the capital of Australia?" in asked[1].text and "Never claim that anything was done" in asked[0].text
        await until(lambda: h.backend.texts[-1].startswith("(Voxling: the user got no spoken answer"))
        assert '"Canberra."' in h.backend.texts[-1]
        for _ in range(5):
            await empty_turn(h)
            await tick(h, 5.0)
        assert h.ev.said == ["Canberra."] and not h.ev.notices
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("words,decider", [
    ("Close the door, honey", Decider(silent.NOTHING)),
    ("and tomorrow it will be cloudy in the north", None),
])
def test_words_that_were_never_a_request_start_nothing(monkeypatch, words, decider):
    calls: list = []

    async def main():
        h = talk_to(monkeypatch, does_the_zip(), calls, decider=decider, written="not json")
        if decider is None:
            h.deps.decider = None  # no decision model at all: the words alone decide
        await h.session.start()
        await silent_request(h, words)
        await until(h.session._taking_over.done)
        for _ in range(8):
            await tick(h, 5.0)
        assert not jobs_started(h) and not calls and not h.brain.runs and h.ev.said == []
        assert notes(h) == 1 and h.ev.state_names[-1] == "listening"
        await h.session.stop()

    run(main())


def test_noise_without_words_starts_nothing(monkeypatch):
    calls: list = []

    async def main():
        h = talk_to(monkeypatch, does_the_zip(), calls)
        await h.session.start()
        for _ in range(6):
            h.backend.push(LiveEvent("activity", active=True))
            h.backend.push(LiveEvent("activity", active=False))
            h.backend.push(LiveEvent("turn_complete"))
            await tick(h, 4.0)
        assert not jobs_started(h) and not calls and "wanted" not in h.judge.asked and h.ev.said == []
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- the voice wakes up


def test_a_voice_that_wakes_up_while_the_job_runs_joins_it_and_repeats_nothing(monkeypatch):
    calls: list = []
    model = HeldModel([[call(ZIP, path="Reports")], [call(job_worker.FINISH, ok=True, summary=FINISHED)]])

    async def main():
        h = talk_to(monkeypatch, model, calls)
        await h.session.start()
        await silent_request(h)
        await until(lambda: h.session.tools.job_running)
        joined = await call_tool(h, "task", call_id="late1", op="delegate", text=WORDS)
        assert joined["started"] is True and "nothing was started twice" in joined["note"]
        refused = await zips(h, "late2")
        assert refused["status"] == "in_progress" and "doing this request now" in refused["note"] and "error" not in refused
        assert calls == []
        model.gate.set()
        await job_over(h)
        # After its end the same work is not done again, whatever way it is asked for.
        for again in (await call_tool(h, "task", call_id="after1", op="delegate", text=WORDS), await zips(h, "after2"),
                      await call_tool(h, "act", call_id="after3", lines=["key ctrl+s"])):
            assert again["status"] == "already_done" and FINISHED in again["note"]
        assert len(calls) == 1 and len(model.seen) == 2
        assert not any("already_done" in line for line in h.session._job_steps)
        await h.session.stop()

    run(main())


def test_a_voice_that_wakes_up_while_the_job_is_being_started_joins_it(monkeypatch):
    calls: list = []

    async def main():
        h = talk_to(monkeypatch, does_the_zip(), calls)
        await h.session.start()
        gate, asked = asyncio.Event(), h.session.tools.asked
        before_job, entered = asked.before_job, []

        async def slow(job, **kw):
            entered.append(job)
            await gate.wait()
            return await before_job(job, **kw)

        monkeypatch.setattr(asked, "before_job", slow)
        await silent_request(h)
        await until(lambda: entered)
        h.backend.push(LiveEvent("tool_call", call_id="late", name="skill", args={"name": ZIP, "args": {"path": "x"}}))
        await asyncio.sleep(0.03)
        assert h.backend.result("late") is None and not calls  # it waits to know whether the job starts
        gate.set()
        await until(lambda: h.backend.result("late") is not None)
        await job_over(h)
        assert h.backend.result("late")["status"] == "in_progress"
        assert calls == [{"path": "Reports"}] and len(entered) == 1
        await h.session.stop()

    run(main())


def test_a_voice_that_wakes_up_before_the_job_starts_does_the_work_itself(monkeypatch):
    calls: list = []

    async def main():
        h = talk_to(monkeypatch, does_the_zip(), calls)
        h.judge.gate = asyncio.Event()  # what the words were is still being asked
        await h.session.start()
        await silent_request(h)
        assert h.session._taking_over is not None
        out = await zips(h, "own")
        assert out["ok"] is True
        h.judge.gate.set()
        await until(h.session._taking_over.done)
        await tick(h, 0.5)
        assert not jobs_started(h) and len(calls) == 1
        await h.session.stop()

    run(main())


def test_a_new_request_after_the_own_job_is_free_to_do_the_same_again(monkeypatch):
    calls: list = []

    async def main():
        h = talk_to(monkeypatch, does_the_zip(), calls)
        await h.session.start()
        await silent_request(h)
        await job_over(h)
        await say_line(h, "Zip it again")
        out = await zips(h, "again")
        assert out["ok"] is True and len(calls) == 2
        await h.session.stop()

    run(main())


def test_after_a_job_that_failed_halfway_only_the_steps_that_worked_are_kept_from_a_second_run():
    own = silent.OwnJob(heard=1)
    own.did("skill", {"name": ZIP}, {"ok": True})
    own.did("skill", {"name": "files.move"}, {"ok": False})
    own.did("act", {"lines": ["click @e1", "key enter"]}, {"ok": True})
    own.outcome = "failed"
    assert own.repeats("skill", {"name": ZIP, "args": {"path": "x"}})
    assert own.repeats("act", {"lines": "Key  Enter"})
    assert not own.repeats("skill", {"name": "files.move"}) and not own.repeats("act", {"lines": ["click @e2"]})
    assert not own.repeats("look", {}) and not own.repeats("skill", {"name": "files.find"})
    own.outcome = "verified"
    assert own.repeats("skill", {"name": "files.move"}) and own.repeats("task", {"op": "delegate", "text": "x"})
    assert not own.repeats("task", {"op": "status"}) and not own.repeats("look", {})


# --------------------------------------------------------------------------- the user goes on, or stops it


def test_new_words_of_the_user_end_the_handover_of_the_old_ones(monkeypatch):
    calls: list = []

    async def main():
        h = talk_to(monkeypatch, does_the_zip(), calls)
        h.judge.gate = asyncio.Event()
        await h.session.start()
        await silent_request(h)
        first = h.session._taking_over
        await say_line(h, "No, leave it")
        h.judge.gate.set()
        await until(first.done)
        await tick(h, 0.1)
        assert not jobs_started(h) and not calls
        await h.session.stop()

    run(main())


def test_esc_while_the_job_is_being_started_stops_it(monkeypatch):
    calls: list = []

    async def main():
        h = talk_to(monkeypatch, does_the_zip(), calls)
        await h.session.start()
        gate, asked = asyncio.Event(), h.session.tools.asked
        entered: list = []

        async def slow(job, **kw):
            entered.append(job)
            await gate.wait()
            return job, None

        monkeypatch.setattr(asked, "before_job", slow)
        await silent_request(h)
        await until(lambda: entered)
        h.session.stop_actions()
        gate.set()
        await until(h.session._taking_over.done)
        for _ in range(4):
            await tick(h, 5.0)
        assert not jobs_started(h) and not calls and h.ev.said == []
        assert h.session.tools.own_job is None
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- what asks today still asks


def test_a_risky_step_of_the_own_job_still_waits_for_the_users_yes(monkeypatch):
    calls: list = []

    async def main():
        h = talk_to(monkeypatch, does_the_zip(), calls, risk=Risk("confirm", "It deletes the folder.", "delete"))
        await h.session.start()
        await silent_request(h)
        await until(lambda: h.ev.confirms)
        await job_over(h)
        assert calls == [] and h.session.tools.pending is not None
        # The voice does not ask either: the question is on the orb, and only the voice is asked again to say it.
        await empty_turn(h)
        await tick(h, 0.2)
        await until(lambda: any("a step is waiting for the user's answer" in t for t in h.backend.texts))
        assert calls == [] and h.ev.said == []
        # A voice that wakes up now can't get round the question.
        again = await zips(h, "late")
        assert again.get("ok") is not True and calls == []
        h.ev.click(True)
        await until(lambda: calls)
        await asyncio.sleep(0.05)
        assert calls == [{"path": "Reports"}]
        await h.session.stop()

    run(main())


def test_the_request_is_checked_like_any_job_before_it_starts(monkeypatch):
    """The same gate as a job of the voice's: words nobody asked work with get an answer, not a job."""
    calls: list = []

    async def main():
        h = talk_to(monkeypatch, does_the_zip(), calls, decider=Decider(silent.WORK, yes=0.05), written="Good.")
        await h.session.start()
        await silent_request(h, "I deleted my old photos yesterday")
        await until(lambda: h.ev.said)
        assert h.ev.said == ["Good."] and not jobs_started(h) and not calls
        await h.session.stop()

    run(main())


def test_practice_mode_changes_nothing(monkeypatch):
    calls: list = []

    async def main():
        h = talk_to(monkeypatch, does_the_zip(), calls, mode="dry-run")
        await h.session.start()
        await silent_request(h)
        await job_over(h)
        assert calls == []
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("why", ["guide", "setting off", "at the spending limit", "nobody"])
def test_where_voxling_may_not_act_by_itself_the_notes_go_on_as_before(monkeypatch, why):
    calls: list = []

    async def main():
        h = talk_to(monkeypatch, does_the_zip(), calls, **({"mode": "guide"} if why == "guide" else {}))
        if why == "setting off":
            h.s.live_next_step = False
        elif why == "nobody":
            h.s.live_job_worker = h.s.live_job_brain = False
            h.deps.brain = None
        await h.session.start()
        if why == "at the spending limit":
            h.session._limit_ask = object()  # the limit's own question is open
            assert h.session._take_over(h.clock()) is False
            h.session._limit_ask = None
        else:
            await say_line(h, WORDS)
            await tick(h, 3.1)
            await until(lambda: notes(h))
            await tick(h, 4.0)
            assert h.session._taking_over is None
            await tick(h, 9.0)
            assert h.ev.notices and h.ev.said == []
        assert not jobs_started(h) and not calls
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- in the middle of a request


def test_a_voice_that_goes_silent_after_the_first_step_hands_over_only_the_rest(monkeypatch):
    calls: list = []
    model = ScriptModel([[call(job_worker.FINISH, ok=True, summary="The email is drafted.")]])

    async def main():
        h = talk_to(monkeypatch, model, calls)
        await h.session.start()
        await say_line(h, "Zip my Reports folder and draft an email with it")
        done = await zips(h, "s1")
        assert done["ok"] is True
        h.backend.push(LiveEvent("transcript_out", text="Drafting the email.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: _reminders(h))
        await empty_turn(h)
        await tick(h, 0.2)
        await until(lambda: model.seen)
        told = model.seen[0][0]["parts"][0]["text"]
        assert "Steps already done for this request; never repeat one that worked" in told and f"skill {ZIP}: ok" in told
        await job_over(h)
        assert len(calls) == 1
        await h.session.stop()

    run(main())


def test_when_every_step_already_worked_the_user_is_only_told(monkeypatch):
    calls: list = []

    async def main():
        h = talk_to(monkeypatch, does_the_zip(), calls, written="Your folder is zipped.",
                    decider=Decider(unfinished=0.03))
        h.session.nudge_s = 0.02
        await h.session.start()
        await say_line(h, WORDS)
        await zips(h, "s1")
        await until(lambda: any(t.startswith("(Voxling: use the last tool result") for t in h.backend.texts))
        await tick(h, 3.6)
        await until(lambda: h.ev.said == ["Your folder is zipped."])
        assert not jobs_started(h) and len(calls) == 1
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- what is written


def test_a_job_that_failed_is_never_written_as_done(monkeypatch):
    model = ScriptModel([[call(job_worker.FINISH, ok=False, summary="The folder was not found.")]])

    async def main():
        h = talk_to(monkeypatch, model, [], written="Done, I zipped your folder.")
        await h.session.start()
        await silent_request(h)
        await job_over(h)
        await empty_turn(h)
        await tick(h, 0.2)
        await until(lambda: h.ev.notices)
        assert h.ev.said == [] and h.ev.notices[-1][:2] == ("warn", "Voxling couldn't finish this request.")
        await h.session.stop()

    run(main())


def test_a_voice_that_says_the_result_gets_no_second_text(monkeypatch):
    async def main():
        h = talk_to(monkeypatch, does_the_zip(), [])
        await h.session.start()
        await silent_request(h)
        await job_over(h)
        await until(lambda: any(FINISHED in t for t in h.backend.texts))
        h.backend.push(LiveEvent("transcript_out", text="Your folder is zipped.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: h.session._empty_at is None and not h.session._model_turn_open)
        for _ in range(4):
            await tick(h, 5.0)
        assert h.ev.said == [] and not any("got no spoken answer" in t for t in h.backend.texts)
        await h.session.stop()

    run(main())


def test_the_log_never_holds_the_words(monkeypatch, caplog):
    async def main():
        h = talk_to(monkeypatch, does_the_zip(), [], written=FINISHED)
        await h.session.start()
        await silent_request(h, "Zip my Penguin folder")
        await job_over(h)
        await empty_turn(h)
        await tick(h, 0.2)
        await until(lambda: h.ev.said)
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling"):
        run(main())
    assert "Penguin" not in caplog.text and FINISHED not in caplog.text
    assert "the user's words went to the job worker" in caplog.text
    assert "empty_turns=" in caplog.text and "own_jobs=1" in caplog.text


# --------------------------------------------------------------------------- what the words were (silent.wanted)


@pytest.mark.parametrize("words,what", [
    ("Open my calendar", silent.WORK), ("What is the capital of Australia?", silent.ANSWER),
    ("and then she said it was fine", silent.NOTHING),
])
def test_without_a_decision_model_only_plain_requests_are_work(words, what):
    assert asyncio.run(silent.wanted(None, words, [Line(words, 0.0)], [])) == what


@pytest.mark.parametrize("words,choice,sure,what", [
    ("Maximise it.", silent.WORK, 0.8, silent.WORK),
    ("Maximise it.", silent.WORK, 0.5, silent.ANSWER),  # not a plain request, and the model is not sure
    ("Open my calendar", silent.ANSWER, 0.45, silent.ANSWER),
    ("Open my calendar", silent.NOTHING, 0.9, silent.NOTHING),
])
def test_the_decision_model_says_what_the_words_were(words, choice, sure, what):
    assert asyncio.run(silent.wanted(Decider(choice, sure=sure), words, [Line(words, 0.0)], [])) == what


def test_a_decision_model_that_hangs_is_not_waited_for(monkeypatch):
    monkeypatch.setattr(silent, "WANTED_S", 0.02)

    async def main():
        slow = Decider(silent.NOTHING)
        slow.gate = asyncio.Event()
        assert await silent.wanted(slow, "Open my calendar", [Line("Open my calendar", 0.0)], []) == silent.WORK

    asyncio.run(main())
