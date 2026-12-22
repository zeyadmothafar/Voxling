"""A chart per series, named by its header, and every chart read back for what it holds.

The user's case (21 Dec): "make a chart for debts and a chart for assets" on Month | Debt ($M) | Assets ($M).
office.excel_chart was called with A1:C61, which made one chart of both columns, and then a Debts-only one; two
retries with "A1:A61,C1:C61" (the runner's own hint) failed before Excel was touched, a later
office.excel_chart_update had data_label_position "not one of the options", and Live said done.

The fake Excel (tests/test_excel_charts_arrange.py) has charts with real series: each has a name (a header cell's
text), values and categories, and its =SERIES formula is what Excel would show. A real hidden Excel test, on a private instance (never the
user's), is at the end.
"""
from __future__ import annotations

import asyncio
import copy
import re
import time
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_excel_charts_arrange import GeoChartObject, GeoSheet, _no_overlap
from tests.test_skills_office import FakeExcel, _installed, com, ctx, private_com, run  # noqa: F401
from voxling.skills import office
from voxling.skills.runner import DraftTracker, SkillRunner, _charts_asked

def _book(com, rows: int = 7) -> GeoSheet:
    """The user's sheet: Month | Debt ($M) | Assets ($M), a row a month."""
    app = FakeExcel()
    book = app.add_book("Book1")
    ws = GeoSheet(book, "Sheet1")
    book.sheets[0] = ws
    book.ActiveSheet = ws
    ws.set(1, 1, "Month"), ws.set(1, 2, "Debt ($M)"), ws.set(1, 3, "Assets ($M)")
    for r in range(2, rows + 1):
        ws.set(r, 1, f"2021-{r - 1:02d}"), ws.set(r, 2, 150 + r), ws.set(r, 3, 300 + 2 * r)
    com.running[office.EXCEL] = app
    return ws


def _held(obj: GeoChartObject) -> list[str]:
    return [s.Name for s in obj.Chart.series]


# --------------------------------------------------------------------------- series by name, one chart each


def test_a_chart_for_debts_and_a_chart_for_assets_separately(com, ctx):
    ws = _book(com)
    r = run("office.excel_chart", ctx, type="line", series=["Debts", "Assets"], separate=True)
    assert r.ok and r.verified is True, r.summary
    assert [_held(o) for o in ws.objects] == [["Debt ($M)"], ["Assets ($M)"]]
    assert [o.Chart.ChartTitle.Text for o in ws.objects] == ["Debt ($M)", "Assets ($M)"]
    assert [s.xvalues for o in ws.objects for s in o.Chart.series] == ["A2:A7", "A2:A7"]  # months label both
    assert [s.values for o in ws.objects for s in o.Chart.series] == ["B2:B7", "C2:C7"]
    assert r.summary.startswith("Made 2 line charts on Sheet1, one per series: Chart 1 'Debt ($M)': series Debt "
                                "($M); Chart 2 'Assets ($M)': series Assets ($M).")
    assert "Labels: Month." in r.summary and "Placed side by side" in r.summary
    assert "Chart 1 'Debt ($M)': series Debt ($M); Chart 2 'Assets ($M)': series Assets ($M)" in r.seen
    # side by side right of the data, level, a gap apart, never on each other
    a, b = ws.objects
    assert a.Top == b.Top == 0.0 and a.Left == 159.0 and b.Left == a.Left + a.Width + office.ARRANGE_GAP
    assert _no_overlap(ws.objects)
    assert [c["series"][0]["values"] for c in r.data["charts"]] == ["B2:B7", "C2:C7"]
    assert r.data["series"] == ["Debt ($M)", "Assets ($M)"] and r.data["separate"] is True


def test_one_chart_of_one_named_series_is_titled_with_it(com, ctx):
    ws = _book(com)
    r = run("office.excel_chart", ctx, series=["assets"])
    assert r.ok and r.verified is True, r.summary
    assert _held(ws.objects[0]) == ["Assets ($M)"] and ws.objects[0].Chart.ChartTitle.Text == "Assets ($M)"
    assert r.summary.startswith("Added a column chart on Sheet1: Chart 1 'Assets ($M)': series Assets ($M).")
    r = run("office.excel_chart", ctx, series=["Debt ($M)", "Assets ($M)"], title="Both")  # one chart of both
    assert r.ok and _held(ws.objects[1]) == ["Debt ($M)", "Assets ($M)"] and ws.objects[1].Chart.ChartTitle.Text == "Both"
    assert _no_overlap(ws.objects), "the second goes under the first"


