"""One thing for each item: when a request asks for six documents, six are made (23 Dec 2026).

"I want you to open Yahoo News and take the top six news articles, put summary for each one of them. In a Word document on
my desktop." Voxling counted six, made one document with all six summaries, called finish twice and told the user that five
were missing. The count was only used to complain at the end. Now:

* the worker is told the number at the start;
* a document that holds several of the items is not made (the one the user asked for in one piece is);
* what is missing at finish is made by the code: from the texts the worker wrote, or from the pages;
* what can't be made is named with its reason, and a combined document that is there stays and is told.

All fakes: a news page and six stories from 127.0.0.1, the fake Word of ``test_skills_office``, a scripted worker and a
scripted text model. Files go to a throwaway home folder.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests import test_live_session as live
from tests.test_articles_to_docs import WORDS, word_docs  # noqa: F401
from tests.test_asked import _hand, _say
from tests.test_live_job_brain import _brain
from tests.test_live_job_worker import TOOL_SPECS, ScriptModel, call as fcall
from tests.test_skills_office import com, ctx  # noqa: F401
from tests.test_web_links import TOP6, Site, browser_and_strip, runner, site, story_url  # noqa: F401
from voxling.brain.decide import Answer
from voxling.brain.live import job_worker
from voxling.brain.live.base import LiveEvent
from voxling.skills import chains, end_state, office, one_each, summarize
from voxling.skills.base import SkillResult
from voxling.skills.end_state import Step
from voxling.skills.runner import DONE, REFUSED, DraftTracker, SkillRunner

USER = ("I want you to open Yahoo News and take the top six news articles, put summary for each one of them. In a Word "
        "document on my desktop.")
IN_ONE = "Open Yahoo News, take the top six news articles and put a summary of each, all in one Word document on my desktop."
PEOPLE = "Write a Word document for each of these three people, Anna, Ben and Carla, with what they do. Save them on my desktop."


def said(i: int) -> str:
    """The worker's summary of story ``i``, in words from its page."""
    w = WORDS[i]
    return f"The {w} plan was discussed again and the town heard new details about its cost and who will pay for it."


def combined(which=range(6), *, style: str = "Heading 1", title: str = "Top news summaries", head=lambda i: TOP6[i]) -> dict[str, Any]:
    paras: list[dict[str, str]] = []
    for i in which:
        paras += [{"style": style, "text": head(i)}, {"style": "Normal", "text": said(i)}]
    return {"title": title, "paragraphs": paras}


def single(i: int) -> dict[str, Any]:
    return {"title": f"Summary: {TOP6[i]}", "paragraphs": [{"text": said(i)}]}


async def yes(_request: dict) -> bool:
    return True


@pytest.fixture
def writer(monkeypatch):
    """The user's text model: a summary for each page, with the page's own words. ``asked``: the headlines it got."""
    asked: list[str] = []

    async def summaries(items, _ctx, *, language="", kind="article"):
        asked.extend(label for label, *_rest in items)
        return [summarize.Summary(f"Summary: {label}", [{"style": "Normal", "text": text.split("\n")[0][:300]}])
                for label, text, *_rest in items]

    monkeypatch.setattr(summarize, "check", lambda _ctx: "")
    monkeypatch.setattr(summarize, "summarize", summaries)
    return asked


@pytest.fixture
def world(com, runner, word_docs, site, browser_and_strip, writer, tmp_path):  # noqa: F811
    """The front page in the browser, Word, the text model, and the skills on them."""
    (tmp_path / "Desktop").mkdir(exist_ok=True)
    return SimpleNamespace(runner=runner, site=site, strip=browser_and_strip[1], desktop=tmp_path / "Desktop", com=com,
                           urls=[story_url(site, i) for i in range(6)], writer=writer, home=tmp_path)


def docs_on(w: Any) -> list[str]:
    return sorted(p.stem for p in w.desktop.glob("*.docx"))


def texts_on(w: Any) -> dict[str, str]:
    """What each document holds: the files on the desktop (``office.word_many`` writes them without Word), and the
    documents in the fake Word."""
    import zipfile

    from voxling.skills import docx_write

    out: dict[str, str] = {}
    for p in w.desktop.glob("*.docx"):
        try:
            out[p.name] = "\r".join(text for _style, text, _rtl in docx_write.read_paragraphs(p))
        except (zipfile.BadZipFile, KeyError):
            continue  # a file the fake Word saved: its text is in the fake Word
    word = w.com.running.get(office.WORD)
    for d in (word.docs if word is not None else []):
        out.setdefault(str(d.Name), str(d.Content.Text))
    return out


