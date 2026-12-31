"""An answer belongs to the work, not to one line; and a newer request is not lost behind an old job's report.

Two conversations of 23 Dec 2026, replayed through the real live session, tools, skill runner and job worker (all
fakes: no model, no Google, no window):

1. "...put each summary in a new Word document" - "Where should I save the documents?" - "On the desktop." The news
   site first wanted to check that the visitor is human, so the job ended. "I verified the access. Continue with your
   job." started it again, and Voxling asked a second time where to save.
2. "Create an event on my Gmail calendar" started a job that ended after 2.6 s: no title, no day, no time. Meanwhile
   the user said the whole thing. Voxling answered with the old job's failure, and they had to say it all again.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tests import going_on_cases as cases
from tests import test_live_session as live
from tests.test_asked import _ended, _hand, _requests, _say, _skill_call
from tests.test_live_job_brain import _brain
from tests.test_live_job_worker import ScriptModel, call
from voxling.brain.live import job_worker
from voxling.brain.live.asked import goes_on
from voxling.brain.live.base import LiveEvent
from voxling.core import save_place
from voxling.skills import web_links
from voxling.skills.base import FunctionSkill, SkillResult

REUTERS = ("go to Reuters News and then take the top six news articles, open each one in a separate tab, and then summarize "
           "each one of them and put each summary in a new Word document")
WHERE = "Where should I save the documents?"
VERIFIED = "I verified the access. Continue with your job."
GMAIL = "Okay, I want you to create an event on my Gmail calendar."
WHOLE = ("I want you to create on Gmail calendar. The same event for next Friday the 25th at 7:00 p.m. and name it "
         "dummy event.")


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))


def finish(ok: bool, summary: str) -> list:
    return [call(job_worker.FINISH, ok=ok, summary=summary)]


ANY = {"type": "object", "properties": {"path": {"type": "string"}, "folder": {"type": "string"},
                                        "title": {"type": "string"}, "when": {"type": "string"}}}


class News:
    """web.articles_to_docs as the app has it: the place first, then the page, which refuses the first ``walls`` times."""

    def __init__(self, walls: int = 1, check=None) -> None:
        self.walls, self.asked, self.saved = walls, 0, []
        self.check = check or (lambda: SkillResult(False, "Found no news stories on reuters.com.", {}, error="no stories"))

    def skills(self) -> dict:
        async def do(args, ctx):
            try:
                folder = save_place.resolve(ctx, args.get("folder") or "", kind="document", folder_only=True, mode=ctx.mode)
            except save_place.NeedPlace as exc:
                self.asked += 1
                asking = save_place.asking_result(exc.question, "web.articles_to_docs", again=exc.again)
                return SkillResult(False, asking["summary"], asking["data"], error=exc.question)
            if self.walls:
                self.walls -= 1
                return self.check()
            self.saved.append(Path(folder).name)
            return SkillResult(True, f"Made 6 documents in {folder}.", {"folder": str(folder)}, verified=True)

        return {"web.articles_to_docs": FunctionSkill("web.articles_to_docs", "Stories into documents.", ANY, do,
                                                      describe_fn=lambda a: "Stories into documents")}


DOCS = [call("web.articles_to_docs")]


async def _until_ended(h, call_id, text):
    out = await _hand(h, text, call_id)
    await _ended(h)
    return out


# --------------------------------------------------------------------------- 1. where to save


def test_the_folder_is_not_asked_for_again_after_the_site_was_unblocked(monkeypatch):
    news = News()
    model = ScriptModel([DOCS, DOCS, finish(False, "The site blocked automatic reading."),
                         DOCS, finish(True, "The six documents are on the desktop.")])

    async def main():
        h, _ = _brain(monkeypatch, model, news.skills())
        await h.session.start()
        await _say(h, REUTERS)
        await _until_ended(h, "d1", REUTERS)
        assert news.asked == 1
        await _say(h, "On the desktop.", voxling=WHERE)
        await _until_ended(h, "d2", "On the desktop")
        assert not news.saved
        await _say(h, VERIFIED, voxling="Reuters blocked automatic reading, so nothing was made.")
        assert (await _until_ended(h, "d3", "Continue the Reuters job: the user verified the access"))["started"] is True
        await h.session.stop()

    live.run(main())
    assert news.asked == 1, "the desktop was settled for this work"
    assert news.saved == ["Desktop"]
    whole = _requests(model)[-1]  # the new job knows all of it, not only "continue"
    for words in ("top six news articles", "separate tab", "new Word document", "On the desktop.", "Continue with your job"):
        assert words in whole, words


# --------------------------------------------------------------------------- 2. the lost request


class Calendar:
    def __init__(self) -> None:
        self.made: list[dict] = []

    def skills(self) -> dict:
        async def do(args, ctx):
            self.made.append(dict(args))
            return SkillResult(True, f"Made '{args.get('title')}'.", {"title": args.get("title")}, verified=True)

        return {"web.event": FunctionSkill("web.event", "Make an event.", ANY, do, describe_fn=lambda a: "Make the event")}


def test_the_whole_request_said_while_the_first_job_ended_is_done(monkeypatch):
    cal = Calendar()
    gate = asyncio.Event()

    class Model(ScriptModel):
        async def next(self, system, tools, contents):
            if len(self.seen) == 0:
                await gate.wait()  # the first job is still thinking when the user begins to speak
            return await super().next(system, tools, contents)

    model = Model([finish(False, "Please provide the event details like title, date, and time."),
                   [call("web.event", title="dummy event", when="2026-12-25 19:00")],
                   finish(True, "The dummy event is in your Gmail calendar on Friday at 7 PM.")])

    async def main():
        h, _ = _brain(monkeypatch, model, cal.skills())
        await h.session.start()
        await _say(h, GMAIL)
        assert (await _hand(h, "Create an event on the user's Gmail calendar", "d1"))["started"] is True
        h.backend.push(LiveEvent("transcript_in", text="I want you to create on Gmail"))  # still being said
        await live.until(lambda: h.session._in_line)
        gate.set()
        await asyncio.sleep(0.2)
        said = json.dumps(h.backend.texts + [str(x) for x in h.backend.tool_results], ensure_ascii=False)
        assert "Please provide" not in said, "the old failure is not told while they say the whole thing"
        h.clock.t += 5
        h.backend.push(LiveEvent("transcript_in", text=WHOLE.removeprefix("I want you to create on Gmail"), final=True))
        await live.until(lambda: cal.made)
        await _ended(h)
        # The live model wakes up and hands it over too: nothing is done twice.
        out = await _hand(h, "Create the event dummy event on Friday 25 December at 7 PM in Google Calendar", "d2")
        assert out["started"] is not True or out.get("added") is not True
        await _ended(h)

        def told() -> str:
            return json.dumps(h.backend.texts + [str(x) for x in h.backend.tool_results], ensure_ascii=False)

        await live.until(lambda: "on Friday at 7 PM" in told())  # the report comes a moment after the job's end
        said = told()
        await h.session.stop()
        return said

    said = live.run(main())
    assert len(cal.made) == 1
    assert "Please provide" not in said and "on Friday at 7 PM" in said


# --------------------------------------------------------------------------- the rule, in the five languages


@pytest.mark.parametrize("text,words,state,said", cases.SAME)
def test_a_line_that_goes_on_with_the_same_work(text, words, state, said):
    assert goes_on(text, words, state, said=said)


@pytest.mark.parametrize("text,words,state,said", cases.OTHER)
def test_a_line_that_asks_for_something_of_its_own(text, words, state, said):
    assert goes_on(text, words, state, said=said) == ""


@pytest.mark.parametrize("state,cut,said", [("new", True, "I'll take care of"), ("new", False, "Sure, I'll take care of that for you right away."),
                                            ("running", True, ""), ("running", False, "I'm working on getting those articles and creating your document.")])
@pytest.mark.parametrize("first,rest", [(first, rest) for first, halves in cases.HALVES for rest in halves])
def test_the_rest_of_a_sentence_cut_in_two(first, rest, state, cut, said):
    assert goes_on(rest, first, state, said=said, cut=cut)


@pytest.mark.parametrize("line", cases.NO_HALVES)
def test_a_line_that_only_starts_like_the_rest_of_a_sentence(line):
    first = cases.HALVES[0][0]
    assert goes_on(line, first, "running", said="I'm working on getting those articles and creating your document.") == ""


@pytest.mark.parametrize("first,rest", [(first, halves[0]) for first, halves in cases.HALVES])
@pytest.mark.parametrize("running", [False, True])
def test_the_rest_of_the_sentence_counts_for_the_request(first, rest, running):
    """Six documents on the desktop, whether the job began before the second half was heard or after it."""
    h = Host()
    h.say(first)
    if running:
        h.tools.asked.started()
    h.say(rest, "I'll take care of")
    drafts = h.tools.skills.drafts
    assert _place(drafts.save) == "Desktop"
    if not running:  # a job that runs hears it itself: test_one_each.py
        assert drafts.asked.get("documents") == 6 and drafts.request.startswith(first.casefold()[:10])


# --------------------------------------------------------------------------- lines, one after the other


class Host:
    """The live tools of a session, with only what a line needs."""

    def __init__(self, **skills) -> None:
        self.h = live.make(skills=skills, live_job_brain=True)
        self.tools = self.h.session.tools

    def say(self, text: str, voxling: str = "") -> None:
        self.h.clock.t += 30
        self.h.session._job_said = voxling
        self.tools.on_user_line(text)
        self.h.session._job_said = ""

    @property
    def save(self):
        return self.tools.skills.drafts.save

    def ask_where(self) -> None:
        self.save.asked, self.save.question = True, WHERE

    def job(self, finished: bool = False, why: str = "It did not work.") -> None:
        work = self.tools.asked.started()
        self.tools.asked.job_ended("the job", finished=finished, work=work, why=why)


def _place(save) -> str:
    places = [save.heard] if save.heard else save.places()
    return places[0].value if places else ""


def _failed_with_a_folder() -> Host:
    h = Host()
    h.say(REUTERS)
    h.job()
    h.ask_where()
    h.say("On the desktop.", WHERE)
    h.job()
    assert _place(h.save) == "Desktop"
    return h


@pytest.mark.parametrize("line", ["continue", "I passed the check", "Try again please", "Ya lo hice, continúa", "C'est fait, réessaie",
                                  "Ik heb het gedaan, ga door", "خلصت، كمل", "جرب مرة ثانية", "make it five", "in Arabic"])
def test_the_folder_and_the_counts_stay_with_the_work(line):
    h = _failed_with_a_folder()
    h.say(line, "Reuters could not be opened.")
    assert _place(h.save) == "Desktop"
    drafts = h.tools.skills.drafts
    assert drafts.asked["documents"] == (5 if "five" in line else 6) and "reuters" in drafts.request


@pytest.mark.parametrize("line,folder", [
    ("Continue, but put them in Documents", "Documents"), ("try again and save them in my Downloads folder this time", "Downloads"),
    ("Continúa, pero guárdalos en Documentos", "Documents"), ("Continue, mais enregistre-les dans Documents", "Documents"),
    ("Ga door, maar zet ze in Documenten", "Documents"), ("كمل بس احفظهم بالمستندات", "Documents"),
    ("The article is open in Downloads, continue", "Desktop")])
def test_a_folder_said_later_wins(line, folder):
    h = _failed_with_a_folder()
    h.say(line)
    assert _place(h.save) == folder


@pytest.mark.parametrize("line", [
    "Write a letter to the bank in Word", "Create a new Word document about dogs", "Now summarize this page into a Word document",
    "Continue. Now write a letter to the bank", "Escribe una carta al banco en Word", "Écris une lettre à la banque dans Word",
    "Schrijf een brief aan de bank in Word", "اكتب رسالة للبنك على الوورد", "Never mind. Make a budget in Excel"])
def test_a_new_request_never_inherits_the_folder(line):
    h = _failed_with_a_folder()
    h.say(line, "Reuters could not be opened.")
    assert _place(h.save) == "" and h.save.folder is None and not h.save.waiting
    assert "reuters" not in h.tools.skills.drafts.request


def test_a_new_request_after_finished_work_never_inherits_the_folder():
    h = _failed_with_a_folder()
    h.say("continue")
    h.job(finished=True)
    for line in ("Create a Word document about dogs", "And write a letter to the bank", "I signed in"):
        h.say(line, "The six documents are on your desktop.")
        assert _place(h.save) == "", line


def test_small_talk_and_another_job_in_between_lose_nothing():
    h = _failed_with_a_folder()
    h.say("Why did it fail?", "Reuters could not be opened.")
    assert _place(h.save) == ""  # a question is no part of the work
    h.say("What's the weather in Amman?", "It wants to check that you are human.")
    h.say("Turn up the volume")
    h.job(finished=True)  # another request, done
    h.say("Okay, I passed the check, you can continue", "The volume is at 60.")
    assert _place(h.save) == "Desktop" and "reuters" in h.tools.skills.drafts.request


def test_never_mind_drops_the_work_until_they_say_continue():
    h = _failed_with_a_folder()
    h.say("Never mind", "Reuters could not be opened.")
    h.say("in Arabic")
    assert _place(h.save) == ""
    h.say("Actually, continue with the news")
    assert _place(h.save) == "Desktop"


def test_the_work_can_go_on_for_half_an_hour_not_for_a_day():
    h = _failed_with_a_folder()
    h.h.clock.t += 1200
    h.say("continue")
    assert _place(h.save) == "Desktop"
    h.job()
    h.h.clock.t += 4000
    h.say("continue")
    assert _place(h.save) == ""


def test_the_same_once_more_keeps_the_folder_with_a_fresh_count():
    h = _failed_with_a_folder()
    h.say("continue")
    h.job(finished=True)
    before = h.tools.skills.drafts
    h.say("Do the same for the BBC", "All six are on your desktop.")
    assert _place(h.save) == "Desktop" and h.tools.skills.drafts is not before and not h.tools.skills.drafts.counted


def test_an_answer_to_voxlings_own_question_keeps_the_folder_of_the_request():
    h = Host()
    h.say("Create a Word document about cats on my desktop")
    h.say("One page is enough", "How long should it be?")
    assert _place(h.save) == "Desktop" and "cats" in h.tools.skills.drafts.request


def test_which_calendar_is_settled_for_the_work():
    from voxling.skills import events

    h = Host()
    h.say("Create an event on Friday at 7 pm called dinner")
    h.job(why="Which calendar?")
    h.say("Google Calendar", "Which calendar should I use, Outlook or Google Calendar?")
    h.job(why="Google wants the user to sign in.")
    h.say("I signed in, try again", "Please sign in to Google first.")
    assert events.named_in(h.tools.skills.drafts.request) == events.named_in("Google Calendar")


# --------------------------------------------------------------------------- jobs


def test_a_human_check_pauses_the_job_and_continue_goes_on_from_there(monkeypatch):
    page = web_links.Page("https://www.reuters.com/", "reuters.com", "Chrome")
    news = News(check=lambda: web_links.wall_result("human", page))
    model = ScriptModel([DOCS, DOCS, DOCS, finish(True, "The six documents are on the desktop.")])

    async def main():
        h, _ = _brain(monkeypatch, model, news.skills())
        await h.session.start()
        await _say(h, REUTERS)
        await _until_ended(h, "d1", REUTERS)
        await _say(h, "On the desktop.", voxling=WHERE)
        await _until_ended(h, "d2", "On the desktop")
        await live.until(lambda: any(web_links.WALLS["human"] in t and "Outcome asking" in t for t in h.backend.texts))
        await _say(h, VERIFIED, voxling="Reuters wants to check that you are human. Please do it, then say continue.")
        await _until_ended(h, "d3", "Continue the job")
        await h.session.stop()

    live.run(main())
    assert news.asked == 1 and news.saved == ["Desktop"]
    assert len(model.seen) == 4 and model.seen[-1][0] == model.seen[0][0], "one job from start to end"


def test_a_request_of_its_own_while_a_job_waits_starts_afresh(monkeypatch):
    news = News(walls=0)
    model = ScriptModel([DOCS, finish(True, "The letter is written.")])

    async def main():
        h, _ = _brain(monkeypatch, model, news.skills())
        await h.session.start()
        await _say(h, REUTERS)
        await _until_ended(h, "d1", REUTERS)
        await _say(h, "Write a letter to the bank about the fees", voxling=WHERE)
        await _until_ended(h, "d2", "Write a letter to the bank about the fees")
        await h.session.stop()

    live.run(main())
    last = _requests(model)[-1]
    assert "letter to the bank" in last and "Reuters" not in last.split("The request:")[-1]


def test_a_question_while_a_job_runs_does_not_change_where_it_saves(monkeypatch):
    gate, news = asyncio.Event(), News(walls=0)

    class Model(ScriptModel):
        async def next(self, system, tools, contents):
            if len(self.seen) == 1:
                await gate.wait()
            return await super().next(system, tools, contents)

    model = Model([[call("web.articles_to_docs")], DOCS, finish(True, "Done.")])
    news.walls = 1

    async def main():
        h, _ = _brain(monkeypatch, model, news.skills())
        await h.session.start()
        await _say(h, REUTERS + " on my desktop")
        assert (await _hand(h, REUTERS, "d1"))["started"] is True
        await live.until(lambda: news.walls == 0)
        await _say(h, "What's the weather in Amman?")
        gate.set()
        await _ended(h)
        await h.session.stop()

    live.run(main())
    assert news.asked == 0 and news.saved == ["Desktop"]


def test_a_folder_said_while_the_job_runs_is_where_it_saves(monkeypatch):
    gate, news = asyncio.Event(), News(walls=0)

    class Model(ScriptModel):
        async def next(self, system, tools, contents):
            await gate.wait()
            return await super().next(system, tools, contents)

    model = Model([DOCS, finish(True, "Done.")])

    async def main():
        h, _ = _brain(monkeypatch, model, news.skills())
        await h.session.start()
        await _say(h, REUTERS)
        assert (await _hand(h, REUTERS, "d1"))["started"] is True
        await _say(h, "and put them on the desktop")
        gate.set()
        await _ended(h)
        await h.session.stop()

    live.run(main())
    assert news.asked == 0 and news.saved == ["Desktop"]


@pytest.mark.parametrize("first,whole", [
    (GMAIL, WHOLE),
    ("Quiero que crees un evento en mi calendario de Gmail", "Crea un evento en mi calendario de Gmail el viernes 25 a las 7 de la tarde y ponle prueba"),
    ("Je veux créer un événement dans mon agenda Gmail", "Crée un événement dans mon agenda Gmail vendredi 25 à 19 heures, nomme-le essai"),
    ("Maak een afspraak in mijn Gmail-agenda", "Maak een afspraak in mijn Gmail-agenda op vrijdag 25 om 7 uur en noem het proef"),
    ("بدي تعمل موعد على تقويم جيميل", "بدي تعمل موعد على تقويم جيميل يوم الجمعة الساعة 7 المسا اسمه تجربة")])
def test_a_line_heard_before_the_job_ends_is_done_by_that_job(monkeypatch, first, whole):
    """The live model has not handed the newer line over yet when the job gives up: the job takes it itself."""
    cal, gate, asked = Calendar(), asyncio.Event(), asyncio.Event()

    class Model(ScriptModel):
        async def next(self, system, tools, contents):
            asked.set()
            if not self.seen:
                await gate.wait()
            return await super().next(system, tools, contents)

    model = Model([finish(False, "Please provide the title, date and time."), [call("web.event", title="dummy")],
                   finish(True, "It is in your calendar.")])

    async def main():
        h, _ = _brain(monkeypatch, model, cal.skills())
        await h.session.start()
        await _say(h, first)
        assert (await _hand(h, first, "d1"))["started"] is True
        await asked.wait()  # said while the worker's model writes its first reply: that one cannot know it
        await _say(h, whole)
        gate.set()
        await _ended(h)
        # The job's report is sent in a task of its own (``LiveSession.note``), a moment after the job's task ends:
        # wait for the report, not only for the job. Read right at the job's end, the texts were empty once (a full
        # run of the suite at midnight on 25 Dec 2026); one more turn of the loop in the sender is enough for that.
        # Nothing here reads the day or the time of day: "Friday the 25th" is only words for the stand-in skill.
        await live.until(lambda: any("It is in your calendar" in t for t in h.backend.texts))
        told = "\n".join(h.backend.texts)
        await h.session.stop()
        return told

    told = live.run(main())
    assert len(cal.made) == 1 and "Please provide" not in told and "It is in your calendar" in told
    assert whole.replace('"', "'")[:40] in json.dumps(model.seen[1], ensure_ascii=False)


@pytest.mark.parametrize("line", ["Okay, thanks", "What's the weather in Amman?", "Open YouTube", "Never mind"])
def test_a_line_about_something_else_does_not_keep_a_failed_job_going(monkeypatch, line):
    cal, gate = Calendar(), asyncio.Event()

    class Model(ScriptModel):
        async def next(self, system, tools, contents):
            await gate.wait()
            return await super().next(system, tools, contents)

    model = Model([finish(False, "Please provide the title, date and time.")])

    async def main():
        h, _ = _brain(monkeypatch, model, cal.skills())
        await h.session.start()
        await _say(h, GMAIL)
        await _hand(h, GMAIL, "d1")
        await _say(h, line)
        gate.set()
        await _ended(h)
        await live.until(lambda: any("Please provide" in t for t in h.backend.texts))
        await h.session.stop()

    live.run(main())
    assert len(model.seen) == 1 and not cal.made


def test_a_failed_planner_job_points_at_what_was_said_since(monkeypatch):
    """Without the job worker, the planner's job can't take the newer line up: the note says that it counts now."""
    h = Host()
    h.say(GMAIL)
    work = h.tools.asked.started()
    h.say(WHOLE)
    note = h.tools.asked.said_since(work)
    assert "dummy event" in note and "That counts now" in note and "earlier try" in note
    h.say("What's the weather?")
    assert h.tools.asked.said_since(work) == ""


def test_a_failed_step_of_the_live_models_own_goes_on_with_its_folder(monkeypatch):
    """Without a job at all: the live model called the skill itself, and it needed something from the user first."""
    news = News()

    async def main():
        h = live.make(skills=news.skills())
        await h.session.start()
        await _say(h, "Put the top six news from Reuters in Word documents on my desktop, one each")
        assert (await _skill_call(h, "s1", "web.articles_to_docs"))["ok"] is False
        await _say(h, "I logged in, try it again", voxling="Reuters wants you to sign in.")
        assert (await _skill_call(h, "s2", "web.articles_to_docs"))["ok"] is True
        await h.session.stop()

    live.run(main())
    assert news.asked == 0 and news.saved == ["Desktop"]


@pytest.mark.parametrize("job,whole", [("Check the weather in Amman", False), ("Open the six articles again", True)])
def test_a_yes_to_something_else_is_not_the_old_work(job, whole):
    h = _failed_with_a_folder()
    h.say("Yes", "Reuters could not be opened. Would you like something else instead?")
    text, instead = live.run(h.tools.asked.before_job(job))
    assert instead is None and ("whole request" in text) is whole


def test_the_next_job_gets_the_whole_request_and_how_the_try_before_ended():
    h = _failed_with_a_folder()
    h.tools.asked.works[-1].why = "Reuters showed a check."
    h.say(VERIFIED, "Reuters could not be opened.")
    text, instead = live.run(h.tools.asked.before_job("Continue the Reuters job"))
    assert instead is None
    for part in (REUTERS, f'Voxling said: "{WHERE}" They answered: "On the desktop."', "Reuters showed a check.",
                 f'Now they say: "{VERIFIED}"', "In short: Continue the Reuters job", "never ask about it again"):
        assert part in text, part


def test_steps_of_the_try_before_count_in_the_look_at_the_end():
    """Two of six were made before the job ended: with the four of the next one all six are there."""
    from voxling.skills import end_state

    class Session:
        seen = None

        async def step(self, name, args):
            return {"ok": True, "status": "done", "skill": "office.word_many", "summary": "Made 4."}

        def look_begin(self):
            return {"request": "six documents", "steps": [], "job": "x", "since": 5.0}

        async def final_look(self, begun, job, steps, *, said_done=True):
            self.seen = [x.out["summary"] for x in [*begun["steps"], *steps]]

    host = Session()
    model = ScriptModel([[call("office.word_many")], finish(True, "All six are there.")])
    worker = job_worker.JobWorker(model, system="", tools=[], step=host.step, skills={"office.word_many": None})
    worker.earlier = [end_state.Step("office.word_many", {}, {"ok": True, "summary": "Made 2."})]
    live.run(worker.run("continue"))
    assert host.seen == ["Made 2.", "Made 4."]
    assert [x.out["summary"] for x in worker.steps_so_far()] == ["Made 2.", "Made 4."]


@pytest.mark.parametrize("line,one", [(WHOLE, True), ("I passed the check, continue", True), ("and also zip the documents", False)])
def test_more_words_for_the_running_job_are_not_called_a_second_thing(monkeypatch, line, one):
    """23 Dec 2026, trial with Gemini: told "it does this too", the voice spoke of two events where one was made."""
    gate = asyncio.Event()

    class Model(ScriptModel):
        async def next(self, system, tools, contents):
            await gate.wait()
            return await super().next(system, tools, contents)

    async def main():
        h, _ = _brain(monkeypatch, Model([finish(True, "Done."), finish(True, "Done.")]), Calendar().skills())
        await h.session.start()
        await _say(h, GMAIL)
        await _hand(h, GMAIL, "d1")
        await _say(h, line)
        out = await _hand(h, line, "d2")
        gate.set()
        await _ended(h)
        await h.session.stop()
        return out

    out = live.run(main())
    assert out["added"] is True and ("one and the same request" in out["note"]) is one and ("does this too" in out["note"]) is not one


@pytest.mark.parametrize("line,folder", [
    ("Put them on the desktop instead", "Desktop"), ("guárdalos en Documentos", "Documents"),
    ("enregistre-les dans Téléchargements", "Downloads"), ("zet ze op het bureaublad", "Desktop"), ("احفظهم بالتنزيلات", "Downloads"),
    ("The article is open in Downloads", ""), ("it is on my desktop already", ""), ("ya está en el escritorio", ""), ("continue", "")])
def test_a_place_to_save_said_later_and_a_place_where_something_is(line, folder):
    place = save_place.later_place(line)
    assert (place.value if place else "") == folder


@pytest.mark.parametrize("line,count", [("make it five", 5), ("hazlo con cuatro", 4), ("maak er vijf van", 5), ("خليهم خمسة", 5),
                                        ("try again at 5", 6), ("continue", 6)])
def test_a_new_number_changes_how_many(line, count):
    from voxling.skills.runner import DraftTracker

    assert DraftTracker(REUTERS).goes_on(line).asked["documents"] == count


@pytest.mark.parametrize("wall", [True, False])
def test_words_from_before_a_human_check_do_not_answer_it(wall):
    """23 Dec 2026, trial with Gemini: the live model handed "save them on the desktop" over twice, the second time while
    the step ran that met the check. The question was dropped and the job ended as failed."""
    page = web_links.Page("https://www.reuters.com/", "reuters.com", "Chrome")
    question = web_links.WALLS["human"] if wall else WHERE
    asking = {"ok": False, "status": "asking", "skill": "web.articles_to_docs", "summary": question, "data": {
        **(web_links.wall_result("human", page).data if wall else {"needs_place": True}), "question": question}}
    steps = []

    async def step(name, args):
        steps.append(name)
        if len(steps) == 1:
            assert worker.add("Save the documents on the desktop")
            return asking
        return {"ok": True, "status": "done", "skill": "web.articles_to_docs", "summary": "Made 6 documents."}

    model = ScriptModel([DOCS, DOCS, finish(True, "Done.")])
    worker = job_worker.JobWorker(model, system="", tools=[], step=step, skills={"web.articles_to_docs": None})
    out = live.run(worker.run("the news"))
    if not wall:
        assert out.state == "done" and len(steps) == 2  # the place was said already: nothing is asked
        return
    assert out.state == "asking" and out.summary == question and len(steps) == 1 and worker.paused
    out = live.run(worker.resume("I verified the access. Continue with your job."))
    assert out.state == "done" and len(steps) == 2
    told = json.dumps(model.seen[1], ensure_ascii=False)
    assert "I verified the access" in told and "Save the documents on the desktop" in told, "what was added is not lost"
