"""The user's chart test of 20 Dec (21:54-21:58), each thing that went wrong.

1. "Put two charts, one for assets and one for debt": office.excel_chart was called seven times (two at once, one of
   them failed, then five more, each with other cells), and every call added a chart. A request now adds at most
   the charts it asks for, whatever cells each call names, with failed and parallel calls counted right.
2. "I'll put them side by side": office.excel_charts_arrange ran without a layout and the charts went one under
   another. The layout now comes from the user's words or the model, is never left to a default for the model's
   own call, and is read back from Excel; the screen check after a "done" names it.
3. "Save this Excel sheet": the save asked "Saves the changes over the Excel file on disk?", the confirm tool gave
   up 0.1 s before the user's yes, and the model went quiet. Saving the document to its own file asks nothing now,
   the confirm tool waits while the yes is still being heard, and "save it and attach it" is one job.
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from tests.test_excel_charts_arrange import GeoChartObject, _no_overlap, _sheet, call, runner  # noqa: F401
from tests.test_skills_office import (FakeExcel, _installed, com, ctx, private_com, run)  # noqa: F401
from voxling.skills import base, office
from voxling.skills.base import FunctionSkill, Risk, SkillContext, SkillResult
from voxling.skills.chart_layout import layout_check, layout_in
from voxling.skills.runner import DraftTracker, SkillRunner

USERS_REQUEST = "The comparison is not correct. Maybe put two charts, one for assets and one for debt."


# --------------------------------------------------------------------------- 1. never more charts than asked


def test_the_users_seven_calls_make_two_charts(com, runner):
    ws = _sheet(com, rows=10)
    runner.drafts = DraftTracker(USERS_REQUEST)
    made = [call(runner, "office.excel_chart", type="column", range=r) for r in ("A2:B10", "C1:C10")]
    assert all(o["skill"] == "office.excel_chart" and o["ok"] for o in made) and len(ws.objects) == 2
    # The same request, the model trying again with other cells each time (C2:C10, A1:B10, B1:C10 ...)
    for cells, kind in (("C2:C10", "column"), ("A1:B10", "column"), ("B1:C10", "pie"), ("A1:C10", "bar")):
        out = call(runner, "office.excel_chart", type=kind, range=cells)
        assert out["skill"] in ("office.excel_chart", "office.excel_chart_update") and len(ws.objects) == 2, out
    refused = call(runner, "office.excel_chart", type="line", range="A5:C9")
    assert not refused["ok"] and "asked for 2 charts in this request" in refused["summary"], refused
    assert "Chart 1" in refused["summary"] and "Chart 2" in refused["summary"] and len(ws.objects) == 2


def test_a_failed_call_adds_nothing_and_does_not_count(com, runner, monkeypatch):
    ws = _sheet(com)
    runner.drafts = DraftTracker("Make two charts, one of sales and one of costs")
    skill = office.REGISTRY["office.excel_chart"]
    real = skill.do

    async def broken_once(args, ctx):
        monkeypatch.setattr(skill, "do", real)
        return SkillResult(False, "Not done: Excel did not answer.", {}, error="Excel did not answer.")

    monkeypatch.setattr(skill, "do", broken_once)
    assert not call(runner, "office.excel_chart", range="B1:B5")["ok"] and not ws.objects
    assert [c for c in runner.charts if c.get("request") is runner.drafts] == [], "the failed call left no slot"
    assert call(runner, "office.excel_chart", range="B1:B5")["ok"]
    assert call(runner, "office.excel_chart", range="C1:C5")["ok"] and len(ws.objects) == 2
    assert not call(runner, "office.excel_chart", range="A1:C5")["ok"] and len(ws.objects) == 2


def test_parallel_calls_in_one_turn_never_add_more_than_asked():
    """Gemini sends tool calls in parallel: each call must see the others' charts before they are made."""
    made: list[dict] = []

    async def make(args, ctx):
        await asyncio.sleep(0.05)  # Excel takes a moment: the other calls run meanwhile
        made.append(dict(args))
        return SkillResult(True, "Added.", {"chart": f"Chart {len(made)}", "workbook": "Book1.xlsx",
                                            "sheet": "Sheet1", "range": args.get("range") or "A1:C5"}, verified=True)

    changed: list[dict] = []

    async def update(args, ctx):
        changed.append(dict(args))
        return SkillResult(True, f"Changed {args.get('chart')}.", {"chart": args.get("chart")}, verified=True)

    registry = {"office.excel_chart": FunctionSkill("office.excel_chart", "Add a chart.", {"type": "object"}, make,
                                                    lambda a: "Add a chart.", lambda a, c: Risk.safe()),
                "office.excel_chart_update": FunctionSkill("office.excel_chart_update", "Change a chart.",
                                                           {"type": "object"}, update, lambda a: "Change it.",
                                                           lambda a, c: Risk.safe())}
    r = SkillRunner(SimpleNamespace(confirmations=True, skills_enabled=True), registry=registry)

    async def turn(*calls: dict) -> list[dict]:
        return list(await asyncio.gather(*(r.call("office.excel_chart", a, mode="background") for a in calls)))

    r.drafts = DraftTracker("make a chart of the sales")
    outs = asyncio.run(turn({"type": "column", "range": "A1:B5"}, {"type": "column", "range": "A1:B5"}))
    assert len(made) == 1, "the same call sent twice: one chart"
    copy = next(o for o in outs if o.get("already_there"))  # it is there, as asked: done, not a failure (22 Dec)
    assert copy["ok"] and copy["status"] == "done" and copy["verified"] is True and not changed
    assert "Already there: Chart 1 was made in this request" in copy["summary"]
    r.drafts = DraftTracker("Make two charts, one for assets and one for debt")  # the live probe's two calls
    outs = asyncio.run(turn({"type": "column"}, {"type": "column"}))
    assert len(made) == 2, "one chart, and the copy is sent back with what to do"
    assert "call it again with that chart's own series" in next(o for o in outs if not o["ok"])["summary"]
    outs = asyncio.run(turn({"type": "column", "range": "A1:A5,C1:C5"}))
    assert len(made) == 3 and outs[0]["ok"], "the second chart the user asked for, with its own cells"
    r.drafts = DraftTracker(USERS_REQUEST)
    outs = asyncio.run(turn({"type": "column", "range": "A2:B10"}, {"type": "column", "range": "C2:D10"},
                            {"type": "column", "range": "A1:B10"}, {"type": "column", "range": "C1:D10"}))
    assert len(made) == 5, f"two charts for this request, whatever cells each call names: {made}"
    assert sum(1 for o in outs if o["skill"] == "office.excel_chart" and o["ok"]) == 2
    assert all(o["ok"] is False and "asked for 2 charts" in o["summary"] for o in outs
               if o["skill"] == "office.excel_chart" and not o["ok"])
    assert not any("pending" in c for c in r.charts), "every held place was given back"


