"""Read a file, then write the result into a new Word document: office.word_new, and failures that name it.

The user's case (0.4.0, a real PC, 2026-12-19): "Open the Excel file in my Downloads, summarise it, and put the
summary in a new Word document." office.excel_read worked; then the model called office.word_replace three times
(each refused in 0 ms by its own argument check: the summary is several lines, or longer than Word's 255
characters), then office.do, and said done without a document. The refusal ("Give the text to find on one
line.") never said which skill writes a new document. The fourth try worked with office.word_new.

Most tests run on the fake Word of ``test_skills_office``, with paragraph directions added. The "real Office"
test starts its own hidden Excel and Word through ``RealCom(private=True)`` (never the user's), writes only under
``tmp_path``, and quits them.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_skills_office import (FakeDoc, FakeExcel, _gone, _installed, com, ctx, run)  # noqa: F401
from voxling.brain import prompt
from voxling.brain.live import prompt as live_prompt, topics
from voxling.skills import office
from voxling.skills.base import REGISTRY, load_all
from voxling.skills.runner import CATALOGUE_BUDGET, SkillRunner, catalogue

SUMMARY = ("The workbook lists monthly sales for 2026.\nSales rose from 11,800 in February to 19,800 in December.\n"
           "The best month was December.")
ARABIC = "يعرض الملف مبيعات كل شهر في عام 2026."


@pytest.fixture
def runner(tmp_path, monkeypatch):
    from voxling.core.config import Settings

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "voxling"))
    (tmp_path / "Documents").mkdir(exist_ok=True)
    r = SkillRunner(Settings())
    r.home = tmp_path
    return r


def call(runner: SkillRunner, name: str, **args: Any) -> dict:
    return asyncio.run(runner.call(name, args, mode="background"))


class WordDoc(FakeDoc):
    """The fake document with Paragraphs.Last and each paragraph's reading order, as Word has."""

    def __init__(self, app, name) -> None:
        super().__init__(app, name)
        self.order: dict[int, int] = {}  # paragraph number -> WdReadingOrder; not there = left to right
        self.deaf = False  # Word takes the direction but keeps it left to right

    def _set_order(self, i: int, value: int) -> None:
        if not self.deaf:
            self.order[i] = value

    @property
    def Paragraphs(self):  # noqa: N802
        paras = FakeDoc.Paragraphs.fget(self)
        doc, item = self, paras.Item

        class Para:
            def __init__(self, i):
                self.__dict__.update(i=i, inner=item(i))

            def __getattr__(self, name):
                return doc.order.get(self.i, 1) if name == "ReadingOrder" else getattr(self.inner, name)

            def __setattr__(self, name, value):
                if name == "ReadingOrder":
                    doc._set_order(self.i, value)
                else:
                    setattr(self.inner, name, value)

        paras.Item = Para
        paras.Last = SimpleNamespace(Range=SimpleNamespace(Text=doc.paras[-1][0] + "\r"))
        return paras

    def Range(self, start: int, end: int):  # noqa: N802
        doc, inner = self, FakeDoc.Range(self, start, end)

        class Format:
            def __setattr__(self, name, value):
                assert name == "ReadingOrder"
                for i in range(1, len(doc.paras) + 1):
                    if doc._start(i) >= start:
                        doc._set_order(i, value)

        class R:
            ParagraphFormat = Format()

            def __setattr__(self, name, value):
                setattr(inner, name, value)

        return R()


@pytest.fixture
def word_docs(monkeypatch):
    monkeypatch.setattr("tests.test_skills_office.FakeDoc", WordDoc)


def _doc(com) -> WordDoc:
    return com.running[office.WORD].docs[-1]


# --------------------------------------------------------------------------- the failure from the log teaches


@pytest.mark.parametrize("args", [
    {"find": "", "replace": SUMMARY},  # nothing to find: the summary as the new text
    {"find": "Summary", "replace": SUMMARY},  # several lines
    {"find": "Summary", "replace": " ".join(SUMMARY.split()) * 3},  # one line, past Word's 255 characters
], ids=["empty-find", "several-lines", "too-long"])
def test_word_replace_with_a_summary_names_the_skill_that_writes_one(com, runner, args):
    out = call(runner, "office.word_replace", **args)
    assert out["ok"] is False and out["status"] == "failed"
    assert "To write new text, use office.word_new for a new document" in out["error"], out
    assert "office.word_append" in out["error"]
    assert office.WORD not in com.running and com.created == []  # refused before Word is touched


