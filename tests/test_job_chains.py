"""Whole-job skills (speed audit D1): the three commonest chains of single skills done in one call.

files.find_and_read, office.excel_to_word and web.mail_with_files run each step as a call of the single skill
through the same skill runner, so every argument check, question, refusal, save-place question and read-back
happens exactly as when the model calls the single skills one by one. These tests put fakes in place of the
single skills (nothing touches Office, a browser or the user's files) and check:

* each chain's success path, with the steps in order and ``verified`` only when every change was read back;
* a failure at each step, with a report that names the step and what was already done;
* several matching files: a list to ask from, nothing opened or drafted;
* a question the user declines in the middle;
* that nothing is ever sent.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from voxling.core import save_place
from voxling.skills import base
from voxling.skills.base import FunctionSkill, Risk, SkillResult
from voxling.skills.runner import CATALOGUE_BUDGET, DraftTracker, SkillRunner, catalogue

FIND_READ, EXCEL_WORD, MAIL = "files.find_and_read", "office.excel_to_word", "web.mail_with_files"
CHAINS = (FIND_READ, EXCEL_WORD, MAIL)


@pytest.fixture(autouse=True)
def _loaded():
    base.load_all()


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "profile"
    for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"):
        (h / name).mkdir(parents=True)
    return h


class Fakes:
    """Stand-ins for the single skills: each records its calls and answers from ``results``."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.results: dict[str, Any] = {}
        self.risks: dict[str, Risk] = {}

    def names(self) -> list[str]:
        return [n for n, _a in self.calls]

    def args(self, name: str) -> dict:
        return next(a for n, a in self.calls if n == name)

    def skill(self, name: str) -> FunctionSkill:
        async def do(args: dict, ctx: Any) -> SkillResult:
            self.calls.append((name, dict(args)))
            answer = self.results.get(name)
            if callable(answer):
                answer = answer(args)
            if answer is None:
                return SkillResult(True, f"{name} done.", {}, verified=True, seen=f"{name} seen")
            return answer

        return FunctionSkill(name, f"Fake {name}.", {"type": "object"}, do, lambda a: f"Fake {name}.",
                             lambda a, ctx: self.risks.get(name, Risk.safe()))


SINGLE = ("files.find", "files.open", "files.read", "office.word_open", "office.word_read", "office.ppt_read",
          "office.excel_open", "office.excel_read", "office.excel_list", "office.excel_chart",
          "office.excel_chart_update", "office.word_new", "office.word_save", "office.outlook_draft",
          "web.mail_draft", "web.mail_attach")


def make_runner(home: Path, fakes: Fakes, request: str = "", **settings: Any) -> SkillRunner:
    values = {"save_ask": False, "save_folder": "", "confirmations": True}
    values.update(settings)
    registry = {n: fakes.skill(n) for n in SINGLE}
    registry.update({n: base.REGISTRY[n] for n in CHAINS})
    r = SkillRunner(SimpleNamespace(**values), home=home, registry=registry)
    r.drafts = DraftTracker(request)
    return r


def call(r: SkillRunner, name: str, args: dict, *, mode: str = "background",
         confirm: Callable | None = None) -> dict:
    return asyncio.run(r.call(name, args, mode=mode, confirm=confirm))


def found(*paths: Path, complete: bool = True) -> SkillResult:
    matches = [{"path": str(p), "kind": "file", "modified": "2026-12-18T10:00:00", "size": 10} for p in paths]
    return SkillResult(True, f"Found {len(matches)} matches.", {"matches": matches, "count": len(matches),
                                                                "complete": complete})


def failed(text: str, **data: Any) -> SkillResult:
    return SkillResult(False, f"Not done: {text}", dict(data), error=text)


# =========================================================================== registration


def test_the_chains_are_registered_with_short_summaries_and_strict_arguments():
    assert "chains" in base.SKILL_MODULES
    for name in CHAINS:
        skill = base.REGISTRY[name]
        assert skill.summary and len(skill.summary) < 300 and "\n" not in skill.summary
        assert skill.params["type"] == "object" and skill.params["additionalProperties"] is False
        assert "send" not in skill.params["properties"], "a chain never sends"
        assert skill.risk({}, base.SkillContext(settings=None)).level == "safe", "each step asks for itself"
        assert skill.describe({}).endswith(".")


