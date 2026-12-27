"""Six summaries in six Word documents, then the email: fast, and asked once (24 Dec 2026).

That day the job took 47 s after two questions asked one after the other, and the email step then read the six
documents back and had the summaries written a second time (19 s). What these tests hold on to:

* a Word document written as its file (``skills.docx_write``): the parts Word expects, the styles by their names,
  Arabic right to left, read back from the file; ``office.word_new`` with ``file_only`` and ``office.word_many`` never
  start Word, and the documents are opened only when the user asked to see them;
* summaries on the fast model of the user's own service first, the text model for one that did not come, all of a
  job at once;
* what was summarised is kept with its document: the email step reads no file back and asks no model again, unless
  the document changed or another language is wanted;
* while the user is asked where to save, the stories are found, read and summarised; nothing the user can see changes
  before the answer, and a step that would need their yes is not done behind their back;
* one question for the news site and the place to save (``brain.live.asked``).

Every model, site, browser and Word here is a fake, except the two tests marked "real Word", which start a hidden Word
of their own (never the user's) and are skipped while Word is open.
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
from xml.etree import ElementTree as ET

import pytest

from tests import test_live_session as live
from tests.test_articles_to_docs import docs, no_word
from tests.test_asked import _done, _ended, _hand, _say
from tests.test_live_job_brain import _brain
from tests.test_live_job_worker import ScriptModel
from tests.test_skill_summaries import CTX, Model
from tests.test_skills_office import _installed, com, ctx, private_com  # noqa: F401
from voxling.brain.live import asked
from voxling.core.config import Settings
from voxling.skills import chains, docx_write, office, summarize
from voxling.skills.base import REGISTRY, FunctionSkill, Risk, SkillResult, load_all
from voxling.skills.runner import ASKING, DONE, DraftTracker, SkillRunner

load_all()

W = docx_write.W
ARABIC = "هذا ملخص قصير عن الجسر الجديد في المدينة."
MIXED = "افتتح الجسر في 2026 بتكلفة 40 مليون دولار حسب Reuters اليوم."


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# =========================================================================== the file itself


PARAS: list[tuple[int | str | None, str]] = [
    (-63, "The harbour plan"), (-2, "Summary"), (-1, "The council voted on Tuesday."), (-49, "Cost: 40 million."),
    (-49, "Work starts in March."), (-50, "First step"), (-181, "A quote."), ("Heading 2", "What comes next"),
    ("no such style", "A last line.")]


def written(tmp_path: Path, paras=PARAS, rtl=None, title="The harbour plan") -> Path:
    path = tmp_path / "doc.docx"
    docx_write.write(path, list(paras), rtl if rtl is not None else [False] * len(paras), title)
    return path


def test_the_file_is_a_word_document_with_every_part_word_expects(tmp_path):
    path = written(tmp_path)
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        parts = {name: z.read(name) for name in names}
    assert names == {"[Content_Types].xml", "_rels/.rels", "word/document.xml", "word/_rels/document.xml.rels",
                     "word/styles.xml", "word/numbering.xml", "word/settings.xml", "word/theme/theme1.xml",
                     "docProps/core.xml", "docProps/app.xml"}
    for name, data in parts.items():
        ET.fromstring(data)  # every part is well-formed XML
    types = parts["[Content_Types].xml"].decode()
    assert all(f'PartName="/{n}"' in types for n in names if n.startswith(("word/", "docProps/")) and "_rels" not in n)
    rels = parts["word/_rels/document.xml.rels"].decode()
    assert all(t in rels for t in ("numbering.xml", "styles.xml", "settings.xml", "theme/theme1.xml"))
    assert "<dc:title>The harbour plan</dc:title>" in parts["docProps/core.xml"].decode()
    assert not list(tmp_path.glob("~*"))  # no half-written file is left beside it


def test_each_paragraph_has_its_style_by_the_name_word_knows(tmp_path):
    back = docx_write.read_paragraphs(written(tmp_path))
    assert [s for s, _t, _r in back] == ["Title", "Heading1", "", "ListBullet", "ListBullet", "ListNumber", "Quote",
                                         "Heading2", ""]  # a style Word would not know stays Normal
    assert [t for _s, t, _r in back] == [t for _s, t in PARAS]
    with zipfile.ZipFile(tmp_path / "doc.docx") as z:
        styles = ET.fromstring(z.read("word/styles.xml"))
        numbering = z.read("word/numbering.xml").decode()
    names = {s.get(f"{{{W}}}styleId"): s.find(f"{{{W}}}name").get(f"{{{W}}}val") for s in styles.iter(f"{{{W}}}style")}
    assert names["Title"] == "Title" and names["Heading1"] == "heading 1" and names["ListBullet"] == "List Bullet"
    assert names["ListNumber"] == "List Number" and names["Quote"] == "Quote" and names["Normal"] == "Normal"
    assert 'w:pStyle w:val="ListBullet"' in numbering and 'w:pStyle w:val="ListNumber"' in numbering  # Word's own lists


@pytest.mark.parametrize("style, sid", [(-63, "Title"), (-75, "Subtitle"), (-2, "Heading1"), (-5, "Heading4"),
                                        (-49, "ListBullet"), (-50, "ListNumber"), (-181, "Quote"), (-1, ""), (None, ""),
                                        ("Title", "Title"), ("heading 3", "Heading3"), ("List  Bullet", "ListBullet"),
                                        ("list_number", "ListNumber"), ("Fancy", ""), (-999, "")])
def test_styles_by_words_number_and_name(style, sid):
    assert docx_write.style_id(style) == sid


def test_arabic_reads_right_to_left_word_by_word_as_word_marks_it(tmp_path):
    path = written(tmp_path, [(-63, "ملخص الخبر"), (-1, MIXED), (-1, "An English line.")], [True, True, False])
    back = docx_write.read_paragraphs(path)
    assert [r for _s, _t, r in back] == [True, True, False] and back[1][1] == MIXED
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    second = list(root.iter(f"{{{W}}}p"))[1]
    runs = [("".join(t.text or "" for t in r.iter(f"{{{W}}}t")),
             r.find(f"{{{W}}}rPr/{{{W}}}rtl") is not None) for r in second.iter(f"{{{W}}}r")]
    assert ("افتتح", True) in runs and ("Reuters", False) not in [(t.strip(), r) for t, r in runs if r]
    assert all(rtl for text, rtl in runs if docx_write._RTL_WORD.fullmatch(text))  # every Arabic word is marked
    assert not any(rtl for text, rtl in runs if any(ch.isascii() and ch.isalnum() for ch in text))  # no Latin word or number
    third = list(root.iter(f"{{{W}}}p"))[2]
    assert third.find(f"{{{W}}}pPr") is None  # a left-to-right Normal paragraph carries nothing extra


def test_text_that_xml_refuses_is_left_out_and_the_rest_survives(tmp_path):
    odd = 'A & B <c> "d" \x00\x0b with a\ttab\nand a second line  with two spaces '
    back = docx_write.read_paragraphs(written(tmp_path, [(-1, odd)]))
    assert back == [("", 'A & B <c> "d"  with a\ttab and a second line  with two spaces ', False)]


def test_a_write_that_fails_leaves_no_file_and_no_half_file(tmp_path, monkeypatch):
    path = tmp_path / "doc.docx"

    def refuse(src, dst):
        raise PermissionError("in use")

    monkeypatch.setattr(docx_write.os, "replace", refuse)
    with pytest.raises(OSError):
        docx_write.write(path, list(PARAS), [False] * len(PARAS))
    assert list(tmp_path.iterdir()) == []


# =========================================================================== office.word_new, as a file


@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "voxling"))
    for folder in ("Documents", "Desktop"):
        (tmp_path / folder).mkdir(exist_ok=True)
    r = SkillRunner(Settings())
    r.home = tmp_path
    return r


def call(r: SkillRunner, name: str, **args: Any) -> dict:
    return run(r.call(name, args, mode="background"))


def test_word_new_as_a_file_never_starts_word_and_reads_itself_back(com, runner, tmp_path):
    target = tmp_path / "Documents" / "Bridge.docx"
    out = call(runner, "office.word_new", title="The bridge", paragraphs=[{"style": "Heading 1", "text": "Summary"},
                                                                         {"text": "It opened on Monday."},
                                                                         {"style": "List Bullet", "text": "Cost: 40."}],
               path=str(target), file_only=True)
    assert out["status"] == DONE and out["verified"] is True, out
    assert no_word(com) and target.is_file()
    assert out["data"]["file_only"] is True and out["data"]["path"] == str(target) and out["data"]["paragraphs"] == 4
    assert "not open in Word" in out["summary"] and "4 paragraphs" in out["seen"]
    assert docx_write.read_paragraphs(target) == [("Title", "The bridge", False), ("Heading1", "Summary", False),
                                                  ("", "It opened on Monday.", False), ("ListBullet", "Cost: 40.", False)]
    assert runner.last_doc is None  # "add a line to it" later does not mean a file Word never had open
    assert any(m["path"] == str(target) for m in runner.made)  # files.find and attachments still know it


def test_without_file_only_or_for_another_format_word_makes_it_as_before(com, runner, tmp_path):
    out = call(runner, "office.word_new", title="Notes", text="A line.")
    assert out["status"] == DONE and office.WORD in com.created and not out["data"].get("file_only")
    assert "file_only" not in str(REGISTRY["office.word_new"].params.get("required") or [])
    assert REGISTRY["office.word_new"].params["properties"]["file_only"].get("x-unlisted") is True  # not in the catalogue


def test_arabic_written_as_a_file_is_checked_for_its_direction(com, runner, tmp_path):
    target = tmp_path / "Documents" / "ar.docx"
    out = call(runner, "office.word_new", title="ملخص الخبر", paragraphs=[{"text": ARABIC}, {"text": "Source: Reuters"}],
               path=str(target), file_only=True)
    assert out["status"] == DONE and out["verified"] is True, out
    assert "2 paragraphs read right to left" in out["seen"]
    assert [r for _s, _t, r in docx_write.read_paragraphs(target)] == [True, True, False]


def test_a_folder_that_voxling_cannot_write_gets_its_document_through_word(com, runner, tmp_path, monkeypatch):
    def refuse(path, paras, rtl, title="", **more):
        raise PermissionError("no")

    monkeypatch.setattr(docx_write, "write", refuse)
    out = call(runner, "office.word_new", title="T", text="x", path=str(tmp_path / "Documents" / "T.docx"), file_only=True)
    assert out["status"] == DONE and office.WORD in com.created and not out["data"].get("file_only")


# =========================================================================== office.word_many: files, shown when asked


def test_six_documents_are_six_files_in_well_under_a_second(com, runner, tmp_path):
    runner.drafts = DraftTracker("Summarise the six articles, each in its own Word document on my desktop.")
    started = time.perf_counter()
    out = call(runner, "office.word_many", documents=docs(6))
    took = time.perf_counter() - started
    assert out["status"] == DONE and out["verified"] is True and out["data"]["made_now"] == 6, out
    assert no_word(com) and len(list((tmp_path / "Desktop").glob("*.docx"))) == 6
    assert out["data"]["shown"] == 0 and "never say they are open" in out["summary"]
    assert "6 Word documents asked, 6 made" in out["count_check"]
    print(f"\n[timing] office.word_many of 6 documents, written as files: {took:.2f} s")
    assert took < 3.0  # 21 s through Word on 24 Dec 2026; about 0.2 s here


def test_they_are_opened_in_word_only_when_the_user_asked_to_see_them(com, runner, tmp_path, monkeypatch):
    opened: list[str] = []

    async def open_it(args, ctx):
        opened.append(str(args.get("path")))
        return SkillResult(True, "Opened it in Word.", {"document": Path(str(args.get("path"))).name}, verified=True)

    monkeypatch.setattr(REGISTRY["office.word_open"], "do", open_it)
    runner.drafts = DraftTracker("Summarise the three articles, each in its own Word document on my desktop, and open them.")
    out = call(runner, "office.word_many", documents=docs(3))
    assert out["status"] == DONE and out["data"]["shown"] == 3, out
    assert opened == out["data"]["paths"] and "They are open in Word." in out["summary"] and out["data"]["open"] == 3
    opened.clear()
    runner.drafts = DraftTracker("Now three more, each in its own Word document on my desktop.")
    out = call(runner, "office.word_many", documents=docs(3, start=4))
    assert out["status"] == DONE and out["data"]["shown"] == 0 and opened == []


@pytest.mark.parametrize("request_text", [
    "summarise each article into its own Word document and open them",
    "make a document for each story, then show me the documents",
    "put each summary in a Word file and open the files",
    "write the six summaries in Word so I can see them",
    "resume cada noticia en un documento de Word y ábrelos",
    "haz un documento por noticia y muéstrame los documentos",
    "résume chaque article dans un document Word et ouvre-les",
    "mets chaque résumé dans un fichier Word puis ouvre les documents",
    "vat elk artikel samen in een eigen Word-document en laat ze zien",
    "maak voor elk artikel een document en open de documenten",
    "لخص كل خبر في مستند وورد وافتحهم",
    "اكتب كل ملخص في ملف وورد ثم افتح الملفات",
])
def test_words_that_ask_to_see_the_documents(request_text):
    assert chains.wants_shown(request_text)


@pytest.mark.parametrize("request_text", [
    "Open the top six news articles, summarise each into its own Word document, then email them",
    "open the six stories in tabs and put each summary in a Word document on my desktop",
    "summarise each article into its own Word document",
    "open the news and make a document for each of the top five",
    "abre las seis noticias principales y resume cada una en un documento de Word",
    "ouvre les six premiers articles et résume chacun dans un document Word",
    "open de zes bovenste artikelen en vat elk samen in een Word-document",
    "افتح اهم ستة اخبار ولخص كل واحد في مستند وورد",
    "", "save them on my desktop",
])
def test_words_that_do_not(request_text):
    assert not chains.wants_shown(request_text)


@pytest.mark.skipif(not _installed("Word.Application"), reason="real Office: Word is not installed")
def test_real_word_opens_the_written_file_with_its_styles_lists_and_arabic(private_com, tmp_path):
    """A hidden Word of its own opens what ``docx_write`` wrote and sees the paragraphs under the styles' own names,
    the points as a list, and the Arabic paragraph right to left."""
    if office.process_running("WINWORD.EXE"):
        pytest.skip("Word is open; Windows would hand back the user's own Word")
    paras = [(-63, "The harbour plan"), (-2, "Summary"), (-1, "The council voted."), (-49, "Cost: 40 million."),
             (-1, ARABIC)]
    path = tmp_path / "written.docx"
    docx_write.write(path, paras, [False, False, False, False, True], "The harbour plan")

    def look() -> list[tuple[str, str, int, int]]:
        app = private_com.active(office.WORD) or private_com.create(office.WORD)
        doc = app.Documents.Open(str(path), False, True, False)  # no conversion dialog, read-only, not in the recent list
        try:
            return [(str(p.Style.NameLocal), str(p.Range.Text).rstrip("\r"), int(p.Range.ListFormat.ListType),
                     int(p.ReadingOrder)) for p in doc.Paragraphs]
        finally:
            doc.Close(False)

    try:
        seen = private_com.call(look, 60)
    except AttributeError:
        pytest.skip("this hidden Word cannot be driven here")
    assert [t for _s, t, _l, _r in seen] == [t for _s, t in paras]
    assert [s for s, _t, _l, _r in seen] == ["Title", "Heading 1", "Normal", "List Bullet", "Normal"]
    assert seen[3][2] != 0 and seen[2][2] == 0  # the point is a list item of Word's own; the paragraph is not
    assert [r for _s, _t, _l, r in seen] == [1, 1, 1, 1, 0]  # wdReadingOrderRtl is 0: only the Arabic paragraph


# =========================================================================== summaries: the fast model first


class Two:
    """The fast model and the user's text model, each a fake ``Model``."""

    def __init__(self, monkeypatch) -> None:
        self.fast, self.own = Model(), Model()
        monkeypatch.setattr(summarize, "provider_for", self.own.provider)
        monkeypatch.setattr(summarize, "fast_provider_for", self.fast.provider)