def test_separate_with_no_series_makes_one_chart_per_column_of_the_data(com, ctx):
    ws = _book(com)
    r = run("office.excel_chart", ctx, separate=True)
    assert r.ok and [_held(o) for o in ws.objects] == [["Debt ($M)"], ["Assets ($M)"]], r.summary


def test_new_separate_charts_go_under_a_chart_already_there(com, ctx):
    ws = _book(com)
    old = ws.add(159.0, 0.0)
    r = run("office.excel_chart", ctx, series=["Debts", "Assets"], separate=True)
    assert r.ok and r.verified is True, r.summary
    new = ws.objects[1:]
    assert new[0].Top == new[1].Top == old.Top + old.Height + office.ARRANGE_GAP
    assert _no_overlap(ws.objects) and "They went under Chart 1" in r.summary


def test_a_series_that_is_not_a_header_is_refused_with_the_headers(com, ctx):
    _book(com)
    r = run("office.excel_chart", ctx, series=["Revenue"])
    assert not r.ok and "No column is called Revenue. The columns are: Month, Debt ($M), Assets ($M)." in r.summary


@pytest.mark.parametrize("want, col", [("Debts", 2), ("debt", 2), ("Debt ($M)", 2), ("ASSETS", 3), ("assets ($m)", 3),
                                       ("C", 3), ("Month", 1), ("months", 1)])
def test_a_header_is_found_by_its_words(want, col):
    headers = [(1, "Month"), (2, "Debt ($M)"), (3, "Assets ($M)")]
    assert office.header_column(want, headers) == col


def test_two_headers_with_the_same_words_are_asked_about():
    with pytest.raises(office.OfficeError, match="More than one column could be sales"):
        office.header_column("sales", [(1, "Month"), (2, "Sales 2024"), (3, "Sales 2025")])


# --------------------------------------------------------------------------- what the chart holds, read back


def test_a_range_chart_says_what_it_really_holds(com, ctx):
    ws = _book(com)
    r = run("office.excel_chart", ctx, type="line", range="A1:C7")  # the user's first chart: both columns
    assert r.ok
    assert r.summary.startswith("Added a line chart of A1:C7 on Sheet1: Chart 1 (no title): series Debt ($M), "
                                "Assets ($M).")
    assert r.data["series"] == ["Debt ($M)", "Assets ($M)"] and "series Debt ($M), Assets ($M)" in r.seen
    r = run("office.excel_chart_update", ctx, chart="Chart 1", title="Assets")  # retitled, still both
    assert r.ok and r.summary.startswith("Changed Chart 1 (Assets; series Debt ($M), Assets ($M)) on Sheet1: title")
    assert r.data["series"] == ["Debt ($M)", "Assets ($M)"] and "series Debt ($M), Assets ($M)" in r.seen
    assert len(ws.objects) == 1


def test_a_chart_that_does_not_hold_what_was_asked_is_not_verified(com, ctx, monkeypatch):
    ws = _book(com)
    real = office._add_series

    def both(ws_, chart, spec, cols):  # Excel kept a series the call did not ask for
        real(ws_, chart, spec, [2, 3])
    monkeypatch.setattr(office, "_add_series", both)
    r = run("office.excel_chart", ctx, series=["Assets"])
    assert r.ok and r.verified is None, r.summary
    assert "Chart 1 holds Debt ($M), Assets ($M), not Assets ($M)" in r.summary
    assert "not as asked" in r.seen and len(ws.objects) == 1