def test_the_catalogue_lists_the_chains_within_its_budget():
    text = catalogue(base.REGISTRY)
    assert len(text.encode("utf-8")) <= CATALOGUE_BUDGET
    for name in CHAINS:
        assert f"{name}(" in text
    # the arguments that make the job one call are listed
    assert "chart?, chart_update?, title?, paragraphs?" in text and "service, find?, attachments?" in text
    # every other skill's line is exactly as it was before the chains were added: nothing else was shortened
    # (apps.install came later, with its own room: 68 bytes on top of the budget; so did voxling.settings and
    # connections.setup, with their two group lines: 126 bytes; web.read and office.word_many: 127 bytes; and
    # web.links and web.articles_to_docs: 136 bytes; office.calendar_event: 69 bytes; office.word_rewrite: 60 bytes;
    # web.pick: 64 bytes; web.scroll, web.press and web.type: 190 bytes)
    later = ("apps.install", "voxling.settings", "connections.setup", "web.read", "office.word_many", "web.links",
             "web.articles_to_docs", "office.calendar_event", "office.word_rewrite",
             "office.calendar_check", "web.pick", "web.scroll", "web.press", "web.type")
    without = {k: v for k, v in base.REGISTRY.items() if k not in CHAINS and k not in later}
    others = [line for line in text.splitlines() if not any(c in line for c in (*CHAINS, *(f"{n}(" for n in later)))
              and line not in ("[voxling]", "[connections]")]
    # 6_760: the budget before the chains; + 11: images.generate's for_deck (tests/test_deck_pictures.py)
    assert others == catalogue(without, budget=6_760 + len(", for_deck?")).splitlines()


def test_both_prompts_say_when_to_use_the_chains():
    from voxling.brain import prompt
    from voxling.brain.live import prompt as live_prompt

    planner = prompt._SKILLS
    live = live_prompt._SKILLS
    for text in (planner, live):
        for name in CHAINS:
            assert name in text
    assert sum(1 for line in planner.splitlines() if FIND_READ in line) == 1
    assert sum(1 for line in live.splitlines() if FIND_READ in line) == 1


def test_practice_runs_no_step(home):
    fakes = Fakes()
    r = make_runner(home, fakes)
    for name, args in ((FIND_READ, {"name": "report", "type": "word"}),
                       (EXCEL_WORD, {"title": "Sales", "text": "Up."}),
                       (MAIL, {"service": "gmail", "find": [{"name": "plan", "type": "powerpoint"}]})):
        out = call(r, name, args, mode="dry-run")
        assert out["ok"] and out["status"] == "practice" and out["summary"].startswith("Practice")
    assert fakes.calls == []


# =========================================================================== find, open and read


def test_find_open_and_read_a_word_file_in_one_call(home):
    fakes = Fakes()
    doc = home / "Downloads" / "Budget Report.docx"
    fakes.results["files.find"] = found(doc)
    fakes.results["office.word_open"] = SkillResult(True, "Budget Report.docx is open in Word.",
                                                    {"document": "Budget Report.docx"}, verified=True,
                                                    seen="Budget Report.docx is open in Word")
    fakes.results["office.word_read"] = SkillResult(True, "Read Budget Report.docx: 3 paragraphs.",
                                                    {"document": "Budget Report.docx",
                                                     "blocks": [{"n": 1, "text": "Q3 budget"}], "truncated": False})
    r = make_runner(home, fakes)
    out = call(r, FIND_READ, {"name": "budget report", "type": "word", "folder": "Downloads"})
    assert out["ok"] and out["status"] == "done"
    assert fakes.names() == ["files.find", "office.word_open", "office.word_read"]
    find = fakes.args("files.find")
    assert find["folder"] == "Downloads" and find["kind"] == "file"
    assert find["name"] == "*budget*report*", "the words match file names written with _ or - too"
    assert "docx" in find["extensions"]
    assert fakes.args("office.word_open") == {"path": str(doc)}
    assert fakes.args("office.word_read") == {"path": str(doc)}
    assert out["verified"] is True, "opening read itself back; reading changes nothing"
    assert out["data"]["path"] == str(doc) and out["data"]["opened"] is True
    assert out["data"]["blocks"] == [{"n": 1, "text": "Q3 budget"}]
    assert "Read Budget Report.docx" in out["summary"]


