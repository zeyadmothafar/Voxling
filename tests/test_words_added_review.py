"""What the review of 31 Dec 2026 found in the job that hears what is added while it runs (``test_words_added_while_a_job_runs``).

- A new request is never answered "added" when the worker did not get it.
- "Stop" while a hand-over waits for the rest of the user's words starts nothing.
- A step whose turn comes after the user said more is planned again, and the user is never asked about an old version.
- A job that ended as "not sure" is not shown as checked, and only a second clear no ends one so.
- Words the job never read are told in every ending.
- A remark, or a request for something else, does not join the job.

Stand-ins everywhere: no model, no Office, no mail, no window."""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime

import pytest

from tests import test_live_session as live
from tests.test_asked import _ended, _hand, _requests, _say
from tests.test_live_job_brain import _brain
from tests.test_live_job_worker import ScriptModel, call
from tests.test_words_added_while_a_job_runs import (AGAIN, BARE, DECK, DO_DECK, DO_PICTURES, FOUND, INSIDE, OPEN, VIDEO, Desk, Judge,
                                                     Studio, _home, _look, reported)  # noqa: F401
from tests.test_work_goes_on import finish
from voxling.brain.evidence import CHECKED_LABEL, UNCONFIRMED_LABEL
from voxling.brain.live import asked, job_worker
from voxling.brain.live.base import LiveEvent
from voxling.skills import calendar_check
from voxling.skills.base import FunctionSkill, Risk, SkillResult

MAIL = "Write an email to Sam at sam@example.com about the invoice"
SPANISH = "the subject should be in Spanish"
TEXT = {"type": "string"}


async def _deck_runs(monkeypatch, model, judge=None):
    """A conversation whose deck job is making its pictures now."""
    studio = Studio()
    h, _ = _brain(monkeypatch, model, studio.skills())
    if judge is not None:
        h.deps.decider = lambda: judge
    await h.session.start()
    await _say(h, DECK)
    await _hand(h, DECK, "d1")
    await asyncio.wait_for(studio.drawing.wait(), 3)
    return h, studio


# --------------------------------------------------------------------------- 1. a new request is never dropped


@pytest.mark.parametrize("before", [INSIDE, "Dinner is ready"])
@pytest.mark.parametrize("new", ["Open YouTube", "Email the presentation to Sam", "Make a Word document about cats"])
def test_a_request_handed_over_before_it_is_written_out_is_not_called_added_and_dropped(monkeypatch, before, new):
    model = ScriptModel([[*DO_PICTURES, *DO_DECK], *[finish(True, "ok")] * 8])

    async def main():
        h, studio = await _deck_runs(monkeypatch, model)
        await _say(h, before)
        task = asyncio.ensure_future(_hand(h, new, "d2"))  # its transcript comes later
        await asyncio.sleep(0.05)
        studio.go_on.set()
        out = await task
        await _say(h, new)
        await _ended(h)
        await h.session.stop()
        return out

    out = live.run(main())
    assert new in json.dumps(model.seen) if out.get("added") or out.get("started") else out["status"] == "asking"


def test_the_line_the_job_took_up_itself_is_not_given_to_it_a_second_time(monkeypatch):
    model = ScriptModel([[*DO_PICTURES, *DO_DECK], DO_DECK, *[finish(True, "ok")] * 4])

    async def main():
        h, studio = await _deck_runs(monkeypatch, model)
        await _say(h, INSIDE)
        given = []
        add = job_worker.JobWorker.add
        monkeypatch.setattr(job_worker.JobWorker, "add", lambda self, text: given.append(text) or add(self, text))
        task = asyncio.ensure_future(_hand(h, "The information should be inside the pictures", "d2"))
        await asyncio.sleep(0.05)
        studio.go_on.set()
        out = await task
        await _ended(h)
        await h.session.stop()
        return out, given

    out, given = live.run(main())
    assert out["added"] is True and not given and INSIDE in json.dumps(model.seen[1])


@pytest.mark.parametrize("job, same", [
    (INSIDE, True), ("Put the information inside the pictures", True), ("The information inside the pictures themselves", True),
    ("Open YouTube", False), ("Email the presentation to Sam", False), ("Make a Word document about cats", False),
    ("The information should be inside the pictures and email it to Sam", False), ("Put the information on the last slide", False)])
def test_the_job_has_it_already_only_when_it_is_those_words(job, same):
    desk = Desk()
    desk.say(DECK)
    desk.job()
    desk.say(INSIDE, 30.0)
    assert desk.tools.asked.rest_for(desk.work) == INSIDE
    assert desk.tools.asked.has_already(job) is same