@pytest.mark.parametrize("formula, cats, values", [
    ("=SERIES(Sheet1!$C$1,Sheet1!$A$2:$A$61,Sheet1!$C$2:$C$61,1)", "A2:A61", "C2:C61"),
    ("=SERIES('My data'!$C$1,'My data'!$A$2:$A$61,'My data'!$C$2:$C$61,2)", "A2:A61", "C2:C61"),
    ("=SERIES(\"Assets, total\",,Sheet1!$C$2:$C$5,1)", "", "C2:C5"),
    ("=SERIES(,(Sheet1!$A$2:$A$3,Sheet1!$A$5:$A$6),(Sheet1!$C$2:$C$3,Sheet1!$C$5:$C$6),1)", "A2:A3,A5:A6",
     "C2:C3,C5:C6"),
])
def test_a_series_formula_is_read_for_its_cells(formula, cats, values):
    parts = office._series_formula_parts(formula)
    assert office._cells_of(parts[1]) == cats and office._cells_of(parts[2]) == values


# --------------------------------------------------------------------------- forgiving arguments


@pytest.mark.parametrize("text, sheet, areas", [
    ("A1:C61", None, [(1, 1, 61, 3)]),
    ("A1:A61,C1:C61", None, [(1, 1, 61, 1), (1, 3, 61, 1)]),  # the user's failed retries
    ("A1:A61, C1:C61", None, [(1, 1, 61, 1), (1, 3, 61, 1)]),
    ("A1:A61;C1:C61", None, [(1, 1, 61, 1), (1, 3, 61, 1)]),
    ("A1:A61 and C1:C61", None, [(1, 1, 61, 1), (1, 3, 61, 1)]),
    ("Sheet1!A1:C61", "Sheet1", [(1, 1, 61, 3)]),
    ("Sheet1!$A$1:$A$61,Sheet1!$C$1:$C$61", "Sheet1", [(1, 1, 61, 1), (1, 3, 61, 1)]),
    ("'My data'!A1:B5", "My data", [(1, 1, 5, 2)]),
    ("A:A,C:C", None, [(0, 1, 0, 1), (0, 3, 0, 1)]),
    ("C:C", None, [(0, 3, 0, 1)]),
    ("$C$1:$C$61", None, [(1, 3, 61, 1)]),
])
def test_chart_cells_are_read_as_written(text, sheet, areas):
    assert office.chart_range(text) == (sheet, areas)


@pytest.mark.parametrize("text", ["Assets", "A1:", "Sheet1!A1:B2,Sheet2!C1:C2", "1:5", "A1:B2:C3"])
def test_cells_that_are_not_cells_are_refused_with_how_to_give_them(text):
    with pytest.raises(office.OfficeError) as err:
        office.chart_range(text)
    assert re.search(r"like A1:C61|one sheet", err.value.message)


@pytest.mark.parametrize("rng", ["A1:A7,C1:C7", "Sheet1!A1:A7,Sheet1!C1:C7", "A:A,C:C", "C1:C7", "C2:C7"])
def test_the_users_failed_ranges_now_make_the_assets_chart(com, ctx, rng):
    ws = _book(com)
    r = run("office.excel_chart", ctx, **office._normalize_chart({"type": "line", "range": rng}))
    assert r.ok and r.verified is True, r.summary
    assert _held(ws.objects[0]) == ["Assets ($M)"], r.summary
    assert ws.objects[0].Chart.series[0].xvalues == "A2:A7", r.summary  # the months label the points
    assert "Labels: Month." in r.summary


def test_the_arguments_models_send_are_mapped():
    n = office._normalize_chart
    assert n({"columns": ["Debts", "Assets"], "separate": "true"}) == {"series": ["Debts", "Assets"], "separate": True}
    assert n({"series": "Debts and Assets"}) == {"series": ["Debts", "Assets"]}
    assert n({"series_names": "Debts, Assets", "one_per_series": "yes"}) == {"series": ["Debts", "Assets"],
                                                                            "separate": True}
    assert n({"data_series": [{"name": "Debts"}, {"header": "Assets"}]}) == {"series": ["Debts", "Assets"]}
    assert n({"columns": 3}) == {"shift_columns": 3}  # a number of columns is still a move
    assert n({"data_range": ["A1:A5", "C1:C5"], "x_column": "Month"}) == {"range": "A1:A5,C1:C5", "category": "Month"}
    assert n({"type": "Line Chart"})["type"] == "line_chart"


