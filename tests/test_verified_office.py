"""The Office skills read their changes back (the completion contract, ``voxling.brain.evidence``).

Every test runs on the fake Office object model of ``test_skills_office`` (and ``test_skills_office_model`` for
``office.do``): no Office app is started and no file outside ``tmp_path`` is touched. The calls that matter go
through ``SkillRunner.call`` so the runner's contract applies: a change the skill read back and did not see is
a failure, never a "done".
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from tests.test_skills_office import (Collection, FakeDoc, FakeExcel, FakeMail, FakeRange, FakeSheet,
                                      com, ctx, run)  # noqa: F401 - fixtures
from tests.test_skills_office_model import fake  # noqa: F401 - fixture
from voxling.skills import office, office_model
from voxling.skills.runner import SkillRunner


@pytest.fixture
def runner(tmp_path, monkeypatch):
    from voxling.core.config import Settings

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "voxling"))
    return SkillRunner(Settings())


def call(runner: SkillRunner, name: str, **args: Any) -> dict:
    return asyncio.run(runner.call(name, args, mode="background"))


# --------------------------------------------------------------------------- a chart that can be moved


class FakeChartObject:
    """An Excel ChartObject: where it is, how big, and the chart inside."""

    def __init__(self, sheet: FakeSheet, left: float, top: float) -> None:
        self.sheet, self.Name = sheet, "Chart 1"
        self.Left, self.Top, self.Width, self.Height = left, top, 480.0, 288.0
        self.Chart = SimpleNamespace(HasTitle=True, ChartTitle=SimpleNamespace(Text="Sales"), ChartType=51,
                                     Parent=self)

    def _cell(self, x: float, y: float) -> FakeRange:
        return FakeRange(self.sheet, int(y // 15) + 1, int(x // 48) + 1, 1, 1)

    @property
    def TopLeftCell(self) -> FakeRange:  # noqa: N802 - Excel's name
        cell = self._cell(self.Left, self.Top)
        cell.Address = cell.address
        return cell

    @property
    def BottomRightCell(self) -> FakeRange:  # noqa: N802
        cell = self._cell(self.Left + self.Width - 1, self.Top + self.Height - 1)
        cell.Address = cell.address
        return cell


def _chart_sheet(com) -> tuple[FakeSheet, FakeChartObject]:
    app = FakeExcel()
    ws = app.add_book("Sales.xlsx").sheets[0]
    for r, row in enumerate([["Month", "Sales"], ["Jan", 3], ["Feb", 5]], 1):
        for c, v in enumerate(row, 1):
            ws.set(r, c, v)
    chart = FakeChartObject(ws, 192.0, 15.0)  # E2
    ws.ChartObjects = lambda: Collection([chart])
    com.running[office.EXCEL] = app
    return ws, chart


def test_a_chart_move_that_moves_nothing_is_not_done(com, runner, monkeypatch):
    """The reported case: "move the chart right" said done, and the chart had not moved. Here every column the
    move could land on starts where the chart already is (hidden columns), so the move's own check holds."""
    ws, chart = _chart_sheet(com)
    monkeypatch.setattr(FakeRange, "Left", property(lambda self: 192.0))
    out = call(runner, "office.excel_chart_update", shift_columns=3)
    assert out["ok"] is False and out["verified"] is False, out
    assert "did not move" in out["summary"] and "not moved or resized" in out["seen"]
    assert (chart.Left, chart.Top) == (192.0, 15.0)


def test_a_chart_move_that_moves_is_read_back(com, runner):
    ws, chart = _chart_sheet(com)
    out = call(runner, "office.excel_chart_update", shift_columns=3)
    assert out["ok"] is True and out["status"] == "done" and out["verified"] is True, out
    assert chart.Left == 48.0 * 7  # E -> H
    assert "left 336" in out["seen"] and "before: left 192" in out["seen"] and "'Sales'" in out["seen"]
    assert "unconfirmed" not in out.get("data", {})