def test_charts_deleted_meanwhile_are_made_again(com, runner):
    ws = _sheet(com)
    runner.drafts = DraftTracker("Make two charts")
    assert call(runner, "office.excel_chart", type="column")["ok"]
    assert call(runner, "office.excel_chart", type="pie")["ok"] and len(ws.objects) == 2
    ws.objects.clear()  # office.do "ActiveSheet.ChartObjects.Delete", as at 21:55:42
    assert call(runner, "office.excel_chart", type="column", range="A1:B5")["ok"]
    assert call(runner, "office.excel_chart", type="pie", range="A1:C5")["ok"] and len(ws.objects) == 2
    assert not call(runner, "office.excel_chart", type="line", range="B1:C5")["ok"] and len(ws.objects) == 2


# --------------------------------------------------------------------------- 2. the layout, explicit and read back


@pytest.mark.parametrize("text, layout", [
    ("put them side by side", "row"), ("next to each other please", "row"), ("in a row", "row"),
    ("make two charts and put them side by side", "row"), ("حطهم جنب بعض", "row"),
    ("put them on top of each other", "column"), ("stacked", "column"), ("one under another", "column"),
    ("above each other", "column"), ("خليهم فوق بعض", "column"),
    ("they are on top of each other, fix it", ""), ("not side by side", ""), ("separate them", ""),
    ("they are stacked, put them side by side", "row"),
])
def test_the_words_for_a_layout(text, layout):
    assert layout_in(text) == layout


