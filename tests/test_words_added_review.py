"""What the review of 31 Dec 2026 found in the job that hears what is added while it runs (``test_words_added_while_a_job_runs``).

- A new request is never answered "added" when the worker did not get it.
- "Stop" while a hand-over waits for the rest of the user's words starts nothing.
- A step whose turn comes after the user said more is planned again, and the user is never asked about an old version.
- A job that ended as "not sure" is not shown as checked, and only a second clear no ends one so.
- Words the job never read are told in every ending.
- What the user says while the job runs goes to its worker, which judges whether it is about the job; no rule here drops a line.
- "Already done" is answered only for the same words, and nothing here makes a step run without the yes it needs.

Stand-ins everywhere: no model, no Office, no mail, no window."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from tests import test_live_session as live
from tests.test_asked import _ended, _hand, _requests, _say
from tests.test_live_job_brain import _brain
from tests.test_live_job_worker import ScriptModel, call
from tests.test_words_added_while_a_job_runs import (AGAIN, BARE, DECK, DO_DECK, DO_PICTURES, FOUND, INSIDE, OPEN, VIDEO, Desk, Judge,
                                                     Studio, _home, _look, reported)  # noqa: F401
from tests.test_work_goes_on import finish
from voxling.brain.evidence import CHECKED_LABEL, UNCONFIRMED_LABEL
from voxling.brain.live import asked, job_worker, tools as live_tools
from voxling.brain.live.base import LiveEvent
from voxling.skills import calendar_change, calendar_check
from voxling.skills.base import FunctionSkill, Risk, SkillResult

MAIL = "Write an email to Sam at sam@example.com about the invoice"
SPANISH = "the subject should be in Spanish"
TEXT = {"type": "string"}
SARA = "and send it to Sara too"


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
        await _say(h, SARA)
        given = []
        add = job_worker.JobWorker.add
        monkeypatch.setattr(job_worker.JobWorker, "add", lambda self, text, **kw: given.append(text) or add(self, text, **kw))
        task = asyncio.ensure_future(_hand(h, "Send it to Sara, please", "d2"))
        await asyncio.sleep(0.05)
        studio.go_on.set()
        out = await task
        await _ended(h)
        await h.session.stop()
        return out, given

    out, given = live.run(main())
    assert out["added"] is True and not given and SARA in json.dumps(model.seen[1])


def _took(line=SARA):
    desk = Desk()
    desk.say(DECK)
    desk.job()
    desk.say(line, 30.0)
    assert desk.tools.asked.rest_for(desk.work) == (line, True)
    return desk


OTHERS = ["Make a presentation about cats", "Print the presentation", "Translate the presentation into Arabic", "Add a slide about the history of robots",
          "Rename the presentation to Bots", "Delete the presentation", "Do not send it to Sara", "Send it to Dana too", "Open YouTube",
          "Take the information out of the pictures", "Send it to Sara and Dana"]


@pytest.mark.parametrize("job, same", [(SARA, True), ("Send it to Sara", True), (f"{DECK}, please", True), *((x, False) for x in OTHERS)])
def test_already_has_it_and_already_done_mean_the_same_words(job, same):
    desk = _took()
    assert desk.tools.asked.has_already(job) is same
    desk.work.state = asked.DONE
    assert desk.tools.asked.did_that(job) is same


def test_words_the_job_was_only_told_of_are_still_handed_over():
    """Its worker may have ignored them: the live model's hand-over of the very same words is no repeat."""
    desk = Desk()
    desk.say(DECK)
    desk.job()
    desk.say(INSIDE, 30.0)
    assert desk.tools.asked.rest_for(desk.work) == (INSIDE, False)
    assert not desk.tools.asked.has_already(INSIDE)
    desk.work.state = asked.DONE
    assert not desk.tools.asked.did_that(INSIDE)