def test_without_open_a_word_file_is_only_read(home):
    fakes = Fakes()
    doc = home / "Documents" / "Notes.docx"
    fakes.results["files.find"] = found(doc)
    r = make_runner(home, fakes)
    out = call(r, FIND_READ, {"name": "notes", "open": False})
    assert out["ok"] and fakes.names() == ["files.find", "office.word_read"]
    assert out.get("verified") is None and "unconfirmed" not in out.get("data", {}), "nothing changed"


def test_a_presentation_is_brought_to_the_front_and_read_in_one_step(home):
    fakes = Fakes()
    deck = home / "Documents" / "Plan.pptx"
    deck.write_bytes(b"not a real deck: the reader is a fake")
    fakes.results["files.open"] = SkillResult(True, 'Opened the file "Plan.pptx".',
                                              {"path": str(deck), "foreground": True}, verified=True,
                                              seen='the presentation "Plan.pptx" is in front')
    fakes.results["office.ppt_read"] = SkillResult(True, "Read 4 slides.", {"presentation": "Plan.pptx",
                                                                            "slides": [{"number": 1}]})
    r = make_runner(home, fakes)
    out = call(r, FIND_READ, {"path": str(deck)})
    # the runner itself opens the deck before ppt_read with show=true, as it does for a single ppt_read
    assert fakes.names() == ["files.open", "office.ppt_read"]
    assert fakes.args("office.ppt_read")["show"] is True
    assert out["ok"] and out["verified"] is True and out["data"]["slides"] == [{"number": 1}]


def test_an_excel_file_is_opened_in_excel_and_its_cells_read(home):
    fakes = Fakes()
    book = home / "Downloads" / "Sales.xlsx"
    fakes.results["files.find"] = found(book)
    fakes.results["office.excel_open"] = SkillResult(True, "Sales.xlsx is open in Excel (1 sheets).",
                                                     {"workbook": "Sales.xlsx", "sheets": ["2026"]}, verified=True)
    fakes.results["office.excel_read"] = SkillResult(True, "Read A1:B3.", {"workbook": "Sales.xlsx",
                                                                           "values": [["Month", "Sales"]]})
    r = make_runner(home, fakes)
    out = call(r, FIND_READ, {"type": "excel", "folder": "Downloads"})
    assert fakes.names() == ["files.find", "office.excel_open", "office.excel_read"]
    assert "name" not in fakes.args("files.find") and "xlsx" in fakes.args("files.find")["extensions"]
    assert fakes.args("office.excel_read") == {"workbook": "Sales.xlsx"}
    assert out["ok"] and out["verified"] is True and out["data"]["values"] == [["Month", "Sales"]]


def test_a_text_file_opens_with_its_app_and_is_read_as_text(home):
    fakes = Fakes()
    note = home / "Documents" / "todo.txt"
    fakes.results["files.find"] = found(note)
    fakes.results["files.open"] = SkillResult(True, 'Opened the file "todo.txt".', {"path": str(note)})
    fakes.results["files.read"] = SkillResult(True, "Read todo.txt.", {"path": str(note), "text": "milk"})
    r = make_runner(home, fakes)
    out = call(r, FIND_READ, {"name": "todo", "type": "text"})
    assert fakes.names() == ["files.find", "files.open", "files.read"]
    assert out["ok"] and out["data"]["text"] == "milk"
    # files.open cannot see whether a text file's window came up: the chain is not verified, and says so
    assert out.get("verified") is None and "unconfirmed" in out["data"]


def test_a_pdf_is_opened_and_the_result_says_voxling_cannot_read_its_text(home):
    fakes = Fakes()
    pdf = home / "Downloads" / "Invoice.pdf"
    fakes.results["files.find"] = found(pdf)
    r = make_runner(home, fakes)
    out = call(r, FIND_READ, {"name": "invoice", "type": "pdf"})
    assert fakes.names() == ["files.find", "files.open"]
    assert out["ok"] and out["data"]["text_read"] is False and "look" in out["summary"]
    out = call(r, FIND_READ, {"path": str(pdf), "open": False})
    assert not out["ok"] and out["error"]


