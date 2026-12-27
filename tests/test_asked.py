"""Only what was asked (``brain/live/asked.py``): two conversations of 22 Dec 2026 replayed, and the ordinary requests
that must start exactly as before.

1. Asked only what it thought of Bitcoin's future, the live model handed the job worker an older conversation's
   request: six news articles were opened and read.
2. Told to suggest a news site first, it picked one by itself and did the whole job.

All fakes: no model, no Google, no window.
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from tests import test_live_session as live
from tests.asked_cases import (CHOICES, COIN, NEWS_NO_SITE, NEWS_WITH_SITE, NO_CHOICE, NOT_ASKED, ORDINARY, STORIES,
                               UNCLEAR)
from tests.test_live_job_brain import _brain
from tests.test_live_job_worker import ScriptModel, _skill, call
from voxling.brain import memory
from voxling.brain.decide import Answer
from voxling.brain.live import asked, job_worker
from voxling.brain.live.asked import ANSWER, RUN, UNSURE, Line, judge
from voxling.brain.live.base import LiveEvent
from voxling.brain.live.prompt import spoken_language
from voxling.core.config import runs_dir
from voxling.core.types import WindowInfo
from voxling.skills.base import SkillResult

SUGGEST = CHOICES[0]


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))


def _done(summary="Done.") -> list:
    return [call(job_worker.FINISH, ok=True, summary=summary)]


def _lines(said: list[str], used=True) -> list[Line]:
    return [Line(text, i * 60.0, "", used and i < len(said) - 1) for i, text in enumerate(said)]


class Decides:
    """A decision model with one answer (``None``: it fails)."""

    name = "fake"

    def __init__(self, yes: float | None, delay: float = 0.0) -> None:
        self.yes, self.delay, self.asked = yes, delay, []

    async def ask(self, jpeg, context, questions):
        assert jpeg is None  # words only: the screen is not sent for this
        self.asked.append(context)
        await asyncio.sleep(self.delay)
        if self.yes is None:
            raise RuntimeError("no answer")
        return {q.key: Answer("yes_no", yes=self.yes, confidence=max(self.yes, 1 - self.yes)) for q in questions}


async def _say(h, text, voxling=""):
    """Voxling says ``voxling`` (its last words), then the user says ``text``, a while later."""
    if voxling:
        h.backend.push(LiveEvent("transcript_out", text=voxling))
        h.backend.push(LiveEvent("transcript_out", text="", final=True))
        await live.until(lambda: voxling in h.session._job_said)
    h.clock.t += 30
    n = h.session.tools.asked.heard_n
    h.backend.push(LiveEvent("transcript_in", text=text, final=True))
    await live.until(lambda: h.session.tools.asked.heard_n > n)


async def _skill_call(h, call_id, name, **args):
    """The live model's own ``skill`` call (its argument is called name too)."""
    h.backend.push(LiveEvent("tool_call", call_id=call_id, name="skill", args={"name": name, "args": args}))
    await live.until(lambda: h.backend.result(call_id) is not None)
    return h.backend.result(call_id)


async def _hand(h, text, call_id):
    return await live.call_tool(h, "task", call_id=call_id, op="delegate", text=text)


async def _ended(h):
    await live.until(lambda: not h.session.tools.job_running)


def _requests(model) -> list[str]:
    """What each worker job was given, whole."""
    return [json.dumps(c[0], ensure_ascii=False) for c in model.seen]


# --------------------------------------------------------------------------- 1. the question about Bitcoin


def _old_conversation() -> None:
    """The conversation of that morning: its first request, then a question answered last."""
    t = time.time() - 3600
    rows = [{"kind": "start", "t": t, "title": "Open Yahoo News. And then open the six top news articles",
             "mode": "background", "provider": "gemini-live:x"},
            {"kind": "heard", "t": t + 1, "text": "Open Yahoo News. And then open the six top news articles"},
            {"kind": "say", "t": t + 60, "text": "The six articles are open."},
            {"kind": "heard", "t": t + 90, "text": "What will the price of a bitcoin be in 2027?"},
            {"kind": "say", "t": t + 95, "text": "Predicting a bitcoin's price for 2027 is uncertain."},
            {"kind": "end", "t": t + 96, "state": "done", "summary": "Predicting a bitcoin's price for 2027 is uncertain."}]
    runs_dir().mkdir(parents=True, exist_ok=True)
    (runs_dir() / "20261222-081924-aaaaaaaa.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")


