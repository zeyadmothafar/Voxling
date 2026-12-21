"""Sorting in Excel: office.excel_sort.

The user's case (0.4.0, a real PC): "make the header row bold and orange and sort by the second column". The
header was styled, but the sort failed. With no range given, the skill sorted the sheet's whole used range: the
data, the totals row under it (=SUM over the data), a calculation row, a blank row and a block of chained
formulas. Excel moved the sums into the data and worked them out again, the column came out of order, the
read-back said so, and the job failed with the sheet scrambled.

Most tests run on the fake Excel of ``test_skills_office``. The "real Office" tests start their own hidden
Excel through ``RealCom(private=True)`` (never the user's), write only under ``tmp_path``, and quit it.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_skills_office import (FakeExcel, FakeSheet, FakeSort, _gone, _installed, com, ctx,  # noqa: F401
                                      run)
from voxling.skills import office, office_model
from voxling.skills.runner import SkillRunner

YES = office._XL_YES

# --------------------------------------------------------------------------- the user's sheet, made up


AMOUNTS = [5, 30, 12, 7, 25, 3, 18, 9]


def _user_sheet(com) -> FakeSheet:
    """Shaped like the user's sheet (made-up values): a header in A1:D1, eight rows, a note in E7 and a formula
    in F2 on data rows, a totals row (=SUM over the data), a calculation row, a blank row, chained formulas."""
    app = FakeExcel()
    book = app.add_book("Calculations.xlsx")
    ws = book.sheets[0]
    for j, h in enumerate(["Item", "Amount", "Kind", "Share"], 1):
        ws.set(1, j, h)
    for i, v in enumerate(AMOUNTS):
        r = i + 2
        ws.set(r, 1, f"Item {i}")
        ws.set(r, 2, float(v))
        ws.set(r, 3, "odd" if v % 2 else "even")
        ws.set(r, 4, float(v * 2))
        ws.cell_formulas[(r, 4)] = f"=B{r}*2"
    ws.set(7, 5, "note")
    ws.set(2, 6, 15.0)
    ws.cell_formulas[(2, 6)] = "=B2*3"
    total = float(sum(AMOUNTS))
    for (r, c), v, f in [((10, 1), "Total", None), ((10, 2), total, "=SUM(B2:B9)"), ((10, 3), "all", None),
                         ((10, 4), total * 2, "=SUM(D2:D9)"), ((11, 1), "Half", None),
                         ((11, 2), total / 2, "=B10/2+B12"), ((11, 4), "x", None), ((11, 5), 2.0, "=1+1"),
                         ((13, 1), "Next", None), ((13, 2), total, "=B11*2"), ((14, 1), "Again", None),
                         ((14, 2), total + 1, "=B13+1"), ((15, 1), "More", None), ((15, 2), total + 2, "=B14+1")]:
        ws.set(r, c, v)
        if f:
            ws.cell_formulas[(r, c)] = f
    com.running[office.EXCEL] = app
    return ws


def _rows(ws: FakeSheet, first: int, last: int, cols: int = 6) -> list[list]:
    return [[ws.grid.get((r, c)) for c in range(1, cols + 1)] for r in range(first, last + 1)]


def test_the_users_request_sorts_the_data_and_leaves_totals_and_calculations_where_they_are(com, ctx):
    ws = _user_sheet(com)
    below = _rows(ws, 10, 15)
    below_formulas = {k: v for k, v in ws.cell_formulas.items() if k[0] >= 10}
    pairs = {ws.grid[(r, 1)]: ws.grid[(r, 2)] for r in range(2, 10)}
    r = run("office.excel_sort", ctx, column=2, order="descending")  # "the second column"
    assert r.ok and r.verified is True, r.summary
    assert r.data["range"] == "A1:F9" and r.data["left_in_place"] == "A10:F11" and r.data["column"] == "B"
    assert r.data["keys"] == [{"column": "B", "order": "descending", "header": "Amount"}]
    assert "A1:D1" not in r.summary and "header row (A1:F1) on top" in r.summary
    assert "totals under the data (A10:F11) stayed where they were" in r.summary
    assert ws.sorts[-1][0] == "A1:F9" and ws.sorts[-1][2] == YES
    assert [ws.grid[(r_, 2)] for r_ in range(2, 10)] == sorted(map(float, AMOUNTS), reverse=True)
    assert [ws.grid.get((1, c)) for c in range(1, 5)] == ["Item", "Amount", "Kind", "Share"]
    assert {ws.grid[(r_, 1)]: ws.grid[(r_, 2)] for r_ in range(2, 10)} == pairs  # whole rows moved
    assert _rows(ws, 10, 15) == below
    assert {k: v for k, v in ws.cell_formulas.items() if k[0] >= 10} == below_formulas
    assert "8 rows of A2:F9 are whole and run by B (B descending), from '30' to '3'" in r.seen


@pytest.mark.parametrize("column", [2, "2", "second", "2nd", "the second column", "column 2", "B", "Amount",
                                    "amount", "column B"])
def test_a_column_is_named_by_its_place_letter_or_header(com, ctx, column):
    ws = _user_sheet(com)
    r = run("office.excel_sort", ctx, column=column)
    assert r.ok and r.data["column"] == "B", r.summary
    assert [ws.grid[(r_, 2)] for r_ in range(2, 10)] == sorted(map(float, AMOUNTS))


def test_the_place_counts_from_the_datas_first_column(com, ctx):
    ws = FakeExcel()
    sheet = ws.add_book("Shifted.xlsx").sheets[0]
    for i, row in enumerate([["Name", "Score"], ["b", 2.0], ["a", 3.0], ["c", 1.0]]):
        for j, v in enumerate(row):
            sheet.set(3 + i, 3 + j, v)  # the data starts at C3
    com.running[office.EXCEL] = ws
    r = run("office.excel_sort", ctx, column="second")
    assert r.ok and r.data["column"] == "D" and r.data["range"] == "C3:D6"
    assert [sheet.grid[(r_, 4)] for r_ in range(4, 7)] == [1.0, 2.0, 3.0]
    r = run("office.excel_sort", ctx, column="last", order="descending")
    assert r.ok and r.data["column"] == "D"


@pytest.mark.parametrize("column, says", [
    (7, "The data has only 6 columns."),
    ("ninth", "The data has only 6 columns."),
    ("Z", "Column Z is outside the data (A:F)."),
    ("Height", "No column is called Height."),
    ("", "Say which column to sort by"),
])
def test_a_column_that_is_not_there_is_refused_before_anything_moves(com, ctx, column, says):
    ws = _user_sheet(com)
    before = dict(ws.grid)
    r = run("office.excel_sort", ctx, column=column)
    assert not r.ok and says in r.summary
    assert ws.grid == before and ws.sorts == []


def test_a_header_named_like_a_letter_or_number_wins(com, ctx):
    app = FakeExcel()
    ws = app.add_book().sheets[0]
    for i, row in enumerate([["B", "2", "Other"], [3.0, 1.0, "x"], [1.0, 3.0, "y"], [2.0, 2.0, "z"]]):
        for j, v in enumerate(row):
            ws.set(1 + i, 1 + j, v)
    com.running[office.EXCEL] = app
    assert run("office.excel_sort", ctx, column="B").data["column"] == "A"  # the header "B", in column A
    assert run("office.excel_sort", ctx, column="2").data["column"] == "B"  # the header "2"


def test_then_by_breaks_ties_and_each_key_keeps_its_order(com, ctx):
    ws = _user_sheet(com)
    r = run("office.excel_sort", ctx, column="Kind", then_by=[{"column": "Amount", "order": "descending"}])
    assert r.ok and r.verified is True, r.summary
    assert [k["column"] for k in r.data["keys"]] == ["C", "B"]
    got = [(ws.grid[(r_, 3)], ws.grid[(r_, 2)]) for r_ in range(2, 10)]
    assert got == sorted(got, key=lambda kv: (kv[0], -kv[1]))
    assert "by column C (ascending), then B (descending)" in r.summary
    from voxling.skills.base import REGISTRY
    from voxling.skills.runner import check_args

    _, error = check_args(REGISTRY["office.excel_sort"].params,
                          {"column": "A", "then_by": [{"column": c} for c in "BCD"]})
    assert "at most 2" in error


def test_types_stay_as_they_were(com, ctx):
    """Excel's own sort moves the cells: numbers stay numbers, dates (serial numbers with a date format) stay
    dates, and text that looks like a number stays text (it sorts after the numbers, as in Excel)."""
    app = FakeExcel()
    ws = app.add_book().sheets[0]
    rows = [["When", "Code", "Qty"], [45300.0, "007", 3.0], [45000.0, "12", 1.0], [45100.0, "3", 2.0]]
    for i, row in enumerate(rows):
        for j, v in enumerate(row):
            ws.set(1 + i, 1 + j, v)
    com.running[office.EXCEL] = app
    r = run("office.excel_sort", ctx, column="When")
    assert r.ok and r.verified is True
    assert _rows(ws, 2, 4, 3) == [[45000.0, "12", 1.0], [45100.0, "3", 2.0], [45300.0, "007", 3.0]]


def test_a_title_above_the_header_is_left_out(com, ctx):
    app = FakeExcel()
    ws = app.add_book().sheets[0]
    ws.set(1, 1, "Sales report")
    for i, row in enumerate([["Name", "Qty"], ["b", 2.0], ["a", 3.0], ["c", 1.0]]):
        for j, v in enumerate(row):
            ws.set(2 + i, 1 + j, v)
    com.running[office.EXCEL] = app
    r = run("office.excel_sort", ctx, column=2)
    assert r.ok and r.data["range"] == "A2:B5" and ws.grid[(1, 1)] == "Sales report"
    assert [ws.grid[(r_, 2)] for r_ in range(3, 6)] == [1.0, 2.0, 3.0]
    app2 = FakeExcel()  # a title with an empty row under it: the data block is further down
    ws2 = app2.add_book().sheets[0]
    ws2.set(1, 1, "Report")
    for i, row in enumerate([["Name", "Qty"], ["b", 2.0], ["a", 3.0]]):
        for j, v in enumerate(row):
            ws2.set(3 + i, 1 + j, v)
    com.running[office.EXCEL] = app2
    r = run("office.excel_sort", ctx, column="Name")
    assert r.ok and r.data["range"] == "A3:B5" and [ws2.grid[(4, 1)], ws2.grid[(5, 1)]] == ["a", "b"]


def test_a_column_worked_out_from_other_rows_is_not_sorted_by(com, ctx):
    """A running total changes its values when the rows move: sorting by it can never come out in order."""
    app = FakeExcel()
    ws = app.add_book().sheets[0]
    for i, row in enumerate([["Name", "Qty", "Running"], ["b", 2.0, 2.0], ["a", 3.0, 5.0], ["c", 1.0, 6.0]]):
        for j, v in enumerate(row):
            ws.set(1 + i, 1 + j, v)
    ws.cell_formulas.update({(2, 3): "=B2", (3, 3): "=C2+B3", (4, 3): "=C3+B4"})
    com.running[office.EXCEL] = app
    before = dict(ws.grid)
    r = run("office.excel_sort", ctx, column="Running", order="descending")
    assert not r.ok and "Column C is worked out from other rows" in r.summary
    assert ws.grid == before and ws.sorts == []
    r = run("office.excel_sort", ctx, column="Name")  # another key: the running total follows the new order
    assert r.ok and r.data["recalculated_columns"] == ["C"] and "use other rows" in r.summary
    assert r.verified is True


def test_the_selected_table_is_sorted_by_its_own_sort(com, ctx):
    app = FakeExcel()
    ws = app.add_book().sheets[0]
    for i, row in enumerate([["Name", "Qty"], ["b", 2.0], ["a", 3.0]]):
        for j, v in enumerate(row):
            ws.set(1 + i, 1 + j, v)
            ws.set(1 + i, 5 + j, v)
    com.running[office.EXCEL] = app
    assert run("office.excel_table", ctx, range="A1:B3", name="First").ok
    assert run("office.excel_table", ctx, range="E1:F3", name="Second").ok
    app.ActiveCell = SimpleNamespace(Worksheet=ws, Row=2, Column=6)  # the selection is in the second table
    r = run("office.excel_sort", ctx, column="Qty", order="descending")
    assert r.ok and r.verified is True and r.data["table"] == "Second" and r.data["range"] == "E1:F3"
    assert ws.tables[1].Sort.Header == YES and ws.sorts[-1][0] == "E1:F3"
    assert [ws.grid[(2, 6)], ws.grid[(3, 6)]] == [3.0, 2.0] and [ws.grid[(2, 2)], ws.grid[(3, 2)]] == [2.0, 3.0]
    app.ActiveCell = None  # no selection on the sheet: the first table
    r = run("office.excel_sort", ctx, column="Name")
    assert r.ok and r.data["table"] == "First" and [ws.grid[(2, 1)], ws.grid[(3, 1)]] == ["a", "b"]


def test_data_already_in_order_is_still_done(com, ctx):
    ws = _user_sheet(com)
    assert run("office.excel_sort", ctx, column=2).ok
    r = run("office.excel_sort", ctx, column=2)
    assert r.ok and r.verified is True and "already in that order" in r.seen


@pytest.fixture
def runner(tmp_path, monkeypatch):
    from voxling.core.config import Settings

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "voxling"))
    return SkillRunner(Settings())


def test_a_sort_that_lost_or_scrambled_rows_is_not_done(com, ctx, runner, monkeypatch):
    ws = _user_sheet(com)
    apply = FakeSort.Apply

    def broken(self):
        apply(self)
        ws.set(3, 1, "someone else")  # a row is not what it was

    monkeypatch.setattr(FakeSort, "Apply", broken)
    out = asyncio.run(runner.call("office.excel_sort", {"column": 2}, mode="background"))
    assert out["ok"] is False and out["status"] == "failed" and "Not done" in out["summary"]
    assert "changed while sorting, not only their order" in out["summary"]

    def out_of_order(self):
        apply(self)
        ws.set(2, 2, 1000.0), ws.set(9, 2, 30.0)  # the order is wrong, and the rows are not whole either

    monkeypatch.setattr(FakeSort, "Apply", out_of_order)
    assert asyncio.run(runner.call("office.excel_sort", {"column": 2}, mode="background"))["ok"] is False


def test_the_order_check_follows_excel():
    cmp = office._key_cmp
    assert cmp(1.0, 2.0, False) == -1 and cmp(2.0, 1.0, False) == 1 and cmp(2.0, 1.0, True) == -1
    assert cmp(1.0, "a", False) == -1 and cmp(1.0, "a", True) == 1  # numbers before text, reversed descending
    assert cmp(None, 1.0, False) == 1 and cmp(None, 1.0, True) == 1  # blanks last either way
    assert cmp("b", "a", False) is None  # text out of Python's order: Excel follows the user's language
    assert cmp("a", "B", False) == -1 and cmp("A", "a", False) == 0
    assert cmp("", 1.0, False) is None  # a formula showing nothing


def test_a_sort_keeps_a_copy_for_undo(com, ctx, tmp_path, monkeypatch):
    _user_sheet(com)
    taken = []

    def snapshot(com_, progid, name):
        taken.append((progid, name))
        copy = tmp_path / "copy.xlsx"
        copy.write_text("before")
        return {"app": "Excel", "path": str(tmp_path / "Calculations.xlsx"), "snapshot": str(copy)}

    monkeypatch.setattr(office, "_snapshot_now", snapshot)
    r = run("office.excel_sort", ctx, column=2)
    assert r.ok and taken == [(office.EXCEL, None)]
    assert r.undo and r.undo[0]["skill"] == "undo.office_restore" and r.undo[0]["args"]["snapshot"].endswith("copy.xlsx")
    r = run("office.excel_sort", ctx, column="Nope")  # refused: no change, so no copy kept
    assert not r.ok and not r.undo and not (tmp_path / "copy.xlsx").exists()


# --------------------------------------------------------------------------- routing: office.do, Live, prompts


def test_office_do_sends_excel_sorting_to_the_sort_skill():
    for step in ["ActiveSheet.Range('A1:D9').Sort(Key1:=ActiveSheet.Range('B2'), Order1:=xlDescending, Header:=xlYes)",
                 "ActiveSheet.Sort.SortFields.Clear", "ActiveSheet.Sort.Apply"]:
        with pytest.raises(office_model.StepError, match="office.excel_sort"):
            office_model.check("excel", [step])
    office_model.check("excel", ["ActiveSheet.Range('A1:D1').Font.Bold = True",
                                 "ActiveSheet.Range('A1:D1').Interior.Color = RGB(255, 165, 0)"])


def test_live_runs_a_skill_called_as_group_colon_name():
    from voxling.brain.live.tools import LiveTools

    t = LiveTools.__new__(LiveTools)
    t.skills = SimpleNamespace(names=lambda: ["office.do", "office.excel_sort", "files.open"])
    assert t._skill_named("office:excel_sort") == "office.excel_sort"  # the user's run: "tool does not exist"
    assert t._skill_named("office:do") == "office.do"
    assert t._skill_named("default_api:files.open") == "files.open" and t._skill_named("files_open") == "files.open"
    assert t._skill_named("office:nothing") == ""


def test_the_prompts_send_sorting_to_the_skill_and_never_to_dragging():
    from voxling.brain import prompt
    from voxling.brain.live import prompt as live_prompt
    from voxling.brain.live import tools as live_tools

    from voxling.brain.live import topics

    office = topics.RULES["office"]  # the live model reads it with the rules tool, or with an Excel screen note
    for text in (prompt.DOCUMENT_WORKFLOW, office, live_tools.OFFICE_HINT):
        assert "sorting rows: office.excel_sort" in text
    for text in (prompt.DOCUMENT_WORKFLOW, office):
        assert "never dragging" in text or "never by dragging" in text
        assert "the second column" in text
    assert "is two lines in one job" in prompt.DOCUMENT_WORKFLOW
    assert "is one job" in office


# --------------------------------------------------------------------------- real Excel (a hidden instance of its own)

VALUES = [["Item", "Amount", "Kind", "Share"]] + [[f"Item {i}", v, "odd" if v % 2 else "even", None]
                                                  for i, v in enumerate(AMOUNTS)]
FORMULAS = {**{f"D{r}": f"=B{r}*2" for r in range(2, 10)}, "A10": "Total", "B10": "=SUM(B2:B9)",
            "D10": "=SUM(D2:D9)", "A11": "Half", "B11": "=B10/2+B12", "A13": "Next", "B13": "=B11*2",
            "A14": "Again", "B14": "=B13+1", "A15": "More", "B15": "=B14+1", "E2": "=DATE(2026,12,1)+B2"}


@pytest.fixture
def private_com():
    layer = office.RealCom(private=True)
    previous = office.use_com_layer(layer)
    yield layer
    layer.shutdown()
    office.use_com_layer(previous)
    for pid in layer.pids:
        assert _gone(pid), "a private Office instance was left running"


def _user_workbook(layer, ctx, path: Path | None = None):
    assert run("office.excel_new", ctx, values=VALUES).ok

    def put():
        ws = layer.active(office.EXCEL).ActiveSheet
        for address, formula in FORMULAS.items():
            ws.Range(address).Formula = formula
        ws.Range("E2").NumberFormat = "yyyy-mm-dd"

    layer.call(put, 30)
    if path is not None:
        assert run("office.excel_save", ctx, path=str(path)).ok


def _read(layer, address: str):
    return layer.call(lambda: office._as_2d(layer.active(office.EXCEL).ActiveSheet.Range(address).Value2), 30)


@pytest.mark.skipif(not _installed("Excel.Application"), reason="real Office: Excel is not installed")
def test_real_excel_sorts_the_users_shape_by_the_second_column(private_com, ctx):
    _user_workbook(private_com, ctx)
    below = _read(private_com, "A10:E15")
    r = run("office.excel_sort", ctx, column=2, order="descending")
    assert r.ok and r.verified is True, (r.summary, r.seen)
    assert r.data["range"] == "A1:E9" and r.data["left_in_place"] == "A10:E11"
    rows = _read(private_com, "A1:E9")
    assert rows[0][:4] == ("Item", "Amount", "Kind", "Share")
    assert [row[1] for row in rows[1:]] == sorted(map(float, AMOUNTS), reverse=True)
    assert all(row[3] == row[1] * 2 for row in rows[1:])  # each row's formula moved with its row
    assert _read(private_com, "A10:E15") == below  # totals and calculations: untouched, same values
    # Only E2 held a date (worked out from its own row): it moved with its row and kept its date format.
    dated = [i for i, row in enumerate(rows) if isinstance(row[4], float)]
    assert len(dated) == 1 and rows[dated[0]][0] == "Item 0"
    text = private_com.call(lambda: str(private_com.active(office.EXCEL).ActiveSheet.Cells(dated[0] + 1, 5).Text), 30)
    assert text.startswith("2026-12-")


@pytest.mark.skipif(not _installed("Excel.Application"), reason="real Office: Excel is not installed")
def test_real_excel_full_request_header_bold_orange_and_sort_in_one_job_and_undo(private_com, tmp_path,
                                                                                    monkeypatch):
    """The whole request through the typed brain: office.do styles the header, office.excel_sort sorts by the
    second column, the job is done with both changes checked, and "Undo that" puts the workbook back."""
    from tests.test_receipt_undo import FakeBin, _brain, _do, _job, _undo
    from voxling.skills import files, undo
    from voxling.skills.base import REGISTRY, SkillContext, load_all

    load_all()
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "_voxling"))
    bin_ = FakeBin(tmp_path / "_bin")
    monkeypatch.setattr(files, "RECYCLER", bin_.recycle)
    monkeypatch.setattr(undo, "RESTORER", bin_.restore)
    home = tmp_path / "profile"
    (home / "Documents").mkdir(parents=True)
    book = home / "Documents" / "Calculations.xlsx"
    _user_workbook(private_com, SkillContext(settings=None, home=home), book)
    before = _read(private_com, "A1:E15")

    b = _brain({n: REGISTRY[n] for n in ("office.do", "office.excel_sort")}, home)
    header = "ActiveSheet.Range('A1').CurrentRegion.Rows(1)"
    out = _job(b, [_do("office.do", app="excel", steps=[f"{header}.Font.Bold = True",
                                                         f"{header}.Interior.Color = RGB(255, 165, 0)"]),
                   _do("office.excel_sort", column=2)],
               request="make the header row bold and orange and sort by the second column")
    assert out.state == "done", out.summary
    changed = out.receipt["changed"]
    assert len(changed) == 2 and all(c["checked"] for c in changed) and all(c["undo"] for c in changed), changed
    assert out.receipt["not_done"] == [] and out.receipt["undo"] == "ready"
    ws = lambda: private_com.active(office.EXCEL).ActiveWorkbook.ActiveSheet  # noqa: E731
    assert private_com.call(lambda: (ws().Range("D1").Font.Bold, ws().Range("A1").Interior.Color), 30) == (True, 0x00A5FF)
    assert [row[1] for row in _read(private_com, "A2:B9")] == sorted(map(float, AMOUNTS))
    assert _read(private_com, "A10:E15") == before[9:]

    out = _undo(b)
    assert out.state == "done", out.summary
    assert _read(private_com, "A1:E15") == before
    assert private_com.call(lambda: ws().Range("A1").Font.Bold, 30) is False
    assert out.summary == "Put back what the last job changed."


@pytest.mark.skipif(not _installed("Excel.Application"), reason="real Office: Excel is not installed")
def test_real_excel_sorts_a_table_with_a_totals_row_by_its_own_sort(private_com, ctx):
    values = [["Name", "Qty", "When"], ["b", 2, 45300], ["a", 3, 45000], ["c", 1, 45100], ["d", 5, 45200]]
    assert run("office.excel_new", ctx, values=values).ok
    assert run("office.excel_table", ctx, name="Orders").ok

    def totals():
        ws = private_com.active(office.EXCEL).ActiveSheet
        ws.Range("C2:C5").NumberFormat = "yyyy-mm-dd"
        ws.ListObjects.Item(1).ShowTotals = True  # a totals row under the table: B6 sums the quantities
        return office.range_address(*office._bounds(ws.ListObjects.Item(1).TotalsRowRange))

    assert private_com.call(totals, 30) == "A6:C6"
    total_row = _read(private_com, "A6:C6")
    r = run("office.excel_sort", ctx, column="When", order="descending")
    assert r.ok and r.verified is True, (r.summary, r.seen)
    assert r.data["table"] == "Orders" and r.data["range"] == "A1:C5" and "left_in_place" not in r.data
    rows = _read(private_com, "A1:C5")
    assert [row[0] for row in rows] == ["Name", "b", "d", "c", "a"] and [row[2] for row in rows[1:]] == [
        45300.0, 45200.0, 45100.0, 45000.0]
    assert _read(private_com, "A6:C6") == total_row
    fmt = private_com.call(lambda: str(private_com.active(office.EXCEL).ActiveSheet.Range("C2:C5").NumberFormat), 30)
    assert fmt == "yyyy-mm-dd"  # the dates stay dates, in their own format
