"""A total row in Excel: office.excel_total_row, and charts that leave it out.

The user's case (0.4.0, a real PC): "Make a new Excel sheet with monthly sales for 2026, made-up but realistic. Add
a total row and a line chart. Put the chart to the right of the data, make the line orange, and title it 'Sales
2026' in the centre." The table and the chart were made and styled, but there was no skill for a total row: the
model tried office.excel_fill with one row and no start cell, which landed on the header and was refused
("A1:B1 already has data"), twice.

Most tests run on the fake Excel of ``test_skills_office``. The "real Office" tests start their own hidden Excel
through ``RealCom(private=True)`` (never the user's), write only under ``tmp_path``, and quit it.
"""
from __future__ import annotations

import json
from types import SimpleNamespace




import pytest

from tests.test_skills_office import FakeExcel, FakeSheet, _gone, _installed, com, ctx, run  # noqa: F401
from voxling.skills import office
from voxling.skills.base import REGISTRY, FunctionSkill, SkillResult, load_all

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
SALES = [12400, 11800, 13950, 14200, 15100, 16800, 17250, 16900, 15400, 14800, 16100, 19800]
VALUES = [["Month", "Sales"]] + [[m, s] for m, s in zip(MONTHS, SALES)]


def _sheet(com, rows=VALUES) -> FakeSheet:
    app = FakeExcel()
    ws = app.add_book("Sales.xlsx").sheets[0]
    for i, row in enumerate(rows):
        for j, v in enumerate(row):
            ws.set(1 + i, 1 + j, v)
    com.running[office.EXCEL] = app
    return ws


def test_a_total_row_goes_under_the_data_with_a_label_and_a_sum(com, ctx):
    ws = _sheet(com)
    r = run("office.excel_total_row", ctx)
    assert r.ok and r.verified is True, (r.summary, r.seen)
    assert r.data["total_row"] == "A14:B14" and r.data["columns"] == ["B"] and r.data["range"] == "A1:B13"
    assert ws.grid[(14, 1)] == "Total" and ws.formulas["B14"] == "=SUM(B2:B13)"
    assert ws.grid[(14, 2)] == float(sum(SALES)) and r.data["totals"] == {"B": float(sum(SALES))}
    assert {(14, 1), (14, 2)} <= ws.bold
    assert f"B14 = {sum(SALES)}" in r.seen and "A14 reads 'Total'" in r.seen
    assert "Added a total row (A14:B14) under A1:B13" in r.summary and "labelled 'Total'" in r.summary
    assert [ws.grid[(i, 2)] for i in range(2, 14)] == SALES  # the data is untouched


def test_a_second_total_row_is_not_added(com, ctx):
    ws = _sheet(com)
    assert run("office.excel_total_row", ctx).ok
    before = dict(ws.grid)
    r = run("office.excel_total_row", ctx)
    assert r.ok and r.data["unchanged"] and "already has a total row (A14:B14); nothing changed" in r.summary
    assert ws.grid == before and not r.undo
    ws2 = _sheet(com, VALUES + [["Total", 999]])  # typed in by hand, no formula: still a total row
    r = run("office.excel_total_row", ctx)
    assert r.ok and r.data["unchanged"] and r.data["total_row"] == "A14:B14" and ws2.grid[(14, 2)] == 999


def test_dates_years_and_ids_are_not_summed_unless_named(com, ctx):
    rows = [["ID", "Year", "When", "Units", "Price"], [7, 2026, 46023.0, 3, 2.5], [8, 2026, 46054.0, 4, 1.5]]
    ws = _sheet(com, rows)
    ws.formats["C2:C3"] = "yyyy-mm-dd"
    r = run("office.excel_total_row", ctx, function="average", label="Average")
    assert r.ok and r.verified is True and r.data["columns"] == ["D", "E"]
    assert ws.formulas["D4"] == "=AVERAGE(D2:D3)" and ws.grid[(4, 4)] == 3.5 and ws.grid[(4, 1)] == "Average"
    assert (4, 2) not in ws.grid and (4, 3) not in ws.grid
    ws = _sheet(com, rows)
    r = run("office.excel_total_row", ctx, columns=["Year", 4])
    assert r.ok and r.data["columns"] == ["B", "D"] and ws.formulas["B4"] == "=SUM(B2:B3)"