@pytest.fixture
def two(monkeypatch) -> Two:
    return Two(monkeypatch)


ITEMS = [(f"S{i}", f"This is story {i}.") for i in range(1, 7)]


def test_every_summary_is_asked_of_the_fast_model_and_the_text_model_is_left_alone(two, caplog):
    caplog.set_level(logging.INFO, logger="voxling.skills.summarize")
    two.fast.delay = 0.02
    out = run(summarize.summarize(ITEMS, CTX))
    assert [s.title for s in out] == [f"Summary of story {i}" for i in range(1, 7)]
    assert len(two.fast.requests) == 6 and two.own.requests == []
    assert two.fast.peak == 6  # all six at once
    assert two.fast.closed == 6 and two.own.closed == 1  # the text model's provider, made for the check, is closed unused
    assert "summaries: 6 of 6 written in English" in caplog.text and "(fast model)" in caplog.text


def test_one_the_fast_model_does_not_write_is_asked_of_the_text_model_once(two, caplog):
    caplog.set_level(logging.INFO, logger="voxling.skills.summarize")
    two.fast.reply = lambda system, user: RuntimeError("busy") if "story 3" in user else Model.default(system, user)
    out = run(summarize.summarize(ITEMS, CTX))
    assert all(out) and out[2].title == "Summary of story 3"
    assert len(two.fast.requests) == 6 and len(two.own.requests) == 1 and "story 3" in two.own.texts()[0]
    assert "1 asked of the text model" in caplog.text