@pytest.mark.parametrize("job, did", [(INSIDE, True), ("Make the robots presentation with the information inside the pictures", True),
                                      ("Open YouTube", False), ("Turn the volume up", False), ("Set a timer for ten minutes", False),
                                      ("Make a Word document about cats", False)])
def test_a_new_request_after_the_job_ended_is_not_called_done_already(job, did):
    desk = Desk()
    desk.say(DECK)
    desk.job()
    desk.say(INSIDE, 30.0)
    assert desk.tools.asked.rest_for(desk.work) == INSIDE
    desk.work.state = asked.DONE
    assert desk.tools.asked.did_that(job) is did


# --------------------------------------------------------------------------- 2. "stop" while a hand-over waits


async def _stopped_while_waiting(monkeypatch, line, gap):
    model = ScriptModel([finish(True, "Done.")] * 4)
    h, _ = _brain(monkeypatch, model, {})
    await h.session.start()
    await _say(h, BARE)
    h.clock.t += 1
    h.backend.push(LiveEvent("activity", active=True))
    await asyncio.sleep(0.02)
    task = asyncio.ensure_future(_hand(h, BARE, "d1"))
    await live.until(lambda: h.session.tools.asked.listening)
    h.clock.t += gap
    if line:
        h.backend.push(LiveEvent("transcript_in", text=line, final=True))
        h.backend.push(LiveEvent("activity", active=False))
    else:
        assert (await live.call_tool(h, "task", call_id="s1", op="stop"))["stopped"] is True
    out = await task
    running = h.session.tools.job_running
    await h.session.stop()
    return out, running, _requests(model)


@pytest.mark.parametrize("gap", [1.0, 8.0], ids=["in the same breath", "later"])
@pytest.mark.parametrize("line", ["Stop", "never mind", "No, cancel that", "forget it", "cancel the email", "para", "no, cancélalo", "déjalo", "arrête",
                                  "non, annule", "laisse tomber", "stop maar", "laat maar", "وقف", "لا، الغي", "خلص بلاش"])
def test_a_stop_during_the_wait_starts_nothing(monkeypatch, line, gap):
    out, running, requests = live.run(_stopped_while_waiting(monkeypatch, line, gap))
    assert out["started"] is False and out["status"] == "called_off" and not running and not requests


def test_the_stop_tool_during_the_wait_starts_nothing(monkeypatch):
    out, running, requests = live.run(_stopped_while_waiting(monkeypatch, "", 1.0))
    assert out["started"] is False and not running and not requests


@pytest.mark.parametrize("line", ["to Sam, to cancel my appointment", "tell them to stop the music", "about the bus stop", "to Sam, never mind the invoice number",
                                  "no, to Dana", "to say that I cancel the order"])
def test_words_of_the_request_are_no_stop(line):
    assert not asked.calls_off(line, BARE)


# --------------------------------------------------------------------------- 3. a step whose turn comes later


def test_a_step_waits_for_an_addition_that_is_still_being_looked_at(monkeypatch):
    """The pictures end while the added words are judged: the deck is not built as first planned."""
    model = ScriptModel([[*DO_PICTURES, *DO_DECK], [call("office.ppt_new", title="Robots", image_layout="poster"), call(job_worker.FINISH_IF_OK)],
                         *[finish(True, "ok")] * 4])
    judged = asked.Asked.before_job

    async def slowly(self, *args, **kw):
        await asyncio.sleep(0.2)
        return await judged(self, *args, **kw)

    async def main():
        h, studio = await _deck_runs(monkeypatch, model, Judge(0.97))
        monkeypatch.setattr(asked.Asked, "before_job", slowly)
        monkeypatch.setattr(asked.Asked, "rest_for", lambda self, work: "")  # it comes through ``task`` alone
        await _say(h, INSIDE)
        task = asyncio.ensure_future(_hand(h, INSIDE, "d2"))
        await asyncio.sleep(0.05)
        studio.go_on.set()
        out = await task
        await _ended(h)
        await h.session.stop()
        return out, studio

    out, studio = live.run(main())
    assert out["added"] is True and studio.names() == ["images.generate", "office.ppt_new"]
    assert studio.ran[1][1]["image_layout"] == "poster"