def _tops(ws) -> list[float]:
    return [o.Top for o in ws.objects]


def _lefts(ws) -> list[float]:
    return [o.Left for o in ws.objects]


def _two(com, runner, request="Make two charts"):
    ws = _sheet(com)
    runner.drafts = DraftTracker(request)
    assert call(runner, "office.excel_chart", type="column")["ok"]
    assert call(runner, "office.excel_chart", type="pie")["ok"]
    return ws


def test_side_by_side_makes_a_row_and_reads_it_back(com, runner):
    ws = _two(com, runner)
    runner.drafts = DraftTracker("Put them side by side")
    out = call(runner, "office.excel_charts_arrange", place="right")  # no layout from the model
    assert out["ok"] and out["verified"] is True and out["data"]["layout"] == "row", out
    assert abs(_tops(ws)[0] - _tops(ws)[1]) < 1 and _lefts(ws)[1] >= _lefts(ws)[0] + ws.objects[0].Width
    assert "side by side, their tops level" in out["summary"]
    assert _no_overlap(ws.objects)


def test_the_users_words_win_over_the_models_layout(com, runner, caplog):
    ws = _two(com, runner)
    runner.drafts = DraftTracker("Put them next to each other")
    with caplog.at_level("INFO", logger="voxling.skills.runner"):
        out = call(runner, "office.excel_charts_arrange", layout="column")
    assert out["ok"] and out["data"]["layout"] == "row" and abs(_tops(ws)[0] - _tops(ws)[1]) < 1
    assert "the user's words say row" in caplog.text


def test_on_top_of_each_other_makes_a_column_and_reads_it_back(com, runner):
    ws = _two(com, runner)
    runner.drafts = DraftTracker("Put them on top of each other")
    out = call(runner, "office.excel_charts_arrange")
    assert out["ok"] and out["verified"] is True and out["data"]["layout"] == "column", out
    assert abs(_lefts(ws)[0] - _lefts(ws)[1]) < 1 and _tops(ws)[1] >= _tops(ws)[0] + ws.objects[0].Height
    assert "one under another, their left edges lined up" in out["summary"]


def test_the_models_call_without_a_layout_or_words_for_one_is_sent_back(com, runner):
    ws = _two(com, runner)
    before = [o.box for o in ws.objects]
    runner.drafts = DraftTracker(USERS_REQUEST)  # the user said nothing about how: the model must say which
    out = call(runner, "office.excel_charts_arrange", place="right")
    assert not out["ok"] and out["status"] == "invalid" and 'layout "row": side by side' in out["summary"]
    assert [o.box for o in ws.objects] == before, "nothing moved"
    out = call(runner, "office.excel_charts_arrange", place="right", layout="side by side")  # the model's words
    assert out["ok"] and out["data"]["layout"] == "row" and abs(_tops(ws)[0] - _tops(ws)[1]) < 1


def test_separate_them_through_a_chart_call_keeps_working(com, runner):
    ws = _two(com, runner)
    runner.drafts = DraftTracker("Now move them to the right and separate them")
    out = call(runner, "office.excel_chart", type="column", move_to="right")
    assert out["skill"] == "office.excel_charts_arrange" and out["ok"] and len(ws.objects) == 2


class StuckChart(GeoChartObject):
    """A chart whose Top Excel keeps where it was (a protected sheet, a chart locked in place)."""

    def __setattr__(self, name, value):
        if name == "Top" and "Top" in self.__dict__:
            return
        super().__setattr__(name, value)