def test_a_fast_model_that_takes_too_long_is_not_waited_for(two, monkeypatch):
    monkeypatch.setattr(summarize, "FAST_TIMEOUT_S", 0.2)
    two.fast.delay = lambda text: 5.0 if "story 2" in text else 0.0
    started = time.perf_counter()
    out = run(summarize.summarize(ITEMS[:3], CTX))
    assert all(out) and len(two.own.requests) == 1 and time.perf_counter() - started < 3.0


def test_neither_model_wrote_it_is_none_and_the_others_are_kept(two):
    two.fast.reply = two.own.reply = lambda system, user: (RuntimeError("no") if "story 4" in user
                                                          else Model.default(system, user))
    out = run(summarize.summarize(ITEMS, CTX))
    assert [s is not None for s in out] == [True, True, True, False, True, True]
    assert len(two.own.requests) == 1  # asked once, never in a loop


def test_which_model_is_the_fast_one():
    def spec(**settings: Any) -> str:
        values = {"provider": "gemini:gemini-4-neon", "fast_provider": "", "base_urls": {}}
        return summarize.fast_spec(SimpleNamespace(settings=SimpleNamespace(**{**values, **settings})))

    assert spec() == "gemini:gemini-3.5-flash-lite"  # the service's own fast model
    assert spec(fast_provider="gemini:gemini-3.8-flash") == "gemini:gemini-3.8-flash"  # the user's choice
    assert spec(fast_provider="openai:gpt-x-mini") == "gemini:gemini-3.5-flash-lite"  # never another cloud service
    assert spec(provider="gemini:gemini-3.5-flash-lite") == ""  # it is the text model itself: asked once, not twice
    assert spec(provider="") == "" and summarize.fast_spec(SimpleNamespace(settings=None)) == ""