class Sane(Judge):
    """Yes for the deck's own request, and for a hand-over only when it can see that the job was asked that; else no idea."""

    def __init__(self) -> None:
        super().__init__(0.97)

    async def ask(self, jpeg, context, questions):
        first = context.split("\n")[0]
        self.covers = [0.97 if DECK in first or "Sara" in first and f'"{SARA}"' in context else 0.5]
        return await super().ask(jpeg, context, questions)


async def _after_the_deck(monkeypatch, model, judge, late):
    """The deck job took SARA up and ended; then ``late`` is handed over, before its words are written out."""
    h, studio = await _deck_runs(monkeypatch, model, judge)
    await _say(h, SARA)
    studio.go_on.set()
    await reported(h)
    before = len(model.seen)
    out = await _hand(h, late, "d2")
    await _ended(h)
    await h.session.stop()
    return out, before


@pytest.mark.parametrize("late", OTHERS[:5])
def test_a_new_request_right_after_the_job_reaches_a_worker(monkeypatch, late):
    model = ScriptModel([[*DO_PICTURES, *DO_DECK], DO_DECK, *[finish(True, "ok")] * 12])
    out, before = live.run(_after_the_deck(monkeypatch, model, Sane(), late))
    assert out["started"] is True and late in json.dumps(model.seen[before:])


@pytest.mark.parametrize("judge, started", [(Sane, False), (None, True)], ids=["with the decision model", "without it, as before"])
def test_the_added_line_handed_over_late_in_other_words(monkeypatch, judge, started):
    model = ScriptModel([[*DO_PICTURES, *DO_DECK], DO_DECK, *[finish(True, "ok")] * 12])
    out, before = live.run(_after_the_deck(monkeypatch, model, judge() if judge else None, "Email the presentation to Sara"))
    assert out["started"] is started and (len(model.seen) > before) is started
    assert started or out["status"] == "already_done"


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
@pytest.mark.parametrize("line", ["Stop", "never mind", "No, cancel that", "forget it", "I changed my mind", "not now", "skip it",
                                  "hmm never mind", "I don't need it", "para", "déjalo", "mejor no", "ya no", "arrête", "laisse", "laisse tomber", "laat maar",
                                  "niet doen", "وقف", "انساه", "انسى الموضوع", "خلص بلاش"])
def test_a_stop_during_the_wait_starts_nothing(monkeypatch, line, gap):
    out, running, requests = live.run(_stopped_while_waiting(monkeypatch, line, gap))
    assert out["started"] is False and out["status"] == "called_off" and not running and not requests


def test_the_stop_tool_during_the_wait_starts_nothing(monkeypatch):
    out, running, requests = live.run(_stopped_while_waiting(monkeypatch, "", 1.0))
    assert out["started"] is False and not running and not requests


@pytest.mark.parametrize("line", ["to Sam, to cancel my appointment", "tell them to stop the music", "about the bus stop", "to Sam, never mind the invoice number",
                                  "no, to Dana", "to say that I cancel the order", "never mind, to Dana", "never mind Sam, to Dana", "cancel my appointment",
                                  "not now but tomorrow", "leave it to Dana", "para Sara", "non, à Dana", "لا، لسارة"])
def test_words_of_the_request_are_no_stop(line):
    assert not asked.calls_off(line)


@pytest.mark.parametrize("line", ["never mind, to Dana", "never mind Sam, to Dana"])
def test_a_correction_during_the_wait_is_part_of_the_request(monkeypatch, line):
    out, _running, requests = live.run(_stopped_while_waiting(monkeypatch, line, 1.0))
    assert out["started"] is True and out.get("status") != "called_off"
    assert not requests or "Dana" in requests[0]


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
        monkeypatch.setattr(asked.Asked, "rest_for", lambda self, work: ("", False))  # it comes through ``task`` alone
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


