"""Several charts on one sheet: made, then moved and separated, never one on top of another.

The user's case (20 Dec): "make two charts, then move them to the right and separate them so they don't overlap".
Both charts went right of the data, one on top of the other; for the move the model called office.excel_chart
twice more, which put two more charts on the same spot, and said done. Then it stopped answering Voxling's
reminders, and the user heard nothing.

The fake Excel here has real geometry: a cell is 48 x 15 points (as ``FakeRange``), every chart object has a
place and a size, every chart its series (tests/test_separate_charts.py), and Excel's read-back is what the
objects hold. A real hidden Excel test, on a private
instance (never the user's), is at the end.
"""
from __future__ import annotations

import asyncio
import re
import time
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_skills_office import (Collection, FakeExcel, FakeRange, FakeSheet, _installed, com, ctx,  # noqa: F401
                                      private_com, run)
from voxling.skills import office
from voxling.skills.runner import DraftTracker, SkillRunner


_LINE_PLACES = {office._DATA_LABEL_POSITIONS[k] for k in ("center", "above", "below", "left", "right")}
_BAR_PLACES = {office._DATA_LABEL_POSITIONS[k] for k in ("center", "inside_end", "inside_base", "outside_end")}


class FakeLabels:
    def __init__(self, series: "FakeSeries") -> None:
        self.__dict__["series"], self.__dict__["_pos"] = series, None

    @property
    def Position(self):  # noqa: N802 - Excel's name
        return self._pos

    @Position.setter
    def Position(self, code: int) -> None:  # noqa: N802
        kind = self.series.chart.ChartType
        allowed = _LINE_PLACES if kind in (4, 65) else _BAR_PLACES if kind in (51, 57) else None
        if allowed is not None and code not in allowed:
            raise RuntimeError("Excel: that label position is not for this chart type")
        self.__dict__["_pos"] = code


class FakeSeries:
    def __init__(self, chart: "GeoChart", name: str = "") -> None:
        self.chart, self._name, self.values, self.xvalues = chart, name, "", ""
        self.HasDataLabels = False
        self._labels = FakeLabels(self)

    @property
    def Name(self) -> str:  # noqa: N802
        m = re.fullmatch(r"='?((?:[^'!]|'')+)'?!\$([A-Z]+)\$(\d+)", self._name)
        if m:  # a header cell: its text, as Excel shows it
            return str(self.chart.sheet.grid.get((int(m.group(3)), office.col_number(m.group(2)))) or "")
        return self._name or f"Series{self.chart.series.index(self) + 1}"

    @Name.setter
    def Name(self, value: str) -> None:  # noqa: N802
        self._name = value

    @property
    def Values(self):  # noqa: N802
        return self.values

    @Values.setter
    def Values(self, rng: FakeRange) -> None:  # noqa: N802
        self.values = rng.address

    @property
    def XValues(self):  # noqa: N802
        return self.xvalues

    @XValues.setter
    def XValues(self, rng: FakeRange) -> None:  # noqa: N802
        self.xvalues = rng.address

    @property
    def Formula(self) -> str:  # noqa: N802
        def ref(cells: str) -> str:
            if not cells:
                return ""
            return "Sheet1!" + ":".join(f"${a}${b}" for a, b in re.findall(r"([A-Z]+)(\d+)", cells))
        name = self._name.lstrip("=") if self._name.startswith("=") else f'"{self.Name}"'
        return f"=SERIES({name},{ref(self.xvalues)},{ref(self.values)},{self.chart.series.index(self) + 1})"

    @Formula.setter
    def Formula(self, text: str) -> None:  # noqa: N802 - Excel parses it into the series' parts
        if len(self.chart.series) == 1 and self.chart.emptied:
            return  # like Excel: a chart once left with no series takes none (see office._add_series)
        name, cats, values, _order = office._series_formula_parts(text)
        self._name = "=" + name if name else ""
        self.xvalues, self.values = office._cells_of(cats), office._cells_of(values)

    def DataLabels(self) -> FakeLabels:  # noqa: N802
        return self._labels

    def Delete(self) -> None:  # noqa: N802
        self.chart.series.remove(self)
        self.chart.emptied = self.chart.emptied or not self.chart.series