def test_no_fast_model_without_a_key_and_none_in_private_mode_on_this_pc():
    from voxling.core import private

    no_key = SimpleNamespace(settings=SimpleNamespace(provider="gemini:gemini-4-neon", fast_provider="", base_urls={},
                                                      spend_limit_day=0.0, spend_limit_month=0.0,
                                                      spend_limit_conversation=0.0),
                             secrets=SimpleNamespace(get=lambda name: ""))
    assert summarize.fast_provider_for(no_key) is None
    keyed = SimpleNamespace(settings=no_key.settings, secrets=SimpleNamespace(get=lambda name: "test-key-not-real"))
    private.start(local=True)
    try:
        assert summarize.fast_provider_for(keyed) is None
    finally:
        private.end()


def test_the_least_thinking_and_a_summary_of_paragraphs():
    assert summarize.EFFORT == "minimal" and summarize.CONCURRENCY == chains.MANY_MAX
    system = summarize._system("article", "English")
    assert "3 or 4 short paragraphs" in system and "Keep every figure exactly as the text gives it" in system
    assert "never add a fact, number, name, date or opinion that is not in it" in system


def test_the_short_form_of_a_summary():
    s = summarize.Summary("T", [{"style": "Normal", "text": "What happened."}, {"style": "Normal", "text": "More."},
                                {"style": "Normal", "text": "https://news.example.com/x"}])
    assert s.short().paragraphs == [{"style": "Normal", "text": "What happened."}] and s.short().title == "T"
    points = summarize.Summary("T", [{"style": "List Bullet", "text": f"Point {i}."} for i in range(4)])
    assert [p["text"] for p in points.short().paragraphs] == ["Point 0.", "Point 1."]
    only_link = summarize.Summary("T", [{"style": "Normal", "text": "https://news.example.com/x"}])
    assert only_link.short() is only_link


# =========================================================================== kept for the conversation


def a_summary(n: int = 1) -> summarize.Summary:
    return summarize.Summary(f"Story {n}", [{"style": "Normal", "text": f"What story {n} says."},
                                           {"style": "Normal", "text": "More of it."}])