def test_every_failure_says_how_to_call_it(com, ctx):
    _book(com)
    r = run("office.excel_chart", ctx, range="Debts")
    assert not r.ok and "name the columns in series" in r.summary
    r = run("office.excel_chart", ctx, range="Sheet1!A1:A7,Sheet2!C1:C7")
    assert not r.ok and "all on one sheet" in r.summary


# --------------------------------------------------------------------------- data labels, in the user's words


@pytest.mark.parametrize("said, place", [
    ("outside end", "outside_end"), ("OutsideEnd", "outside_end"), ("xlLabelPositionOutsideEnd", "outside_end"),
    ("outside", "outside_end"), ("at the end", "outside_end"), ("on top", "outside_end"), ("inside", "inside_end"),
    ("inside end", "inside_end"), ("Inside Base", "inside_base"), ("base", "inside_base"), ("centre", "center"),
    ("middle", "center"), ("centered", "center"), ("above", "above"), ("over", "above"),
    ("below", "below"), ("under the points", "below"), ("beneath", "below"), ("left", "left"), ("right", "right"),
    ("best fit", "best_fit"), ("BestFit", "best_fit"), ("auto", "best_fit"), ("automatic", "best_fit"),
])
def test_data_label_places_in_natural_words(said, place):
    assert office.label_place(said) == place
    assert office._normalize_chart({"label_position": said}) == {"data_label_position": place}


@pytest.mark.parametrize("asked, kind, place", [
    ("outside_end", 65, "above"), ("inside_end", 65, "below"), ("best_fit", 65, "above"), ("above", 65, "above"),
    ("above", 51, "outside_end"), ("below", 51, "inside_base"), ("outside_end", 51, "outside_end"),
    ("outside_end", 52, "inside_end"), ("above", 5, "outside_end"), ("best_fit", 5, "best_fit"),
    ("center", 1, "center"),
])
def test_a_label_place_fits_the_chart_type(asked, kind, place):
    assert office.label_fit(asked, kind) == place


def test_outside_end_on_a_line_chart_goes_above_and_says_so(com, ctx):
    ws = _book(com)
    assert run("office.excel_chart", ctx, type="line", series=["Debts", "Assets"], separate=True).ok
    r = run("office.excel_chart_update", ctx, **office._normalize_chart({"chart": "Chart 2",
                                                                         "data_labels_position": "outside end"}))
    assert r.ok and r.verified is True, r.summary
    assert "data labels above (this chart type has no outside end; above is nearest)" in r.summary
    assert all(s.DataLabels().Position == office._DATA_LABEL_POSITIONS["above"] for s in ws.objects[1].Chart.series)
    r = run("office.excel_chart", ctx, type="column", series=["Assets"], data_label_position="above", move_to="A20")
    assert r.ok and r.verified is True and "data labels outside end" in r.summary, r.summary


# --------------------------------------------------------------------------- the runner: counted, and checked


@pytest.fixture
def runner(tmp_path, monkeypatch):
    from voxling.core.config import Settings

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "voxling"))
    return SkillRunner(Settings())


def call(runner: SkillRunner, name: str, **args: Any) -> dict:
    return asyncio.run(runner.call(name, args, mode="background"))


@pytest.mark.parametrize("text, n", [
    ("make a chart for debts and a chart for assets, separately", 2),
    ("make a chart for debts and one for assets", 2), ("one chart for debts and one for assets", 2),
    ("okay, i want you to generate two charts, one for debts and one for assets.", 2),
    ("make a chart of the sales", 1), ("make a chart with a title", 1), ("make a pie and a line chart", 2),
])
def test_how_many_charts_these_requests_ask_for(text, n):
    assert _charts_asked(text) == n


def test_the_users_request_makes_two_charts_each_counted(com, runner):
    ws = _book(com)
    runner.drafts = DraftTracker("Make a chart for debts and a chart for assets, separately")
    out = call(runner, "office.excel_chart", type="line", series=["Debts", "Assets"], separate=True)
    assert out["ok"] and out["verified"] is True and len(ws.objects) == 2, out
    assert out["summary"].startswith("Made 2 line charts on Sheet1, one per series: Chart 1 'Debt ($M)': series "
                                     "Debt ($M); Chart 2 'Assets ($M)': series Assets ($M).")
    again = call(runner, "office.excel_chart", type="line", series=["Assets"])  # both are made: no third
    assert again["ok"] and again["already_there"] is True and "Already there: Chart 2" in again["summary"], again
    other = call(runner, "office.excel_chart", type="pie", range="A1:C7")  # one nobody asked for
    assert not other["ok"] and "they are made: Chart 1" in other["summary"] and "Chart 2" in other["summary"]
    assert len(ws.objects) == 2