def do(w: Any, name: str, **args: Any) -> dict:
    return asyncio.run(w.runner.call(name, args, mode="background", confirm=yes))


def work(w: Any, request: str, *replies: list[dict], add: str = "") -> tuple[Any, ScriptModel]:
    """A worker's job for ``request`` through the real skills."""
    w.runner.drafts = DraftTracker(request)
    model = ScriptModel(list(replies))

    class Host:
        def look_begin(self) -> dict:
            return {"request": w.runner.drafts.request, "job": request, "steps": [], "since": 0.0}

        async def final_look(self, begun, job, steps, *, said_done=True):
            return await w.runner.final_look(steps, request=begun["request"], also=job)

        async def step(self, name, args):
            assert name == "skill", name
            return await w.runner.call(args["name"], args["args"], mode="background", confirm=yes)

    worker = job_worker.JobWorker(model, system="", tools=TOOL_SPECS, step=Host().step, skills=w.runner.registry,
                                  describe=w.runner.describe)
    return asyncio.run(worker.run(request)), model


def finish(summary: str = "The six summaries are on your desktop.", ok: bool = True) -> list[dict]:
    return [fcall(job_worker.FINISH, ok=ok, summary=summary)]


LINKS = [fcall("web.links", kind="articles", count=6)]


def reading(w: Any, which=range(6)) -> list[dict]:
    return [fcall("web.read", urls=[w.urls[i] for i in which])]


# --------------------------------------------------------------------------- 1. told at the start


def test_the_worker_is_told_the_number_before_it_starts(world):
    _out, model = work(world, USER, finish("Nothing was done.", ok=False))
    first = model.seen[0][0]["parts"][0]["text"]
    assert f"The request: {USER}" in first
    assert "6 Word documents, one for each article, not one document with all of them" in first
    assert "web.articles_to_docs with count 6" in first and "office.word_many" in first


@pytest.mark.parametrize("request_", ["Turn the volume down", "Put them in a Word document", "Make a chart of the sales"])
def test_nothing_is_told_when_nothing_is_counted(world, request_):
    _out, model = work(world, request_, finish("x", ok=False))
    assert model.seen[0][0]["parts"][0]["text"] == f"The request: {request_}"


def test_one_document_for_all_is_told_as_one(world):
    _out, model = work(world, IN_ONE, finish("x", ok=False))
    assert "ONE Word document that holds everything" in model.seen[0][0]["parts"][0]["text"]


# --------------------------------------------------------------------------- 2. the wrong document is not made


@pytest.mark.parametrize("spec", [
    combined(), combined(style="Heading 2"), combined(range(2)), combined(head=lambda i: f"{i + 1}. {TOP6[i][:40]}"),
    {"title": "Top news", "text": "\n".join(f"{i + 1}. {TOP6[i]}\n{said(i)}" for i in range(6))},
    {"title": "News of today", "paragraphs": [{"text": said(i)} for i in range(6)]},
    {"title": "ملخص أهم الأخبار", "paragraphs": [p for i in range(6) for p in (
        {"style": "Heading 1", "text": f"الخبر رقم {i + 1}"}, {"text": "ناقشت المدينة الخطة مرة أخرى وسمع الناس تفاصيل جديدة."})]},
], ids=["headings", "headings-2", "two-of-six", "numbered-headings", "plain-text", "only-paragraphs", "arabic"])
def test_one_document_with_several_articles_is_not_made(world, spec):
    world.runner.drafts = DraftTracker(USER)
    assert do(world, "web.links", kind="articles", count=6)["ok"]
    assert do(world, "web.read", urls=world.urls)["ok"]
    out = do(world, "office.word_new", path="Top news.docx", **spec)
    assert out["status"] == REFUSED and out["data"]["one_each"] is True, out
    assert "office.word_many" in out["summary"] and "6 Word documents" in out["summary"]
    assert not docs_on(world) and office.WORD not in world.com.running  # nothing was made
    many = do(world, "office.word_many", documents=[single(i) for i in range(6)])
    assert many["status"] == DONE and len(docs_on(world)) == 6


def test_a_few_articles_in_one_document_are_sent_to_the_call_that_makes_them_all(world):
    world.runner.drafts = DraftTracker(USER)
    do(world, "web.links", kind="articles", count=6)
    do(world, "web.read", urls=world.urls[:2])
    out = do(world, "office.word_new", path="Top news.docx", **combined(range(2)))
    assert out["status"] == REFUSED and "web.articles_to_docs" in out["summary"] and "count 6" in out["summary"]