def test_a_summary_is_kept_with_its_document_until_the_document_changes(tmp_path):
    memory: dict = {}
    file = tmp_path / "Story 1.docx"
    file.write_bytes(b"first")
    assert not summarize.any_kept(memory) and summarize.kept(memory, file) is None
    summarize.keep(memory, "https://news.example.com/1", a_summary(), "English", file=str(file))
    assert summarize.any_kept(memory)
    assert summarize.kept(memory, str(file), "", CTX.settings).title == "Story 1"
    assert summarize.kept(memory, str(file).upper(), "en", CTX.settings) is not None  # the same file, written another way
    assert summarize.kept(memory, tmp_path / "Other.docx", "", CTX.settings) is None
    assert summarize.kept(memory, str(file), "ar", CTX.settings) is None  # another language is wanted now
    time.sleep(0.02)
    file.write_bytes(b"the user changed it")
    assert summarize.kept(memory, str(file), "", CTX.settings) is None  # read and summarised anew
    file.unlink()
    assert summarize.kept(memory, str(file), "", CTX.settings) is None


def test_kept_summaries_grow_old_and_never_pile_up(tmp_path, monkeypatch):
    memory: dict = {}
    now = [1000.0]
    monkeypatch.setattr(summarize.time, "monotonic", lambda: now[0])
    files = []
    for i in range(summarize.KEPT_MAX + 5):
        f = tmp_path / f"{i}.docx"
        f.write_bytes(b"x")
        files.append(f)
        now[0] += 1
        summarize.keep(memory, f"u{i}", a_summary(i), "English", file=str(f))
    held = memory[summarize.KEPT_KEY]
    assert len(held) == summarize.KEPT_MAX and summarize.kept(memory, files[0], "", CTX.settings) is None
    assert summarize.kept(memory, files[-1], "", CTX.settings) is not None
    now[0] += summarize.KEPT_S + 1
    assert summarize.kept(memory, files[-1], "", CTX.settings) is None
    summarize.keep(memory, "new", a_summary(), "English", file=str(files[0]))
    assert len(memory[summarize.KEPT_KEY]) == 1  # the old ones went when the next was kept


# =========================================================================== the whole job on stand-ins


STORIES = [(f"Story {i} about the plan", f"This is story {i}. " + "The council met and decided. " * 40) for i in range(6)]
URLS = [f"https://news.example.com/story-{i}" for i in range(6)]
REQUEST = "Open Example News, take the top six news articles and summarise each into its own Word document"


class Web:
    """The news site, the browser and the email page: what each was asked, and when."""

    def __init__(self, *, read_needs_tabs: tuple[int, ...] = (), ask_to_read: bool = False, slow: float = 0.0) -> None:
        self.calls: list[str] = []
        self.opened: list[str] = []
        self.read: list[list[str]] = []
        self.drafts: list[dict[str, Any]] = []
        self.word_reads: list[str] = []
        self.read_needs_tabs, self.ask_to_read, self.slow = read_needs_tabs, ask_to_read, slow

    async def links(self, args: dict, ctx: Any) -> SkillResult:
        self.calls.append("web.links")
        await asyncio.sleep(self.slow)
        links = [{"n": i + 1, "text": STORIES[i][0], "url": URLS[i]} for i in range(int(args.get("count") or 6))]
        return SkillResult(True, f"{len(links)} article links.", {"links": links, "page_url": "https://news.example.com/",
                                                                  "page_title": "Example News"}, verified=True)

    async def open(self, args: dict, ctx: Any) -> SkillResult:
        self.calls.append("web.open")
        self.opened += [str(u) for u in args.get("urls") or []]
        return SkillResult(True, f"Opened {len(args['urls'])} pages in new tabs.", {"opened": list(args["urls"])},
                           verified=True)

    async def read_pages(self, args: dict, ctx: Any) -> SkillResult:
        self.calls.append("web.read")
        urls = [str(u) for u in args.get("urls") or []]
        self.read.append(urls)
        await asyncio.sleep(self.slow)
        pages = []
        for n, url in enumerate(urls):
            i = URLS.index(url)
            if i in self.read_needs_tabs and url not in self.opened:  # the site hands it out only to the browser
                pages.append({"n": n + 1, "url": url, "title": "", "host": "news.example.com", "text": "", "ok": False,
                              "why": "the site refused"})
            else:
                pages.append({"n": n + 1, "url": url, "title": STORIES[i][0], "headline": STORIES[i][0],
                              "host": "news.example.com", "text": STORIES[i][1]})
        good = sum(1 for p in pages if p["text"])
        return SkillResult(good > 0, f"Read {good} of {len(pages)} pages.", {"pages": pages, "read": good})

    async def draft(self, args: dict, ctx: Any) -> SkillResult:
        self.calls.append("web.mail_draft")
        self.drafts.append(dict(args))
        return SkillResult(True, "Opened a Gmail draft with the files attached. Not sent.",
                           {"draft_state": "open", "attachments": list(args.get("attachments") or [])}, verified=True)

    async def word_read(self, args: dict, ctx: Any) -> SkillResult:
        path = Path(str(args.get("path") or args.get("document")))
        self.word_reads.append(path.name)
        blocks = [{"text": t} for _s, t, _r in docx_write.read_paragraphs(path)]
        return SkillResult(True, f"Read {path.name}.", {"document": path.name, "blocks": blocks})

    def install(self, runner: SkillRunner) -> None:
        registry = dict(runner.registry)
        for name, do, changes in (("web.links", self.links, False), ("web.open", self.open, True),
                                  ("web.read", self.read_pages, False), ("web.mail_draft", self.draft, True),
                                  ("office.word_read", self.word_read, False)):
            real = registry[name]
            risky = self.ask_to_read and name == "web.read"
            registry[name] = FunctionSkill(name, real.summary, dict(real.params or {}), do,
                                           describe_fn=lambda a, _n=name: _n,
                                           risk_fn=lambda a, c, _r=risky: Risk("confirm", "asks first") if _r else Risk("safe"),
                                           read_only=not changes)
        runner._registry = registry