@pytest.mark.parametrize("judging", [0.45, 1.6], ids=["the job hears it before its end", "the job has ended by then"])
def test_an_addition_that_takes_too_long_to_judge_is_still_done(monkeypatch, judging):
    """The step no longer waits and runs as planned: what they added is then done to what it made, never left out."""
    monkeypatch.setattr(live_tools, "HANDED_S", 0.3)
    model = ScriptModel([[*DO_PICTURES, *DO_DECK],
                         [call("office.ppt_update", presentation="Robots.pptx", image_layout="poster")], *[finish(True, "ok")] * 6])
    judged = asked.Asked.before_job

    async def slowly(self, *args, **kw):
        await asyncio.sleep(judging)
        return await judged(self, *args, **kw)

    async def main():
        h, studio = await _deck_runs(monkeypatch, model, Sane())
        monkeypatch.setattr(asked.Asked, "before_job", slowly)
        monkeypatch.setattr(asked.Asked, "rest_for", lambda self, work: ("", False))  # it comes through ``task`` alone
        await _say(h, INSIDE)
        task = asyncio.ensure_future(_hand(h, INSIDE, "d2"))
        await asyncio.sleep(0.05)
        studio.go_on.set()
        out = await task
        await _ended(h)
        await h.session.stop()
        return out, studio

    out, studio = live.run(main())
    assert studio.names() == ["images.generate", "office.ppt_new", "office.ppt_update"]
    assert out["started"] is True and bool(out.get("added")) is (judging < 1) and INSIDE in json.dumps(model.seen[1:])


def test_a_question_that_is_not_put_never_ends_the_job_in_silence(monkeypatch):
    """A step after a skill of the same name asks for a yes, and the user has just said more."""
    ran: list = []
    line = 'do web.email {"to": "sam@example.com", "subject": "Second"}'
    model = ScriptModel([[call("web.email", to="sam@example.com", subject="First")], [call("act", lines=[line])], *[finish(True, "ok")] * 6])

    async def main():
        at, go_on = asyncio.Event(), asyncio.Event()

        async def slow(n):
            if n:
                at.set()
                await go_on.wait()

        skills = _mail_skill(ran, slow=slow)
        skills["web.email"].risk_fn = lambda a, ctx: Risk("confirm", "It sends an email.", "send") if a["subject"] == "Second" else Risk("safe")
        h, _ = _brain(monkeypatch, model, skills)
        await h.session.start()
        await _say(h, MAIL)
        await _hand(h, MAIL, "d1")
        await asyncio.wait_for(at.wait(), 3)
        await _say(h, SPANISH)
        go_on.set()
        note = await reported(h)
        last = h.session.tools.job_last
        await h.session.stop()
        return note, last

    note, last = live.run(main())
    assert "The job was stopped." not in last and "Outcome" in note
    assert SPANISH in json.dumps(model.seen[2]) and [a["subject"] for a in ran] == ["First"], "nothing ran without a yes"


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
        note = await reported(h)
        asking = tools.pending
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


@pytest.mark.parametrize("request_", ["Write emails to Sam and Dana", "Email Sam and Dana separately about the invoice", "Write an email to Sam and another one to Dana"])
def test_the_one_more_try_may_make_the_second_thing(request_):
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
    live.run(worker.run(request_))
    assert made == ["sam@example.com", "dana@example.com"]
    assert "do not make a second one beside it when one was asked for" in json.dumps(model.seen[1])


def test_a_change_to_the_event_of_this_request_goes_the_normal_way():
    """An older gym event was the one found: nothing in the request says that it may be changed."""
    line = "Create a calendar event for the gym tomorrow at 5"
    opened = {calendar_check.MADE_KEY: {"app": "google", "title": "Gym", "request": line}}
    _args, held = calendar_change.settle_action({"title": "Gym", "action": "change", "new_when": "tomorrow at 6"}, line, opened, [line])
    assert held


# --------------------------------------------------------------------------- 8. every line goes to the worker