def test_a_step_that_waited_for_its_turn_is_not_run_as_it_was_planned(monkeypatch):
    model = ScriptModel([[*DO_PICTURES, *DO_DECK], [call("office.ppt_new", title="Robots", image_layout="poster"), call(job_worker.FINISH_IF_OK)],
                         *[finish(True, "ok")] * 4])

    async def main():
        h, studio = await _deck_runs(monkeypatch, model, Judge(0.97))
        tools, worker = h.session.tools, h.session.tools._job_worker
        locked, waits = tools._locked, []

        async def after_more(run, *, fresh):
            if job_worker.IN_WORKER.get() and not waits:
                waits.append(1)
                worker.add(INSIDE)  # said while the step waited for the tools
            return await locked(run, fresh=fresh)

        monkeypatch.setattr(tools, "_locked", after_more)
        studio.go_on.set()
        await _ended(h)
        steps = [x.name for x in h.session.final.steps]
        await h.session.stop()
        return studio, steps, waits

    studio, steps, waits = live.run(main())
    assert waits and [a.get("image_layout") for n, a in studio.ran if n == "office.ppt_new"] == ["poster"]
    assert steps.count("office.ppt_new") == 1, "a step that did not run is no failed step of the request"


def test_a_bare_request_that_waits_does_not_hold_the_running_job(monkeypatch):
    model = ScriptModel([[*DO_PICTURES, *DO_DECK], *[finish(True, "ok")] * 8])

    async def main():
        h, studio = await _deck_runs(monkeypatch, model, Judge(0.97))
        await _say(h, BARE)
        h.clock.t += 1
        h.backend.push(LiveEvent("activity", active=True))
        await asyncio.sleep(0.02)
        task = asyncio.ensure_future(_hand(h, BARE, "d2"))
        await live.until(lambda: h.session.tools.asked.listening)
        began = time.monotonic()
        studio.go_on.set()
        await live.until(lambda: "office.ppt_new" in studio.names())
        took, still = time.monotonic() - began, h.session.tools.asked.listening
        h.backend.push(LiveEvent("activity", active=False))
        await task
        await h.session.stop()
        return took, still

    took, still = live.run(main())
    assert still and took < 1.0


# --------------------------------------------------------------------------- 4. "not sure" stays so


class Words:
    """The decision model after a turn: the voice said that it is done."""

    def __init__(self, **yes: float) -> None:
        self.yes = yes

    async def ask(self, jpeg, context, questions):
        from voxling.brain.decide import Answer

        return {q.key: Answer("yes_no", yes=(y := self.yes.get(q.key, 0.95)), confidence=max(y, 1 - y)) for q in questions}


@pytest.mark.parametrize("doubts", [0.05, 0.95])
@pytest.mark.parametrize("sure", [False, True])
def test_a_job_that_ended_as_not_sure_is_never_shown_as_checked(monkeypatch, sure, doubts):
    ran: list = []

    async def do(args, ctx):
        ran.append(args)
        return SkillResult(True, "Opened the video.", data={"title": "News clip", "url": "https://video.example.com/1"}, verified=True,
                           seen="the video News clip is open")

    skill = FunctionSkill("web.open", "Open a video.", {"type": "object", "properties": {"query": TEXT}}, do, describe_fn=lambda a: "Open a video")

    async def main():
        h, _ = _brain(monkeypatch, ScriptModel([OPEN, *[FOUND] * 6]), {"web.open": skill})
        h.deps.decider = lambda: Judge(0.97 if sure else 0.1)
        await h.session.start()
        await _say(h, VIDEO)
        await _hand(h, VIDEO, "d1")
        await reported(h)
        states: list = []
        h.deps.events.state = lambda state, label="": states.append((state, label))
        s, told = h.session, len(h.backend.texts)
        assert s.final.end.doubted is not sure
        steps = ["skill web.open: ok, verified."]
        await s._judge_with(Words(unfinished=0.05, claims_done=0.95, doubted=doubts), s._job_request, steps, "I opened it.", "It is done.", 1, s._progress)
        texts = h.backend.texts[told:]
        await h.session.stop()
        return states, texts

    states, texts = live.run(main())
    labels = [label for _state, label in states]
    assert (CHECKED_LABEL in labels) is sure and (UNCONFIRMED_LABEL in labels) is not sure
    assert sure or not texts, "the voice is not told that nothing is left to doubt"


# --------------------------------------------------------------------------- 6. words the job never read