class GeoChart:
    """An Excel chart with series: each has a name (a header cell's text), values and categories, and the =SERIES
    formula Excel would show."""

    def __init__(self, parent: "GeoChartObject", title: str = "") -> None:
        self.Parent, self.source, self.ChartType = parent, None, 51
        self.HasTitle = bool(title)
        self.ChartTitle = SimpleNamespace(Text=title)
        self.sheet = parent.sheet
        self.series: list[FakeSeries] = [FakeSeries(self)]  # Excel fills a new chart from what is selected
        self.emptied = False

    def SeriesCollection(self) -> Collection:  # noqa: N802
        chart = self

        class Series(Collection):
            def NewSeries(self) -> FakeSeries:  # noqa: N802
                part = FakeSeries(chart)
                chart.series.append(part)
                return part

        return Series(self.series)

    def SetSourceData(self, rng: FakeRange) -> None:  # noqa: N802 - Excel's own guess: a series per column after A
        self.source = rng.address
        self.series = []
        for col in range(rng.c + 1, rng.c + rng.nc):
            part = FakeSeries(self, f"='Sheet1'!${office.col_letters(col)}${rng.r}")
            part.values = office.range_address(rng.r + 1, col, rng.nr - 1, 1)
            part.xvalues = office.range_address(rng.r + 1, rng.c, rng.nr - 1, 1)
            self.series.append(part)


