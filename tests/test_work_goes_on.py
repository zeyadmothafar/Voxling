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

from tests import test_live_session as live
from tests.test_asked import _ended, _hand, _requests, _say
from tests.test_live_job_brain import _brain
from tests.test_live_job_worker import ScriptModel, call
from voxling.brain.live import job_worker
from voxling.brain.live.base import LiveEvent
from voxling.core import save_place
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

    def __init__(self, walls: int = 1) -> None:
        self.walls, self.asked, self.saved = walls, 0, []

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
                return SkillResult(False, "Found no news stories on reuters.com.", {}, error="no stories")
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
        said = json.dumps(h.backend.texts + [str(x) for x in h.backend.tool_results], ensure_ascii=False)
        await h.session.stop()
        return said

    said = live.run(main())
    assert len(cal.made) == 1
    assert "Please provide" not in said and "on Friday at 7 PM" in said