def _mail_skill(ran: list, *, asks: bool = True, slow=None):
    async def do(args, ctx):
        ran.append(dict(args))
        return SkillResult(True, "The email is written.", data={"subject": args.get("subject"), "to": args.get("to")}, verified=True, seen="the email is there")

    async def ready(args, ctx):
        if slow is not None:
            await slow(len(ran))
        return args

    return {"web.email": FunctionSkill("web.email", "An email.", {"type": "object", "properties": {"to": TEXT, "subject": TEXT, "edit": {"type": "boolean"}}}, do,
                                       describe_fn=lambda a: f"Send the email \"{a.get('subject')}\"",
                                       risk_fn=(lambda a, ctx: Risk("confirm", "It sends an email.", "send")) if asks else None, prepare_fn=ready)}


@pytest.mark.parametrize("when", ["before the question", "as the question goes up"])
def test_a_question_is_put_only_with_what_the_user_added_in_it(monkeypatch, when):
    ran: list = []
    model = ScriptModel([[call("web.email", to="sam@example.com", subject="Invoice")], [call("web.email", to="sam@example.com", subject="Factura")],
                         *[finish(True, "ok")] * 4])

    async def main():
        at, go_on = asyncio.Event(), asyncio.Event()

        async def slow(n):
            if not at.is_set():
                at.set()
                await go_on.wait()

        h, _ = _brain(monkeypatch, model, _mail_skill(ran, slow=slow))
        await h.session.start()
        await _say(h, MAIL)
        await _hand(h, MAIL, "d1")
        await asyncio.wait_for(at.wait(), 3)
        tools = h.session.tools
        if when.startswith("before"):
            await _say(h, SPANISH)
            assert tools._job_worker.unread() == [SPANISH]
        else:  # between the question and the end of the step that asks it
            back, said = job_worker.JobWorker._taken_back, []

            async def said_then(worker, result):
                if not said:
                    said.append(1)
                    worker.add(SPANISH)
                return await back(worker, result)

            monkeypatch.setattr(job_worker.JobWorker, "_taken_back", said_then)
        go_on.set()
        await _ended(h)
        asking = tools.pending
        note = h.backend.texts[-1]
        assert not ran and asking is not None and not asking.decision.done()
        tools._decide(asking, True, "click")
        await live.until(lambda: ran)
        await h.session.stop()
        return asking, note, [str(c) for c in h.ev.confirms]

    asking, note, cards = live.run(main())
    if when.startswith("before"):
        assert len(cards) == 1 and "Factura" in cards[0], "the old version never came up on the screen"
    assert "Factura" in asking.what and [a["subject"] for a in ran] == ["Factura"], "one question, one email, with their words in it"
    assert SPANISH in json.dumps(model.seen[1]) and "Not run yet" in json.dumps(model.seen[1])
    assert "nothing of it was done" not in note


def test_a_question_in_the_middle_of_a_step_is_not_put_over_unread_words(monkeypatch):
    """The step has done something by then: it is told that nobody was asked, and what it did is kept."""
    from voxling.skills import runner

    got: list = []
    model = ScriptModel([[call("web.email", to="sam@example.com", subject="Invoice")], *[finish(True, "ok")] * 6])

    async def main():
        at, go_on = asyncio.Event(), asyncio.Event()

        async def do(args, ctx):
            at.set()
            await go_on.wait()
            got.append(await runner.ASK.get()("Tell Dana too", "She gets it as well.", None))
            return SkillResult(True, "The email is written.", data={"subject": "Invoice"}, verified=True, seen="the email is there")

        registry = {"web.email": FunctionSkill("web.email", "An email.", {"type": "object", "properties": {"to": TEXT, "subject": TEXT}}, do,
                                               describe_fn=lambda a: "Write the email")}
        h, _ = _brain(monkeypatch, model, registry)
        await h.session.start()
        await _say(h, MAIL)
        await _hand(h, MAIL, "d1")
        await asyncio.wait_for(at.wait(), 3)
        await _say(h, SPANISH)
        go_on.set()
        await _ended(h)
        cards = list(h.ev.confirms)
        await h.session.stop()
        return cards

    cards = live.run(main())
    told = json.dumps(model.seen[1])
    assert got == [False] and not cards
    assert SPANISH in told and "has refused nothing" in told and "Not run yet" not in told


def _runs_out(kind: str):
    """A worker whose job ends while words wait: its steps ran out, its model went away, or its question could not be taken back."""
    worker = None

    async def step(name, args):
        worker.add(SPANISH)
        if kind == "waiting":
            return {"ok": False, "needs_confirmation": {"id": "c1", "what": "Send the email", "why": "it sends"}}
        return {"ok": True, "status": "done", "summary": "ok"}

    class Gone(ScriptModel):
        async def next(self, system, tools, contents):
            if self.seen:
                raise job_worker.WorkerError("it went away")
            return await super().next(system, tools, contents)

    model = (Gone if kind == "error" else ScriptModel)([[call("web.email", subject="Invoice")]])
    worker = job_worker.JobWorker(model, system="", tools=[], step=step, skills={"web.email": None}, max_steps=1 if kind == "steps" else 9)
    return live.run(worker.run(MAIL))