def test_several_matching_files_are_listed_and_nothing_is_opened(home):
    fakes = Fakes()
    a, b = home / "Documents" / "Report 2025.docx", home / "Downloads" / "Report 2026.docx"
    fakes.results["files.find"] = found(a, b)
    r = make_runner(home, fakes)
    out = call(r, FIND_READ, {"name": "report", "type": "word"})
    assert fakes.names() == ["files.find"], "never picks one silently"
    assert out["ok"] and out["data"]["needs_choice"] is True
    assert [c["path"] for c in out["data"]["choose"]] == [str(a), str(b)]
    assert "Report 2025.docx" in out["summary"] and "path" in out["summary"] and "ask" in out["summary"].lower()


def test_one_match_from_a_search_that_stopped_early_is_not_taken_as_the_one(home):
    fakes = Fakes()
    fakes.results["files.find"] = found(home / "Documents" / "Report.docx", complete=False)
    r = make_runner(home, fakes)
    out = call(r, FIND_READ, {"name": "report"})
    assert fakes.names() == ["files.find"] and out["data"]["needs_choice"] is True


def test_no_match_says_nothing_was_opened(home):
    fakes = Fakes()
    fakes.results["files.find"] = found()
    r = make_runner(home, fakes)
    out = call(r, FIND_READ, {"name": "budget", "folder": "Downloads"})
    assert not out["ok"] and fakes.names() == ["files.find"]
    assert out["data"]["failed_step"] == "files.find" and out["data"]["done"] == []
    assert "Downloads" in out["summary"] and out["error"]


def test_a_failed_search_is_reported_as_the_failed_step(home):
    fakes = Fakes()
    fakes.results["files.find"] = failed("Could not find the folder")
    r = make_runner(home, fakes)
    out = call(r, FIND_READ, {"name": "budget", "folder": "Nowhere"})
    assert not out["ok"] and out["data"]["failed_step"] == "files.find"
    assert "Could not find the folder" in out["summary"]


def test_a_failure_when_opening_names_the_step_and_reads_nothing(home):
    fakes = Fakes()
    doc = home / "Documents" / "Report.docx"
    fakes.results["files.find"] = found(doc)
    fakes.results["office.word_open"] = failed("Word did not start")
    r = make_runner(home, fakes)
    out = call(r, FIND_READ, {"name": "report"})
    assert fakes.names() == ["files.find", "office.word_open"]
    assert not out["ok"] and out["data"]["failed_step"] == "office.word_open"
    assert out["data"]["done"] == ["files.find"] and str(doc) in out["summary"]
    assert "Word did not start" in out["summary"] and "single skills" in out["summary"]


def test_a_failure_when_reading_says_the_file_is_already_open(home):
    fakes = Fakes()
    doc = home / "Documents" / "Report.docx"
    fakes.results["files.find"] = found(doc)
    fakes.results["office.word_read"] = failed("the file is damaged")
    r = make_runner(home, fakes)
    out = call(r, FIND_READ, {"name": "report"})
    assert not out["ok"] and out["data"]["failed_step"] == "office.word_read"
    assert out["data"]["done"] == ["files.find", "office.word_open"]
    assert "office.word_open" in out["summary"] and "do not redo" in out["summary"].lower()


def test_a_question_the_user_declines_stops_the_chain(home):
    fakes = Fakes()
    doc = home / "Documents" / "Report.docx"
    fakes.results["files.find"] = found(doc)
    fakes.risks["office.word_read"] = Risk("confirm", "It is in another app's data folder.", "privacy")
    asked: list[dict] = []

    async def no(request: dict) -> bool:
        asked.append(request)
        return False

    r = make_runner(home, fakes)
    out = call(r, FIND_READ, {"name": "report"}, confirm=no)
    assert [q["skill"] for q in asked] == ["office.word_read"], "the step asks exactly as it does alone"
    assert fakes.names() == ["files.find", "office.word_open"]
    assert not out["ok"] and out["data"]["failed_step"] == "office.word_read"
    assert out["data"]["status"] == "declined" and "did not allow" in out["summary"]


def test_find_and_read_needs_something_to_look_for(home):
    fakes = Fakes()
    r = make_runner(home, fakes)
    out = call(r, FIND_READ, {"folder": "Downloads"})
    assert not out["ok"] and fakes.calls == [] and out["error"]