@pytest.mark.parametrize("job", [job for said, job in NOT_ASKED if said == [COIN]])
def test_the_bitcoin_question_is_answered_and_starts_no_job(monkeypatch, job):
    _old_conversation()
    model = ScriptModel([_done()])
    calls: list = []

    async def main():
        h, _ = _brain(monkeypatch, model, {"web.articles_to_docs": _skill("web.articles_to_docs", SkillResult(True, "x"), calls)},
                      history_enabled=True)
        h.deps.decider = lambda: pytest.fail("a clear case needs no model")
        await h.session.start()
        assert "Yahoo" not in h.backend.system and "six" not in h.backend.system.split("recall first")[0][-400:]
        await _say(h, "What do you see on the screen?")
        await _say(h, COIN, voxling="A video about a price chart.")
        out = await _hand(h, job, "d1")
        assert out["started"] is False and out["status"] == "not_asked"
        assert COIN in out["note"] and "Answer those now" in out["note"]
        # The same job as one skill call of the live model's own.
        out = await _skill_call(h, "s1", "web.articles_to_docs", path="x")
        assert out["status"] == "not_asked" and out["skill"] == "web.articles_to_docs"
        assert not h.session.tools.job_running and not model.seen and not calls
        # Asked for in so many words, it runs.
        await _say(h, "Okay. Now open Yahoo News and the six top articles.", voxling="Nobody can know that.")
        assert (await _hand(h, STORIES + " from Yahoo News", "d2"))["started"] is True
        await _ended(h)
        await h.session.stop()

    live.run(main())


def test_the_worker_is_not_told_about_earlier_conversations(monkeypatch):
    _old_conversation()
    seen: list[str] = []

    class Model(ScriptModel):
        async def next(self, system, tools, contents):
            seen.append(system)
            return await super().next(system, tools, contents)

    async def main():
        h, _ = _brain(monkeypatch, Model([_done()]), {}, history_enabled=True)
        await h.session.start()
        assert memory.PAST_NOTE.strip() in h.backend.system
        await _say(h, "Make a letter to the bank")
        assert (await _hand(h, "Write a letter to the bank", "d1"))["started"]
        await _ended(h)
        await h.session.stop()

    live.run(main())
    assert seen and "Yahoo" not in seen[0] and memory.PAST_NOTE.strip() not in seen[0]


@pytest.mark.parametrize("said, job", NOT_ASKED)
def test_a_question_is_not_a_job(said, job):
    assert judge(job, _lines(said)).what == ANSWER


# --------------------------------------------------------------------------- 2. "suggest a website"


def test_suggest_a_website_offers_waits_and_then_does_the_whole_job(monkeypatch):
    model = ScriptModel([_done("The six documents are on your desktop."), _done("The draft is open."), _done("In Gmail too.")])
    opened: list = []

    async def main():
        h, _ = _brain(monkeypatch, model, {"web.open": _skill("web.open", SkillResult(True, "Opened."), opened),
                                           "web.search": _skill("web.search", SkillResult(True, "Found."), opened)})
        h.deps.decider = lambda: pytest.fail("a clear case needs no model")
        await h.session.start()
        # The line comes in pieces, as it did.
        for piece in ("I want you to open the news.", SUGGEST.split(". ", 1)[1]):
            h.clock.t += 1.5
            h.backend.push(LiveEvent("transcript_in", text=piece, final=True))
        await live.until(lambda: h.session.tools.asked.heard_n == 2)
        assert len(h.session.tools.asked.lines) == 1
        out = await _hand(h, "Open BBC News, open the top six in tabs, summarize each in a Word document", "d1")
        assert out["started"] is False and out["status"] == "asking"
        assert "two or three options" in out["note"] and "ask for none of that again" in out["note"]
        assert h.ev.said[-1] == asked.WHICH_ONE  # beside the orb
        # It waits: neither the same job again nor its first step by another way starts anything.
        assert (await _hand(h, "Open BBC News and do it", "d2"))["status"] == "asking"
        out = await _skill_call(h, "s1", "web.open", path="https://bbc.com")
        assert out["status"] == "asking" and not opened
        out = await live.call_tool(h, "act", call_id="a1", lines=['open "https://bbc.com"'])
        assert out["status"] == "asking" and not h.shell.opened
        assert not (await _skill_call(h, "s2", "web.search", path="news sites")).get("status") == "asking"  # looking for options is fine
        # A question about them is answered, and it still waits.
        offer = "BBC News for world news, Reuters for short facts, or Yahoo News for a mix. Which one?"
        await _say(h, "What's the difference between the first two?", voxling=offer)
        assert (await _hand(h, "Open BBC News and do it", "d3"))["status"] == "asking"
        assert not model.seen
        await _say(h, "Reuters.", voxling=offer)
        assert (await _hand(h, "Reuters", "d4"))["started"] is True
        await _ended(h)
        whole = _requests(model)[0]
        for words in ("top six news in each separate tab", "separate Word document", "Save the documents on my desktop",
                      "Reuters for short facts", 'They answered: \\"Reuters.\\"'):
            assert words in whole, words
        drafts = h.session.tools.skills.drafts
        assert drafts.asked["documents"] == 6 and drafts.save.places()  # six, and on the desktop: not asked again
        # What came after it that day still runs.
        await _say(h, "Good. Now start an Outlook email with the summaries in it", voxling="All six are there.")
        assert (await _hand(h, "Open a new Outlook email with the summaries in its body", "d5"))["started"] is True
        await _ended(h)
        await _say(h, "The same again, in Gmail", voxling="It's open in Outlook.")
        assert (await _hand(h, "Draft a Gmail email with the summaries", "d6"))["started"] is True
        await _ended(h)
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("line, offer", [
    (SUGGEST, "BBC News for world news, Reuters for short facts, or Yahoo News for a mix. Which one?"),
    (NEWS_NO_SITE[0], "Which site: BBC News, Reuters or Yahoo News?")])