class GeoChartObject:
    """An Excel ChartObject: its place and size in points, and the chart inside."""

    def __init__(self, sheet: "GeoSheet", name: str, left: float, top: float, width: float = 480.0,
                 height: float = 288.0, title: str = "") -> None:
        self.sheet, self.Name = sheet, name
        self.Left, self.Top, self.Width, self.Height = left, top, width, height
        self.Chart = GeoChart(self, title)

    def _cell(self, x: float, y: float) -> FakeRange:
        cell = FakeRange(self.sheet, int(max(0.0, y) // 15) + 1, int(max(0.0, x) // 48) + 1, 1, 1)
        cell.Address = cell.address
        return cell

    @property
    def TopLeftCell(self) -> FakeRange:  # noqa: N802 - Excel's name
        return self._cell(self.Left, self.Top)

    @property
    def BottomRightCell(self) -> FakeRange:  # noqa: N802
        return self._cell(self.Left + self.Width - 1, self.Top + self.Height - 1)

    @property
    def box(self) -> tuple[float, float, float, float]:
        return self.Left, self.Top, self.Width, self.Height


class GeoSheet(FakeSheet):
    def __init__(self, book, name: str) -> None:
        super().__init__(book, name)
        self.objects: list[GeoChartObject] = []

    def ChartObjects(self) -> Collection:  # noqa: N802
        return Collection(self.objects)

    def add(self, left: float, top: float, **kw: Any) -> GeoChartObject:
        obj = GeoChartObject(self, f"Chart {len(self.objects) + 1}", left, top, **kw)
        self.objects.append(obj)
        return obj

    @property
    def Shapes(self):  # noqa: N802
        sheet = self

        def add_chart(style, kind, left, top, width, height):
            obj = sheet.add(left, top, width=width, height=height)
            obj.Chart.ChartType = kind
            return SimpleNamespace(Chart=obj.Chart)

        return SimpleNamespace(AddChart2=add_chart)


def _sheet(com, rows: int = 5) -> GeoSheet:
    """Month | Sales | Costs in A1:C<rows>: the data's right edge is at 144 points, its bottom at 15 * rows."""
    app = FakeExcel()
    book = app.add_book("Sales.xlsx")
    ws = GeoSheet(book, "Sheet1")
    book.sheets[0] = ws
    book.ActiveSheet = ws
    ws.set(1, 1, "Month"), ws.set(1, 2, "Sales"), ws.set(1, 3, "Costs")
    for r in range(2, rows + 1):
        ws.set(r, 1, f"M{r}"), ws.set(r, 2, r * 3), ws.set(r, 3, r * 2)
    com.running[office.EXCEL] = app
    return ws


def _no_overlap(objs: list[GeoChartObject]) -> bool:
    return not any(office._overlap(a.box, b.box) for i, a in enumerate(objs) for b in objs[i + 1:])


DATA_BOX = (0.0, 0.0, 144.0, 75.0)  # A1:C5


# --------------------------------------------------------------------------- arranging, read back


def test_two_overlapping_charts_go_right_of_the_data_one_under_another(com, ctx):
    ws = _sheet(com)
    a, b = ws.add(159.0, 0.0), ws.add(170.0, 10.0)  # the user's two charts, one on top of the other
    r = run("office.excel_charts_arrange", ctx)
    assert r.ok and r.verified is True, r.summary
    assert a.box == (159.0, 0.0, 480.0, 288.0)  # right of the data (144) and a 15-point gap
    assert b.box == (159.0, 303.0, 480.0, 288.0)  # under it, 15 points apart, the same size
    assert _no_overlap(ws.objects) and not office._overlap(a.box, DATA_BOX) and not office._overlap(b.box, DATA_BOX)
    assert "Arranged 2 charts on Sheet1 one under another, right of the data, 15 points apart" in r.summary
    assert "no chart overlaps another or the data" in r.summary and "no chart overlaps" in r.seen
    assert [c["chart"] for c in r.data["charts"]] == ["Chart 1", "Chart 2"]
    assert r.data["charts"][1]["top"] == 303.0 and r.data["charts"][1]["cells"].startswith("D21:")
    assert r.data["before"]["Chart 2"] == (170.0, 10.0, 480.0, 288.0)


def test_three_charts_next_to_each_other_right_of_the_data(com, ctx):
    ws = _sheet(com)
    for _ in range(3):
        ws.add(200.0, 30.0, width=400.0, height=250.0)
    ws.objects[1].Width, ws.objects[1].Height = 300.0, 200.0  # one size for all: the first chart's
    args = office._normalize_arrange({"place": "next to each other to the right", "spacing": 20})
    assert args == {"place": "to the right", "layout": "row", "gap": 20}
    r = run("office.excel_charts_arrange", ctx, **args)
    assert r.ok and r.verified is True, r.summary
    assert [o.box for o in ws.objects] == [(164.0, 0.0, 400.0, 250.0), (584.0, 0.0, 400.0, 250.0),
                                           (1004.0, 0.0, 400.0, 250.0)]
    assert "side by side, right of the data, 20 points apart" in r.summary


def test_charts_below_the_table_side_by_side(com, ctx):
    ws = _sheet(com, rows=8)
    ws.add(500.0, 0.0), ws.add(500.0, 100.0)
    args = office._normalize_arrange({"move_to": "below the table"})
    r = run("office.excel_charts_arrange", ctx, **args)
    assert r.ok and r.verified is True, r.summary
    assert [o.box[:2] for o in ws.objects] == [(0.0, 135.0), (495.0, 135.0)]  # under row 8, a gap below it
    assert "side by side, below the data" in r.summary


def test_named_charts_a_size_and_a_cell(com, ctx):
    ws = _sheet(com)
    ws.add(159.0, 0.0, title="Sales"), ws.add(159.0, 0.0, title="Costs")
    r = run("office.excel_charts_arrange", ctx, charts=["Costs", "Sales"], place="H2", layout="row", size="small")
    assert r.ok and r.verified is True, r.summary
    costs, sales = ws.objects[1], ws.objects[0]
    assert costs.box == (336.0, 15.0, 360.0, 216.0) and sales.box == (711.0, 15.0, 360.0, 216.0)
    assert "side by side from H2" in r.summary


def test_a_move_in_a_direction_moves_the_group_from_where_it_is(com, ctx):
    ws = _sheet(com)
    ws.add(240.0, 30.0), ws.add(250.0, 40.0)  # top-left cell F3
    r = run("office.excel_charts_arrange", ctx, place="right 2")
    assert r.ok and r.verified is True, r.summary
    assert ws.objects[0].box[:2] == (336.0, 30.0) and ws.objects[1].box[:2] == (336.0, 333.0)  # from H3
    assert office.arrange_place("to the right") == ("right", None)
    assert office.arrange_place("below the table") == ("below", None)
    assert office.arrange_place("down 4") == ("shift", (4, 0))
    assert office.arrange_place("$J$4") == ("cell", "J4")


def test_a_chart_put_on_the_data_or_left_on_another_is_not_done(com, ctx):
    ws = _sheet(com)
    ws.add(159.0, 0.0), ws.add(159.0, 0.0)
    r = run("office.excel_charts_arrange", ctx, place="A1")  # the charts would cover the data
    assert not r.ok and r.verified is False
    assert "Chart 1 covers the data" in r.summary and "Tell the user it is not done" in r.summary
    # a chart left out of the arrangement still counts: the arranged one must not land on it
    ws2 = _sheet(com)
    ws2.add(159.0, 0.0), ws2.add(900.0, 0.0), ws2.add(159.0, 0.0)  # Chart 3 sits where Chart 1 will go
    r = run("office.excel_charts_arrange", ctx, charts=["Chart 1", "Chart 2"])
    assert not r.ok and "Chart 1 and Chart 3 overlap" in r.summary


def test_a_chart_excel_will_not_move_is_read_back_as_not_done(com, ctx, monkeypatch):
    ws = _sheet(com)
    ws.add(159.0, 0.0), ws.add(159.0, 0.0)
    real = GeoChartObject.__setattr__

    def stubborn(self, name, value):  # Excel takes the call but keeps the second chart where it is
        if name == "Top" and getattr(self, "Name", "") == "Chart 2" and hasattr(self, "Top"):
            return
        real(self, name, value)

    monkeypatch.setattr(GeoChartObject, "__setattr__", stubborn)
    r = run("office.excel_charts_arrange", ctx)
    assert not r.ok and r.verified is False
    assert "Chart 2 is not where it was put" in r.summary and "Chart 1 and Chart 2 overlap" in r.summary


def test_a_layout_that_is_not_a_row_or_a_column_is_refused():
    with pytest.raises(office.OfficeError, match="in a row"):
        office.arrange_layout("diagonal")
    assert office._normalize_arrange({"arrangement": "diagonal"}) == {"layout": "diagonal"}  # the schema says why


@pytest.mark.parametrize("args, says", [
    ({"gap": 900}, "from 0 to 300 points"),
    ({"place": "somewhere nice"}, "cell such as H2"),
    ({"size": "large", "width": 500}, "not both"),
])
def test_an_arrangement_that_cannot_be_is_refused_before_excel(com, ctx, args, says):
    _sheet(com)
    r = run("office.excel_charts_arrange", ctx, **args)
    assert not r.ok and says in r.summary


def test_a_new_chart_goes_under_the_chart_already_there(com, ctx):
    ws = _sheet(com)
    assert run("office.excel_chart", ctx, type="column").ok
    r = run("office.excel_chart", ctx, type="pie")
    assert r.ok and "It went under Chart 1, so the charts don't overlap." in r.summary
    assert ws.objects[1].Top == ws.objects[0].Top + ws.objects[0].Height + office.ARRANGE_GAP
    assert _no_overlap(ws.objects)


# --------------------------------------------------------------------------- the runner: change, never duplicate


@pytest.fixture
def runner(tmp_path, monkeypatch):
    from voxling.core.config import Settings

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "voxling"))
    return SkillRunner(Settings())