# =========================================================================== Excel to Word


def _excel(fakes: Fakes, *, open_books: list[dict] | None = None) -> None:
    books = open_books if open_books is not None else [{"name": "Sales.xlsx", "active": True, "sheets": ["2026"]}]
    fakes.results["office.excel_list"] = SkillResult(True, f"{len(books)} workbooks.",
                                                     {"running": bool(books), "workbooks": books})
    fakes.results["office.excel_read"] = SkillResult(True, "Read A1:B13 from 2026 of Sales.xlsx.", {
        "workbook": "Sales.xlsx", "sheet": "2026", "range": "A1:B13",
        "values": [["Month", "Sales"], ["Jan", 100], ["Feb", 120]], "rows": 13})
    fakes.results["office.excel_chart"] = SkillResult(True, "Added Chart 1.", {"chart": "Chart 1"}, verified=True,
                                                      seen="Chart 1 shows A1:B13")
    fakes.results["office.word_new"] = SkillResult(True, "Created Document3 in Word with 4 paragraphs.",
                                                   {"document": "Document3", "paragraphs": 4}, verified=True,
                                                   seen="4 paragraphs written")
    fakes.results["office.word_save"] = lambda a: SkillResult(True, f"Saved to {a['path']}.",
                                                              {"document": "Sales summary.docx", "path": a["path"]},
                                                              verified=True, seen="saved")


SUMMARY = {"title": "Sales 2026", "paragraphs": [{"style": "Heading 1", "text": "Overview"},
                                                 {"text": "Sales rose every month."}]}


def test_excel_to_word_makes_the_chart_reads_and_writes_the_summary_in_one_call(home):
    fakes = Fakes()
    _excel(fakes)
    r = make_runner(home, fakes)
    out = call(r, EXCEL_WORD, {**SUMMARY, "chart": {"type": "line", "title": "Sales"}})
    assert fakes.names() == ["office.excel_list", "office.excel_read", "office.excel_chart", "office.word_new"]
    assert fakes.args("office.excel_chart") == {"type": "line", "title": "Sales", "workbook": "Sales.xlsx"}
    assert fakes.args("office.excel_read") == {"workbook": "Sales.xlsx"}
    assert fakes.args("office.word_new") == SUMMARY, "the model's summary goes to word_new as it is"
    assert out["ok"] and out["verified"] is True
    assert out["data"]["document"] == "Document3" and out["data"]["workbook"] == "Sales.xlsx"
    assert "Chart 1 shows A1:B13" in out["seen"] and "4 paragraphs written" in out["seen"]


def test_excel_to_word_saves_through_the_save_place_question(home):
    fakes = Fakes()
    _excel(fakes)
    r = make_runner(home, fakes, request="summarise the Excel file into a new Word document and save it",
                    save_ask=True)
    out = call(r, EXCEL_WORD, {**SUMMARY, "path": "Sales summary"})
    assert out["status"] == "asking" and out["data"]["needs_place"] is True
    assert out["data"]["question"] == save_place.QUESTION
    assert fakes.calls == [], "the question comes before anything is made"
    assert r.drafts.save.hear("on the desktop")
    out = call(r, EXCEL_WORD, {**SUMMARY, "path": "Sales summary"})
    saved = home / "Desktop" / "Sales summary.docx"
    assert fakes.names()[-2:] == ["office.word_new", "office.word_save"]
    assert fakes.args("office.word_save") == {"document": "Document3", "path": str(saved)}
    assert out["ok"] and out["verified"] is True
    assert out["data"]["path"] == str(saved) and out["data"]["saved_to"] == str(saved)
    assert str(saved) in out["summary"]


def test_excel_to_word_without_a_summary_reads_and_asks_for_one(home):
    fakes = Fakes()
    _excel(fakes)
    r = make_runner(home, fakes)
    out = call(r, EXCEL_WORD, {"chart": {"type": "column"}})
    assert fakes.names() == ["office.excel_list", "office.excel_read", "office.excel_chart"]
    assert out["ok"] and out["data"]["values"][0] == ["Month", "Sales"]
    assert "again" in out["summary"] and "title" in out["summary"] and "chart" in out["summary"]
    # the second call, with the summary, does not add a second chart in the same request
    out = call(r, EXCEL_WORD, {**SUMMARY, "chart": {"type": "column"}})
    assert fakes.names().count("office.excel_chart") == 1
    assert out["ok"] and fakes.names()[-1] == "office.word_new"