def test_options_the_model_offered_by_itself_are_not_asked_for_again(monkeypatch, line, offer):
    """The live model followed the rule and asked before calling anything: the answer starts the whole request."""
    model = ScriptModel([_done()])

    async def main():
        h, _ = _brain(monkeypatch, model, {})
        await h.session.start()
        await _say(h, line)
        await _say(h, "What's the difference?", voxling=offer)
        assert (await _hand(h, "Open Reuters", "d0"))["status"] == "asking"  # a question is no answer
        await _say(h, "Reuters, please.", voxling="Reuters is shorter. Which one?")
        assert (await _hand(h, "Open Reuters", "d1"))["started"] is True
        await _ended(h)
        whole = _requests(model)[0]
        assert "the top six news" in whole and "Reuters, please." in whole
        await h.session.stop()

        h, _ = _brain(monkeypatch, ScriptModel([_done()]), {})
        await h.session.start()
        await _say(h, line)
        await _say(h, "Reuters.", voxling=offer)
        out = await _hand(h, "Open Reuters and do the rest", "d1")
        assert out["started"] is True and h.session.tools.asked.held is None
        await _ended(h)
        await h.session.stop()

    live.run(main())


def test_a_request_said_on_over_a_cut_off_sentence_is_no_answer(monkeypatch):
    """gemini-4-live began to answer the first piece and was cut off, twice (seen with the real model, 22 Dec 2026):
    "Save the documents on my desktop" is the rest of the request, not the user's choice."""
    model = ScriptModel([_done()])
    first, rest = SUGGEST.split(". And suggest", 1)
    middle, last = ("Suggest" + rest).rsplit(". ", 1)

    async def main():
        h, _ = _brain(monkeypatch, model, {})
        await h.session.start()
        await _say(h, first + ".")
        await _say(h, middle + ".", voxling="I can open")
        h.clock.t -= 12
        await _say(h, last, voxling="Since you")
        h.clock.t -= 12
        await _say(h, "And email Dana the Excel list of them", voxling="Sure")  # about other things, and still the same
        assert (await _hand(h, "Open BBC News, six stories in tabs, into Word documents", "d1"))["status"] == "asking"
        await _say(h, "Reuters.", voxling="BBC News, Reuters or Yahoo News. Which one would you like?")
        assert (await _hand(h, "Reuters", "d2"))["started"] is True
        await _ended(h)
        whole = _requests(model)[0]
        for words in ("I want you to open the news", "top six news", "separate Word document", "on my desktop",
                      "email Dana", "Reuters."):
            assert words in whole, words
        await h.session.stop()

    live.run(main())