def call(runner: SkillRunner, name: str, **args: Any) -> dict:
    return asyncio.run(runner.call(name, args, mode="background"))


def test_the_users_case_two_charts_then_move_and_separate_them(com, runner, caplog):
    ws = _sheet(com)
    runner.drafts = DraftTracker("Make two charts of this data")
    assert call(runner, "office.excel_chart", type="column")["ok"]
    assert call(runner, "office.excel_chart", type="pie")["ok"]
    assert len(ws.objects) == 2
    runner.drafts = DraftTracker("Now move them to the right and separate them so they don't overlap")
    with caplog.at_level("INFO", logger="voxling.skills.runner"):
        out = call(runner, "office.excel_chart", type="column", move_to="right")
        again = call(runner, "office.excel_chart", type="pie", move_to="right")
    assert len(ws.objects) == 2, "no third chart"
    assert out["skill"] == "office.excel_charts_arrange" and out["ok"] and out["verified"] is True, out
    assert again["ok"] and again["verified"] is True  # the same arrangement again: still verified
    assert "arranged the charts already on the sheet instead of adding more" in out["summary"]
    assert _no_overlap(ws.objects) and not any(office._overlap(o.box, DATA_BOX) for o in ws.objects)
    assert "arranging the charts instead of adding another" in caplog.text
    assert "separate" not in caplog.text  # the log never holds what the user asked