def test_excel_to_word_opens_a_named_workbook_that_is_not_open(home):
    fakes = Fakes()
    _excel(fakes, open_books=[])
    book = home / "Downloads" / "Sales.xlsx"
    fakes.results["files.find"] = found(book)
    fakes.results["office.excel_open"] = SkillResult(True, "Sales.xlsx is open in Excel.",
                                                     {"workbook": "Sales.xlsx"}, verified=True)
    r = make_runner(home, fakes)
    out = call(r, EXCEL_WORD, {**SUMMARY, "workbook": "sales"})
    assert fakes.names() == ["office.excel_list", "files.find", "office.excel_open", "office.excel_read",
                             "office.word_new"]
    assert "xlsx" in fakes.args("files.find")["extensions"]
    assert fakes.args("office.excel_open") == {"path": str(book)}
    assert out["ok"] and out["verified"] is True


def test_excel_to_word_uses_an_open_workbook_named_by_its_path(home):
    fakes = Fakes()
    _excel(fakes, open_books=[{"name": "Other.xlsx", "active": True}, {"name": "Sales.xlsx", "active": False}])
    r = make_runner(home, fakes)
    out = call(r, EXCEL_WORD, {**SUMMARY, "workbook": str(home / "Downloads" / "Sales.xlsx"), "sheet": "2026"})
    assert fakes.names() == ["office.excel_list", "office.excel_read", "office.word_new"]
    assert fakes.args("office.excel_read") == {"workbook": "Sales.xlsx", "sheet": "2026"}
    assert out["ok"]


def test_excel_to_word_with_no_workbook_open_says_so(home):
    fakes = Fakes()
    _excel(fakes, open_books=[])
    r = make_runner(home, fakes)
    out = call(r, EXCEL_WORD, SUMMARY)
    assert not out["ok"] and fakes.names() == ["office.excel_list"] and out["error"]


@pytest.mark.parametrize("step, done", [
    ("office.excel_open", ["office.excel_list", "files.find"]),
    ("office.excel_read", ["office.excel_list", "files.find", "office.excel_open"]),
    ("office.excel_chart", ["office.excel_list", "files.find", "office.excel_open", "office.excel_read"]),
    ("office.word_new", ["office.excel_list", "files.find", "office.excel_open", "office.excel_read",
                         "office.excel_chart"]),
    ("office.word_save", ["office.excel_list", "files.find", "office.excel_open", "office.excel_read",
                          "office.excel_chart", "office.word_new"]),
])
def test_excel_to_word_reports_a_failure_at_each_step_with_what_was_done(home, step, done):
    fakes = Fakes()
    _excel(fakes, open_books=[])
    fakes.results["files.find"] = found(home / "Downloads" / "Sales.xlsx")
    fakes.results["office.excel_open"] = SkillResult(True, "Sales.xlsx is open in Excel.",
                                                     {"workbook": "Sales.xlsx"}, verified=True)
    fakes.results[step] = failed(f"{step} broke")
    r = make_runner(home, fakes)
    out = call(r, EXCEL_WORD, {**SUMMARY, "workbook": "Sales.xlsx", "chart": {"type": "bar"},
                               "path": str(home / "Documents" / "Sales summary.docx")})
    assert not out["ok"] and out["status"] == "failed"
    assert out["data"]["failed_step"] == step and out["data"]["done"] == done
    assert fakes.names() == done + [step], "nothing runs after the failed step"
    assert f"{step} broke" in out["summary"] and out["error"]
    if "office.word_new" in done:
        assert "Document3" in out["summary"], "says which document was made, so it is saved, not made again"


def test_excel_to_word_stops_when_the_user_declines_the_save(home):
    fakes = Fakes()
    _excel(fakes)
    fakes.risks["office.word_save"] = Risk("confirm", "Replaces the existing file.", "files")
    r = make_runner(home, fakes)

    async def no(request: dict) -> bool:
        return False

    out = call(r, EXCEL_WORD, {**SUMMARY, "path": str(home / "Documents" / "Sales summary.docx")}, confirm=no)
    assert not out["ok"] and out["data"]["failed_step"] == "office.word_save"
    assert out["data"]["status"] == "declined"
    assert out["data"]["done"] == ["office.excel_list", "office.excel_read", "office.word_new"]
    assert "office.word_save" not in fakes.names()