def test_a_wrong_layout_fails_the_read_back_and_says_so(com, runner):
    ws = _sheet(com)
    ws.objects = [StuckChart(ws, "Chart 1", 200, 0), StuckChart(ws, "Chart 2", 200, 300)]
    runner.drafts = DraftTracker("Put the charts side by side")
    out = call(runner, "office.excel_charts_arrange")
    assert not out["ok"] and out["verified"] is not True, out
    assert "the charts are not side by side: their tops are 0, 300 points" in out["summary"]
    assert "don't say it is" in out["summary"]


def test_the_layout_check_itself():
    row = [(200.0, 0.0, 480.0, 288.0), (695.0, 0.0, 480.0, 288.0)]
    column = [(200.0, 0.0, 480.0, 288.0), (200.0, 303.0, 480.0, 288.0)]
    assert office._layout_problems(row, "row", 15.0) == [] and office._layout_problems(column, "column", 15.0) == []
    assert office._layout_problems(column, "row", 15.0)[0].startswith("the charts are not side by side")
    assert office._layout_problems(row, "column", 15.0)[0].startswith("the charts are not one under another")
    touching = [(200.0, 0.0, 480.0, 288.0), (680.0, 0.0, 480.0, 288.0)]
    assert office._layout_problems(touching, "row", 15.0) == ["the charts are not a gap apart in a row"]
    assert office._layout_problems(list(reversed(row)), "row", 15.0) == []  # a right-to-left sheet's order


def test_the_receipt_says_the_layout_the_skill_uses():
    assert "(side by side, below the data)" in office.REGISTRY["office.excel_charts_arrange"].describe(
        {"place": "below"})
    assert "(one under another, right of the data)" in office.REGISTRY["office.excel_charts_arrange"].describe({})
    assert "(side by side, right of the data)" in office.REGISTRY["office.excel_charts_arrange"].describe(
        {"layout": "row"})


def test_the_screen_check_question_carries_the_layout():
    from voxling.brain.live.prompt import done_question
    from voxling.brain.live.session import _layout_asked

    q = done_question("Put the debt and assets charts side by side")
    assert layout_check("row") in q and "one under another mean no" in q
    assert layout_check("") == "" and "side by side" not in done_question("Make a chart")
    steps = ["skill office.excel_chart: ok, verified. Added a column chart.",
             "skill office.excel_charts_arrange: ok, verified. Arranged 2 charts on Sheet1 one under another, "
             "right of the data, 15 points apart: Chart 1 at D1:K19."]
    assert _layout_asked(USERS_REQUEST, steps) == "column"
    assert _layout_asked("Put them side by side", steps) == "row", "the user's words first"
    sent_back = ['skill office.excel_charts_arrange: failed. Nothing was moved: say how to arrange the charts. '
                 'layout "row": side by side; layout "column": one under another']
    assert _layout_asked(USERS_REQUEST, sent_back) == ""
    assert _layout_asked("Make a chart", []) == ""


def test_the_prompt_and_the_catalogue_name_the_layout():
    from voxling.brain.live import prompt as live_prompt
    from voxling.skills.runner import catalogue

    line = next(l for l in catalogue(base.load_all()).splitlines() if l.startswith("office.excel_charts_arrange"))
    assert line.startswith("office.excel_charts_arrange(layout?") and "row or column" in line
    from voxling.brain.live import topics

    text = topics.RULES["office"]  # the live model reads it with the rules tool
    assert 'row for "side by side", "next to each other" or "in a row"' in text
    assert "make only as many charts as the user asked for" in text