def test_a_chart_resize_that_changes_nothing_is_not_done(com, runner, monkeypatch):
    ws, chart = _chart_sheet(com)
    real = FakeChartObject.__setattr__

    def stubborn(self, name, value):  # Excel reports the new size but keeps the old one
        if name in ("Width", "Height") and hasattr(self, name):
            return
        real(self, name, value)

    monkeypatch.setattr(FakeChartObject, "__setattr__", stubborn)
    out = call(runner, "office.excel_chart_update", size="large")
    assert out["ok"] is False and out["verified"] is False, out


def test_a_partly_done_chart_change_is_not_called_checked(com, runner):
    ws, chart = _chart_sheet(com)
    out = call(runner, "office.excel_chart_update", shift_columns=2, legend="bottom")  # the fake has no legend
    assert out["ok"] is True and "verified" not in out and "not taken" in out["seen"], out
    assert "unconfirmed" in out["data"]


# --------------------------------------------------------------------------- Excel cells


def test_a_fill_is_read_back(com, ctx):
    app = FakeExcel()
    app.add_book("Budget.xlsx")
    com.running[office.EXCEL] = app
    r = run("office.excel_fill", ctx, values=[["Item", "Cost"], ["Rent", 900], ["Food", "007"]], start="B2")
    assert r.ok and r.verified is True, r.seen
    assert "B2:C4 on Sheet1 has 6 filled cells" in r.seen and "B2 reads 'Item'" in r.seen and "C4 reads" in r.seen


def test_a_fill_excel_dropped_is_a_failure(com, runner, monkeypatch):
    app = FakeExcel()
    app.add_book("Budget.xlsx")
    com.running[office.EXCEL] = app
    monkeypatch.setattr(FakeRange, "Value2", property(FakeRange.Value2.fget, lambda self, value: None))
    out = call(runner, "office.excel_fill", values=[["a", 1]])
    assert out["ok"] is False and out["verified"] is False and "A1 is empty" in out["seen"], out


def test_a_read_back_that_fails_is_no_evidence(com, ctx, runner, monkeypatch):
    app = FakeExcel()
    app.add_book("Budget.xlsx")
    com.running[office.EXCEL] = app

    def broken(*_a):
        raise RuntimeError("the read-back broke")

    monkeypatch.setattr(office, "_fill_seen", broken)
    r = run("office.excel_fill", ctx, values=[["a", 1]])
    assert r.ok and r.verified is None and r.seen == ""  # the fill stands: only the evidence is missing
    out = call(runner, "office.excel_fill", values=[["b", 2]], start="C1")
    assert out["ok"] is True and "verified" not in out and "unconfirmed" in out["data"]


def test_formula_column_table_and_sort_are_read_back(com, ctx):
    from tests.test_skills_office import _data_sheet

    ws = _data_sheet(com)
    r = run("office.excel_formula_column", ctx, header="Double", formula="=C2*2")
    assert r.verified is True and "D1 reads 'Double'" in r.seen and "3 of 3 cells" in r.seen
    r = run("office.excel_table", ctx, range="A1:C4", name="People")
    assert r.verified is True and "table People on Sheet1 covers A1:C4" in r.seen
    r = run("office.excel_sort", ctx, column="Age", order="descending")
    assert r.verified is True and "3 rows of A2:C4 are whole and run by B (B descending), from '40' to '25'" in r.seen
    assert r.data["table"] == "People"
    before = {"left": 1, "moving": set(), "header": None, "rows": None}
    keys = [(2, False)]  # 40, 31, 25 is not ascending
    assert office._sort_seen(ws, "A2:D4", None, before, keys, "B", False)[0] is False
    assert office._sort_seen(ws, "A2:D4", None, before, keys, "B", True)[0] is None  # a filter hides rows