# =========================================================================== email with attachments


def test_mail_with_files_finds_the_files_and_drafts_one_gmail_email(home):
    fakes = Fakes()
    deck = home / "Documents" / "Plan.pptx"
    fakes.results["files.find"] = found(deck)
    fakes.results["web.mail_draft"] = SkillResult(True, "Opened a new Gmail email and attached 2 files. Not sent.",
                                                  {"service": "Gmail", "attached": 2}, verified=True,
                                                  seen="2 attachments show")
    r = make_runner(home, fakes)
    made = str(home / "Documents" / "Summary.docx")
    out = call(r, MAIL, {"service": "gmail", "find": [{"name": "plan", "type": "powerpoint"}],
                         "attachments": [made], "to": ["sam@example.com"], "subject": "The plan",
                         "body": "Here it is."})
    assert fakes.names() == ["files.find", "web.mail_draft"]
    assert fakes.args("web.mail_draft") == {"service": "gmail", "to": ["sam@example.com"], "subject": "The plan",
                                            "body": "Here it is.", "attachments": [made, str(deck)]}
    assert out["ok"] and out["verified"] is True and out["data"]["attachments"] == [made, str(deck)]
    assert "not sent" in out["summary"].lower()


def test_mail_with_files_goes_to_outlook_on_this_pc_unless_on_the_web(home):
    fakes = Fakes()
    r = make_runner(home, fakes)
    made = str(home / "Documents" / "Summary.docx")
    out = call(r, MAIL, {"service": "outlook", "attachments": [made], "subject": "Summary"})
    assert fakes.names() == ["office.outlook_draft"] and out["ok"]
    assert fakes.args("office.outlook_draft") == {"subject": "Summary", "attachments": [made]}
    out = call(r, MAIL, {"service": "outlook", "on_the_web": True, "attachments": [made], "subject": "Again"})
    assert fakes.names()[-1] == "web.mail_draft" and out["ok"]
    assert fakes.calls[-1][1] == {"service": "outlook", "on_the_web": True, "subject": "Again", "attachments": [made]}


def test_mail_with_files_passes_an_unsaved_document_to_the_mail_skill_which_saves_it_first(home):
    fakes = Fakes()
    r = make_runner(home, fakes)
    out = call(r, MAIL, {"service": "gmail", "attachments": ["Document3"]})
    assert fakes.names() == ["web.mail_draft"] and fakes.args("web.mail_draft")["attachments"] == ["Document3"]
    assert out["ok"]


def test_mail_with_files_lists_several_matches_and_drafts_nothing(home):
    fakes = Fakes()
    fakes.results["files.find"] = found(home / "Documents" / "Plan A.pptx", home / "Documents" / "Plan B.pptx")
    r = make_runner(home, fakes)
    out = call(r, MAIL, {"service": "gmail", "find": [{"name": "plan", "type": "powerpoint"}]})
    assert fakes.names() == ["files.find"]
    assert out["ok"] and out["data"]["needs_choice"] is True and len(out["data"]["choose"]) == 2
    assert "attachments" in out["summary"]


def test_mail_with_files_reports_a_file_it_could_not_find_and_drafts_nothing(home):
    fakes = Fakes()
    fakes.results["files.find"] = found()
    r = make_runner(home, fakes)
    out = call(r, MAIL, {"service": "gmail", "find": [{"name": "plan"}]})
    assert not out["ok"] and fakes.names() == ["files.find"]
    assert out["data"]["failed_step"] == "files.find" and "plan" in out["summary"]


