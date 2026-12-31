"""People speak a request in pieces: the job that already runs does the whole of it, and is not called done when Voxling's own
check says it is not. All four faults were seen in one conversation on 31 Dec 2026.

- Words added while a job runs reach its worker, before the step they change or after it.
- The live model's own try at a step of that job is answered at once, with nothing it could report as a failure.
- A clear no of the comparison at the end is not lifted by the worker's word alone.
- A request that names no content waits for its rest while the user still speaks, and only then.

Stand-ins everywhere: no model, no Office, no window."""
from __future__ import annotations

import asyncio
import json
import logging
import time

import pytest

from tests import test_live_session as live
from tests.asked_cases import ORDINARY
from tests.test_asked import _ended, _hand, _requests, _say
from tests.test_live_job_brain import _brain
from tests.test_live_job_worker import ScriptModel, call
from tests.test_work_goes_on import finish
from voxling.brain.live import asked, job_worker
from voxling.brain.live.base import LiveEvent
from voxling.core import save_place
from voxling.skills.base import FunctionSkill, SkillResult

DECK = "Make a PowerPoint presentation about robots with three slides and a picture on each slide"
INSIDE = "The information should be inside the pictures themselves"
FILL = "And I want each picture to fill the whole slide"
DO_DECK = [call("office.ppt_new", title="Robots"), call(job_worker.FINISH_IF_OK)]
DO_PICTURES = [call("images.generate", prompt="a robot")]


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    # Pictures for a deck get Voxling's own folder without a question: here, never the user's Documents.
    monkeypatch.setattr(save_place, "default_folder", lambda *_a, **_k: tmp_path)


class Studio:
    """Stand-ins for the pictures and the deck. A deck lays its pictures beside the text unless it is told otherwise."""

    def __init__(self, stubborn: bool = False) -> None:
        self.ran: list[tuple[str, dict]] = []
        self.drawing, self.go_on = asyncio.Event(), asyncio.Event()
        self.stubborn = stubborn

    def skills(self) -> dict:
        async def pictures(args, ctx):
            self.ran.append(("images.generate", dict(args)))
            self.drawing.set()
            await self.go_on.wait()
            return SkillResult(True, "Made 3 pictures.", data={"files": ["a.png", "b.png", "c.png"]}, verified=True, seen="3 pictures")

        def deck(name):
            async def do(args, ctx):
                self.ran.append((name, dict(args)))
                layout = "beside" if self.stubborn else args.get("image_layout") or "beside"
                return SkillResult(True, "The deck has 3 slides.", data={"presentation": "Robots.pptx", "slides": 3,
                                   "layouts": {str(n): layout for n in (1, 2, 3)}}, verified=True, seen=f"3 slides, pictures {layout}")
            return do

        text = {"type": "string"}
        return {
            "images.generate": FunctionSkill("images.generate", "Make pictures.", {"type": "object", "properties": {
                "prompt": text, "for_deck": text}}, pictures, describe_fn=lambda a: "Make pictures"),
            **{name: FunctionSkill(name, "A deck.", {"type": "object", "properties": {
                "title": text, "presentation": text, "image_layout": text}}, deck(name), describe_fn=lambda a: "Make the deck")
               for name in ("office.ppt_new", "office.ppt_update")}}

    def names(self) -> list[str]:
        return [name for name, _args in self.ran]


class Held(ScriptModel):
    """Its reply number ``at`` waits for ``gate``."""

    def __init__(self, replies, at: int) -> None:
        super().__init__(replies)
        self.at, self.n, self.asked, self.gate = at, 0, asyncio.Event(), asyncio.Event()

    async def next(self, system, tools, contents):
        self.n += 1
        held = self.n == self.at
        reply = await super().next(system, tools, contents)
        if held:
            self.asked.set()
            await self.gate.wait()
        return reply


class Judge:
    """The decision model: each comparison at the end takes the next of ``covers`` (the last one stays)."""

    def __init__(self, *covers: float) -> None:
        self.covers, self.compared = list(covers), []

    async def ask(self, jpeg, context, questions):
        from voxling.brain.decide import Answer

        out = {}
        for q in questions:
            yes = 0.95
            if q.key == "covers":
                self.compared.append(context)
                yes = self.covers.pop(0) if len(self.covers) > 1 else self.covers[0]
            out[q.key] = Answer("yes_no", yes=yes, confidence=max(yes, 1 - yes))
        return out