@pytest.mark.parametrize("request_", [
    IN_ONE, "Take the top six news articles, summarize them all in a single document on my desktop",
    "Open the top six news and put them in a Word document on my desktop",
    "خذ أهم ستة أخبار وحط ملخصاتهم كلهم في مستند وورد واحد على سطح المكتب"])
def test_everything_in_one_document_is_still_possible(world, request_):
    world.runner.drafts = DraftTracker(request_)
    do(world, "web.links", kind="articles", count=6)
    do(world, "web.read", urls=world.urls)
    out = do(world, "office.word_new", path=str(world.desktop / "Top news.docx"), **combined())
    assert out["status"] == DONE, out
    assert docs_on(world) == ["Top news"] and "count_short" not in out


TECH_NEWS = ("Find today's top three technology news stories, write a short summary of each in a new Word document, save it as "
             "Tech news in my Documents, Voxling demo folder, and leave it open.")


def tech_news_path(w: Any) -> str:
    """The path as the worker gave it. Only Windows takes a folder inside "Documents" written with backslashes apart
    (``SkillContext.resolve_path``), and the Mac app has none of these skills: there the test gives the whole path."""
    return "Documents\\Voxling demo\\Tech news.docx" if sys.platform == "win32" else str(
        w.home / "Documents" / "Voxling demo" / "Tech news.docx")


@pytest.mark.parametrize("which", [range(2), range(3)], ids=["two-found", "all-three"])
def test_a_short_summary_of_each_in_a_new_document_is_one_document(world, which):
    """27 Dec 2026: refused twice ("3 documents are asked for, one for each, and this one holds 2 of them"), and nothing was made."""
    (world.home / "Documents" / "Voxling demo").mkdir(parents=True)
    world.runner.drafts = DraftTracker(TECH_NEWS)
    do(world, "web.links", kind="articles", count=3)
    do(world, "web.read", urls=[world.urls[i] for i in which])
    out = do(world, "office.word_new", path=tech_news_path(world), **combined(which, title="Top Technology News"))
    assert out["status"] == DONE, out
    assert [p.name for p in world.home.rglob("*.docx")] == ["Tech news.docx"]
    text = str(world.com.running[office.WORD].docs[0].Content.Text)
    assert all(f"The {WORDS[i]} plan" in text for i in which)


def test_the_job_of_the_27th_ends_with_its_one_document(world):
    (world.home / "Documents" / "Voxling demo").mkdir(parents=True)
    out, model = work(world, TECH_NEWS, [fcall("web.links", kind="articles", count=3)], reading(world, range(3)),
                      [fcall("office.word_new", path=tech_news_path(world), **combined(range(3)))],
                      finish("The three summaries are in Tech news."))
    assert "ONE Word document that holds everything" in model.seen[0][0]["parts"][0]["text"]
    assert out.outcome == "verified", job_worker.job_note(out)
    assert [p.name for p in world.home.rglob("*.docx")] == ["Tech news.docx"] and not world.writer


def test_a_refusal_that_was_only_worked_out_says_what_is_accepted(world):
    """The owner's words mean six, but nobody said "separate": the way on is told, and the answer to the question counts."""
    world.runner.drafts = DraftTracker(USER)
    do(world, "web.links", kind="articles", count=6)
    do(world, "web.read", urls=world.urls)
    out = do(world, "office.word_new", path="Top news.docx", **combined())
    assert out["status"] == REFUSED and "office.word_many once" in out["summary"]
    question = "One Word document with all 6, or a separate one for each?"
    assert question in out["summary"] and "do not send this again" in out["summary"]
    typed = DraftTracker(f'{USER}\n(You asked: "{question}" The user answered: "one")')
    for drafts in (world.runner.drafts.goes_on("all in one"), typed):
        world.runner.drafts = drafts
        assert "documents" not in drafts.asked and drafts.spread.kind == "one"
    typed.did = [Step("web.links", {}, {"ok": True})]
    assert do(world, "office.word_new", path=str(world.desktop / "All.docx"), **combined())["status"] == DONE
    assert docs_on(world) == ["All"]


def test_a_refusal_of_what_was_said_outright_asks_nothing(world):
    world.runner.drafts = DraftTracker("Take the top six news articles and make a separate Word document for each on my desktop")
    do(world, "web.links", kind="articles", count=6)
    do(world, "web.read", urls=world.urls)
    out = do(world, "office.word_new", path="Top news.docx", **combined())
    assert out["status"] == REFUSED and "One Word document with all" not in out["summary"]