def test_mail_with_files_passes_on_a_failed_attachment_with_the_draft_still_open(home):
    fakes = Fakes()
    fakes.results["files.find"] = found(home / "Documents" / "Plan.pptx")
    fakes.results["web.mail_draft"] = SkillResult(
        False, "Opened a new Gmail email. Could not attach Plan.pptx: say it is NOT attached.",
        {"reason": "no_dialog", "draft_open": True, "not_attached": ["Plan.pptx"]}, error="Not attached.")
    r = make_runner(home, fakes)
    out = call(r, MAIL, {"service": "gmail", "find": [{"name": "plan"}]})
    assert not out["ok"] and out["data"]["failed_step"] == "web.mail_draft"
    assert out["data"]["done"] == ["files.find"]
    assert out["data"]["step_data"]["draft_open"] is True and "NOT attached" in out["summary"]
    assert "web.mail_draft" in fakes.names() and fakes.names().count("web.mail_draft") == 1


def test_mail_with_files_stops_when_the_user_declines_the_draft(home):
    fakes = Fakes()
    fakes.results["files.find"] = found(home / "Documents" / "Plan.pptx")
    fakes.risks["web.mail_draft"] = Risk("confirm", "A file leaves this PC.", "privacy")
    r = make_runner(home, fakes)

    async def no(request: dict) -> bool:
        return False

    out = call(r, MAIL, {"service": "gmail", "find": [{"name": "plan"}]}, confirm=no)
    assert not out["ok"] and out["data"]["status"] == "declined"
    assert out["data"]["failed_step"] == "web.mail_draft" and out["data"]["done"] == ["files.find"]


def test_mail_with_files_never_sends(home):
    fakes = Fakes()
    fakes.results["files.find"] = found(home / "Documents" / "Plan.pptx")
    r = make_runner(home, fakes)
    out = call(r, MAIL, {"service": "gmail", "find": [{"name": "plan"}], "to": ["sam@example.com"]})
    assert out["ok"]
    for name, args in fakes.calls:
        assert "send" not in name and not any("send" in str(k).lower() for k in args)
    # an argument asking to send is refused before anything runs
    out = call(r, MAIL, {"service": "gmail", "find": [{"name": "plan"}], "send": True})
    assert out["status"] == "invalid" and len(fakes.calls) == 2


def test_mail_with_files_needs_a_file(home):
    fakes = Fakes()
    r = make_runner(home, fakes)
    out = call(r, MAIL, {"service": "gmail", "subject": "Hi"})
    assert not out["ok"] and fakes.calls == [] and "web.mail_draft" in out["summary"]


# =========================================================================== the receipt


def test_each_step_is_in_the_receipt_once_and_the_chain_adds_no_change_of_its_own(home):
    from voxling.brain.receipt import CURRENT, JobLedger

    fakes = Fakes()
    _excel(fakes)
    r = make_runner(home, fakes)
    ledger = JobLedger()
    token = CURRENT.set(ledger)
    try:
        out = call(r, EXCEL_WORD, {**SUMMARY, "chart": {"type": "line"}})
    finally:
        CURRENT.reset(token)
    assert out["ok"]
    changed = [e.skill for e in ledger.entries if e.changes]
    assert changed == ["office.excel_chart", "office.word_new"]


def test_a_bare_name_without_its_extension_is_found_before_reading(home):
    fakes = Fakes()
    (home / "Documents" / "Minutes.docx").write_bytes(b"x")
    r = make_runner(home, fakes)
    out = call(r, FIND_READ, {"path": "Minutes"})
    assert fakes.names() == ["office.word_open", "office.word_read"]
    assert Path(fakes.args("office.word_read")["path"]).name == "Minutes.docx" and out["ok"]


# =========================================================================== the user's limits


def test_ask_first_for_excel_asks_once_per_excel_step_and_never_for_the_chain_itself(home):
    from tests.test_access import SHEET, gate_for, make_access
    from voxling.core.config import Settings

    s = Settings()
    s.app_permissions = {"excel": "ask"}
    a, _ = make_access([SHEET], s)
    fakes = Fakes()
    _excel(fakes)
    r = make_runner(home, fakes)
    r.settings, r.gate = s, gate_for(a)
    asked: list[dict] = []

    async def yes(request: dict) -> bool:
        asked.append(request)
        return True

    out = call(r, EXCEL_WORD, {**SUMMARY, "chart": {"type": "line"}}, confirm=yes)
    assert out["ok"], out
    assert [q["skill"] for q in asked] == ["office.excel_list", "office.excel_read", "office.excel_chart"]
    assert EXCEL_WORD not in [q["skill"] for q in asked]