def test_without_word_open_the_error_names_word_new(com, runner, word_docs):
    for name, args in (("office.word_replace", {"find": "cat", "replace": "dog"}),
                       ("office.word_append", {"text": "More"})):
        out = call(runner, name, **args)
        assert out["ok"] is False
        assert out["error"] == ("Word is not open. To write a new document, use office.word_new; to open a file, "
                                "office.word_open."), (name, out)
    assert call(runner, "office.word_new", text="x")["ok"]
    out = call(runner, "office.word_replace", find="cat", replace="dog", document="Summary.docx")
    assert out["error"].startswith("No open document is called Summary.docx. To write a new document, use "
                                   "office.word_new")
    out = call(runner, "office.word_replace", find="zebra", replace="x")
    assert out["ok"] and "To write new text, use office.word_new" in out["summary"]


def test_excel_and_powerpoint_say_what_to_use_too(com, runner):
    out = call(runner, "office.excel_read")
    assert out["error"] == ("Excel is not open. To open a workbook file, use office.excel_open; for a new workbook, "
                            "office.excel_new."), out
    out = call(runner, "office.ppt_update", slides=[{"title": "x"}])
    assert "To make a new deck, use office.ppt_new" in out["error"], out
    com.running[office.EXCEL] = FakeExcel()
    out = call(runner, "office.excel_read")
    assert out["error"].startswith("No workbook is open in Excel. To open a workbook file, use office.excel_open")


def test_an_open_workbook_is_found_by_the_path_a_file_search_returned(com, runner):
    """Gemini passes the path files.find returned as the workbook (or as path): that is the open Sales.xlsx."""
    app = FakeExcel()
    ws = app.add_book("Sales.xlsx").sheets[0]
    ws.set(1, 1, "Month")
    ws.set(1, 2, "Sales")
    com.running[office.EXCEL] = app
    found = r"C:\Users\user\Downloads\Sales.xlsx"
    for args in ({"workbook": found}, {"path": found}, {"workbook": "C:/Users/user/Downloads/Sales"}):
        out = call(runner, "office.excel_read", **args)
        assert out["ok"] and out["data"]["workbook"] == "Sales.xlsx", (args, out)
    out = call(runner, "office.excel_read", path=r"C:\Users\user\Downloads\Other.xlsx")
    assert out["error"].startswith(r"No open workbook is called C:\Users\user\Downloads\Other.xlsx. To open a "
                                   "workbook file, use office.excel_open"), out
    assert office._same_doc("Sales.xlsx", r"D:\x\sales.XLSX") and not office._same_doc("Sales.xlsx", "x/Sales2")


# --------------------------------------------------------------------------- one skill for a new document


def test_word_new_writes_a_title_headings_paragraphs_and_bullets(com, runner, word_docs):
    out = call(runner, "office.word_new", title="Sales 2026",
               paragraphs=[{"style": "Heading 1", "text": "Totals"}, {"text": "Sales rose in March."},
                           {"style": "List Bullet", "text": "North: 1,200"}, {"style": "bullet", "text": "South: 900"}])
    assert out["ok"] and out["verified"] is True, out
    assert _doc(com).paras == [["Sales 2026", -63], ["Totals", -2], ["Sales rose in March.", -1],
                               ["North: 1,200", -49], ["South: 900", -49]]
    assert "Created Document1 in Word with 5 paragraphs." == out["summary"]
    assert _doc(com).order == {}  # left-to-right text: the directions are Word's own


def test_word_new_takes_the_shapes_models_write(com, runner, word_docs):
    """Near-misses become arguments instead of an INVALID that costs a turn (one was in the user's log)."""
    out = call(runner, "office.word_new", title="Report", content="First line\nSecond line",
               bullets=["One", "Two"], filename="report")
    assert out["ok"], out
    assert _doc(com).paras == [["Report", -63], ["One", -49], ["Two", -49], ["First line", -1], ["Second line", -1]]
    assert out["data"]["path"].endswith("report.docx")
    out = call(runner, "office.word_new", paragraphs=["Plain", {"heading": "Part"}, {"bullets": ["a", "b"]},
                                                      {"type": "Heading 2", "text": "Sub"}, {"content": "Body"}])
    assert out["ok"], out
    assert _doc(com).paras == [["Plain", -1], ["Part", -2], ["a", -49], ["b", -49], ["Sub", -3], ["Body", -1]]
    out = call(runner, "office.word_append", title="Appendix", bullets=["c"])
    assert out["ok"], out
    assert _doc(com).paras[-2:] == [["Appendix", -63], ["c", -49]]