def test_a_name_said_a_moment_later_makes_it_one(world):
    first = DraftTracker(USER)
    assert first.asked["documents"] == 6
    assert "documents" not in first.goes_on("Save it as Top news").asked
    assert first.goes_on("Save it on my desktop").asked["documents"] == 6
    said = DraftTracker("Take the top six news articles and make a separate Word document for each")
    assert said.goes_on("Save it as Top news").asked["documents"] == 6


def test_a_change_of_mind_to_one_document_counts(world):
    world.runner.drafts = DraftTracker(USER)
    do(world, "web.links", kind="articles", count=6)
    do(world, "web.read", urls=world.urls)
    world.runner.drafts = world.runner.drafts.goes_on("No, put them all in one document")
    assert "documents" not in world.runner.drafts.asked
    assert do(world, "office.word_new", path=str(world.desktop / "All.docx"), **combined())["status"] == DONE
    world.runner.drafts = world.runner.drafts.goes_on("Actually make a separate document for each one")
    assert world.runner.drafts.asked["documents"] == 6
    assert do(world, "office.word_new", path="Again.docx", **combined())["status"] == REFUSED


def test_a_request_said_in_two_pieces_is_read_as_one(world):
    first = DraftTracker("Open Yahoo News and take the top six news articles, put a summary for each one of them")
    assert "documents" not in first.asked
    assert first.goes_on("In a Word document on my desktop.").asked["documents"] == 6
    added = DraftTracker("Open Yahoo News and take the top six news articles, put a summary for each one of them")
    added.add("In a Word document on my desktop.")
    assert added.asked["documents"] == 6


def test_a_document_for_one_article_is_made_and_six_of_them_are_six(world):
    """Each summary in a call of its own: the second is no new version of the first (six files, none replaced)."""
    world.runner.drafts = DraftTracker(USER)
    do(world, "web.links", kind="articles", count=6)
    do(world, "web.read", urls=world.urls)
    for i in range(6):
        spec = single(i)
        spec["paragraphs"].insert(0, {"style": "Heading 1", "text": "Summary"})
        spec["paragraphs"].append({"style": "Heading 1", "text": "Why it matters"})
        spec["paragraphs"].append({"text": "The vote is next week."})
        out = do(world, "office.word_new", path=f"Story {i}.docx", **spec)
        assert out["status"] == DONE, out
    assert len(docs_on(world)) == 6 and "6 made: that count is complete" in out["count_check"]


def test_people_named_in_the_request_each_get_a_document_of_their_own(world):
    world.runner.drafts = DraftTracker(PEOPLE)
    paras = [p for n in ("Anna", "Ben", "Carla") for p in (
        {"style": "Heading 1", "text": n}, {"text": f"{n} works in the office and answers the phone every morning."})]
    out = do(world, "office.word_new", title="Our people", paragraphs=paras, path="People.docx")
    assert out["status"] == REFUSED and "3 Word documents" in out["summary"]
    assert not docs_on(world)


def test_a_document_that_only_looks_like_several_is_held_once(world):
    """Three parts, three documents asked, and nothing says what the parts are: asked once, then it is made."""
    world.runner.drafts = DraftTracker("Write three Word documents about our garden and save them on my desktop")
    spec = {"title": "The garden", "paragraphs": [p for h in ("Soil", "Water", "Light") for p in (
        {"style": "Heading 1", "text": h}, {"text": f"{h} is what a plant needs to grow well in the first year."})]}
    first = do(world, "office.word_new", path="Garden.docx", **spec)
    assert first["status"] == REFUSED and first["data"]["one_each"] is True and "same call again" in first["summary"]
    assert do(world, "office.word_new", path="Garden.docx", **spec)["status"] == DONE


def test_with_one_more_that_holds_all_of_them_the_combined_one_is_made_and_counts_apart(world):
    world.runner.drafts = DraftTracker("Take the top six news articles, put a summary of each in its own Word document, "
                                       "and one more document with all of them together, on my desktop")
    do(world, "web.links", kind="articles", count=6)
    do(world, "web.read", urls=world.urls)
    out = do(world, "office.word_new", path=str(world.desktop / "All.docx"), **combined())
    assert out["status"] == DONE and "6 still missing" in out["count_check"]


# --------------------------------------------------------------------------- 3. the code makes what is missing


def test_the_job_of_the_23rd_gives_six_documents(world):
    """The worker reads the six stories, tries one document with all of them, then calls finish as if it were done."""
    out, model = work(world, USER, LINKS, reading(world), [fcall("office.word_new", path="Top news.docx", **combined())],
                      finish())
    assert out.outcome == "verified", job_worker.job_note(out)
    made = docs_on(world)
    assert len(made) == 6, made
    assert not world.writer  # the worker's own texts were used: no page was summarised a second time
    texts = texts_on(world)
    for i in range(6):
        mine = [n for n, t in texts.items() if f"The {WORDS[i]} plan" in t]
        assert len(mine) == 1, (i, texts)
    assert len(model.seen) == 4  # and the worker was not asked again
    note = job_worker.job_note(out)
    assert "Outcome verified" in note and "6 Word documents in Desktop" in note and "missing" not in note.casefold()