@pytest.mark.parametrize("kind, state", [("steps", "failed"), ("error", "failed"), ("waiting", "waiting")])
def test_words_the_job_ended_without_reading_are_told(kind, state):
    out = _runs_out(kind)
    note = job_worker.job_note(out)
    assert out.state == state and out.unread == [SPANISH] and SPANISH in note and "nothing of it was done" in note


# --------------------------------------------------------------------------- 7. fine jobs end as they did


@pytest.mark.parametrize("second", [0.6, 0.84, 0.3])
def test_an_unsure_second_look_ends_as_an_unsure_look_always_did(monkeypatch, second):
    _model, note, _end, ran = _look(monkeypatch, [OPEN, AGAIN, *[FOUND] * 6], Judge(0.1, 0.1, second))
    assert len(ran) == 2 and "Outcome verified" in note


def test_a_second_look_that_nobody_answers_changes_nothing(monkeypatch):
    class Leaves(Judge):
        async def ask(self, jpeg, context, questions):
            if any(q.key == "covers" for q in questions) and len(self.compared) >= 2:
                self.compared.append(context)
                return None
            return await super().ask(jpeg, context, questions)

    judge = Leaves(0.1)
    _model, note, _end, _ran = _look(monkeypatch, [OPEN, AGAIN, *[FOUND] * 6], judge)
    assert len(judge.compared) > 2 and "Outcome verified" in note


def test_an_answer_that_is_to_be_spoken_is_not_missing_among_the_things(monkeypatch):
    """"... and tell me how many PDFs I have": the first comparison says no for want of the number, and is asked again with that said."""
    class Strict(Judge):
        async def ask(self, jpeg, context, questions):
            self.covers = [0.5 if "not listed" in context else 0.05]
            return await super().ask(jpeg, context, questions)

    judge = Strict(0.05)
    model, note, _end, ran = _look(monkeypatch, [OPEN, *[FOUND] * 6], judge)
    assert "Outcome verified" in note and len(ran) == 1 and len(model.seen) == 2
    assert any("not listed" in c for c in judge.compared) and "it is not what the user asked for" not in json.dumps(model.seen)


@pytest.mark.parametrize("skill, first, second, change", [
    ("web.email", {"to": "sam@example.com", "subject": "Hello"}, {"to": "sam@example.com", "subject": "Invoice"}, {"edit": True}),
    ("office.calendar_event", {"title": "Gym", "when": "tomorrow at 5"}, {"title": "Gym", "when": "tomorrow at 17:00"}, {"action": "change"})])
def test_the_one_more_try_makes_no_second_draft_or_event(monkeypatch, skill, first, second, change):
    ran: list = []

    async def do(args, ctx):
        ran.append(dict(args))
        if skill == "office.calendar_event":
            calendar_check.remember(ctx, "google", args["title"], datetime(2027, 1, 1, 17))
        return SkillResult(True, "It is there.", data={"title": args.get("subject") or args.get("title")}, verified=True, seen="it is there")

    props = {k: TEXT for k in ("to", "subject", "title", "when", "action")} | {"edit": {"type": "boolean"}}
    registry = {skill: FunctionSkill(skill, "One.", {"type": "object", "properties": props}, do, describe_fn=lambda a: "One")}
    line = MAIL if skill == "web.email" else "Create a calendar event for the gym tomorrow at 5"
    model = ScriptModel([[call(skill, **first), call(job_worker.FINISH_IF_OK)], [call(skill, **second)], [call(skill, **second, **change)],
                         *[finish(True, "ok")] * 6])

    async def main():
        h, _ = _brain(monkeypatch, model, registry)
        h.deps.decider = lambda: Judge(0.1, 0.1, 0.95)
        await h.session.start()
        await _say(h, line)
        await _hand(h, line, "d1")
        await _ended(h)
        await h.session.stop()

    live.run(main())
    told = json.dumps(model.seen[1])
    assert "Change what is there; never make a second one" in told
    assert len(ran) == 2 and all(ran[1].get(k) == v for k, v in change.items()), "the second one was changed, not made"
    assert "Not run: this request has its" in json.dumps(model.seen[2])