def test_a_second_chart_call_for_the_same_data_becomes_an_update(com, runner):
    ws = _sheet(com)
    runner.drafts = DraftTracker("Make a chart of the sales")
    assert call(runner, "office.excel_chart", type="column")["ok"]
    out = call(runner, "office.excel_chart", type="bar", title="Sales")  # the same request again: a retry
    assert out["skill"] == "office.excel_chart_update" and out["ok"], out
    assert len(ws.objects) == 1 and ws.objects[0].Chart.ChartType == office.CHART_TYPES["bar"]
    assert "instead of adding another" in out["summary"]
    runner.drafts = DraftTracker("Make it orange and move it down")
    out = call(runner, "office.excel_chart", move_to="down")
    assert out["skill"] == "office.excel_chart_update" and len(ws.objects) == 1
    assert ws.objects[0].Top == 75.0  # five rows down from the top
    out = call(runner, "office.excel_chart")  # nothing to change: no second chart, and it says why
    assert not out["ok"] and "already made in this conversation" in out["summary"] and len(ws.objects) == 1


def test_another_chart_asked_for_is_made(com, runner):
    ws = _sheet(com)
    runner.drafts = DraftTracker("Make a chart")
    assert call(runner, "office.excel_chart", type="column")["ok"]
    runner.drafts = DraftTracker("Add another chart of the same data as a pie")
    out = call(runner, "office.excel_chart", type="pie")
    assert out["skill"] == "office.excel_chart" and len(ws.objects) == 2 and _no_overlap(ws.objects)
    runner.drafts = DraftTracker("What is the weather")  # says nothing about the charts: as asked
    out = call(runner, "office.excel_chart", type="line")
    assert out["skill"] == "office.excel_chart" and len(ws.objects) == 3


def test_a_chart_the_user_deleted_is_made_again(com, runner):
    ws = _sheet(com)
    runner.drafts = DraftTracker("Make a chart")
    assert call(runner, "office.excel_chart", type="column")["ok"]
    ws.objects.clear()
    runner.drafts = DraftTracker("Move it to H2")
    out = call(runner, "office.excel_chart", move_to="H2")
    assert out["skill"] == "office.excel_chart" and out["ok"] and len(ws.objects) == 1
    assert ws.objects[0].box[:2] == (336.0, 15.0)


@pytest.mark.parametrize("text, n", [
    ("make two charts of the data", 2), ("make a pie and a line chart", 2), ("add another chart", 1),
    ("make a chart", 1), ("create 3 charts", 3), ("make it a pie chart", 0), ("make the chart orange", 0),
    ("make both charts orange", 0), ("move them to the right and separate them", 0), ("اعمل رسمين", 2),
])
def test_how_many_charts_a_request_asks_for(text, n):
    from voxling.skills.runner import _charts_asked

    assert _charts_asked(text.casefold()) == n