def test_a_worker_that_only_read_the_pages_gets_its_documents_made(world):
    out, _model = work(world, USER, LINKS, reading(world), finish("Here are the summaries."))
    assert out.outcome == "verified" and len(docs_on(world)) == 6
    assert len(world.writer) == 6 and not world.strip.launches  # no tab was asked for


def test_only_the_missing_ones_are_made_and_none_twice(world):
    out, _model = work(world, USER, LINKS, reading(world),
                       [fcall("office.word_new", path=str(world.desktop / "Senate.docx"), **single(0)),
                        fcall("office.word_new", path=str(world.desktop / "Doctor.docx"), **single(3))], finish())
    assert out.outcome == "verified", job_worker.job_note(out)
    assert len(docs_on(world)) == 6 and {"Senate", "Doctor"} <= set(docs_on(world))
    assert sorted(world.writer) == sorted(TOP6[i] for i in (1, 2, 4, 5))


def test_the_documents_go_where_the_user_said_even_when_the_worker_put_none_there(world):
    out, _model = work(world, USER.replace("on my desktop", "in my Documents folder"), LINKS, reading(world), finish())
    assert out.outcome == "verified" and not docs_on(world)
    assert len(list((world.home / "Documents").rglob("*.docx"))) == 6


def test_a_story_that_cannot_be_read_is_named_with_its_reason_after_a_second_try(world, browser_and_strip):  # noqa: F811
    browser, _strip = browser_and_strip
    gone = f"{world.site}/news/gone-for-good-story-99.html"
    browser.tabs[0]["rows"] = [(t, gone if u == world.urls[3] else u, r, o) for t, u, r, o in browser.tabs[0]["rows"]]
    world.urls[3] = gone
    out, model = work(world, USER, LINKS, reading(world), [fcall("office.word_new", path="Top news.docx", **combined((0, 1, 2, 4, 5)))],
                      finish(), finish())
    assert out.outcome == "incomplete" and len(docs_on(world)) == 5
    told = json.dumps(model.seen[4][-1])
    assert "Not finished" in told and TOP6[3] in told  # the worker may still find a way
    note = job_worker.job_note(out)
    assert "Missing: 1 of the 6 Word documents" in note and TOP6[3] in note and "5 Word documents in Desktop" in note
    assert f"({out.end.missing[0].rpartition('(')[2]}" in note and "(" in out.end.missing[0]  # the reason


def test_a_combined_document_that_is_there_stays_and_is_told(world):
    """One that was made before anybody knew better: it is not deleted, it counts for none of the six, and it is named."""
    steps = [Step("web.links", {}, {"ok": True, "status": "done", "data": {"page_url": f"{world.site}/front", "links": [
        {"n": i + 1, "text": TOP6[i], "url": world.urls[i]} for i in range(6)]}})]
    path = world.desktop / "Top news.docx"
    path.write_bytes(b"x")
    steps.append(Step("office.word_new", combined(), {"ok": True, "status": "done", "verified": True, "data": {
        "document": "Top news.docx", "path": str(path)}}))
    end = asyncio.run(end_state.look(steps, request=USER))
    assert end.missing and end.missing[0].startswith("6 of the 6 Word documents")
    assert "holds several of them together" in end.text() and "Top news" in end.text()
    assert [name for name, _a in end.todo] == ["office.word_many"]
    assert len(end.todo[0][1]["documents"]) == 6 and end.todo[0][1]["folder"] == str(world.desktop)


def test_the_user_is_asked_when_the_place_is_not_known(world):
    world.runner.settings.save_ask = True
    request = USER.replace(" on my desktop", "")
    out, _model = work(world, request, LINKS, reading(world), [fcall("office.word_many", documents=[single(i) for i in range(6)])],
                       finish())
    assert out.state == "asking"  # the worker's own call asks first, as before
    out, model = work(world, request, LINKS, reading(world), finish())
    assert out.state == "asking" and "where" in out.summary.casefold(), out
    assert out.outcome != "verified" and len(model.seen) == 3