def notes(h) -> str:
    return "\n".join(t for t in h.backend.texts if "Outcome" in t)


async def reported(h) -> str:
    await _ended(h)
    await live.until(lambda: notes(h))
    return notes(h)


# --------------------------------------------------------------------------- 1. words added while the job runs


@pytest.mark.parametrize("ahead", [True, False], ids=["the deck was planned already", "the deck comes in the next reply"])
def test_words_added_while_the_pictures_are_made_change_the_deck_before_it_is_built(monkeypatch, ahead):
    async def main():
        studio, judge = Studio(), Judge(0.97)
        first = [*DO_PICTURES, *DO_DECK] if ahead else DO_PICTURES
        model = ScriptModel([first, [call("office.ppt_new", title="Robots", image_layout="poster"), call(job_worker.FINISH_IF_OK)],
                             finish(True, "The deck is ready.")])
        h, _ = _brain(monkeypatch, model, studio.skills())
        h.deps.decider = lambda: judge
        await h.session.start()
        await _say(h, DECK)
        assert (await _hand(h, DECK, "d1"))["started"] is True
        await asyncio.wait_for(studio.drawing.wait(), 3)
        await _say(h, INSIDE)
        await _say(h, FILL)
        assert studio.names() == ["images.generate"]
        studio.go_on.set()
        note = await reported(h)
        await h.session.stop()
        return studio, model, judge, note

    studio, model, judge, note = live.run(main())
    assert studio.names() == ["images.generate", "office.ppt_new"], "one deck, never one as first planned and a second"
    assert studio.ran[1][1]["image_layout"] == "poster" and "Documents" not in str(studio.ran)
    told = json.dumps(model.seen[1])
    assert INSIDE in told and FILL in told
    assert ("Not run yet" in told) is ahead
    # The comparison at the end is with all of their words.
    assert judge.compared and all(DECK in c and INSIDE in c and FILL in c for c in judge.compared)
    assert "Outcome verified" in note


def test_words_added_after_the_deck_was_made_change_that_deck(monkeypatch):
    async def main():
        studio = Studio()
        studio.go_on.set()
        model = Held([DO_PICTURES, [call("office.ppt_new", title="Robots")], finish(True, "The deck is ready."),
                      [call("office.ppt_update", presentation="Robots.pptx", image_layout="poster")], finish(True, "Changed.")], at=3)
        h, _ = _brain(monkeypatch, model, studio.skills())
        h.deps.decider = lambda: Judge(0.97)
        await h.session.start()
        await _say(h, DECK)
        await _hand(h, DECK, "d1")
        await asyncio.wait_for(model.asked.wait(), 3)
        await _say(h, INSIDE)
        model.gate.set()
        note = await reported(h)
        await h.session.stop()
        return studio, model, note

    studio, model, note = live.run(main())
    assert studio.names() == ["images.generate", "office.ppt_new", "office.ppt_update"]
    assert studio.ran[-1][1]["image_layout"] == "poster"
    assert INSIDE in json.dumps(model.seen[3]) and "Outcome verified" in note


def test_words_that_could_not_be_done_are_told_and_not_called_done(monkeypatch):
    async def main():
        studio = Studio(stubborn=True)
        model = ScriptModel([[*DO_PICTURES, *DO_DECK], DO_DECK, *[finish(True, "All done.")] * 6])
        h, _ = _brain(monkeypatch, model, studio.skills())
        h.deps.decider = lambda: Judge(0.1)
        await h.session.start()
        await _say(h, DECK)
        await _hand(h, DECK, "d1")
        await asyncio.wait_for(studio.drawing.wait(), 3)
        await _say(h, INSIDE)
        studio.go_on.set()
        note = await reported(h)
        await h.session.stop()
        return model, note

    model, note = live.run(main())
    assert "Outcome verified" not in note and "inside the picture" in note and "never say" in note.lower()
    assert len(model.seen) <= 6


@pytest.mark.parametrize("line", [
    INSIDE, FILL, "each picture should fill its slide", "the title should be in Spanish", "also add a slide about the future",
    "quiero que el texto esté dentro de las imágenes", "chaque image doit remplir la diapositive", "de tekst moet in de afbeeldingen staan",
    "بدي المعلومات تكون داخل الصور نفسها"])