def test_the_arrange_skill_is_in_the_catalogue_within_its_budget():
    from voxling.skills.runner import CATALOGUE_BUDGET, catalogue
    from voxling.skills.base import load_all

    registry = load_all()
    text = catalogue(registry)
    assert "office.excel_charts_arrange" in text and len(text.encode()) <= CATALOGUE_BUDGET
    # the budget grew by the new line alone: without it, at the budget less its line, every other line is as it was
    line = next(l for l in text.splitlines() if l.startswith("office.excel_charts_arrange"))
    without = catalogue({k: v for k, v in registry.items() if k != "office.excel_charts_arrange"},
                        budget=CATALOGUE_BUDGET - len(line.encode()) - 1)
    assert [l for l in text.splitlines() if not l.startswith("office.excel_charts_arrange")] == without.splitlines()


# --------------------------------------------------------------------------- a real hidden Excel


@pytest.mark.skipif(not _installed("Excel.Application"), reason="real Office: Excel is not installed")
def test_real_excel_two_overlapping_charts_are_arranged_and_read_back(private_com, ctx):
    """On a private hidden Excel (never the user's): two charts on top of each other, then arranged. The geometry
    is read straight from Excel, not from the skill's report."""
    values = [["Month", "Sales", "Costs"], ["Jan", 10, 7], ["Feb", 14, 8], ["Mar", 12, 9], ["Apr", 18, 11]]
    assert run("office.excel_new", ctx, values=values, header=True).ok
    assert run("office.excel_chart", ctx, type="column", title="Sales").ok
    assert run("office.excel_chart", ctx, type="pie", title="Share", move_to="D1").ok  # right on top of Chart 1
    excel = private_com._owned[office.EXCEL]

    def boxes():
        objs = excel.ActiveWorkbook.ActiveSheet.ChartObjects()
        return [(float(objs.Item(i).Left), float(objs.Item(i).Top), float(objs.Item(i).Width),
                 float(objs.Item(i).Height)) for i in range(1, int(objs.Count) + 1)]

    def data_box():
        ws = excel.ActiveWorkbook.ActiveSheet
        return 0.0, 0.0, float(ws.Range("D1").Left), float(ws.Range("A6").Top)

    first = private_com.call(boxes, 10)
    assert len(first) == 2 and office._overlap(first[0], first[1]), first
    t0 = time.perf_counter()
    r = run("office.excel_charts_arrange", ctx)
    took = time.perf_counter() - t0
    assert r.ok and r.verified is True, r.summary
    now, cells = private_com.call(boxes, 10), private_com.call(data_box, 10)
    assert not office._overlap(now[0], now[1]) and not any(office._overlap(b, cells) for b in now), (now, cells)
    assert abs(now[1][1] - (now[0][1] + now[0][3] + office.ARRANGE_GAP)) <= 1.5  # under it, one gap apart
    assert abs(now[0][2] - now[1][2]) <= 1 and abs(now[0][3] - now[1][3]) <= 1  # one size
    r = run("office.excel_charts_arrange", ctx, layout="row", place="below")
    assert r.ok and r.verified is True, r.summary
    now = private_com.call(boxes, 10)
    assert abs(now[0][1] - now[1][1]) <= 1.5 and now[1][0] >= now[0][0] + now[0][2]  # side by side
    assert min(b[1] for b in now) >= cells[3]  # below the data
    print(f"\n[real Excel] two charts arranged and read back in {took * 1000:.0f} ms: {now}")

    def right_to_left(on):
        excel.ActiveWorkbook.ActiveSheet.DisplayRightToLeft = on

    private_com.call(lambda: right_to_left(True), 10)  # column A on the right: the charts go beyond the data
    try:
        r = run("office.excel_charts_arrange", ctx, layout="row", place="right")
        assert r.ok and r.verified is True, r.summary
        r = run("office.excel_charts_arrange", ctx, place="A1")  # on the data: read back as not done
        assert not r.ok and "covers the data" in r.summary
    finally:
        private_com.call(lambda: right_to_left(False), 10)