# --------------------------------------------------------------------------- the user's language, Arabic right to left


def test_which_paragraphs_read_right_to_left():
    rtl = office._rtl_paragraphs
    assert rtl(["مرحبا", "Hello"]) == [True, False]
    assert rtl([ARABIC, "2026", "Excel"]) == [True, True, False]  # a number follows the whole text
    assert rtl(["Sales", "2026"]) == [False, False]
    assert rtl(["ملف Excel الخاص بالمبيعات"]) == [True]  # more Arabic letters than Latin ones
    assert rtl(["שלום עולם"]) == [True]  # Hebrew too
    assert rtl(["", "—"]) == [False, False]


def test_an_arabic_summary_reads_right_to_left_and_is_read_back(com, runner, word_docs):
    out = call(runner, "office.word_new", title="ملخص المبيعات",
               paragraphs=[{"text": ARABIC}, {"style": "List Bullet", "text": "Excel: Sales.xlsx"},
                           {"style": "List Bullet", "text": "19,800"}])
    assert out["ok"] and out["verified"] is True, out
    doc = _doc(com)
    assert [doc.order.get(i, 1) for i in (1, 2, 3, 4)] == [0, 0, 1, 0]
    assert "3 paragraphs read right to left" in out["seen"]


class DeafDoc(WordDoc):
    def __init__(self, app, name) -> None:
        super().__init__(app, name)
        self.deaf = True


def test_arabic_left_left_to_right_is_not_verified(com, runner, monkeypatch):
    monkeypatch.setattr("tests.test_skills_office.FakeDoc", DeafDoc)
    out = call(runner, "office.word_new", text=ARABIC)
    assert out["ok"] is False and out["verified"] is False, out
    assert "paragraph 1 does not read in the direction of its language" in out["seen"]


def test_the_prompts_send_new_text_to_word_new_in_the_users_language():
    workflow = prompt.DOCUMENT_WORKFLOW
    assert "new text in a new Word document: office.word_new" in workflow
    assert "into a NEW Word document, finish reading first, then call office.word_new ONCE" in workflow
    assert "Write it in the language the user is speaking" in workflow and "right to left" in workflow
    assert "Never use office.word_replace (it only swaps words a document already has)" in workflow
    assert ("new text you wrote (a summary, notes, a letter) in a new Word document: office.word_new with title and "
            "paragraphs, never office.word_replace or office.do") in topics.RULES["office"]
    load_all()
    listing = catalogue(REGISTRY)
    assert len(listing.encode()) <= CATALOGUE_BUDGET
    line = next(x for x in listing.splitlines() if x.startswith("office.word_new("))
    assert line.startswith("office.word_new(title?, paragraphs?, text?, path?"), line  # all its arguments, always
    assert "): Create a NEW Word document" in line, line
    assert "office.word_new" in REGISTRY["office.word_replace"].summary


# --------------------------------------------------------------------------- saved where saves go


def test_word_new_saves_to_a_path_through_the_shared_save_place(com, runner, word_docs, tmp_path):
    out = call(runner, "office.word_new", title="Summary", text=SUMMARY, path="Sales summary")
    target = tmp_path / "Documents" / "Sales summary.docx"
    assert out["ok"] and out["verified"] is True and target.is_file(), out
    assert out["data"]["path"] == str(target) and out["data"]["document"] == "Sales summary.docx"
    assert "Sales summary.docx is on disk" in out["seen"] and "the last reads" in out["seen"]
    assert out["summary"] == f"Created Sales summary.docx in Word with 4 paragraphs, saved to {target}."
    word = REGISTRY["office.word_new"]
    ctx = runner_ctx(runner)
    assert word.risk({"text": "x"}, ctx).level == "safe"
    assert word.risk({"text": "x", "path": "New one"}, ctx).level == "safe"
    risk = word.risk({"text": "x", "path": "Sales summary.docx"}, ctx)
    assert risk.level == "confirm" and "Replaces the existing file" in risk.reason
    out = call(runner, "office.word_new", text=SUMMARY, path="Sales summary.pdf")
    assert out["ok"] and (tmp_path / "Documents" / "Sales summary.pdf").is_file()
    assert out["summary"].endswith(f"and saved a PDF of it to {tmp_path / 'Documents' / 'Sales summary.pdf'}.")
    assert _doc(com).Name == "Document2"  # a PDF copy: the document itself stays unsaved