def test_a_chart_of_both_series_for_a_separate_request_is_caught(com, runner, caplog):
    ws = _book(com)
    runner.drafts = DraftTracker("Make a chart for debts and a chart for assets, separately")
    with caplog.at_level("INFO", logger="voxling.skills.runner"):
        out = call(runner, "office.excel_chart", type="line", range="A1:C7")  # what Live did on 21 Dec
    assert out["ok"] and out["verified"] is None and out["data"].get("unconfirmed"), out
    assert out["summary"].startswith("Not as asked: the user wants a separate chart per series, and Chart 1 holds "
                                     "Debt ($M), Assets ($M).")
    assert "debts" not in caplog.text.casefold()  # the log never holds what the user asked
    # the request check reads the step line: the problem is in its first 160 characters
    from voxling.brain.live.session import _step_line

    line = _step_line(SimpleNamespace(name="skill", args={"name": "office.excel_chart"}), out)
    assert "unverified" in line and "Chart 1 holds Debt ($M), Assets ($M)" in line
    # "it should show only the assets": a retitled chart that still holds both is caught too
    runner.drafts = DraftTracker("The chart on the right shows both debt and assets. It should show only the assets.")
    out = call(runner, "office.excel_chart_update", chart="Chart 1", title="Assets")
    assert out["ok"] and out["verified"] is None and out["summary"].startswith("Not as asked"), out
    assert len(ws.objects) == 1


def test_a_two_series_chart_is_not_flagged_when_nobody_asked_for_separate_ones(com, runner):
    _book(com)
    runner.drafts = DraftTracker("Make a chart of debts and assets")
    out = call(runner, "office.excel_chart", type="line", series=["Debts", "Assets"])
    assert out["ok"] and out["verified"] is True and not out["summary"].startswith("Not as asked"), out
    runner.drafts = DraftTracker("Move them to the right and separate them so they don't overlap")
    out = call(runner, "office.excel_chart_update", chart="Chart 1", move_to="right")
    assert not out["summary"].startswith("Not as asked"), out


# --------------------------------------------------------------------------- what the model is told


def test_the_catalogue_shows_series_and_separate_and_nothing_else_moved():
    from voxling.skills.base import load_all
    from voxling.skills.runner import CATALOGUE_BUDGET, catalogue

    registry = load_all()
    text = catalogue(registry)
    assert len(text.encode()) == CATALOGUE_BUDGET  # exact
    line = next(l for l in text.splitlines() if l.startswith("office.excel_chart("))
    assert line == "office.excel_chart(series?, separate?, …): Add charts of named series…"
    old = copy.copy(registry["office.excel_chart"])
    old.summary = "Add a chart of a range next to the data."
    old.params = copy.deepcopy(old.params)
    props = old.params["properties"]
    props = {"type": props["type"], "range": props["range"], **{k: v for k, v in props.items()
                                                                  if k not in ("type", "range")}}
    old.params["properties"] = props
    before = catalogue({**registry, "office.excel_chart": old}, budget=CATALOGUE_BUDGET - 4)
    assert "office.excel_chart(type?, range?, …): Add a chart of a range next…" in before.splitlines()
    # the budget grew by the four bytes of this line alone: every other line is as it was
    assert [l for l in text.splitlines() if l != line] == \
        [l for l in before.splitlines() if not l.startswith("office.excel_chart(")]


def test_the_office_topic_says_separate_in_one_call():
    from voxling.brain.live.topics import OFFICE_OBJECTS

    assert "series [X, Y] and separate true" in OFFICE_OBJECTS and "\"separately\"" in OFFICE_OBJECTS


# --------------------------------------------------------------------------- a real hidden Excel