def test_a_job_whose_choice_is_no_longer_wanted_is_dropped(monkeypatch):
    model = ScriptModel([_done(), _done()])

    async def main():
        h, _ = _brain(monkeypatch, model, {})
        await h.session.start()
        await _say(h, SUGGEST)
        assert (await _hand(h, STORIES, "d1"))["status"] == "asking"
        await _say(h, "Never mind.", voxling="BBC, Reuters or Yahoo?")
        assert h.session.tools.asked.held is None
        await _say(h, SUGGEST)
        assert (await _hand(h, STORIES, "d2"))["status"] == "asking"
        await _say(h, "Actually, make an Excel sheet with my expenses", voxling="BBC, Reuters or Yahoo?")
        assert (await _hand(h, "Create an Excel sheet with expenses", "d3"))["started"] is True
        await _ended(h)
        assert "news" not in _requests(model)[0]  # the new request alone
        await _say(h, SUGGEST)
        assert (await _hand(h, STORIES, "d4"))["status"] == "asking"
        h.clock.t += asked.KEEP_S + 60  # they went away and came back with something else
        await _say(h, "Write a letter to the bank")
        assert (await _hand(h, "Write a letter to the bank", "d5"))["started"] is True
        await _ended(h)
        assert "website" not in _requests(model)[1]
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("line", CHOICES)
def test_lines_that_ask_for_options_first(line):
    assert asked.asks_choice(line)


@pytest.mark.parametrize("line", NO_CHOICE + [said[-1] for said, _ in ORDINARY])
def test_lines_that_do_not(line):
    assert not asked.asks_choice(line)


# --------------------------------------------------------------------------- 3. the news, and no site named


def test_the_news_with_no_site_asks_once(monkeypatch):
    model = ScriptModel([_done(), _done()])
    line = NEWS_NO_SITE[0]

    async def main():
        h, _ = _brain(monkeypatch, model, {})
        await h.session.start()
        await _say(h, line)
        out = await _hand(h, "Open Yahoo News, the top six in tabs, and summarize them in Word", "d1")
        assert out["status"] == "asking" and "named no news site" in out["note"] and "BBC News" in out["note"]
        assert h.ev.said[-1] == asked.WHICH_NEWS_SITE
        await _say(h, "Let's go with the second one", voxling="BBC News, Reuters or Yahoo News?")
        assert (await _hand(h, "Reuters", "d2"))["started"] is True
        await _ended(h)
        assert "top six news in separate tabs" in _requests(model)[0] and "BBC News, Reuters or Yahoo" in _requests(model)[0]
        await _say(h, "Open the news again and put the top five in Word", voxling="Done.")
        assert (await _hand(h, "Open Reuters, top five into Word", "d3"))["started"] is True  # answered once: known
        await _ended(h)
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("title, app, note, asks", [
    ("Yahoo News: Latest and Breaking News - Google Chrome", "chrome", "", False),
    ("BBC Home - Breaking News, World News - Microsoft Edge", "msedge", "", False),
    ("Bitcoin in 2027 - YouTube - Google Chrome", "chrome", "", True),
    ("news.docx - Word", "winword", "", True),
    ("New Tab - Google Chrome", "chrome", "For news I like Reuters", False),
    ("New Tab - Google Chrome", "chrome", "I like short answers", True),
])
def test_a_news_page_in_front_or_a_preferred_site_is_used_without_asking(monkeypatch, title, app, note, asks):
    if note:
        assert memory.save_preferences(note)

    async def main():
        h, _ = _brain(monkeypatch, ScriptModel([_done()]), {})
        h.shell.window = WindowInfo(hwnd=100, pid=1, app=app, title=title, rect=(0, 0, 800, 600))
        await h.session.start()
        await _say(h, "Open the top six news in tabs")
        out = await _hand(h, "Open the top six news in tabs", "d1")
        assert (out.get("status") == "asking") is asks and out["started"] is not asks
        await _ended(h)
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("line", NEWS_NO_SITE)
def test_news_lines_with_no_site(line):
    assert asked.news_without_site(line)


@pytest.mark.parametrize("line", NEWS_WITH_SITE + [said[-1] for said, _ in ORDINARY])
def test_news_lines_that_need_no_question(line):
    assert not asked.news_without_site(line)


# --------------------------------------------------------------------------- 4. ordinary requests start as before


def test_there_are_enough_ordinary_requests():
    arabic = [said for said, _ in ORDINARY if any("\u0600" <= ch <= "\u06ff" for ch in said[-1])]
    assert len(ORDINARY) >= 45 and len(arabic) >= 12 and sum(len(said) > 1 for said, _ in ORDINARY) >= 12