@pytest.mark.parametrize("request_, line", [
    *((DECK, x) for x in ("Dinner is ready", "My mom is calling", "I should call the bank", "La cena está lista", "العشا جاهز", "The font should be bigger",
                          "without animations", "the text is too small", "Put the information inside the pictures", "Take the information out of the pictures",
                          "los títulos deben estar en rojo", "de titels moeten groter", "العناوين لازم تكون بالعربي")),
    *((MAIL, x) for x in ("don't send it", "cc Dana", "the invoice number is 4521", "the amount is 500 dollars", "tell him I'll call tomorrow", "it's urgent",
                          SPANISH, "y mándaselo a Sara también", "no", "no lo envíes", "لا ترسله", "ما تبعته", "ne l'envoie pas", "n'envoie rien",
                          "stuur het niet", "niet versturen", "stuur niets", "send nothing", "stop sending", "para de enviar", "arrête d'envoyer"))])
@pytest.mark.parametrize("gap", [8.0, 40.0])
def test_a_line_said_while_the_job_runs_goes_to_its_worker(request_, line, gap):
    desk = Desk()
    desk.say(request_)
    desk.job()
    desk.say(line, gap)
    assert desk.tools.asked.rest_for(desk.work) == (line, False)
    assert line not in desk.work.drafts.lines, "it settles nothing about whether the user is asked"
    assert not desk.tools.asked.newer_words(desk.work), "told once"


def test_a_line_that_may_not_be_for_the_job_is_told_so_and_a_request_is_not():
    worker = job_worker.JobWorker(ScriptModel([]), system="", tools=[], step=None, skills={})
    worker.add("Dinner is ready", asked=False)
    worker.add(SARA)
    told = worker._added(worker.unread())
    assert 'also said while you worked: "Dinner is ready"' in told and "ignore it" in told
    assert f"when this is done too): {SARA}\n" in told and "Dinner" not in worker.request and SARA in worker.request
    worker.add("Dinner is ready")  # handed over in the same words: asked for now
    told = worker._added(worker.unread())
    assert "ignore it" not in told and told.count("Dinner is ready") == 1


def test_what_the_worker_may_have_ignored_is_not_called_asked_for(monkeypatch):
    async def main():
        h, _ = _brain(monkeypatch, ScriptModel([]), {})
        await h.session.start()
        end = await h.session.final.look({"job": DECK, "request": DECK, "steps": [], "joined": [SARA, INSIDE], "heard": [INSIDE]}, DECK, [])
        await h.session.stop()
        return end

    end = live.run(main())
    assert end.asked == [DECK, SARA] and end.heard == [INSIDE]


def test_do_not_send_it_reaches_the_worker_before_the_question(monkeypatch):
    ran: list = []
    model = ScriptModel([[call("web.email", to="sam@example.com", subject="Invoice")], *[finish(True, "Nothing was sent.")] * 4])

    async def main():
        at, go_on = asyncio.Event(), asyncio.Event()

        async def slow(n):
            at.set()
            await go_on.wait()

        h, _ = _brain(monkeypatch, model, _mail_skill(ran, slow=slow))
        await h.session.start()
        await _say(h, MAIL)
        await _hand(h, MAIL, "d1")
        await asyncio.wait_for(at.wait(), 3)
        await _say(h, "don't send it")
        go_on.set()
        await _ended(h)
        cards = list(h.ev.confirms)
        await h.session.stop()
        return cards

    assert not live.run(main()) and not ran and "don't send it" in json.dumps(model.seen[1])