def test_nothing_is_made_for_a_job_the_user_stopped(world):
    world.runner.drafts = DraftTracker(USER)
    model = ScriptModel([LINKS, reading(world), finish()])
    stop = {"now": False}

    async def step(name, args):
        out = await world.runner.call(args["name"], args["args"], mode="background", confirm=yes)
        stop["now"] = args["name"] == "web.read"
        return out

    worker = job_worker.JobWorker(model, system="", tools=TOOL_SPECS, step=step, skills=world.runner.registry,
                                  should_stop=lambda: stop["now"])
    assert asyncio.run(worker.run(USER)).state == "stopped" and not docs_on(world)


def test_people_get_their_missing_documents_from_the_text_that_was_refused(world):
    paras = [p for n in ("Anna", "Ben", "Carla") for p in (
        {"style": "Heading 1", "text": n}, {"text": f"{n} works in the office and answers the phone every morning."})]
    out, _model = work(world, PEOPLE, [fcall("office.word_new", title="Our people", paragraphs=paras, path="People.docx")], finish())
    assert out.outcome == "verified" and docs_on(world) == ["Anna", "Ben", "Carla"]


def test_arabic_summaries_made_out_of_order_are_known_by_their_names_and_numbers():
    """No word of an Arabic summary is in the English page, but its names and numbers are: none is made twice."""
    items = [one_each.Item(f"https://news.example/{i}", f"Story {i}", "", f"{name} spoke for {num} minutes about the plan. {name} left.")
             for i, (name, num) in enumerate([("Raskin", 415), ("Merkel", 733), ("Lopez", 912)])]
    docs = [Step("office.word_new", {"title": "ملخص", "text": f"تحدث {name} لمدة {num} دقيقة عن الخطة"}, {
        "ok": True, "status": "done", "data": {"path": f"{name}.docx"}}) for name, num in (("Lopez", 912), ("Merkel", 733))]
    assert [d.item for d in one_each.made(docs, items, 3, "")] == [2, 1]


def _read(*pages: tuple[str, str, str]) -> Step:
    return Step("web.read", {}, {"ok": True, "status": "done", "data": {"pages": [
        {"n": i + 1, "url": u, "headline": t, "title": t, "text": text} for i, (u, t, text) in enumerate(pages)]}})


def test_which_pages_the_items_are():
    """The page the stories were found on is none of them, with or without web.links; what was read counts before what was
    only listed, and stories from two sites count together."""
    stories = [(f"https://bbc.example/news/{i}", TOP6[i], said(i)) for i in range(3)]
    front = ("https://bbc.example/news", "BBC News", "Top stories: " + "; ".join(TOP6))
    assert [x.headline for x in one_each.known_items([_read(front), _read(*stories)]).of(4)] == TOP6[:3]
    links = Step("web.links", {}, {"ok": True, "status": "done", "data": {"page_url": front[0], "links": [
        {"text": TOP6[i], "url": f"https://bbc.example/news/{i}"} for i in range(6)]}})
    assert [x.headline for x in one_each.known_items([links, _read(stories[2])]).of(2)] == [TOP6[0], TOP6[2]]
    other = [(f"https://cnn.example/{i}", f"Another site says number {i}", f"text {i}") for i in range(3)]
    assert len(one_each.known_items([links, _read(*stories), _read(*other)]).of(6)) == 6
    assert {x.url for x in one_each.known_items([links, _read(*stories), _read(*other)]).of(6)} == {u for u, *_ in [*stories, *other]}


def test_pages_to_translate_are_never_summarised_by_the_code(world):
    out, model = work(world, "Take the top six news articles and translate each one into Arabic, each in its own Word document on my desktop",
                      LINKS, reading(world), finish(), finish())
    assert out.outcome == "incomplete" and not docs_on(world) and not world.writer
    assert "6 of the 6 Word documents" in json.dumps(model.seen[3][-1])  # the worker is told, and may still do it


# --------------------------------------------------------------------------- 4. tabs


TABS = "Open Yahoo News and open the top five articles, each in its own tab"


def test_missing_tabs_are_opened_by_the_code(world):
    out, _model = work(world, TABS, [fcall("web.links", kind="articles", count=5)], [fcall("web.open", urls=world.urls[:3])], finish())
    assert out.outcome == "verified", job_worker.job_note(out)
    assert world.strip.launches == [world.urls[:3], world.urls[3:5]]


# --------------------------------------------------------------------------- 4b. slides, sheets, emails


def _did(name: str, data: dict, **args: Any) -> Step:
    return Step(name, args, {"ok": True, "status": "done", "verified": True, "summary": "Done.", "data": data})


def _end(request: str, *steps: Step, sheets: list[str] | None = None) -> Any:
    async def call(name, _args):
        if name == "office.excel_list" and sheets is not None:
            return SkillResult(True, "", {"running": True, "workbooks": [{"name": "Book1", "sheets": sheets}]})
        return None

    return asyncio.run(end_state.look(list(steps), request=request, also=request, call=call))