def _column(*values):
    rows = tuple((v,) for v in values)
    return SimpleNamespace(Range=lambda a: SimpleNamespace(Value2=rows, Row=1, Rows=SimpleNamespace(Count=len(rows))))


def test_sorted_text_out_of_language_order_is_uncertain_not_failed():
    before = {"left": 1, "moving": set(), "header": None, "rows": None}
    up, down = [(1, False)], [(1, True)]
    assert office._sort_seen(_column("b", "a", "é"), "A1:A3", None, before, up, "A", False)[0] is None
    ws = _column(1.0, "a", True, None)
    assert office._sort_seen(ws, "A1:A4", None, before, up, "A", False)[0] is True
    assert office._sort_seen(ws, "A1:A4", None, before, down, "A", False)[0] is False


def test_saves_are_read_back_from_disk(com, ctx, tmp_path):
    from tests.test_skills_office import _data_sheet

    _data_sheet(com)
    r = run("office.excel_save", ctx, path="out.xlsx")
    assert r.verified is True and "out.xlsx is on disk" in r.seen and "written just now" in r.seen
    r = run("office.excel_save", ctx)
    assert r.verified is True and "Excel reports no unsaved changes" in r.seen
    com.running[office.EXCEL].books[0].Saved = False
    assert run("office.excel_save", ctx).verified is False


# --------------------------------------------------------------------------- Word


class LastParagraph(FakeDoc):
    """The fake document with Paragraphs.Last, as Word has."""

    @property
    def Paragraphs(self):  # noqa: N802
        paras = FakeDoc.Paragraphs.fget(self)
        doc = self
        paras.Last = SimpleNamespace(Range=SimpleNamespace(Text=doc.paras[-1][0] + "\r"))
        return paras


def test_word_writes_and_replaces_are_read_back(com, ctx, runner, monkeypatch):
    monkeypatch.setattr("tests.test_skills_office.FakeDoc", LastParagraph)
    r = run("office.word_new", ctx, text="Title")
    assert r.verified is True and "has 1 paragraph" in r.seen
    r = run("office.word_append", ctx, text="Hello cat\nThe Cat sat")
    assert r.verified is True and "has 3 paragraphs; the last reads 'The Cat sat'" in r.seen
    r = run("office.word_replace", ctx, find="cat", replace="dog", match_case=True)
    assert r.verified is True and "'cat' is no longer found" in r.seen
    r = run("office.word_replace", ctx, find="dog", replace="dogs")  # the new text holds the old
    assert r.verified is True and "'dogs' is now found" in r.seen
    r = run("office.word_replace", ctx, find="zebra", replace="x")
    assert r.verified is True and "nothing to replace" in r.seen
    doc = com.running[office.WORD].docs[0]
    original = doc.__class__.Content.fget

    def deaf(self):  # Word reports the replace done, but the text stays
        content = original(self)
        find = content.Find
        content.__class__.Find = property(lambda _s: SimpleNamespace(
            ClearFormatting=find.ClearFormatting, Replacement=find.Replacement,
            Execute=lambda *a: a[-1] == 0 and "Cat" in a[0]))
        return content

    monkeypatch.setattr(LastParagraph, "Content", property(deaf))
    out = call(runner, "office.word_replace", find="Cat", replace="Dog", match_case=True)
    assert out["ok"] is False and out["verified"] is False and "'Cat' is still found" in out["seen"], out


# --------------------------------------------------------------------------- PowerPoint and Outlook