@pytest.mark.skipif(not _installed("Excel.Application"), reason="real Office: Excel is not installed")
def test_real_excel_side_by_side_tops_match(private_com, ctx):
    """On a private hidden Excel (never the user's): two charts, "side by side", then the geometry read straight
    from Excel."""
    values = [["Item", "Assets", "Debt"], ["Cash", 120, 40], ["Car", 80, 30], ["House", 300, 210], ["Card", 0, 12]]
    assert run("office.excel_new", ctx, values=values, header=True).ok
    assert run("office.excel_chart", ctx, type="column", range="A1:B5", title="Assets").ok
    assert run("office.excel_chart", ctx, type="column", range="C1:C5", title="Debt").ok
    excel = private_com._owned[office.EXCEL]

    def boxes():
        objs = excel.ActiveWorkbook.ActiveSheet.ChartObjects()
        return [(float(objs.Item(i).Left), float(objs.Item(i).Top), float(objs.Item(i).Width),
                 float(objs.Item(i).Height)) for i in range(1, int(objs.Count) + 1)]

    t0 = time.perf_counter()
    r = run("office.excel_charts_arrange", ctx, layout=office.arrange_layout("side by side"))
    took = time.perf_counter() - t0
    assert r.ok and r.verified is True and r.data["layout"] == "row", r.summary
    row = now = private_com.call(boxes, 10)
    assert len(now) == 2 and abs(now[0][1] - now[1][1]) <= 1.0, now  # the tops match
    first, second = sorted(now)
    assert second[0] >= first[0] + first[2] + office.ARRANGE_GAP - 1.5 and not office._overlap(now[0], now[1])
    r = run("office.excel_charts_arrange", ctx, layout="column")
    assert r.ok and r.verified is True
    now = private_com.call(boxes, 10)
    assert abs(now[0][0] - now[1][0]) <= 1.0 and abs(now[0][1] - now[1][1]) > 100  # one under another
    print(f"\n[real Excel] side by side in {took * 1000:.0f} ms, read back: {row}; then a column: {now}")


# --------------------------------------------------------------------------- 3. saving without a stall


def test_saving_the_documents_own_file_asks_nothing(com, tmp_path):
    app = FakeExcel()
    book = app.add_book("Calculations.xlsx")
    book.Path = str(tmp_path / "Downloads")
    (tmp_path / "Downloads").mkdir()
    (tmp_path / "Downloads" / "Calculations.xlsx").write_bytes(b"PK")
    com.running[office.EXCEL] = app
    asked: list = []

    async def confirm(request):
        asked.append(request)
        return True

    r = SkillRunner(SimpleNamespace(confirmations=True, skills_enabled=True, save_ask=False, save_folder=""),
                    home=tmp_path)
    r.drafts = DraftTracker("Can you save this Excel sheet")
    out = asyncio.run(r.call("office.excel_save", {}, mode="background", confirm=confirm))
    assert out["ok"] and out["risk"] == "safe" and not asked, out
    own = str(tmp_path / "Downloads" / "Calculations.xlsx")
    out = asyncio.run(r.call("office.excel_save", {"path": own}, mode="background", confirm=confirm))
    assert out["ok"] and not asked, "its own file, named in full, is saving in place"
    other = tmp_path / "Downloads" / "Other.xlsx"
    other.write_bytes(b"PK")
    risk = base.REGISTRY["office.excel_save"].risk({"path": str(other)}, SkillContext(settings=None, home=tmp_path))
    assert (risk.level, risk.reason) == ("confirm", "Replaces the existing file Other.xlsx."), "another file asks"


def test_saving_a_workbook_voxling_made_asks_nothing(tmp_path):
    made = tmp_path / "Documents" / "Budget.xlsx"
    made.parent.mkdir(parents=True)
    made.write_bytes(b"PK")
    risk = base.REGISTRY["office.excel_save"].risk
    mine = SkillContext(settings=None, home=tmp_path, made=(str(made),))
    assert risk({"path": str(made)}, mine).level == "safe"
    assert risk({}, mine).level == "safe"
    assert risk({"path": str(made)}, SkillContext(settings=None, home=tmp_path)).level == "confirm"