def test_a_remark_does_not_make_a_fine_job_not_sure(monkeypatch):
    class Reads(Judge):
        async def ask(self, jpeg, context, questions):
            self.covers = [0.02 if "Dinner" in context and "is never missing" not in context else 0.97]
            return await super().ask(jpeg, context, questions)

    judge, model = Reads(0.97), ScriptModel([[*DO_PICTURES, *DO_DECK], DO_DECK, *[finish(True, "ok")] * 6])

    async def main():
        h, studio = await _deck_runs(monkeypatch, model, judge)
        await _say(h, "Dinner is ready")
        studio.go_on.set()
        note = await reported(h)
        await h.session.stop()
        return note, studio

    note, studio = live.run(main())
    assert "Outcome verified" in note and studio.names() == ["images.generate", "office.ppt_new"]
    assert any("Dinner is ready" in c for c in judge.compared)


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


# --------------------------------------------------------------------------- what is asked, and what is taken as done


@pytest.mark.parametrize("sure, started", [(0.87, True), (0.93, False)])
def test_a_late_request_is_taken_as_done_only_on_a_clear_yes_and_by_name(monkeypatch, sure, started):
    class About(Sane):
        async def ask(self, jpeg, context, questions):
            self.sure = sure if "Email the presentation" in context.split("\n")[0] else 0.97
            self.covers = [self.sure]
            return await Judge.ask(self, jpeg, context, questions)

    model = ScriptModel([[*DO_PICTURES, *DO_DECK], DO_DECK, *[finish(True, "ok")] * 12])
    out, _before = live.run(_after_the_deck(monkeypatch, model, About(), "Email the presentation to Sara"))
    assert out["started"] is started
    assert started or '"Email the presentation to Sara"' in out["note"] and "ask again" in out["note"]


@pytest.mark.parametrize("line", ["delete it", "change it to Friday", ""])
def test_a_line_said_while_an_event_is_prepared_leaves_its_question_as_it_is(monkeypatch, line):
    """"delete it" goes to the worker. It does not make the event that was asked for one to delete, which held the step back."""
    ran: list = []
    skill = _mail_skill(ran)["web.email"]
    skill.name, skill.params = "office.calendar_event", {"type": "object", "properties": {"title": TEXT, "when": TEXT, "start": TEXT}}
    event = call("office.calendar_event", title="Gym", start="2027-01-05T17:00")
    request = "Create a calendar event for the gym on 5 January 2027 at 5 pm"
    model = ScriptModel([[event], [event], *[finish(True, "ok")] * 6])

    async def main():
        at, go_on = asyncio.Event(), asyncio.Event()

        async def ready(args, ctx):
            at.set()
            await go_on.wait()
            return args

        skill.prepare_fn = ready
        h, _ = _brain(monkeypatch, model, {"office.calendar_event": skill})
        await h.session.start()
        await _say(h, request)
        await _hand(h, request, "d1")
        await asyncio.wait_for(at.wait(), 3)
        if line:
            await _say(h, line)
        go_on.set()
        for _ in range(60):
            if h.ev.confirms:
                break
            await asyncio.sleep(0.05)
        cards = list(h.ev.confirms)
        await h.session.stop()
        return cards

    assert len(live.run(main())) == 1 and not ran, json.dumps(model.seen[1:])[-900:]
    assert line in json.dumps(model.seen[1:])


@pytest.mark.parametrize("line", ["No, the information should be beside the pictures", "the information should be under the pictures"])
def test_a_correction_of_the_layout_said_while_the_job_runs_is_kept(monkeypatch, line):
    """The worker asks for the pictures beside the text, as the user's last words say: no older wish makes it a poster."""
    beside = call("office.ppt_new", title="Robots", image_layout="beside")
    model = ScriptModel([DO_PICTURES, [beside], *[finish(True, "ok")] * 6])

    async def main():
        h, studio = await _deck_runs(monkeypatch, model, Judge(0.97))
        await _say(h, "The information should be inside the pictures")
        await _say(h, line)
        studio.go_on.set()
        note = await reported(h)
        await h.session.stop()
        return note, studio

    note, studio = live.run(main())
    assert studio.names() == ["images.generate", "office.ppt_new"] and studio.ran[1][1]["image_layout"] == "beside"
    assert "Outcome verified" in note