@pytest.mark.skipif(not _installed("Excel.Application"), reason="real Office: Excel is not installed")
def test_real_excel_a_chart_per_series_read_back(private_com, ctx):
    """On a private hidden Excel (never the user's): Month | Debt ($M) | Assets ($M), a chart for each, read straight
    from Excel; the user's failed range forms; and data labels in natural words on a line chart."""
    values = [["Month", "Debt ($M)", "Assets ($M)"]] + [[f"2021-{m:02d}", 150 + m, 300 + 3 * m] for m in range(1, 13)]
    assert run("office.excel_new", ctx, values=values, header=True).ok
    t0 = time.perf_counter()
    r = run("office.excel_chart", ctx, type="line", series=["Debts", "Assets"], separate=True)
    took = time.perf_counter() - t0
    assert r.ok and r.verified is True, r.summary
    excel = private_com._owned[office.EXCEL]

    def charts():
        objs = excel.ActiveWorkbook.ActiveSheet.ChartObjects()
        out = []
        for i in range(1, int(objs.Count) + 1):
            obj = objs.Item(i)
            coll = obj.Chart.SeriesCollection()
            out.append({"title": str(obj.Chart.ChartTitle.Text),
                        "series": [str(coll.Item(j).Name) for j in range(1, int(coll.Count) + 1)],
                        "formula": [str(coll.Item(j).Formula) for j in range(1, int(coll.Count) + 1)],
                        "box": (float(obj.Left), float(obj.Top), float(obj.Width), float(obj.Height))})
        return out

    now = private_com.call(charts, 10)
    assert [c["series"] for c in now] == [["Debt ($M)"], ["Assets ($M)"]], now
    assert [c["title"] for c in now] == ["Debt ($M)", "Assets ($M)"]
    assert "$A$2:$A$13" in now[0]["formula"][0] and "$C$2:$C$13" in now[1]["formula"][0], now
    assert abs(now[0]["box"][1] - now[1]["box"][1]) <= 1.5 and not office._overlap(now[0]["box"], now[1]["box"])
    assert r.summary.startswith("Made 2 line charts on Sheet1, one per series: Chart 1 'Debt ($M)': series Debt "
                                "($M); Chart 2 'Assets ($M)': series Assets ($M).") or \
        re.match(r"Made 2 line charts on Sheet1, one per series: Chart \d+ 'Debt \(\$M\)': series Debt \(\$M\); "
                 r"Chart \d+ 'Assets \(\$M\)': series Assets \(\$M\)\.", r.summary), r.summary

    # the user's 0 ms failures: several cells, whole columns, the sheet's name
    for rng in ("A1:A13,C1:C13", "Sheet1!A1:A13,Sheet1!C1:C13", "A:A,C:C"):
        r = run("office.excel_chart", ctx, **office._normalize_chart({"type": "line", "range": rng}))
        assert r.ok and r.verified is True and r.data["series"] == ["Assets ($M)"], (rng, r.summary)
    now = private_com.call(charts, 10)
    assert len(now) == 5 and all(c["series"] == ["Assets ($M)"] for c in now[2:])
    boxes = [c["box"] for c in now]
    assert not any(office._overlap(a, b) for i, a in enumerate(boxes) for b in boxes[i + 1:]), boxes

    # data labels in the user's words, on a line chart: "outside end" is above it there
    name = r.data["chart"]
    r = run("office.excel_chart_update", ctx, **office._normalize_chart({"chart": name,
                                                                         "label_position": "Outside End"}))
    assert r.ok and r.verified is True and "data labels above" in r.summary, r.summary

    def positions():
        coll = excel.ActiveWorkbook.ActiveSheet.ChartObjects(name).Chart.SeriesCollection()
        return [int(coll.Item(j).DataLabels().Position) for j in range(1, int(coll.Count) + 1)]
    assert private_com.call(positions, 10) == [office._DATA_LABEL_POSITIONS["above"]]
    r = run("office.excel_chart_update", ctx, chart=name, data_label_position=office.label_place("under"))
    assert r.ok and private_com.call(positions, 10) == [office._DATA_LABEL_POSITIONS["below"]], r.summary
    print(f"\n[real Excel] two charts, one per series, made and read back in {took * 1000:.0f} ms: "
          f"{[(c['title'], c['series']) for c in now[:2]]}")