def test_save_it_and_attach_it_to_an_outlook_email_is_one_job(tmp_path, monkeypatch):
    from tests.test_job_chains import Fakes

    base.load_all()
    fakes = Fakes()
    full = str(tmp_path / "Downloads" / "Calculations.xlsx")
    real = base.REGISTRY["office.excel_save"]

    async def save(args, ctx):
        fakes.calls.append(("office.excel_save", dict(args)))
        return SkillResult(True, "Saved Calculations.xlsx.", {"workbook": "Calculations.xlsx", "path": full},
                           verified=True)

    async def open_doc(text):
        return ("office.excel_save", "workbook", "Calculations.xlsx", full) if "Calculations" in text else None

    monkeypatch.setattr(office, "open_saved_document", open_doc)
    registry = {"office.outlook_draft": fakes.skill("office.outlook_draft"),
                "office.excel_save": FunctionSkill("office.excel_save", real.summary, real.params, save,
                                                   real.describe_fn, real.risk_fn),
                "web.mail_with_files": base.REGISTRY["web.mail_with_files"]}
    asked: list = []

    async def confirm(request):
        asked.append(request)
        return True

    r = SkillRunner(SimpleNamespace(confirmations=True, skills_enabled=True, save_ask=False, save_folder=""),
                    home=tmp_path, registry=registry)
    r.drafts = DraftTracker("Save this Excel sheet, attach it to a new Outlook email and put a summary in the body")
    out = asyncio.run(r.call("web.mail_with_files", {"service": "outlook", "save": True, "attachments": [full],
                                                     "subject": "Calculations", "body": "A summary."},
                             mode="background", confirm=confirm))
    assert out["ok"], out
    assert fakes.names() == ["office.excel_save", "office.outlook_draft"] and not asked
    assert fakes.args("office.excel_save") == {"workbook": "Calculations.xlsx"}
    assert fakes.args("office.outlook_draft")["attachments"] == [full]
    assert "Save the open files, then draft a Outlook email" in r.describe("web.mail_with_files",
                                                                           {"service": "outlook", "save": True})


def test_a_yes_still_being_heard_when_the_grace_ends_counts():
    """21:57:17: confirm answered "not heard" after its grace, and the yes came 0.1 s later."""
    from tests.test_live_tools import FakeLiveBackend_call, raise_send, started, until
    from voxling.brain.live.base import LiveEvent

    async def main():
        h = await started()
        h.session.tools.confirm_grace_s = 0.05
        cid = await raise_send(h)
        h.backend.push(LiveEvent("activity", active=True))  # the user answers...
        h.backend.push(LiveEvent("activity", active=False))  # ... and stops; no words written out yet
        await asyncio.sleep(0.05)
        h.backend.push(FakeLiveBackend_call("k", "confirm", id=cid, approved=True))
        await asyncio.sleep(0.4)  # well past the grace
        assert h.backend.result("k") is None, "still waiting: the user's words are being written out"
        h.backend.push(LiveEvent("transcript_in", text="Yes, send it", final=True))
        await until(lambda: h.backend.result("k") is not None)
        assert h.backend.result("k")["ok"] is True and h.els.acts == [(3, "invoke", "")]
        await h.session.stop()

    asyncio.run(main())


def test_no_yes_is_a_wait_for_the_user_not_an_error():
    from tests.test_live_tools import FakeLiveBackend_call, raise_send, started, until
    from voxling.brain.live.tools import NOT_HEARD_YES

    async def main():
        h = await started()
        h.session.tools.confirm_grace_s = 0.05
        cid = await raise_send(h)
        h.backend.push(FakeLiveBackend_call("k", "confirm", id=cid, approved=True))
        await until(lambda: h.backend.result("k") is not None)
        out = dict(h.backend.result("k"))
        out.pop("answer_in", None)
        assert out == {"ok": False, "waiting": True, "error": NOT_HEARD_YES} and h.els.acts == []
        assert "Voxling runs the step itself and tells you how it went" in NOT_HEARD_YES
        await h.session.stop()

    asyncio.run(main())