@pytest.mark.parametrize("gap", [4.0, 30.0])
def test_a_line_that_says_how_it_should_be_goes_to_the_running_job(line, gap):
    desk = Desk()
    desk.say(DECK)
    desk.job()
    desk.say(line, gap)
    assert desk.tools.asked.rest_for(desk.work) == line
    assert asked.fold(line) in asked.fold(desk.work.drafts.request) and line in desk.work.all_words()


@pytest.mark.parametrize("line", [
    "What's the weather in Amman?", "Open YouTube", "Send an email to sam@example.com about lunch", "create a word document about cats",
    "make me another presentation about cooking", "close the browser", "set a timer for ten minutes", "افتح اليوتيوب",
    "nice, that looks good", "okay thanks", "hold on a second"])
def test_another_request_or_a_remark_does_not(line):
    desk = Desk()
    desk.say(DECK)
    desk.job()
    desk.say(line, 30.0)
    assert desk.tools.asked.rest_for(desk.work) == ""


class Desk:
    """The conversation's tools, with nothing behind them."""

    def __init__(self) -> None:
        self.h = live.make()
        self.tools, self.work = self.h.session.tools, None

    def say(self, line: str, gap: float = 1.0) -> None:
        self.h.clock.t += gap
        self.tools.asked.heard(line)
        self.tools.asked.line_for(line)

    def job(self) -> None:
        self.work = self.tools.asked.started()
        for line in self.tools.asked.lines:
            line.used = True


def test_a_new_request_while_the_job_runs_stays_its_own(monkeypatch):
    async def main():
        studio = Studio()
        model = ScriptModel([[*DO_PICTURES, *DO_DECK], finish(True, "The deck is ready.")])
        h, _ = _brain(monkeypatch, model, studio.skills())
        h.deps.decider = lambda: Judge(0.97)
        await h.session.start()
        await _say(h, DECK)
        await _hand(h, DECK, "d1")
        await asyncio.wait_for(studio.drawing.wait(), 3)
        await _say(h, "What's the weather in Amman?")
        studio.go_on.set()
        await _ended(h)
        await h.session.stop()
        return studio, model

    studio, model = live.run(main())
    assert studio.names() == ["images.generate", "office.ppt_new"]
    assert "weather" not in json.dumps(model.seen)


def test_only_a_step_that_changes_something_waits_for_the_added_words():
    ran: list = []
    worker = None

    async def step(name, args):
        ran.append(args.get("name") if name == "skill" else name)
        if len(ran) == 1:
            worker.add("and put the total in bold")
        return {"ok": True, "status": "done", "summary": "ok"}

    model = ScriptModel([[call("office.excel_read"), call("look"), call("office.excel_edit")], [call("office.excel_edit")], finish(True, "Done.")])
    worker = job_worker.JobWorker(model, system="", tools=[], step=step, skills=dict.fromkeys(("office.excel_read", "office.excel_edit")))
    out = live.run(worker.run("add up the sheet"))
    assert ran == ["office.excel_read", "look", "office.excel_edit"] and out.state == "done"


# --------------------------------------------------------------------------- 2. the live model's own try


@pytest.mark.parametrize("name,args", [("images.generate", {"prompt": "a robot"}), ("skill", {"name": "images.generate", "args": {"prompt": "x"}}),
                                       ("act", {"lines": ["press enter"]})])
def test_a_step_of_the_running_job_is_answered_at_once_and_not_as_a_failure(monkeypatch, caplog, name, args):
    async def main():
        studio = Studio()
        h, _ = _brain(monkeypatch, ScriptModel([DO_PICTURES, finish(True, "Done.")]), studio.skills())
        await h.session.start()
        await _say(h, DECK)
        await _hand(h, DECK, "d1")
        await asyncio.wait_for(studio.drawing.wait(), 3)
        assert h.session.tools.lock.locked(), "the job's own step holds the tools"
        began = time.monotonic()
        h.backend.push(LiveEvent("tool_call", call_id="own", name=name, args=args))
        await live.until(lambda: h.backend.result("own") is not None, 2.0)
        took, out, steps = time.monotonic() - began, h.backend.result("own"), list(h.session._job_steps)
        studio.go_on.set()
        await _ended(h)
        await h.session.stop()
        return took, out, steps, studio

    with caplog.at_level(logging.INFO):
        took, out, steps, studio = live.run(main())
    assert took < 1.0 and studio.names() == ["images.generate"]
    assert out["status"] == "in_progress" and "error" not in out and out.get("ok") is not False
    said = out["note"].lower()
    assert "nothing went wrong" in said and "say nothing about this call" in said and "task's answer" in said
    assert "stop it first" not in said and "do not stop it unless the user asks" in said
    assert not any("failed" in line for line in steps)
    assert "job_running" in caplog.text