def test_a_label_goes_left_of_the_data_when_every_column_is_numbers(com, ctx):
    ws = FakeExcel()
    sheet = ws.add_book().sheets[0]
    for i, row in enumerate([["North", "South"], [1, 2], [3, 4]]):
        for j, v in enumerate(row):
            sheet.set(1 + i, 2 + j, v)  # B1:C3
    com.running[office.EXCEL] = ws
    r = run("office.excel_total_row", ctx)
    assert r.ok and r.verified is True and r.data["total_row"] == "A4:C4" and sheet.grid[(4, 1)] == "Total"
    assert sheet.grid[(4, 2)] == 4.0 and sheet.grid[(4, 3)] == 6.0


@pytest.mark.parametrize("args, says", [
    ({"label": "=cmd()"}, "plain text"),
    ({"columns": ["Nope"]}, "No column is called Nope."),
])
def test_wrong_requests_change_nothing(com, ctx, args, says):
    ws = _sheet(com)
    before = dict(ws.grid)
    r = run("office.excel_total_row", ctx, **args)
    assert not r.ok and says in r.summary and ws.grid == before


def test_no_room_under_a_named_range_and_no_numbers_are_refused(com, ctx):
    ws = _sheet(com)
    r = run("office.excel_total_row", ctx, range="A1:B6")  # row 7 holds data
    assert not r.ok and "The row under the data (A7:B7) is not empty" in r.summary and ws.grid[(7, 1)] == "Jun"
    _sheet(com, [["Name", "City"], ["a", "x"], ["b", "y"]])
    r = run("office.excel_total_row", ctx)
    assert not r.ok and "no column of numbers" in r.summary


def test_a_table_gets_its_own_totals_row(com, ctx):
    ws = _sheet(com)
    assert run("office.excel_table", ctx, name="Sales").ok
    r = run("office.excel_total_row", ctx)
    assert r.ok and r.verified is True, (r.summary, r.seen)
    table = ws.tables[0]
    assert table.ShowTotals and r.data["table"] == "Sales" and r.data["total_row"] == "A14:B14"
    assert ws.grid[(14, 1)] == "Total" and ws.grid[(14, 2)] == float(sum(SALES))
    assert ws.cell_formulas[(14, 2)] == "=SUBTOTAL(109,B2:B13)" and table.columns[1].TotalsCalculation == 1
    r = run("office.excel_total_row", ctx)
    assert r.ok and r.data["unchanged"] and "table Sales" in r.summary


def test_a_total_row_keeps_a_copy_for_undo(com, ctx, tmp_path, monkeypatch):
    _sheet(com)

    def snapshot(com_, progid, name):
        copy = tmp_path / "copy.xlsx"
        copy.write_text("before")
        return {"app": "Excel", "path": str(tmp_path / "Sales.xlsx"), "snapshot": str(copy)}

    monkeypatch.setattr(office, "_snapshot_now", snapshot)
    r = run("office.excel_total_row", ctx)
    assert r.ok and r.undo and r.undo[0]["skill"] == "undo.office_restore"
    r = run("office.excel_total_row", ctx)  # nothing changed: no copy kept
    assert r.ok and not r.undo and not (tmp_path / "copy.xlsx").exists()


@pytest.mark.parametrize("table", [False, True])
def test_a_new_chart_leaves_the_total_row_out(com, ctx, table):
    ws = _sheet(com)
    if table:
        assert run("office.excel_table", ctx).ok
    assert run("office.excel_total_row", ctx).ok
    r = run("office.excel_chart", ctx, type="line")
    assert r.ok and r.data["range"] == "A1:B13" and ws.charts[0].Chart.source == "A1:B13"


def test_sorting_leaves_a_total_row_in_place(com, ctx):
    ws = _sheet(com)
    assert run("office.excel_total_row", ctx).ok
    r = run("office.excel_sort", ctx, column="Sales", order="descending")
    assert r.ok and r.data["range"] == "A1:B13" and r.data["left_in_place"] == "A14:B14"
    assert ws.grid[(14, 1)] == "Total" and ws.grid[(2, 2)] == max(SALES)