def runner_ctx(runner: SkillRunner):
    from voxling.skills.base import SkillContext

    return SkillContext(settings=runner.settings, home=runner.home)


# --------------------------------------------------------------------------- the whole request as one job


REQUEST = "Open the Excel file in my Downloads, summarise it, and put the summary in a new Word document."
VALUES = [["Month", "Sales"], ["Jan", 12400], ["Feb", 11800], ["Dec", 19800]]


def _summary_lines(path: str | None = None) -> list[str]:
    from tests.test_receipt_undo import _do

    word = {"title": "Sales summary 2026",
            "paragraphs": [{"style": "Heading 1", "text": "Overview"}, {"text": SUMMARY.splitlines()[0]},
                           {"style": "List Bullet", "text": "Lowest: February, 11,800"},
                           {"style": "List Bullet", "text": "Highest: December, 19,800"}]}
    if path:
        word["path"] = path
    return [_do("office.excel_read"), _do("office.word_new", **word)]


def test_read_excel_then_write_a_new_word_document_in_one_job(com, tmp_path, monkeypatch, word_docs):
    from tests.test_receipt_undo import _brain, _job

    load_all()
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "_voxling"))
    app = FakeExcel()
    ws = app.add_book("Sales.xlsx").sheets[0]
    for i, row in enumerate(VALUES):
        for j, v in enumerate(row):
            ws.set(1 + i, 1 + j, v)
    com.running[office.EXCEL] = app
    b = _brain({n: REGISTRY[n] for n in ("office.excel_read", "office.word_new")}, tmp_path)
    out = _job(b, _summary_lines(), request=REQUEST)
    assert out.state == "done", out.summary
    changed = out.receipt["changed"]
    assert len(changed) == 1 and changed[0]["checked"] and out.receipt["not_done"] == [], out.receipt
    assert out.receipt["where"] == ["Word: Document1"]
    assert [p[0] for p in _doc(com).paras][:2] == ["Sales summary 2026", "Overview"]
    assert ws.grid[(4, 2)] == 19800  # the workbook was only read


# --------------------------------------------------------------------------- real Office (hidden instances of its own)


@pytest.fixture
def private_com():
    layer = office.RealCom(private=True)
    previous = office.use_com_layer(layer)
    yield layer
    layer.shutdown()
    office.use_com_layer(previous)
    for pid in layer.pids:
        assert _gone(pid), "a private Office instance was left running"


@pytest.mark.skipif(not (_installed("Excel.Application") and _installed("Word.Application")),
                    reason="real Office: Excel and Word are not installed")
def test_real_excel_to_a_new_word_document_with_an_arabic_summary(private_com, ctx, tmp_path):
    if office.process_running("WINWORD.EXE"):
        pytest.skip("Word is open; Windows would hand back the user's own Word")
    book = tmp_path / "Downloads" / "Sales.xlsx"
    book.parent.mkdir()
    assert run("office.excel_new", ctx, values=VALUES, header=True).ok
    assert run("office.excel_save", ctx, path=str(book)).ok
    r = run("office.excel_open", ctx, path=str(book))
    assert r.ok, r.summary
    r = run("office.excel_read", ctx)
    assert r.ok and r.data["values"][3] == ["Dec", 19800], r.data
    paragraphs = [{"style": "Heading 1", "text": "نظرة عامة"}, {"text": ARABIC},
                  {"style": "List Bullet", "text": "أعلى شهر: ديسمبر، 19,800"},
                  {"style": "List Bullet", "text": "Excel: Sales.xlsx"}]
    out = tmp_path / "ملخص.docx"
    r = run("office.word_new", ctx, title="ملخص المبيعات", paragraphs=paragraphs, path=str(out))
    assert r.ok and r.verified is True, (r.summary, r.seen)
    assert out.is_file() and "4 paragraphs read right to left" in r.seen, r.seen

    def directions():
        doc = private_com.active(office.WORD).ActiveDocument
        n = int(doc.Paragraphs.Count)
        return [(int(doc.Paragraphs(i).ReadingOrder), int(doc.Paragraphs(i).Alignment)) for i in range(1, n + 1)]

    found = private_com.call(directions, 30)
    print(f"\n[real Word] (reading order, alignment) of each paragraph: {found}")
    assert [d for d, _ in found] == [0, 0, 0, 0, 1], found
    r = run("office.word_read", ctx, path=str(out))
    assert r.ok and "ملخص المبيعات" in json.dumps(r.data, ensure_ascii=False), r.summary