def test_a_request_for_two_drafts_still_gets_its_second():
    made: list = []

    async def step(name, args):
        made.append(args["args"]["to"])
        return {"ok": True, "status": "done", "skill": "web.email", "summary": "Written.", "verified": True, "seen": "a draft"}

    model = ScriptModel([[call("web.email", to="sam@example.com"), call(job_worker.FINISH_IF_OK)], [call("web.email", to="dana@example.com")],
                         *[finish(True, "ok")] * 4])
    worker = job_worker.JobWorker(model, system="", tools=[], step=step, skills={"web.email": None})
    said = ["no", "no"]

    async def covers(begun, job, end):
        end.cover = said.pop(0) if said else "yes"
        return end.cover == "yes"

    worker.covers = covers
    live.run(worker.run("Write emails to Sam and Dana"))
    assert made == ["sam@example.com", "dana@example.com"]


# --------------------------------------------------------------------------- 8. what does not join the job


@pytest.mark.parametrize("line", [
    "Dinner is ready", "My mom is calling", "I'll be there in a minute", "Set an alarm for the presentation tomorrow",
    "Put the picture of my cat as my wallpaper", "Add a picture to my Instagram post", "The baby is crying", "My picture is on the fridge",
    "I should call the bank", "Add a slide to my other presentation", "Take a screenshot", "La cena está lista", "Mi madre está llamando",
    "Le dîner est prêt", "Ma mère appelle", "Het eten is klaar", "Mijn moeder belt", "العشا جاهز", "امي عم تتصل", "حط صورة قطتي خلفية للشاشة"])
@pytest.mark.parametrize("gap", [8.0, 40.0])
def test_a_remark_or_a_request_for_something_else_does_not_join_the_job(line, gap):
    desk = Desk()
    desk.say(DECK)
    desk.job()
    desk.say(line, gap)
    assert desk.tools.asked.rest_for(desk.work) == ""


@pytest.mark.parametrize("request_, line", [
    (DECK, "The font should be bigger"), (DECK, "without animations"), (DECK, "the text is too small"), (DECK, "each slide needs a title"),
    (DECK, "The last slide should say thank you"), (DECK, "make it blue"), (DECK, "los títulos deben estar en rojo"), (DECK, "les titres doivent être en rouge"),
    (DECK, "de titels moeten groter"), (DECK, "العناوين لازم تكون بالعربي"), (MAIL, SPANISH), (MAIL, "tell them it is late"), (MAIL, "make it short"),
    ("Create a calendar event tomorrow at 5 called gym", "make it at 6")])
def test_a_line_about_the_work_still_joins_it(request_, line):
    desk = Desk()
    desk.say(request_)
    desk.job()
    desk.say(line, 40.0)
    assert desk.tools.asked.rest_for(desk.work) == line


# --------------------------------------------------------------------------- parts that no test needed


def test_the_look_at_the_end_counts_the_voices_own_steps_after_a_line_that_joined(monkeypatch):
    """The session's request is the added line by then: what the live model did itself for the request still belongs to the job."""
    from voxling.skills import end_state

    async def main():
        h, _ = _brain(monkeypatch, ScriptModel([]), {})
        await h.session.start()
        final, read = h.session.final, []

        async def _read(steps, request, also, since):
            read.append([x.name for x in steps])

        monkeypatch.setattr(final, "_read", _read)
        final.steps = [end_state.Step("web.open", {}, {"ok": True}, "")]
        for joined, now in (([INSIDE], INSIDE), ([], INSIDE), ([], DECK)):
            h.session._job_request = now
            await final.look({"job": DECK, "request": DECK, "steps": [], "joined": joined}, DECK, [])
        await h.session.stop()
        return read

    assert live.run(main()) == [["web.open"], [], ["web.open"]]


def test_a_long_request_is_compared_with_what_was_said_last(monkeypatch):
    long = f"{VIDEO}, {'and please look carefully at every result ' * 60}".strip()
    last = "it must be the one with Dana Reed"

    async def main():
        h, _ = _brain(monkeypatch, ScriptModel([]), {})
        judge = Judge(0.95)
        h.deps.decider = lambda: judge
        await h.session.start()
        from voxling.skills import end_state

        end = end_state.EndState(there=["the video News clip is open"])
        await h.session.final.covers(f"{long}\n{last}", end)
        await h.session.stop()
        return judge.compared

    compared, = live.run(main())
    assert last in compared and VIDEO in compared and len(compared) < 2400