# --------------------------------------------------------------------------- 3. the comparison says no

VIDEO = "Open the latest interview with Mira Stone on YouTube"


def _video_skill(ran: list):
    async def do(args, ctx):
        ran.append(args.get("query"))
        return SkillResult(True, "Opened the video.", data={"title": f"News clip {len(ran)}", "url": "https://video.example.com/1"},
                           verified=True, seen=f"the video News clip {len(ran)} is open")

    return {"web.open": FunctionSkill("web.open", "Open a video.", {"type": "object", "properties": {"query": {"type": "string"}}}, do,
                                      describe_fn=lambda a: "Open a video")}


def _look(monkeypatch, replies, judge):
    ran: list = []

    async def main():
        model = ScriptModel(replies)
        h, _ = _brain(monkeypatch, model, _video_skill(ran))
        h.deps.decider = lambda: judge
        await h.session.start()
        await _say(h, VIDEO)
        await _hand(h, VIDEO, "d1")
        note = await reported(h)
        await asyncio.sleep(0.05)
        open_ = await h.session.final.still_open(h.session._job_request)
        end = (list(h.backend.texts), h.session.tools.job_running, open_, h.session._job_stuck)
        await h.session.stop()
        return model, note, end

    return (*live.run(main()), ran)


OPEN = [call("web.open", query="Mira Stone interview"), call(job_worker.FINISH_IF_OK)]
AGAIN = [call("web.open", query="Mira Stone full interview")]
FOUND = finish(True, "I found and opened the latest interview.")


def test_a_clear_no_is_not_lifted_by_the_workers_word(monkeypatch):
    model, note, (texts, running, still_open, told), ran = _look(monkeypatch, [OPEN, *[FOUND] * 8], Judge(0.15))
    assert "Outcome not_verified" in note and "Outcome verified" not in note
    assert VIDEO.lower() in note and "video.example.com" in note and "may not" in note and "Never say it is done" in note
    assert len(ran) == 1 and len(model.seen) <= 3, "one more try at most"
    assert "Not finished" in json.dumps(model.seen[1:]) and not running
    assert len([t for t in texts if "Outcome" in t]) == 1
    # It is not finished, and no reminder has it done once more: the user is told where it stands.
    assert still_open is True and told is True


def test_a_second_result_that_fits_ends_verified(monkeypatch):
    model, note, _end, ran = _look(monkeypatch, [OPEN, AGAIN, FOUND], Judge(0.15, 0.93))
    assert ran == ["Mira Stone interview", "Mira Stone full interview"] and "Outcome verified" in note


def test_a_second_result_that_does_not_fit_either_ends_as_not_sure(monkeypatch):
    model, note, _end, ran = _look(monkeypatch, [OPEN, AGAIN, *[FOUND] * 8], Judge(0.15))
    assert len(ran) == 2 and "Outcome not_verified" in note and len(model.seen) <= 4


def test_a_worker_that_says_itself_that_it_may_not_fit_is_told_so(monkeypatch):
    _model, note, _end, _ran = _look(monkeypatch, [OPEN, *[finish(False, "It is a news clip about her.")] * 3], Judge(0.15))
    assert "Outcome not_verified" in note and "news clip about her" in note


def test_an_unsure_comparison_stays_as_it_was(monkeypatch):
    model, note, _end, ran = _look(monkeypatch, [OPEN, FOUND], Judge(0.5))
    assert "Outcome verified" in note and len(ran) == 1 and len(model.seen) == 2


def test_with_no_reply_left_for_another_try_a_clear_no_still_counts():
    async def step(name, args):
        return {"ok": True, "status": "done", "skill": "web.open", "summary": "Opened.", "verified": True, "seen": "a clip"}

    worker = job_worker.JobWorker(ScriptModel([[call("web.open"), call(job_worker.FINISH_IF_OK)]]), system="", tools=[],
                                  step=step, skills={"web.open": None}, max_steps=1)

    async def covers(begun, job, end):
        end.cover = "no"
        return False

    worker.covers = covers
    out = live.run(worker.run(VIDEO))
    assert out.outcome != "verified"