def test_the_prompts_send_a_total_row_to_its_skill():
    from voxling.brain import prompt
    from voxling.brain.live import prompt as live_prompt
    from voxling.brain.live import tools as live_tools

    from voxling.brain.live import topics

    for text in (prompt.DOCUMENT_WORKFLOW, topics.RULES["office"]):  # live: the rules tool
        assert "office.excel_total_row (never office.excel_fill" in text
    assert "a total row: office.excel_total_row" in live_tools.OFFICE_HINT


def test_a_chart_named_by_its_number_is_found(monkeypatch):
    """The user's run, and the probe: Gemini sent "chart": 1 (a number), which the schema refused."""
    norm = REGISTRY["office.excel_chart_update"].normalize
    assert norm({"chart": 1, "color": "orange"}) == {"chart": "1", "color": "orange"}
    ws = SimpleNamespace(Name="Sheet1")
    charts = [SimpleNamespace(Name="Chart 3", Chart=SimpleNamespace(HasTitle=False)),
              SimpleNamespace(Name="Chart 7", Chart=SimpleNamespace(HasTitle=False))]
    monkeypatch.setattr(office, "_chart_objects", lambda w: charts)
    assert office._find_chart(None, ws, "2") is charts[1] and office._find_chart(None, ws, "Chart 3") is charts[0]
    with pytest.raises(office.OfficeError):
        office._find_chart(None, ws, "3")


# --------------------------------------------------------------------------- the whole request as one job

REQUEST = ("Make a new Excel sheet with monthly sales for 2026, made-up but realistic. Add a total row and a line "
           "chart. Put the chart to the right of the data, make the line orange, and title it 'Sales 2026' in the "
           "centre.")
STYLE = {"move_to": "right", "color": "orange", "title": "Sales 2026", "title_position": "center"}


def _lines():
    from tests.test_receipt_undo import _do

    return [_do("office.excel_new", values=VALUES, header=True), _do("office.excel_total_row"),
            _do("office.excel_chart", type="line"), _do("office.excel_chart_update", **STYLE)]


def test_the_whole_request_is_one_job_with_the_total_row_out_of_the_chart(com, tmp_path, monkeypatch):
    """Fake Excel: the real skills, except the chart's styling (a stand-in: the fake chart has no line colors or
    title places; office.excel_chart_update has its own tests)."""
    from tests.test_receipt_undo import _brain, _job

    load_all()
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "_voxling"))
    styled = []

    async def style(args, ctx):
        styled.append(dict(args))
        return SkillResult(True, "Changed Chart 1.", {"chart": "Chart 1"}, verified=True, seen="Chart 1 changed")

    registry = {n: REGISTRY[n] for n in ("office.excel_new", "office.excel_total_row", "office.excel_chart")}
    registry["office.excel_chart_update"] = FunctionSkill("office.excel_chart_update", "x",
                                                          {"type": "object", "additionalProperties": True}, style,
                                                          describe_fn=lambda a: "Change Chart 1")
    home = tmp_path / "profile"
    (home / "Documents").mkdir(parents=True)
    b = _brain(registry, home)
    out = _job(b, _lines(), request=REQUEST)
    assert out.state == "done", out.summary
    changed = out.receipt["changed"]
    assert len(changed) == 4 and out.receipt["not_done"] == [], json.dumps(out.receipt)
    # The fake chart has no ChartObjects to read back, so only the chart's making is unconfirmed here (the real
    # Excel test below checks all four).
    assert [c["checked"] for c in changed] == [True, True, False, True], changed
    assert changed[1]["text"].startswith("Add a total row")
    ws = com.running[office.EXCEL].ActiveWorkbook.ActiveSheet
    assert ws.grid[(14, 1)] == "Total" and ws.formulas["B14"] == "=SUM(B2:B13)"
    assert ws.charts[0].Chart.source == "A1:B13" and ws.charts[0].Chart.ChartType == office.CHART_TYPES["line"]
    assert styled == [STYLE]