@pytest.mark.parametrize("said, job", ORDINARY)
def test_an_ordinary_request_starts_at_once(monkeypatch, said, job):
    """Through the real session and tools, with no decision model: no question, no wait, the job's text unchanged."""
    model = ScriptModel([_done() for _ in said])
    slept: list[float] = []

    class Watched:  # ``asyncio`` as the check sees it: a wait for words still on their way is a sleep
        def __getattr__(self, name):
            return getattr(asyncio, name)

        async def sleep(self, seconds):
            slept.append(seconds)
            await asyncio.sleep(seconds)

    monkeypatch.setattr(asked, "asyncio", Watched())

    async def main():
        h, _ = _brain(monkeypatch, model, {})
        h.deps.decider = lambda: pytest.fail("a clear case needs no model")
        await h.session.start()
        for i, line in enumerate(said):
            more = "تم. هل تريد شيئا آخر؟" if spoken_language(said[0]) == "ar" else "Done. Anything else?"
            await _say(h, line, voxling=more if i else "")  # in their language: any other is never played
            out = await _hand(h, job if i == len(said) - 1 else line, f"d{i}")
            assert out["started"] is True, out
            await _ended(h)
        await h.session.stop()
        what, _why, took = h.session.tools.asked.checks[-1]
        # 2 ms here, 115 ms once on GitHub's Intel Mac (27 Dec 2026). Waiting for words (``HEAR_S``, 1 s) or for the
        # decision model (``DECIDE_S``, 1.2 s) would still be over this.
        assert what == RUN and took < 0.5 and not slept

    live.run(main())
    assert job in json.loads(_requests(model)[-1])["parts"][0]["text"]


def test_the_check_takes_no_time():
    cases = [(_lines(said), job) for said, job in ORDINARY + NOT_ASKED]
    began = time.perf_counter()
    for lines, job in cases:
        judge(job, lines)
    assert (time.perf_counter() - began) / len(cases) < 0.02


# --------------------------------------------------------------------------- 5. what the local rule can't tell


@pytest.mark.parametrize("said, job, _asked", UNCLEAR)
def test_only_unclear_cases_go_to_the_decision_model(said, job, _asked):
    assert judge(job, _lines(said)).what == UNSURE


@pytest.mark.parametrize("yes, delay, said, job, started, status", [
    (0.9, 0, "How do I save this as a PDF?", "Save the document as a PDF", True, None),
    (0.1, 0, "How do I save this as a PDF?", "Save the document as a PDF", False, "not_asked"),
    # Undecided: a job that writes is asked about, tabs open for words that asked for something, a question's don't.
    (0.45, 0, "How do I save this as a PDF?", "Save the document as a PDF", False, "asking"),
    (None, 0, "How do I save this as a PDF?", "Save the document as a PDF", False, "asking"),
    (0.45, 0, "Get me something to listen to while I work", "Open Spotify and play some music", True, None),
    (0.45, 0, "This bitcoin chart looks crazy", "Open the six top articles on Yahoo News in tabs", False, "asking"),
    (0.9, 5, "Get me something to listen to while I work", "Open Spotify and play some music", True, None),
])
def test_an_unclear_job_goes_by_the_decision_model_and_then_by_what_a_mistake_costs(monkeypatch, yes, delay, said, job,
                                                                                   started, status):
    monkeypatch.setattr(asked, "DECIDE_S", 0.05)
    model, decides = ScriptModel([_done()]), Decides(yes, delay)

    async def main():
        h, _ = _brain(monkeypatch, model, {})
        h.deps.decider = lambda: decides
        await h.session.start()
        await _say(h, said)
        out = await _hand(h, job, "d1")
        assert out["started"] is started and out.get("status") == status
        assert len(decides.asked) == 1 and said in decides.asked[0] and job in decides.asked[0]
        if status == "asking":  # a yes is enough, and the question is not asked again
            await _say(h, "Yes", voxling="Do you want me to do that?")
            assert (await _hand(h, job, "d2"))["started"] is True
        await _ended(h)
        await h.session.stop()

    live.run(main())


def test_words_still_being_written_out_are_waited_for(monkeypatch):
    """The service can call the tool before it has written the user's words: the line before them must not decide."""
    async def main():
        h, _ = _brain(monkeypatch, ScriptModel([_done()]), {})
        await h.session.start()
        await _say(h, COIN)
        h.clock.t += 20
        h.session._speech_at = h.clock.t  # the user spoke again; no words yet
        h.backend.push(live.FakeLiveBackend.tool_call("d1", "task", op="delegate", text="Create an Excel sheet with expenses"))
        await asyncio.sleep(0.1)
        assert h.backend.result("d1") is None
        h.backend.push(LiveEvent("transcript_in", text="Make an Excel sheet with my expenses", final=True))
        await live.until(lambda: h.backend.result("d1") is not None)
        assert h.backend.result("d1")["started"] is True
        await _ended(h)
        await h.session.stop()

    live.run(main())