@pytest.fixture
def world(com, runner, tmp_path, monkeypatch):
    """A runner whose web skills are the stand-ins, with a fast model and a text model that are fakes."""
    two = Two(monkeypatch)
    web = Web()
    web.install(runner)
    monkeypatch.setattr(chains, "_front_title", lambda: "Example News - Google Chrome")  # never the windows of this PC
    return SimpleNamespace(runner=runner, web=web, fast=two.fast, own=two.own, com=com, desktop=tmp_path / "Desktop",
                           home=tmp_path)


async def a_call(runner: SkillRunner, name: str, confirm: Any = None, **args: Any) -> dict:
    return await runner.call(name, args, mode="background", confirm=confirm)


def test_site_and_place_given_six_summaries_in_six_documents_in_one_call(world):
    world.runner.drafts = DraftTracker(REQUEST + " on my desktop.")
    out = run(a_call(world.runner, "web.articles_to_docs", count=6))
    assert out["status"] == DONE and out["verified"] is True and out["data"]["made"] == 6, out["summary"]
    assert world.web.calls == ["web.links", "web.open", "web.read"]
    assert len(world.fast.requests) == 6 and world.own.requests == [] and no_word(world.com)
    assert len(list(world.desktop.glob("*.docx"))) == 6
    assert "6 Word documents asked, 6 made" in out["count_check"]
    assert "not opened in Word" in out["summary"]


# --------------------------------------------------------------------------- the email step uses what was written


def mail(world, **args: Any) -> dict:
    world.runner.drafts = DraftTracker("Now put a short summary of those articles in a new Gmail email and attach the six documents.")
    return run(a_call(world.runner, "web.mail_with_files", service="gmail", summary=True, **args))


def six_documents(world, **args: Any) -> list[str]:
    world.runner.drafts = DraftTracker(REQUEST + " on my desktop.")
    out = run(a_call(world.runner, "web.articles_to_docs", count=6, **args))
    assert out["status"] == DONE and out["data"]["made"] == 6, out["summary"]
    return list(out["data"]["paths"])


def test_the_email_step_reads_no_document_back_and_asks_no_model_again(world, caplog):
    paths = six_documents(world)
    asked_before = len(world.fast.requests)
    caplog.set_level(logging.INFO, logger="voxling.skills.chains")
    started = time.perf_counter()
    out = mail(world, attachments=paths)
    took = time.perf_counter() - started
    assert out["status"] == DONE, out["summary"]
    assert world.web.word_reads == [] and len(world.fast.requests) == asked_before and world.own.requests == []
    draft = world.web.drafts[-1]
    assert draft["attachments"] == paths
    body = draft["body"]
    for i in range(6):
        assert f"## Summary of story {i}" in body and f"What story {i} says, in short." in body
    assert "One point of story" not in body and "news.example.com" not in body  # the short form: the documents hold the rest
    assert "6 kept from earlier in this conversation, 0 read and written now" in caplog.text
    assert "used the summaries of 6 files written earlier" in str(out["data"]) or out["ok"]
    print(f"\n[timing] the email step's own share (reading and body text) for 6 documents: {took:.2f} s")
    assert took < 2.0  # 18.8 s on 24 Dec 2026


def test_a_document_changed_since_is_read_and_summarised_again_and_only_that_one(world):
    paths = six_documents(world)
    asked_before = len(world.fast.requests)
    time.sleep(0.02)
    docx_write.write(Path(paths[2]), [(-63, "Rewritten"), (-1, "The user rewrote this document.")], [False, False])
    world.own.reply = lambda system, user: "TITLE: The rewritten one\nWhat the user wrote, in short."
    out = mail(world, attachments=paths)
    assert out["status"] == DONE, out["summary"]
    # a file read back is asked of the text model, as before (the fast model writes news stories only)
    assert world.web.word_reads == [Path(paths[2]).name] and len(world.fast.requests) == asked_before
    assert len(world.own.requests) == 1 and "The user rewrote this document." in world.own.texts()[-1]
    body = world.web.drafts[-1]["body"]
    assert "## The rewritten one\n\nWhat the user wrote, in short." in body and "What story 2 says" not in body
    assert all(f"## Summary of story {i}" in body for i in (0, 1, 3, 4, 5))


def test_another_language_for_the_email_is_written_anew(world):
    paths = six_documents(world)
    out = mail(world, attachments=paths[:2], language="ar")
    assert out["status"] == DONE and len(world.web.word_reads) == 2
    assert len(world.own.requests) == 2 and all("Write in Arabic" in s for s in world.own.systems())


def test_a_file_this_conversation_never_summarised_goes_the_old_way(world):
    other = world.desktop / "Notes.docx"
    docx_write.write(other, [(-63, "Notes"), (-1, "This is story 7. Some notes of the user's own.")], [False, False])
    out = mail(world, attachments=[str(other)])
    assert out["status"] == DONE and world.web.word_reads == ["Notes.docx"]
    assert len(world.own.requests) == 1 and world.fast.requests == []
    assert "What story 7 says, in short." in world.web.drafts[-1]["body"]


def test_one_kept_document_alone_gives_its_whole_summary(world):
    paths = six_documents(world)
    out = mail(world, attachments=paths[:1])
    assert out["status"] == DONE and world.web.word_reads == []
    body = world.web.drafts[-1]["body"]
    assert "What story" in body and "- One point of story" in body  # one document: all of its summary