# --------------------------------------------------------------------------- real Excel (a hidden instance of its own)


@pytest.fixture
def private_com():
    layer = office.RealCom(private=True)
    previous = office.use_com_layer(layer)
    yield layer
    layer.shutdown()
    office.use_com_layer(previous)
    for pid in layer.pids:
        assert _gone(pid), "a private Office instance was left running"


def _series(layer) -> tuple[str, int]:
    def read():
        chart = layer.active(office.EXCEL).ActiveSheet.ChartObjects(1).Chart
        series = chart.SeriesCollection(1)
        return str(series.Formula), int(series.Points().Count)

    return layer.call(read, 30)


@pytest.mark.skipif(not _installed("Excel.Application"), reason="real Office: Excel is not installed")
def test_real_excel_the_whole_request_in_one_job(private_com, tmp_path, monkeypatch):
    from tests.test_receipt_undo import _brain, _job

    load_all()
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "_voxling"))
    home = tmp_path / "profile"
    (home / "Documents").mkdir(parents=True)
    names = ("office.excel_new", "office.excel_total_row", "office.excel_chart", "office.excel_chart_update")
    b = _brain({n: REGISTRY[n] for n in names}, home)
    out = _job(b, _lines(), request=REQUEST)
    assert out.state == "done", out.summary
    changed = out.receipt["changed"]
    assert len(changed) == 4 and all(c["checked"] for c in changed) and out.receipt["not_done"] == [], changed

    def cells():
        ws = private_com.active(office.EXCEL).ActiveSheet
        return (office._as_2d(ws.Range("A14:B14").Value2)[0], str(ws.Range("B14").Formula),
                bool(ws.Range("A14").Font.Bold))

    assert private_com.call(cells, 30) == (("Total", float(sum(SALES))), "=SUM(B2:B13)", True)
    formula, points = _series(private_com)
    assert points == 12 and "$B$2:$B$13" in formula  # the total is not a thirteenth month

    def chart():
        obj = private_com.active(office.EXCEL).ActiveSheet.ChartObjects(1)
        c = obj.Chart
        return (int(obj.TopLeftCell.Column), str(c.ChartTitle.Text), int(c.ChartType),
                int(c.SeriesCollection(1).Format.Line.ForeColor.RGB))

    left_col, title, kind, color = private_com.call(chart, 30)
    assert left_col >= 3 and title == "Sales 2026" and kind == office.CHART_TYPES["line"]
    r, g, bl = color & 0xFF, (color >> 8) & 0xFF, color >> 16
    assert r > 200 and 80 < g < 200 and bl < 80, hex(color)  # orange


@pytest.mark.skipif(not _installed("Excel.Application"), reason="real Office: Excel is not installed")
def test_real_excel_total_row_after_the_chart_and_in_a_table(private_com, ctx):
    """The user's order (the chart first, then the total row): the chart keeps its twelve months. In a table,
    the table's own totals row is used and read back."""
    assert run("office.excel_new", ctx, values=VALUES).ok
    assert run("office.excel_chart", ctx, type="line").ok
    r = run("office.excel_total_row", ctx)
    assert r.ok and r.verified is True and r.data["total_row"] == "A14:B14", (r.summary, r.seen)
    assert _series(private_com)[1] == 12

    assert run("office.excel_new", ctx, values=VALUES).ok
    assert run("office.excel_table", ctx, name="Sales").ok
    r = run("office.excel_total_row", ctx, function="average", label="Average")
    assert r.ok and r.verified is True and r.data["table"] == "Sales", (r.summary, r.seen)

    def totals():
        ws = private_com.active(office.EXCEL).ActiveSheet
        t = ws.ListObjects.Item(1)
        return bool(t.ShowTotals), office._as_2d(ws.Range("A14:B14").Value2)[0], str(ws.Range("B14").Formula)

    shown, row, formula = private_com.call(totals, 30)
    assert shown and row == ("Average", sum(SALES) / 12) and "SUBTOTAL(101" in formula
    r = run("office.excel_chart", ctx, type="line")
    assert r.ok and r.data["range"] == "A1:B13"