# --------------------------------------------------------------------------- 4. the first clause of a request

BARE = "I want you to write an email"
REST = "to Sam at sam@example.com, about the invoice"


@pytest.mark.parametrize("line", [BARE, "Create a presentation", "Quiero que escribas un correo", "Je veux écrire un email", "Maak een presentatie", "بدي تكتب ايميل"])
def test_a_clause_that_names_no_content(line):
    assert asked.bare(line)


@pytest.mark.parametrize("line", ["Write an email to Sam", "Make a deck about cats", "Make a five slide deck", "Save the document", "Open Teams", "Open my email",
                                  "Put this in a Word document", "What is in my calendar?", *(line for lines, _job in ORDINARY for line in lines)])
def test_a_whole_request_is_not_one(line):
    assert not asked.bare(line)


def _mail(monkeypatch, line, during):
    """``line`` is said and handed over; ``during(h)`` runs beside the hand-over. (The worker's request, how long it took.)"""
    model = ScriptModel([finish(True, "Done.")] * 4)

    async def main():
        h, _ = _brain(monkeypatch, model, {})
        await h.session.start()
        await _say(h, line)
        before = asyncio.ensure_future(during(h))
        await asyncio.sleep(0)
        began = time.monotonic()
        out = await _hand(h, line, "d1")
        took = time.monotonic() - began
        await before
        await _ended(h)
        await h.session.stop()
        assert out["started"] is True
        return took

    took = live.run(main())
    return _requests(model), took


def test_the_job_waits_for_the_rest_while_the_user_speaks(monkeypatch):
    monkeypatch.setattr(asked, "WRITTEN_S", 0.2)

    async def speaks(h):
        h.clock.t += 1
        h.backend.push(LiveEvent("activity", active=True))
        await asyncio.sleep(0.3)
        h.backend.push(LiveEvent("transcript_in", text=REST, final=True))
        h.backend.push(LiveEvent("activity", active=False))

    requests, _took = _mail(monkeypatch, BARE, speaks)
    assert len(requests) == 1 and REST in requests[0], "one job, with all of it"


async def _nothing(h):
    return None


async def _hangs_over(h):
    h.deps.detector.speaking = True  # the detector stays on for a moment after every line


@pytest.mark.parametrize("line", [BARE, "Write an email to Sam about the invoice"])
@pytest.mark.parametrize("during", [_nothing, _hangs_over])
def test_nothing_waits_when_nobody_speaks_on(monkeypatch, line, during):
    async def never(self, job):
        raise AssertionError("it waited")

    monkeypatch.setattr(asked.Asked, "_speaking_on", never, raising=False)
    requests, _took = _mail(monkeypatch, line, during)
    assert requests


def test_a_whole_request_does_not_wait_for_a_user_who_speaks_on(monkeypatch):
    async def never(self, job):
        raise AssertionError("it waited")

    async def speaks(h):
        h.clock.t += 1
        h.backend.push(LiveEvent("activity", active=True))

    monkeypatch.setattr(asked.Asked, "_speaking_on", never, raising=False)
    assert _mail(monkeypatch, "Write an email to Sam about the invoice", speaks)[0]


def test_sound_without_words_holds_it_for_a_moment_only(monkeypatch):
    monkeypatch.setattr(asked, "BARE_S", 0.2)

    async def noise(h):
        h.clock.t += 1
        h.backend.push(LiveEvent("activity", active=True))

    requests, took = _mail(monkeypatch, BARE, noise)
    assert requests and took < 1.5


@pytest.mark.parametrize("other", ["What's the weather in Amman?", "Open YouTube"])
def test_another_request_meanwhile_is_not_mixed_in(monkeypatch, other):
    works = []
    started = asked.Asked.started
    monkeypatch.setattr(asked.Asked, "started", lambda self: works.append(started(self)) or works[-1])

    async def speaks(h):
        h.clock.t += 1
        h.backend.push(LiveEvent("activity", active=True))
        await asyncio.sleep(0.2)
        h.clock.t += 6
        h.backend.push(LiveEvent("transcript_in", text=other, final=True))
        h.backend.push(LiveEvent("activity", active=False))

    requests, _took = _mail(monkeypatch, BARE, speaks)
    assert requests and not any(other[5:] in r for r in requests) and works[0].words == BARE