def _mail(to: str, **more: Any) -> Step:
    return _did("web.mail_draft", {"service": "gmail"}, to=[to], subject="Friday", **more)


DECK = "Make a presentation about cats with five slides"
BOOK = "Make an Excel workbook with three sheets, one for each month"
MAILS = "Write an email to each of these three people, Anna, Ben and Carla, and invite them for Friday"


@pytest.mark.parametrize("request_, steps, sheets, missing", [
    (DECK, [_did("office.ppt_new", {"presentation": "P", "slides": 3})], None, ["2 of the 5 slides"]),
    (DECK, [_did("office.ppt_new", {"presentation": "P", "slides": 6})], None, []),
    (DECK, [_did("office.ppt_new", {"presentation": "P", "slides": 3}), _did("office.ppt_update", {"presentation": "P", "slides": 5})],
     None, []),
    (BOOK, [_did("office.excel_new", {"workbook": "Book1", "sheet": "January"})], ["January"], ["2 of the 3 sheets"]),
    (BOOK, [_did("office.excel_new", {"workbook": "Book1", "sheet": "January"})], ["January", "May"], ["1 of the 3 sheets"]),
    (BOOK, [_did("office.excel_new", {"workbook": "Book1", "sheet": "January"})], ["January", "February", "March"], []),
    (BOOK, [_did("office.excel_new", {"workbook": "Book1", "sheet": "January"})], None, []),  # Excel can't be asked: nobody knows
    (MAILS, [_mail("a@example.com")], None, ["2 of the 3 email drafts"]),
    (MAILS, [_mail("a@example.com"), _mail("a@example.com", edit=True), _mail("b@example.com")], None, ["1 of the 3 email drafts"]),
    (MAILS, [_mail("a@example.com"), _mail("b@example.com"), _mail("c@example.com")], None, []),
])
def test_slides_sheets_and_emails_that_are_missing_are_named(request_, steps, sheets, missing):
    end = _end(request_, *steps, sheets=sheets)
    assert end.missing == missing and not end.todo  # what goes in them is the worker's to write: it is sent back once


# --------------------------------------------------------------------------- 5. the parts


def _items() -> list[one_each.Item]:
    return [one_each.Item(f"https://news.example/{i}", TOP6[i], f"Story {i}", f"{said(i)} More about the {WORDS[i]}.") for i in range(6)]


@pytest.mark.parametrize("spec, says", [
    (combined(), one_each.SURE), (combined(range(1)), ""), (single(2), ""),
    ({"title": TOP6[0], "paragraphs": [p for h in ("What", "Who", "When", "Where", "Why", "Next") for p in (
        {"style": "Heading 1", "text": h}, {"text": said(0)})]}, ""),  # six parts, all about one story
    ({"title": "ملخص القانون", "paragraphs": [p for i in range(6) for p in (
        {"style": "Heading 1", "text": f"النقطة {i}"}, {"text": "سمعت المدينة تفاصيل جديدة عن الخطة."})]}, one_each.PERHAPS),
    ({"title": TOP6[1], "paragraphs": [p for i in (1, 2) for p in ({"style": "Heading 1", "text": f"Part {i}"}, {"text": said(i)})]}, ""),
    ({"title": "x", "paragraphs": []}, ""), ({}, "")])
def test_what_a_document_holds(spec, says):
    assert one_each.holds_several(spec, _items(), 6, USER)[0] == says


@pytest.mark.parametrize("a, b, same", [
    ("https://www.bbc.com/news/1?at_medium=x#top", "http://bbc.com/news/1/", True), ("https://a.b/1", "https://a.b/2", False),
    ("https://a.b/v?id=1&utm_source=z", "https://a.b/v?id=1", True), ("https://a.b/v?id=1", "https://a.b/v?id=2", False)])
def test_one_page_has_one_address(a, b, same):
    assert (one_each.key(a) == one_each.key(b)) is same


@pytest.mark.parametrize("request_, code", [
    (USER, "en"), (USER + " Write them in Arabic.", "ar"), ("Open the BBC in English and write the summaries in Spanish", "es"),
    ("خذ أهم ستة أخبار وحط ملخص كل واحد في مستند وورد", "ar"), ("Pon un resumen de cada noticia en un documento de Word", "es"),
    ("Mets un résumé de chaque article dans un document Word", "fr"), ("Zet een samenvatting van elk artikel in een document", "nl")])
def test_the_language_of_the_missing_summaries(request_, code):
    assert one_each.language(request_) == code