def test_the_rest_of_a_job_goes_on_after_a_question_asked_while_it_ran(monkeypatch):
    model = ScriptModel([[call(job_worker.FINISH, ok=False, summary="Two documents are missing.")], _done(), _done()])

    async def main():
        h, _ = _brain(monkeypatch, model, {})
        await h.session.start()
        await _say(h, "Make six Word documents from the articles on this page")
        gate = asyncio.Event()
        first = model.next

        async def slow(*a):
            await gate.wait()
            return await first(*a)

        model.next = slow
        assert (await _hand(h, "Make six Word documents from the articles", "d1"))["started"]
        await _say(h, "What's the capital of Australia?")
        gate.set()
        await _ended(h)
        assert (await _hand(h, "Make the two missing Word documents", "d2"))["started"] is True  # it failed: the rest
        await _ended(h)
        out = await _hand(h, "Make six Word documents from the articles", "d3")  # it is done now: not again
        assert out["status"] == "not_asked"
        await h.session.stop()

    live.run(main())


def test_an_answer_to_a_jobs_own_question_goes_to_that_job(monkeypatch):
    ask = SkillResult(False, "Where should it be saved?", {"question": "Where should I save it?"}, error="Where?")

    async def main():
        registry = {"office.word_new": _skill("office.word_new", ask)}
        model = ScriptModel([[call("office.word_new", path="x")], _done()])
        h, _ = _brain(monkeypatch, model, registry)
        await h.session.start()
        real = h.session.tools.skills.call

        async def asking(*a, **k):
            return {**await real(*a, **k), "status": "asking"}

        h.session.tools.skills.call = asking
        await _say(h, "Make a letter to the bank")
        assert (await _hand(h, "Write a letter to the bank", "d1"))["started"]
        await _ended(h)
        assert h.session.tools._paused_job() is not None
        await _say(h, COIN, voxling="Where should I save it?")
        assert (await _hand(h, STORIES, "d0"))["status"] == "not_asked"
        assert h.session.tools._paused_job() is not None  # it still waits
        await _say(h, "What was the folder called? Oh, documents.", voxling="Nobody can know. Where should I save it?")
        assert (await _hand(h, "In Documents", "d2"))["started"] is True
        await _ended(h)
        await h.session.stop()

    live.run(main())


def test_a_screen_job_is_checked_too(monkeypatch):
    async def main():
        h, _ = _brain(monkeypatch, ScriptModel([]), {})
        h.session.tools._screen_client = lambda: object()
        started = []

        async def work(text, client, *, inline=False):
            started.append(text)

        h.session.tools._screen_work = work
        await h.session.start()
        await _say(h, COIN)
        out = await live.call_tool(h, "screen_job", call_id="j1", op="start", text="Open the news site and click six articles")
        assert out["status"] == "not_asked" and not started
        await _say(h, "Drag the chart's title down", voxling="Nobody can know.")
        assert (await live.call_tool(h, "screen_job", call_id="j2", op="start", text="Move the chart title down"))["started"]
        await h.session.stop()

    live.run(main())


def test_a_remark_may_be_answered_with_an_offer_and_a_yes_starts_it(monkeypatch):
    async def main():
        h, _ = _brain(monkeypatch, ScriptModel([_done()]), {})
        h.deps.decider = lambda: Decides(0.2)
        await h.session.start()
        await _say(h, "My desktop is a mess")
        job = "Move the files on the desktop into folders by type"
        out = await _hand(h, job, "d1")
        assert out["status"] == "not_asked" and "ask in one short sentence" in out["note"]
        await _say(h, "Yes, do that", voxling="It is. Do you want me to sort the files into folders?")
        assert (await _hand(h, job, "d2"))["started"] is True
        await _ended(h)
        await h.session.stop()

    live.run(main())


def test_the_models_are_told_too():
    """The live model's job tool and the typed requests' instruction hold the same two rules."""
    from voxling.brain.live.tools import BRAIN_TASK, LEAN_TASK
    from voxling.brain.prompt import system_prompt

    for text in (BRAIN_TASK.description, LEAN_TASK.description):
        assert "Only work the user asked for" in text and "two or three options" in text
    assert "write ask with two or three options" in system_prompt("background", "pixels", "say \"...\"")