# --------------------------------------------------------------------------- while the user is asked where to save


async def asked_then_answered(world, *, wait: float = 0.6, confirm: Any = None, answer: str = "On the desktop.",
                              second: dict | None = None, also: Any = None) -> tuple[dict, dict, dict[str, Any]]:
    world.runner.drafts = DraftTracker(REQUEST)
    first = await a_call(world.runner, "web.articles_to_docs", confirm, count=6)
    during: dict[str, Any] = {}
    await asyncio.sleep(wait)  # the voice asks, the user answers
    during.update(calls=list(world.web.calls), summaries=len(world.fast.requests), opened=list(world.web.opened),
                  files=len(list(world.home.rglob("*.docx"))))
    if also is not None:
        during["also"] = also()
    assert world.runner.drafts.save.hear(answer)
    done = await a_call(world.runner, "web.articles_to_docs", confirm, **(second or {"count": 6}))
    return first, done, during


def test_while_the_place_is_asked_the_stories_are_found_read_and_summarised(world, caplog):
    caplog.set_level(logging.INFO, logger="voxling.skills.chains")
    first, done, during = run(asked_then_answered(world))
    assert first["status"] == ASKING and first["data"]["needs_place"] is True and first["data"]["preparing"] is True
    assert "only the saving waits for the answer" in first["summary"]
    # before the answer: found, read and summarised; no tab opened, no file made, Word not started
    assert during == {"calls": ["web.links", "web.read"], "summaries": 6, "opened": [], "files": 0}
    # after it: the tabs and the documents, and nothing is found, read or summarised a second time
    assert done["status"] == DONE and done["verified"] is True and done["data"]["made"] == 6, done["summary"]
    assert world.web.calls == ["web.links", "web.read", "web.open"]
    assert len(world.fast.requests) == 6 and world.own.requests == [] and no_word(world.com)
    assert done["data"]["done"] == ["web.links", "web.open", "web.read", "summaries", "office.word_many"]
    assert done["data"]["read"] == 6 and done["data"]["tabs_verified"] is True
    assert "6 Word documents asked, 6 made" in done["count_check"]
    assert "prepared while the question was open: ok" in caplog.text and "the answer came; 6 stories, 6 pages and 6 summaries" in caplog.text
    assert chains.PREPARED_KEY not in world.runner.opened_tabs  # used once


def test_an_answer_that_comes_before_the_reading_is_done_waits_for_it_and_does_nothing_twice(world):
    world.web.slow = 0.3
    first, done, during = run(asked_then_answered(world, wait=0.05))
    assert during["summaries"] == 0  # still at it when the answer came
    assert done["status"] == DONE and done["data"]["made"] == 6
    assert world.web.calls.count("web.links") == 1 and world.web.calls.count("web.read") == 1
    assert len(world.fast.requests) == 6


def test_a_page_the_site_gives_only_to_the_browser_is_read_from_its_tab_after_the_answer(world):
    world.web.read_needs_tabs = (4,)
    first, done, during = run(asked_then_answered(world))
    assert during["summaries"] == 5
    assert done["status"] == DONE and done["data"]["made"] == 6 and done["data"]["read"] == 6, done["summary"]
    assert world.web.read == [URLS, [URLS[4]]]  # only the one that was missing, once its tab was open
    assert len(world.fast.requests) == 6


def test_a_step_that_needs_the_users_yes_is_not_done_behind_the_question(world):
    """Reading this site asks first. While the place is asked there is nobody to ask, so nothing is read then; the
    call after the answer asks as always."""
    world.web.ask_to_read = True
    world.web.install(world.runner)
    asked_for: list[str] = []

    async def yes(request: dict) -> bool:
        asked_for.append(str(request.get("skill")))
        return True

    first, done, during = run(asked_then_answered(world, confirm=yes, also=lambda: list(asked_for)))
    assert first["status"] == ASKING
    assert during["calls"] == ["web.links"] and during["summaries"] == 0 and during["also"] == []
    assert done["status"] == DONE and done["data"]["made"] == 6, done["summary"]
    assert asked_for == ["web.read"]  # asked once, by the call the user is there for


def test_the_question_asked_twice_prepares_once(world):
    async def main() -> dict:
        world.runner.drafts = DraftTracker(REQUEST)
        first = await a_call(world.runner, "web.articles_to_docs", count=6)
        again = await a_call(world.runner, "web.articles_to_docs", count=6)  # the model calls before the user answered
        await asyncio.sleep(0.5)
        assert first["status"] == again["status"] == ASKING and again["data"].get("already_asked") is True
        assert world.web.calls == ["web.links", "web.read"] and len(world.fast.requests) == 6
        assert world.runner.drafts.save.hear("desktop")
        return await a_call(world.runner, "web.articles_to_docs", count=6)

    done = run(main())
    assert done["status"] == DONE and done["data"]["made"] == 6 and len(world.fast.requests) == 6


def test_what_was_prepared_for_other_stories_is_not_used(world):
    first, done, during = run(asked_then_answered(world, second={"count": 3}))
    assert done["status"] == DONE and done["data"]["made"] == 3, done["summary"]
    assert world.web.calls == ["web.links", "web.read", "web.links", "web.open", "web.read"]  # found and read for this call


