"""What a review of the fast documents (``tests/test_docs_speed.py``) found, each as the test that showed it.

* the work behind "where should I save them?" belongs to that question: "stop", the end of the conversation or
  another request end it, and with a tab named nothing is done behind the question (reading a tab selects it);
* the answer to "which one, and where should I save them?" names a place only in what is left of it once the
  choice is taken out: "the one open here" and "the one with videos" name none;
* documents written as files are not "the document" of the conversation, and neither is an older one any more;
* "...on my desktop. Then open them", "open all of them", "show me"; one document alone is made in Word, as before;
* a model on this PC is asked for two summaries at a time; a spreadsheet's data stays with the text model;
* a kept summary is used whatever the language is called, and never for a document that was not written now;
* a file that cannot be written is made through Word; the paper and the language are the user's.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests import test_live_session as live
from tests.test_articles_to_docs import docs, no_word
from tests.test_asked import _done, _ended, _hand, _say
from tests.test_docs_speed import (REQUEST, SIX, STORIES, URLS, Two, Web, a_call, call, held_question, mail, run,  # noqa: F401
                                   runner, six_documents, world)
from tests.test_live_job_brain import _brain
from tests.test_live_job_worker import ScriptModel
from tests.test_skill_summaries import CTX, Model
from tests.test_skills_office import _installed, com, ctx, private_com  # noqa: F401
from voxling.brain.live import asked
from voxling.core import save_place
from voxling.skills import chains, docx_write, office, summarize
from voxling.skills.base import REGISTRY, SkillContext, SkillResult
from voxling.skills.runner import ASKING, DONE, DraftTracker


# =========================================================================== S1: who ends the work behind the question


async def asked_and_then(world, then: Any, *, wait: float = 0.05, after: float = 0.9, **args: Any) -> tuple[dict, Any]:
    world.runner.drafts = DraftTracker(REQUEST)
    first = await a_call(world.runner, "web.articles_to_docs", count=6, **args)
    prep = world.runner.opened_tabs.get(chains.PREPARED_KEY)
    await asyncio.sleep(wait)
    then()
    await asyncio.sleep(after)
    return first, prep


@pytest.mark.parametrize("next_request", [
    "",  # what "stop" leaves (``LiveTools._drop_asked``)
    "What's the weather in Cairo tomorrow?",  # another request
])
def test_a_stop_or_another_request_ends_the_work_behind_the_question(world, next_request):
    world.web.slow = 0.3

    def moved_on() -> None:
        world.runner.drafts = DraftTracker(next_request)

    first, prep = run(asked_and_then(world, moved_on))
    assert first["status"] == ASKING and first["data"]["preparing"] is True
    assert prep.task.done() and prep.outcome == "stopped"
    assert world.web.calls == ["web.links"] and world.fast.requests == []  # nothing more was fetched or paid for


def test_stop_ends_it_also_when_the_request_stays(world):
    world.web.slow = 0.3
    first, prep = run(asked_and_then(world, lambda: world.runner.stop_meanwhile("stopped")))
    assert prep.task.done() and prep.outcome == "stopped" and world.fast.requests == []


@pytest.mark.parametrize("answer", [
    lambda d: d.goes_on("Put them on the desktop."),  # the voice: the same request goes on
    lambda d: DraftTracker(d.request + ' (You asked: "Where should I save them?" The user answered: "on the desktop")'),
])
def test_the_answer_does_not_end_it(world, answer):
    world.web.slow = 0.2

    async def main() -> dict:
        world.runner.drafts = DraftTracker(REQUEST)
        await a_call(world.runner, "web.articles_to_docs", count=6)
        await asyncio.sleep(0.05)
        world.runner.drafts = answer(world.runner.drafts)
        return await a_call(world.runner, "web.articles_to_docs", count=6)

    done = run(main())
    assert done["status"] == DONE and done["data"]["made"] == 6, done["summary"]
    assert world.web.calls.count("web.links") == 1 and world.web.calls.count("web.read") == 1
    assert len(world.fast.requests) == 6


def test_after_a_stop_the_same_request_prepares_again(world):
    world.web.slow = 0.2

    async def main() -> dict:
        world.runner.drafts = DraftTracker(REQUEST)
        await a_call(world.runner, "web.articles_to_docs", count=6)
        await asyncio.sleep(0.05)
        world.runner.drafts = DraftTracker("")
        await asyncio.sleep(0.05)
        world.runner.drafts = DraftTracker(REQUEST)
        again = await a_call(world.runner, "web.articles_to_docs", count=6)
        await asyncio.sleep(0.9)
        return again

    again = run(main())
    assert again["status"] == ASKING and again["data"]["preparing"] is True
    assert world.web.calls == ["web.links", "web.links", "web.read"] and len(world.fast.requests) == 6


def test_with_a_tab_named_nothing_is_done_behind_the_question(world):
    """``web.links`` with ``tab`` selects that tab to read it, and back: the user would see their browser move
    while they are being asked something."""

    async def main() -> tuple[dict, list[str], dict]:
        world.runner.drafts = DraftTracker(REQUEST)
        first = await a_call(world.runner, "web.articles_to_docs", count=6, tab="Example News")
        await asyncio.sleep(0.4)
        during = list(world.web.calls)
        assert world.runner.drafts.save.hear("desktop")
        return first, during, await a_call(world.runner, "web.articles_to_docs", count=6, tab="Example News")

    first, during, done = run(main())
    assert first["status"] == ASKING and not first["data"].get("preparing")
    assert "Meanwhile" not in first["summary"] and during == [] and chains.PREPARED_KEY not in world.runner.opened_tabs
    assert done["status"] == DONE and done["data"]["made"] == 6
    assert world.web.calls == ["web.links", "web.open", "web.read"]


def test_esc_and_the_end_of_the_conversation_end_what_the_runner_holds(monkeypatch):
    seen: dict[str, Any] = {}

    async def long() -> None:
        await asyncio.sleep(30)

    async def main() -> None:
        h, _ = _brain(monkeypatch, ScriptModel([_done()]), {})
        await h.session.start()
        skills = h.session.tools.skills
        one = asyncio.ensure_future(long())
        skills.meanwhile(one)
        h.session.tools.halt()  # Esc twice, "stop"
        await asyncio.sleep(0.01)
        seen["halt"] = one.cancelled()
        two = asyncio.ensure_future(long())
        skills.meanwhile(two)
        await h.session.stop()
        await asyncio.sleep(0.01)
        seen["end"] = two.cancelled()

    live.run(main())
    assert seen == {"halt": True, "end": True}


# =========================================================================== S2: the place in the answer


@pytest.mark.parametrize("answer, place", [
    ("BBC, desktop", "Desktop"),
    ("Reuters. Desktop.", "Desktop"),
    ("you pick, desktop", "Desktop"),
    ("the second one, in my documents", "Documents"),
    ("BBC and save them here", "here"),  # said as a place, with its verb
    ("Yahoo, downloads", "Downloads"),
    ("la BBC, en el escritorio", "Desktop"),
    ("BBC على سطح المكتب", "Desktop"),
    ("The one open here", ""),  # which one, not where
    ("the one with videos", ""),
    ("the page here", ""),
    ("BBC here", ""),
    ("the music one", ""),
    ("the one with the pictures", ""),
    ("BBC", ""),
    ("the first one", ""),
    ("Yahoo, videos", ""),  # a bare "videos" is no folder said in passing
])
def test_the_place_is_read_from_what_is_left_once_the_choice_is_taken_out(answer, place):
    found = asked.place_in_answer(answer)
    assert (("here" if found.kind == "here" else found.value) if found is not None else "") == place


@pytest.mark.parametrize("answer, heard", [
    ("The one open here", None),
    ("the one with videos", None),
    ("BBC, desktop", "Desktop"),
    ("you pick, desktop", "Desktop"),
])
def test_the_job_after_the_answer_saves_only_where_the_user_said(monkeypatch, answer, heard):
    async def then(h: Any, seen: dict) -> None:
        await _say(h, answer, voxling="BBC News, Reuters or Yahoo News, and where should I save them?")
        seen["started"] = await _hand(h, "the news site they chose", "d2")
        save = h.session.tools.skills.drafts.save
        seen["place"] = None if save.heard is None else "here" if save.heard.kind == "here" else save.heard.value

    seen = held_question(monkeypatch, SIX, "Open a news site, the top six, each summarised into its own Word document", then)
    assert seen["started"]["started"] is True and seen["place"] == heard


def test_the_page_here_is_a_choice_and_the_site_is_not_asked_again(monkeypatch):
    async def then(h: Any, seen: dict) -> None:
        await _say(h, "the page here", voxling="BBC News, Reuters or Yahoo News, and where should I save them?")
        seen["started"] = await _hand(h, "the page in front", "d2")

    seen = held_question(monkeypatch, SIX, "Open a news site, the top six, each summarised into its own Word document", then)
    assert seen["started"]["started"] is True


@pytest.mark.parametrize("answer, only", [
    ("the page here", False), ("here", False), ("videos", False), ("the one here", False),
    ("on the desktop", True), ("desktop", True), ("my documents", True), ("in downloads", True),
])
def test_an_answer_that_is_only_a_place(answer, only):
    assert asked._only_place(answer) is only


@pytest.mark.parametrize("request_text, together", [
    (SIX, True),
    ("Open the news and save the top story as a Word document", True),
    ("Suggest a website where I can export my photos, then open it", False),  # "export", and no file is made
    ("Suggest a news site and save me some time", False),
    ("Open the news and put the top five in a Word document", False),
])
def test_the_place_is_asked_with_the_site_only_when_a_document_is_made(monkeypatch, request_text, together):
    tools = SimpleNamespace(settings=SimpleNamespace(save_ask=True, save_folder=""), skills=None)
    assert asked.Asked._asks_place(SimpleNamespace(tools=tools), request_text) is together


# =========================================================================== S3: "the document" after files


def test_after_documents_written_as_files_an_older_word_document_is_not_the_one_meant(com, runner, tmp_path):
    runner.drafts = DraftTracker("Write my notes in a Word document")
    first = call(runner, "office.word_new", title="Notes", text="A line of notes.")
    assert first["status"] == DONE and runner.last_doc is not None
    runner.drafts = DraftTracker("Make it shorter")
    assert runner.same_document({"title": "Notes", "text": "Short."}) is not None  # so far "it" is that document

    runner.drafts = DraftTracker("Summarise the six articles, each in its own Word document on my desktop.")
    made = call(runner, "office.word_many", documents=docs(6))
    assert made["status"] == DONE and made["data"]["made_now"] == 6
    runner.drafts = DraftTracker("Make it shorter")
    assert runner.same_document({"title": "Summary", "text": "Short."}) is None  # never the notes from before
    assert runner.last_doc is None


# =========================================================================== S4: asked to see them


@pytest.mark.parametrize("request_text", [
    "Summarise each article into its own Word document on my desktop. Then open them.",
    "summarise each article into its own Word document and open all of them",
    "put each summary in a Word document and open each one",
    "summarise each story into its own Word document and show me",
    "make a Word document for each article. Show me them when you are done",
    "resume cada noticia en un documento de Word. Luego ábrelos.",
    "résume chaque article dans un document Word. Ensuite ouvre-les tous.",
    "vat elk artikel samen in een Word-document. Open ze daarna allemaal.",
    "لخص كل خبر في مستند وورد. ثم افتحهم كلهم.",
])
def test_more_words_that_ask_to_see_the_documents(request_text):
    assert chains.wants_shown(request_text)


@pytest.mark.parametrize("request_text", [
    "Summarise each article into its own Word document. Then open Gmail and email them.",
    "Summarise each article into its own Word document and show me the weather",
    "Make a Word document for each story. Then open the next six stories.",
    "summarise each article into its own Word document and email them all",
])
def test_and_words_that_still_do_not(request_text):
    assert not chains.wants_shown(request_text)


def test_the_model_is_told_they_are_not_open_and_nothing_about_what_the_user_asked(com, runner, tmp_path):
    runner.drafts = DraftTracker("Summarise the six articles, each in its own Word document on my desktop.")
    out = call(runner, "office.word_many", documents=docs(6))
    assert "not opened in Word" in out["summary"] and "never say they are open" in out["summary"]
    assert "did not ask" not in out["summary"]


# =========================================================================== S5: one document alone


def test_one_document_alone_is_made_in_word_and_shown_as_before(com, runner, tmp_path):
    runner.drafts = DraftTracker("Summarise the article into a Word document on my desktop.")
    out = call(runner, "office.word_many", documents=docs(1))
    assert out["status"] == DONE and out["data"]["made_now"] == 1, out
    assert office.WORD in com.created  # Word made it, so the user sees it
    assert "not opened in Word" not in out["summary"]
    assert runner.last_doc is not None  # "make it shorter" means this one


def test_the_one_still_missing_of_several_is_a_file_like_the_others(com, runner, tmp_path):
    runner.drafts = DraftTracker("Summarise the three articles, each in its own Word document on my desktop.")
    assert call(runner, "office.word_many", documents=docs(2))["status"] == DONE
    out = call(runner, "office.word_many", documents=docs(3))
    assert out["status"] == DONE and out["data"]["made_now"] == 1 and out["data"]["made_before"] == 2
    assert no_word(com)


# =========================================================================== S6: a model on this PC


def local_ctx(provider: str) -> SkillContext:
    return SkillContext(settings=SimpleNamespace(provider=provider, fast_provider="", language="", ui_language="en",
                                                 base_urls={}))


def test_a_model_on_this_pc_is_asked_for_two_at_a_time_and_each_clock_starts_with_its_turn(monkeypatch):
    own = Model(delay=0.15)
    monkeypatch.setattr(summarize, "provider_for", own.provider)
    monkeypatch.setattr(summarize, "TIMEOUT_S", 0.4)  # six at once on a model that serves one or two would lose half
    out = run(summarize.summarize([(f"S{i}", f"story {i}") for i in range(6)], local_ctx("ollama:llama3.2")))
    assert own.peak == summarize.LOCAL_CONCURRENCY == 2
    assert all(out)


def test_a_cloud_model_is_still_asked_for_all_at_once(monkeypatch):
    own = Model(delay=0.05)
    monkeypatch.setattr(summarize, "provider_for", own.provider)
    monkeypatch.setattr(summarize, "fast_provider_for", lambda ctx: None)
    out = run(summarize.summarize([(f"S{i}", f"story {i}") for i in range(8)], CTX))
    assert all(out) and own.peak == 8


def test_what_the_fast_model_refuses_does_not_all_go_to_the_text_model_at_once(monkeypatch):
    two = Two(monkeypatch)
    two.fast.reply = lambda system, user: RuntimeError("429")
    two.own.delay = 0.05
    out = run(summarize.summarize([(f"S{i}", f"story {i}") for i in range(8)], CTX))
    assert all(out) and two.own.peak == summarize.FALLBACK_CONCURRENCY == 4


# =========================================================================== S7: which kinds the fast model writes


def test_a_spreadsheets_data_and_an_attached_file_are_summarised_by_the_text_model(monkeypatch):
    """Measured on 24 Dec 2026: the fast model repeated a sheet's rows and left a file's figures out."""
    two = Two(monkeypatch)
    out = run(summarize.summarize([("Sales.xlsx", "Region,Sales\nNorth,10\nSouth,12", "sheet"),
                                   ("Notes.docx", "Notes of the meeting.", "file"),
                                   ("S1", "This is story 1.", "article")], CTX))
    assert all(out)
    asked_of_own = " | ".join(two.own.systems())
    assert len(two.own.requests) == 2 and "a spreadsheet's data" in asked_of_own and "You summarise a file" in asked_of_own
    assert len(two.fast.requests) == 1 and "news story" in two.fast.systems()[0]


# =========================================================================== S8: the language of a kept summary


def kept_one(tmp_path: Path, language: str) -> tuple[dict, Path]:
    memory: dict = {}
    file = tmp_path / "one.docx"
    file.write_bytes(b"a document")
    summarize.keep(memory, "https://news.example.com/1", summarize.Summary("T", [{"style": "Normal", "text": "x"}]),
                   summarize.language_name(language, CTX.settings), file=str(file))
    return memory, file


@pytest.mark.parametrize("written, asked_for, reused", [
    ("english", "", True),  # the model named it in small letters for the documents, and not at all for the email
    ("english", "English", True),
    ("English", "en", True),
    ("en", "ENGLISH", True),
    ("ar", "", True),  # no language named for the email: the one the documents were written in
    ("Arabic", "arabic", True),
    ("en", "ar", False),
    ("ar", "English", False),
])
def test_a_kept_summary_is_used_whatever_its_language_is_called(tmp_path, written, asked_for, reused):
    memory, file = kept_one(tmp_path, written)
    assert (summarize.kept(memory, str(file), asked_for, CTX.settings) is not None) is reused


def test_the_language_by_its_name_in_any_case():
    assert summarize.language_name("english") == "English" and summarize.language_name("ARABIC") == "Arabic"
    assert summarize.language_name("en-GB") == "English" and summarize.language_name("Egyptian Arabic") == "Egyptian Arabic"


# =========================================================================== S9: only what was written now is kept


def test_a_document_that_was_not_written_again_keeps_the_summary_it_holds(world):
    paths = six_documents(world)
    world.runner.opened_tabs.pop(chains.ARTICLES_KEY)  # listed anew: the summaries are written again
    world.fast.reply = lambda system, user: Model.default(system, user).replace("What story", "Another telling of story")
    world.runner.drafts = DraftTracker(REQUEST + " on my desktop.")
    again = run(a_call(world.runner, "web.articles_to_docs", count=6))
    assert again["status"] == DONE and [d["made"] for d in again["data"]["documents"]] == ["earlier"] * 6, again["summary"]
    assert len(world.fast.requests) == 12  # the summaries were written again, the documents were not
    out = mail(world, attachments=paths)
    assert out["status"] == DONE
    body = world.web.drafts[-1]["body"]
    assert "What story 0 says, in short." in body and "Another telling" not in body  # what the attached files say


def test_one_kept_document_gives_the_start_of_a_long_summary_and_all_of_a_short_one(world, tmp_path):
    long = summarize.Summary("The harbour", [{"style": "Normal", "text": f"Paragraph {i}. " + "word " * 60} for i in range(4)])
    file = world.desktop / "The harbour.docx"
    docx_write.write(file, [(-63, "The harbour")] + [(-1, p["text"]) for p in long.paragraphs], [False] * 5)
    summarize.keep(world.runner.opened_tabs, "https://news.example.com/h", long, "English", file=str(file))
    out = mail(world, attachments=[str(file)])
    assert out["status"] == DONE and world.web.word_reads == []
    body = world.web.drafts[-1]["body"]
    assert "Paragraph 0." in body and "Paragraph 1." not in body  # "a short summary": the document holds the rest


# =========================================================================== S10: a file that cannot be written


def test_a_file_held_for_a_moment_is_written_at_the_second_try(tmp_path, monkeypatch):
    real, tries = os.replace, []

    def held(src: Any, dst: Any) -> None:
        tries.append(1)
        if len(tries) < 3:
            raise PermissionError(13, "in use")  # an antivirus or a sync client reading the new file
        real(src, dst)

    monkeypatch.setattr(docx_write.os, "replace", held)
    monkeypatch.setattr(docx_write, "RETRY_S", 0.01)
    target = tmp_path / "T.docx"
    docx_write.write(target, [(-63, "T"), (-1, "x")], [False, False])
    assert len(tries) == 3 and target.is_file() and not list(tmp_path.glob("~*"))


def test_a_folder_voxling_may_not_write_gets_its_document_through_word(com, runner, tmp_path, monkeypatch):
    """Controlled folder access lets Word write on the Desktop and no program it does not know."""

    def refuse(path, paras, rtl, title="", **more):
        raise PermissionError(13, "blocked")

    monkeypatch.setattr(docx_write, "write", refuse)
    out = call(runner, "office.word_new", title="T", text="x", path=str(tmp_path / "Desktop" / "T.docx"), file_only=True)
    assert out["status"] == DONE, out
    assert office.WORD in com.created and not out["data"].get("file_only")


def test_a_write_that_took_too_long_leaves_no_file_behind_later(runner, tmp_path, monkeypatch):
    monkeypatch.setattr(office, "FILE_WRITE_TIMEOUT_S", 0.1)
    real = docx_write._props

    def slow(title, paras):
        time.sleep(0.4)
        return real(title, paras)

    monkeypatch.setattr(docx_write, "_props", slow)
    target = tmp_path / "Documents" / "Late.docx"

    async def main() -> str:
        try:
            await office._word_file([(-63, "T"), (-1, "x")], target, "T")
        except office.OfficeError as exc:
            said = str(getattr(exc, "message", "") or exc)
        else:
            said = "written"
        await asyncio.sleep(0.6)
        return said

    assert "took too long" in run(main())
    assert not target.exists() and not list(target.parent.glob("~*"))


def test_half_a_character_is_left_out_like_other_text_xml_refuses(tmp_path):
    target = tmp_path / "S.docx"
    docx_write.write(target, [(-1, "before \ud83d after")], [False])
    assert docx_write.read_paragraphs(target) == [("", "before  after", False)]


# =========================================================================== S11: the user's paper and language


def parts(path: Path) -> dict[str, str]:
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n).decode("utf-8") for n in ("word/document.xml", "word/styles.xml", "word/settings.xml")}


@pytest.mark.parametrize("paper, size", [(9, 'w:w="11906" w:h="16838"'), (1, 'w:w="12240" w:h="15840"'),
                                         (5, 'w:w="12240" w:h="20160"'), (0, 'w:w="11906" w:h="16838"')])
def test_the_page_is_the_paper_of_the_users_region(tmp_path, monkeypatch, paper, size):
    monkeypatch.setattr(docx_write, "_region", lambda: (paper, "nl-NL"))
    target = tmp_path / "P.docx"
    docx_write.write(target, [(-1, "x")], [False])
    assert size in parts(target)["word/document.xml"]


def test_the_text_is_marked_with_the_users_language_not_always_us_english(tmp_path, monkeypatch):
    monkeypatch.setattr(docx_write, "_region", lambda: (9, "nl-NL"))
    target = tmp_path / "L.docx"
    docx_write.write(target, [(-1, "x")], [False])
    found = parts(target)
    assert 'w:val="nl-NL"' in found["word/styles.xml"] and "en-US" not in found["word/styles.xml"].split("<w:lang")[1][:40]
    monkeypatch.setattr(docx_write, "_region", lambda: (9, ""))  # not known: no language is claimed
    docx_write.write(target, [(-1, "x")], [False])
    assert "<w:lang w:bidi=" in parts(target)["word/styles.xml"]


def test_real_word_opens_an_english_and_an_arabic_file_without_repairing_them(private_com, tmp_path):
    """The read-back in the skill reads the file's own text. This is Word itself: a hidden one of the test's own,
    files the test wrote, opened with repairing turned off, so a file Word would have to mend fails here."""
    if not _installed(office.WORD):
        pytest.skip("Word is not installed")
    english = tmp_path / "English.docx"
    arabic = tmp_path / "Arabic.docx"
    docx_write.write(english, [(-63, "The harbour plan"), (-2, "Summary"), (-1, "It opened on Monday & cost <40>."),
                               (-49, "One point."), (-49, "Another point.")], [False] * 5, "The harbour plan")
    docx_write.write(arabic, [(-63, "ملخص الخبر"), (-1, "افتتح الجسر في 2026 بتكلفة 40 مليون دولار حسب Reuters اليوم."),
                              (-49, "النقطة الأولى.")], [True, True, True], "ملخص الخبر")

    def work() -> list[tuple[int, int, str]]:
        app = private_com.active(office.WORD) or private_com.create(office.WORD)
        app.DisplayAlerts = 0
        seen = []
        for path in (english, arabic):
            doc = app.Documents.Open(str(path), False, True, False, "", "", False, "", "", 0, 0, False, False)
            try:
                seen.append((int(doc.Paragraphs.Count), int(doc.Paragraphs(1).ReadingOrder),
                             str(doc.Paragraphs(1).Range.Text).strip()))
            finally:
                doc.Close(0)
        return seen

    seen = private_com.call(work, timeout=90)
    assert seen[0] == (5, 1, "The harbour plan")  # 1: left to right
    assert seen[1] == (3, 0, "ملخص الخبر")  # 0: right to left


# =========================================================================== S12: what was ready when the time ran out


def test_when_the_time_runs_out_what_is_complete_is_kept(world, monkeypatch, caplog):
    """The stories were found and read, three summaries were written, and the model hung on the other three: the
    call after the answer finds nothing again, reads nothing again and asks only for the three that are missing."""
    caplog.set_level(logging.INFO, logger="voxling.skills.chains")
    monkeypatch.setattr(chains, "PREPARE_S", 0.4)
    world.fast.delay = lambda text: 5.0 if any(f"story {i}." in text for i in (3, 4, 5)) else 0.0

    async def main() -> tuple[Any, dict]:
        world.runner.drafts = DraftTracker(REQUEST)
        await a_call(world.runner, "web.articles_to_docs", count=6)
        prep = world.runner.opened_tabs[chains.PREPARED_KEY]
        await asyncio.sleep(0.7)
        assert prep.task.done()
        world.fast.delay = 0.0
        assert world.runner.drafts.save.hear("desktop")
        return prep, await a_call(world.runner, "web.articles_to_docs", count=6)

    prep, done = run(main())
    assert prep.outcome == "part" and len(prep.links) == 6 and len(prep.pages) == 6 and len(prep.summaries) == 3
    assert done["status"] == DONE and done["data"]["made"] == 6, done["summary"]
    assert world.web.calls == ["web.links", "web.read", "web.open"]  # found and read once
    assert len(world.fast.requests) == 9  # six asked behind the question, then only the three that never came


def test_when_the_time_runs_out_while_reading_the_stories_found_are_kept(world, monkeypatch):
    monkeypatch.setattr(chains, "PREPARE_S", 0.3)

    async def slow_read(args: dict, ctx: Any) -> SkillResult:
        if not world.web.opened:
            world.web.calls.append("web.read")
            await asyncio.sleep(5.0)
        return await Web.read_pages(world.web, args, ctx)

    real = world.runner._registry["web.read"]
    monkeypatch.setattr(real, "do", slow_read)

    async def main() -> dict:
        world.runner.drafts = DraftTracker(REQUEST)
        await a_call(world.runner, "web.articles_to_docs", count=6)
        await asyncio.sleep(0.6)
        assert world.runner.drafts.save.hear("desktop")
        return await a_call(world.runner, "web.articles_to_docs", count=6)

    done = run(main())
    assert done["status"] == DONE and done["data"]["made"] == 6, done["summary"]
    assert world.web.calls.count("web.links") == 1  # the list is not fetched a second time


# =========================================================================== notes


def test_the_fast_model_of_a_service_that_passes_text_on_is_of_the_same_maker_or_the_users_own_choice():
    def spec(provider: str, fast: str = "") -> str:
        return summarize.fast_spec(SkillContext(settings=SimpleNamespace(provider=provider, fast_provider=fast,
                                                                         base_urls={})))

    assert spec("openrouter:google/gemini-4-neon") == ""  # never to another company than the user's model names
    assert spec("openrouter:anthropic/claude-opus-5.6") == "openrouter:anthropic/claude-haiku-5.5"
    assert spec("openrouter:google/gemini-4-neon", "openrouter:google/gemini-3.5-flash-lite") == \
        "openrouter:google/gemini-3.5-flash-lite"  # the fast model the user chose themself
    assert spec("gemini:gemini-4-neon") == "gemini:gemini-3.5-flash-lite"


def test_a_reply_cut_at_the_length_limit_loses_its_unfinished_end(monkeypatch):
    own = Model(reply=lambda system, user: "TITLE: T\nA whole first paragraph.\nA second one that stops in the mid")
    made = own.provider

    def cut(ctx: Any) -> Any:
        p = made(ctx)
        p.last_stop_reason = "length"
        return p

    monkeypatch.setattr(summarize, "provider_for", cut)
    monkeypatch.setattr(summarize, "fast_provider_for", lambda ctx: None)
    out = run(summarize.summarize([("S1", "story 1")], CTX))
    assert [p["text"] for p in out[0].paragraphs] == ["A whole first paragraph."]


def test_the_files_written_can_be_undone(com, runner, tmp_path):
    target = tmp_path / "Documents" / "U.docx"
    out = run(office._word_file([(-63, "T"), (-1, "x")], target, "T"))
    assert out.ok and out.undo and out.undo[0]["skill"] == "undo.recycle_created"
    assert out.undo[0]["args"]["paths"] == [str(target)]


def test_each_file_of_a_batch_is_on_the_receipt_with_its_undo(com, runner, tmp_path):
    from voxling.brain import receipt

    ledger = receipt.JobLedger()
    token = receipt.CURRENT.set(ledger)
    try:
        runner.drafts = DraftTracker("Summarise the three articles, each in its own Word document on my desktop.")
        out = call(runner, "office.word_many", documents=docs(3))
    finally:
        receipt.CURRENT.reset(token)
    assert out["status"] == DONE
    undone = [e.undo[0] for e in ledger.entries if e.skill == "office.word_new" and e.undo]
    assert [u["skill"] for u in undone] == ["undo.recycle_created"] * 3
    assert [u["args"]["paths"][0] for u in undone] == out["data"]["paths"]


def test_keeping_and_looking_up_do_not_read_the_disk_on_the_loop(world, monkeypatch):
    """The size and time of a file on a network folder or a sleeping disk can take seconds: read in a thread."""
    import threading

    main_thread = threading.get_ident()
    where: list[bool] = []
    real = summarize._stamp

    def watched(path: str) -> Any:
        where.append(threading.get_ident() == main_thread)
        return real(path)

    monkeypatch.setattr(summarize, "_stamp", watched)
    paths = six_documents(world)
    kept_at = len(where)
    out = mail(world, attachments=paths)
    assert out["status"] == DONE and kept_at >= 6 and len(where) >= kept_at + 6 and not any(where)