def test_ppt_new_update_and_picture_are_read_back(com, ctx, tmp_path):
    r = run("office.ppt_new", ctx, slides=[{"title": "Plan", "subtitle": "2025"}, {"title": "Goals",
                                                                                   "bullets": ["Grow", "Hire"]}])
    assert r.verified is True and "has 2 slides" in r.seen and "slide 1: its title reads 'Plan'" in r.seen
    r = run("office.ppt_update", ctx, slides=[{"number": 2, "title": "Aims"}], slide_count=3)
    assert r.verified is True and "has 3 slides" in r.seen and "slide 2: its title reads 'Aims'" in r.seen
    deck, = com.running[office.POWERPOINT].decks
    title = deck.slides[0].Shapes.Item(1).TextFrame.TextRange
    holds, said = office._slide_seen(deck.slides[0], {"title": "Something else"})
    assert not holds and "'Plan'" in said and title.Text == "Plan"
    path = tmp_path / "Documents" / "pic.png"
    Image.new("RGB", (20, 10)).save(path)
    r = run("office.add_image", ctx, app="powerpoint", path=path.name, slide=1)
    assert r.verified is True and "now has 3 shapes (was 2)" in r.seen


def test_outlook_draft_is_read_back_without_touching_recipients(com, ctx, monkeypatch):
    class GuardedMail(FakeMail):
        """Reading the recipients after the draft is shown would raise Outlook's security prompt."""

        Sent = False

        def __init__(self):
            super().__init__()
            self.Attachments.Count = 0
            self.shown = False

        def Display(self, modal):  # noqa: N802
            super().Display(modal)
            self.shown = True

        def __getattribute__(self, name):
            if name in ("To", "CC", "BCC", "Body", "Recipients") and object.__getattribute__(self, "__dict__").get("shown"):
                pytest.fail(f"the draft's {name} was read back")
            return object.__getattribute__(self, name)

    monkeypatch.setattr("tests.test_skills_office.FakeMail", GuardedMail)
    from tests import test_skills_office

    monkeypatch.setattr(test_skills_office.FakeOutlook, "CreateItem",
                        lambda app, kind: app.mails.append(GuardedMail()) or app.mails[-1])
    r = run("office.outlook_draft", ctx, to=["a@example.com"], subject="Report", body="Hi")
    assert r.ok and r.verified is True and r.seen == "the draft is not sent; its subject reads 'Report'; 0 attachments"


def test_outlook_draft_read_back_on_an_old_fake_is_no_evidence(com, ctx):
    r = run("office.outlook_draft", ctx, subject="Report", body="Hi")
    assert r.ok and r.verified is None


# --------------------------------------------------------------------------- office.do


def test_office_do_sets_that_do_not_hold_are_verified_false(fake, runner):
    out = call(runner, office_model.SKILL.name, app="excel", steps=["ActiveSheet.Range('A1').Stubborn = 3"])
    assert out["ok"] is False and out["verified"] is False and "step 1" in out["seen"] and "7" in out["seen"], out


def test_office_do_verified_only_when_every_set_held(fake, ctx):
    r = asyncio.run(office_model.SKILL.run({"app": "excel", "steps": ["ActiveSheet.Range('A1').Font.Bold = True",
                                                                      "ActiveSheet.Name = 'Data'"]}, ctx))
    assert r.ok and r.verified is True and r.seen.startswith("2 of 2 settings read back as set")
    r = asyncio.run(office_model.SKILL.run({"app": "excel", "steps": ["ActiveSheet.Name = 'Q1'",
                                                                      "ActiveSheet.Calculate"]}, ctx))
    assert r.ok and r.verified is None and "1 method call not read back" in r.seen
    r = asyncio.run(office_model.SKILL.run({"app": "excel", "steps": ["ActiveSheet.Range('A1').Font.Size"]}, ctx))
    assert r.ok and r.verified is True and "nothing was changed" in r.seen


def test_seen_never_carries_long_document_text(com, ctx, caplog):
    caplog.set_level("DEBUG", logger="voxling.skills")
    app = FakeExcel()
    app.add_book("Budget.xlsx")
    com.running[office.EXCEL] = app
    secret = "SECRET-" + "x" * 200
    r = run("office.excel_fill", ctx, values=[[secret]])
    assert r.verified is True and "x" * 60 not in r.seen and len(r.seen) <= 300
    assert "SECRET" not in caplog.text