def test_nothing_is_prepared_in_practice_or_without_a_text_model(world, monkeypatch):
    async def practice() -> dict:
        world.runner.drafts = DraftTracker(REQUEST)
        out = await world.runner.call("web.articles_to_docs", {"count": 6}, mode="dry-run")
        await asyncio.sleep(0.2)
        return out

    run(practice())
    assert world.web.calls == [] and world.fast.requests == []

    def none(ctx: Any) -> Any:
        raise summarize.Unavailable("no key")

    monkeypatch.setattr(summarize, "provider_for", none)
    world.runner.drafts = DraftTracker(REQUEST)

    async def no_model() -> dict:
        out = await a_call(world.runner, "web.articles_to_docs", count=6)
        await asyncio.sleep(0.2)
        return out

    out = run(no_model())
    assert out["status"] == DONE and "Nothing is in Word yet" in out["summary"]  # the two-call way, as before
    assert chains.PREPARED_KEY not in world.runner.opened_tabs


def test_the_preparation_is_bounded(world, monkeypatch):
    monkeypatch.setattr(chains, "PREPARE_S", 0.2)
    world.web.slow = 5.0

    async def main() -> tuple[str, bool]:
        world.runner.drafts = DraftTracker(REQUEST)
        await a_call(world.runner, "web.articles_to_docs", count=6)
        prep = world.runner.opened_tabs[chains.PREPARED_KEY]
        await asyncio.sleep(0.6)
        return prep.outcome, prep.task.done()

    assert run(main()) == ("no", True)


# =========================================================================== one question: the site and the place


SIX = "Open the news, take the top six articles and summarise each into its own Word document"


def held_question(monkeypatch, line: str, job: str, then: Any = None, **settings: Any) -> dict:
    model = ScriptModel([_done(), _done()])
    seen: dict[str, Any] = {}

    async def main() -> None:
        h, _ = _brain(monkeypatch, model, {})
        for key, value in settings.items():
            setattr(h.session.tools.settings, key, value)
        await h.session.start()
        await _say(h, line)
        seen["out"] = await _hand(h, job, "d1")
        seen["shown"] = h.ev.said[-1]
        if then is not None:
            await then(h, seen)
        await _ended(h)
        await h.session.stop()

    live.run(main())
    return seen


def test_the_news_site_and_the_place_to_save_are_one_question(monkeypatch):
    async def then(h: Any, seen: dict) -> None:
        await _say(h, "BBC, desktop", voxling="BBC News, Reuters or Yahoo News, and where should I save them?")
        seen["started"] = await _hand(h, "BBC News, saved on the desktop", "d2")
        save = h.session.tools.skills.drafts.save
        seen["place"] = (save.heard.value if save.heard is not None else save.folder.name if save.folder else "")

    seen = held_question(monkeypatch, SIX, "Open a news site, the top six, each summarised into its own Word document", then)
    out = seen["out"]
    assert out["status"] == "asking" and "named no news site" in out["note"] and "BBC News" in out["note"]
    assert "ask where to save them in the SAME question" in out["note"] and "never a second one later" in out["note"]
    assert seen["shown"] == asked.WHICH_SITE_AND_PLACE
    assert seen["started"]["started"] is True and seen["place"] == "Desktop"  # no "where should I save it?" after this


@pytest.mark.parametrize("line, settings", [
    (SIX + ". Save them on my desktop.", {}),  # a place is named
    (SIX, {"save_ask": False}),  # the user turned the question off: the folder from Settings is used
    ("Open the news and put the top five in a Word document", {}),  # one document: Word shows it, no file is needed
    ("Open the news", {}),
])
def test_the_place_is_not_asked_when_it_is_named_not_wanted_or_not_needed(monkeypatch, line, settings):
    seen = held_question(monkeypatch, line, "Open a news site and do it", **settings)
    assert seen["out"]["status"] == "asking" and "named no news site" in seen["out"]["note"]
    assert "SAME question" not in seen["out"]["note"] and seen["shown"] == asked.WHICH_NEWS_SITE


def test_only_the_place_answered_keeps_it_and_asks_for_the_site_alone(monkeypatch):
    async def then(h: Any, seen: dict) -> None:
        await _say(h, "On the desktop", voxling="BBC News, Reuters or Yahoo News, and where should I save them?")
        seen["still"] = await _hand(h, "Save them on the desktop", "d2")
        await _say(h, "Reuters", voxling="Which news site would you like?")
        seen["started"] = await _hand(h, "Reuters", "d3")
        save = h.session.tools.skills.drafts.save
        seen["place"] = save.heard.value if save.heard is not None else ""

    seen = held_question(monkeypatch, SIX, "Open a news site, top six into Word documents", then)
    assert seen["still"]["status"] == "asking" and seen["still"]["started"] is False
    assert "They told you where to save: do not ask that again." in seen["still"]["note"]
    assert seen["started"]["started"] is True and seen["place"] == "Desktop"


@pytest.mark.parametrize("answer, only", [
    ("on the desktop", True), ("desktop", True), ("in my documents", True), ("en el escritorio", True),
    ("sur le bureau", True), ("op het bureaublad", True), ("على سطح المكتب", True),
    ("BBC, desktop", False), ("the first one, desktop", False), ("you pick, desktop", False), ("Reuters", False),
    ("save them on the desktop please", False), ("2, desktop", False), ("", False),
])
def test_an_answer_that_is_only_a_place(answer, only):
    assert asked._only_place(answer) is only


def test_the_new_words_are_in_all_five_languages():
    from voxling.ui import i18n

    for lang in i18n.TRANSLATED:
        table = i18n.load_catalogue(lang)
        for text in (asked.WHICH_SITE_AND_PLACE, "Saving {file} took too long."):
            assert table.get(text, "").strip() and table[text] != text, (lang, text)
    assert set(i18n.TRANSLATED) == {"ar", "es", "fr", "nl"}