# --------------------------------------------------------------------------- 6. in a conversation


class Judge:
    """The decision model: it says "unfinished" to everything, and counts how often it is asked."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def ask(self, _jpeg, _context, questions):
        self.asked += [q.key for q in questions]
        return {q.key: Answer("yes_no", yes=0.95, confidence=0.9) for q in questions}


def test_the_end_of_a_job_is_told_before_anybody_asks_whether_the_request_is_finished():
    """18:54:23 on 23 December: the job ended, and 23 ms later the stall watch asked if the request was finished, because the
    model had been quiet while the job ran. The next step it planned came while the end was being told, and was dropped."""
    from voxling.brain.live.session import STALL_S

    async def main():
        h = live.make()
        judge = Judge()
        h.deps.decider = lambda: judge
        await h.session.start()
        await live.say_line(h, USER)
        h.backend.push(LiveEvent("transcript_out", text="I'll get those six articles for you."))
        await live.until(lambda: "six articles" in h.session._out_line)
        h.clock.advance(STALL_S + 30)  # a job ran for as long, and the model said nothing
        h.session.report_owed("[Voxling] Outcome incomplete. Missing: 5 of the 6 Word documents.")
        await h.session.tick()
        await asyncio.sleep(0.05)
        assert "unfinished" not in judge.asked, "its end is on the way to the user"
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("job", [USER, "Open Yahoo News, take the top six news articles, summarize them and put the summaries in a "
                                       "Word document on the desktop"])
def test_the_users_own_words_count_not_the_job_text_of_the_live_model(monkeypatch, world, job):
    model = ScriptModel([LINKS, reading(world), [fcall("office.word_new", path="Top news.docx", **combined())], finish(), finish()])

    real = world.runner.call  # the test site is on this PC, which web.read asks about: yes
    monkeypatch.setattr(world.runner, "call", lambda name, args, *, mode, confirm=None: real(name, args, mode=mode, confirm=yes))

    async def main():
        h, _made = _brain(monkeypatch, model, {})
        h.session.tools.skills = world.runner
        await h.session.start()
        await _say(h, USER)
        assert (await _hand(h, job, "d1"))["started"] is True
        await live.until(lambda: any("[Voxling] Outcome" in t for t in h.backend.texts), timeout=8.0)
        assert h.session.task_outcomes == ["verified"], h.backend.texts[-1]
        await h.session.stop()

    live.run(main())
    first = model.seen[0][0]["parts"][0]["text"]
    assert "6 Word documents, one for each article" in first
    assert len(docs_on(world)) == 6 and len(model.seen) == 4


@pytest.mark.parametrize("late", [False, True])
def test_a_pause_before_the_last_words_changes_nothing(monkeypatch, world, late):
    """Trial of 23 December, twice: the user paused before "in a Word document on my desktop", and the count and the folder were
    lost with it. ``late``: the job had begun when those words came."""
    first, rest = USER.split(" In a Word")[0], "in a word document on my desktop."
    gate = asyncio.Event()

    class Model(ScriptModel):
        async def next(self, system, tools, contents):
            if len(self.seen) == 1 and late:
                await gate.wait()
            return await super().next(system, tools, contents)

    model = Model([LINKS, reading(world), [fcall("office.word_new", path="Top news.docx", **combined())], finish(), finish()])
    real = world.runner.call
    monkeypatch.setattr(world.runner, "call", lambda name, args, *, mode, confirm=None: real(name, args, mode=mode, confirm=yes))

    async def main():
        h, _made = _brain(monkeypatch, model, {})
        h.session.tools.skills = world.runner
        await h.session.start()
        await _say(h, first)
        if late:
            assert (await _hand(h, first, "d1"))["started"] is True
            await live.until(lambda: len(model.seen) >= 1)
        h.clock.t += 6
        await _say(h, rest, voxling="I'll take care of")
        gate.set()
        out = await _hand(h, "Put the summaries in a Word document on the desktop" if late else USER, "d2")
        assert out["started"] is True and bool(out.get("added")) is late
        await live.until(lambda: any("[Voxling] Outcome" in t for t in h.backend.texts), timeout=8.0)
        assert h.session.task_outcomes == ["verified"], h.backend.texts[-1]
        await h.session.stop()

    live.run(main())
    assert len(docs_on(world)) == 6, docs_on(world)
    told = [json.dumps(contents, ensure_ascii=False) for contents in model.seen]
    assert "6 Word documents, one for each article" in told[2 if late else 0], "it hears that before it writes anything"
    assert sum(t.count("6 Word documents, one for each article, not one") for t in told[-1:]) == 1, "and once"

