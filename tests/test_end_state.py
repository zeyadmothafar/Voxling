"""What is there at the end decides how a job is reported (22 Dec 2026), and the opposite of each case.

The three conversations of that afternoon: a pie of both and a bar chart each, all made, told as "couldn't add the two
bar charts"; six articles in six documents, told as "one is still missing"; a suggestion asked for, answered with "I'll
open its top six stories". And what must never be called done: a bar chart that is missing, one mixed chart where
single ones were asked, five of six documents, a changed cell that did not take.

Charts run through the app's own Excel code on the tests' fake Excel; the last test uses a real, hidden Excel of its
own (``private_com``), never the user's. No model, no Google, no window.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
from types import SimpleNamespace
from typing import Any

import pytest

from tests import test_live_session as live
from tests.test_asked import _hand, _say
from tests.test_live_job_brain import _brain
from tests.test_live_job_worker import TOOL_SPECS, ScriptModel, _skill, call as fcall
from tests.test_separate_charts import _book
from tests.test_skills_office import _installed, com, ctx, private_com  # noqa: F401
from voxling.brain.decide import Answer
from voxling.brain.live import done_claim, job_worker
from voxling.brain.live.base import LiveEvent
from voxling.skills import chart_wishes, end_state, office
from voxling.skills.base import SkillResult
from voxling.skills.end_state import Step
from voxling.skills.runner import DraftTracker, SkillRunner

THREE = ("Put dummy monthly debts and assets for 2021 in a new sheet, then make a pie chart that compares both, and two "
         "bar charts, one for debts and one for assets, so there are three charts in total.")
SIX = "Open the top six news articles on BBC News in tabs, and put a summary of each in its own Word document on my desktop."
PIE = {"type": "pie", "series": ["Debts", "Assets"]}
BARS = {"type": "bar", "series": ["Debts", "Assets"], "separate": True}
MIXED = {"type": "bar", "series": ["Debts", "Assets"]}


def _runner() -> SkillRunner:
    return SkillRunner(SimpleNamespace(confirmations=True, skills_enabled=True))


def _job(request: str, *calls: dict, runner: SkillRunner | None = None) -> tuple[SkillRunner, list[Step], Any]:
    """These office.excel_chart calls, one after another, for ``request``, and the look at the end."""
    r = runner or _runner()
    r.drafts = DraftTracker(request)

    async def go():
        steps = []
        for args in calls:
            out = await r.call("office.excel_chart", dict(args), mode="background")
            steps.append(Step("office.excel_chart", dict(args), out, r.describe("office.excel_chart", args)))
        return steps, await r.final_look(steps, request=request)

    steps, end = asyncio.run(go())
    return r, steps, end


def _kinds(ws) -> list[tuple[str, list[str]]]:
    return [(office.chart_kind(o.Chart.ChartType), [s.Name for s in o.Chart.series]) for o in ws.objects]


# --------------------------------------------------------------------------- 1. the charts of 15:15


def test_a_pie_of_both_and_a_bar_chart_each_is_done(com):
    ws = _book(com)
    _r, steps, end = _job(THREE, PIE, BARS)
    assert _kinds(ws) == [("pie", ["Debt ($M)", "Assets ($M)"]), ("bar", ["Debt ($M)"]), ("bar", ["Assets ($M)"])]
    assert steps[0].out["verified"] is True and "Not as asked" not in steps[0].out["summary"]
    assert end.complete and end.matched and not end.missing, end
    assert "3 charts on Sheet1: a pie chart of Debt ($M) and Assets ($M), a bar chart of Debt ($M)" in end.text()


def test_the_same_bar_charts_asked_again_are_there_not_refused(com):
    """What the user heard: "I couldn't add the two bar charts because Excel indicated that a chart already exists"."""
    ws = _book(com)
    _r, steps, end = _job(THREE, PIE, BARS, BARS, {"type": "column", "series": ["Assets"]})
    for again in steps[2:]:
        assert again.out["ok"] and again.out["status"] == "done" and again.out["already_there"] is True, again.out
        assert "Not added" not in again.out["summary"] and "this step is done" in again.out["summary"]
    assert len(ws.objects) == 3 and end.complete and not end.stumbles
    assert len([c for c in _r.charts if c.get("request") is _r.drafts]) == 3, "a repeat is not one more chart"


def test_a_missing_bar_chart_is_named_and_not_done(com):
    ws = _book(com)
    _r, _s, end = _job(THREE, PIE, {"type": "bar", "series": ["Debts"]})
    assert len(ws.objects) == 2 and not end.complete and end.missing == ["a bar chart of Assets ($M) alone"], end


def test_one_mixed_chart_where_single_ones_were_asked_is_not_done(com):
    ws = _book(com)
    _r, _s, end = _job(THREE, PIE, MIXED)
    assert len(ws.objects) == 2 and not end.complete
    assert sorted(end.missing) == ["a bar chart of Assets ($M) alone", "a bar chart of Debt ($M) alone"], end
    _r, steps, end = _job("Make a chart for debts and a chart for assets, separately", MIXED)
    assert not end.complete and len(end.missing) == 2


def test_the_pie_missing_is_named(com):
    _book(com)
    _r, _s, end = _job(THREE, BARS)
    assert not end.complete and len(end.missing) == 1 and "pie chart that compares both" in end.missing[0]


def test_a_chart_deleted_before_the_end_is_missing(com):
    ws = _book(com)
    r, steps, end = _job(THREE, PIE, BARS)
    assert end.complete
    ws.objects.pop()
    end = asyncio.run(r.final_look(steps, request=THREE))
    assert not end.complete and end.missing == ["a bar chart of Assets ($M) alone"], end


def test_a_repeat_after_the_charts_were_deleted_makes_them_again(com):
    ws = _book(com)
    r, _steps, _end = _job(THREE, PIE, BARS)
    del ws.objects[1:]
    out = asyncio.run(r.call("office.excel_chart", dict(BARS), mode="background"))
    assert out["ok"] and not out.get("already_there") and len(ws.objects) == 3, out


# --------------------------------------------------------------------------- 2. the set of charts, in five languages

PIE_2, BAR_A, BAR_B = ({"type": "pie", "series": ["A", "B"]}, {"type": "bar", "series": ["A"]},
                       {"type": "bar", "series": ["B"]})
ALL = [PIE_2, BAR_A, BAR_B]
MIX = {"type": "column", "series": ["A", "B"]}


@pytest.mark.parametrize("request_", [
    "a pie chart comparing A and B, and a bar chart for each",
    "make a pie chart that compares both, and two bar charts, one for each",
    "Haz un gráfico circular que compare ambos, y un gráfico de barras para cada uno",
    "Fais un camembert qui compare les deux, et un graphique en barres pour chacun",
    "Maak een cirkeldiagram dat beide vergelijkt, en een staafdiagram voor elk",
    "اعمل مخطط دائري يقارن بين الاثنين ومخطط أعمدة لكل واحد منهما"])
def test_a_mixed_chart_and_single_ones_are_read_from_the_whole_request(request_):
    w = chart_wishes.wishes(request_)
    assert w.may_mix and chart_wishes.missing(w, ALL) == []
    assert chart_wishes.missing(w, [PIE_2, MIX]), "the bar charts must hold one series each"
    assert chart_wishes.missing(w, [BAR_A, BAR_B]), "the pie is missing"
    assert chart_wishes.missing(w, [PIE_2, BAR_A]) or w.each, "a bar chart is missing"


@pytest.mark.parametrize("request_", [
    "make two charts, one for A and one for B", "Haz dos gráficos, uno para A y otro para B",
    "Fais deux graphiques, un pour A et un pour B", "Maak twee grafieken, een voor A en een voor B",
    "اعمل رسمين بيانيين، واحد للدخل وواحد للمصاريف"])
def test_one_chart_per_thing_is_never_one_mixed_chart(request_):
    w = chart_wishes.wishes(request_)
    assert not w.may_mix and w.count == 2
    assert chart_wishes.missing(w, [BAR_A, BAR_B]) == []
    assert chart_wishes.missing(w, [MIX]) and chart_wishes.missing(w, [BAR_A])


@pytest.mark.parametrize("request_", [
    "make a chart of the sales", "Add a column chart of sales per month", "make the chart bigger and change its title",
    "Make a chart of debts and assets", "draw a red car", "Make a sheet of the bars and restaurants near me"])
def test_ordinary_requests_never_miss_a_chart_that_is_there(request_):
    assert chart_wishes.missing(chart_wishes.wishes(request_), [MIX]) == []


def _c(kind: str, *names: str) -> dict:
    return {"type": kind, "series": list(names)}


@pytest.mark.parametrize("request_, there", [
    ("Delete the pie chart and add a line chart of the sales", [_c("line", "Sales")]),
    ("Turn the pie chart into a bar chart", [_c("bar", "Sales")]),
    ("Replace the two bar charts with one line chart", [_c("line", "Sales", "Costs")]),
    ("Don't make a pie chart, make a bar chart of sales", [_c("bar", "Sales")]),
    ("Make a column chart of sales, not a pie", [_c("column", "Sales")]),
    ("Make a graph with income and costs, one line for each", [_c("line", "Income", "Costs")]),
    ("Make a chart for each region", [_c("column", "North"), _c("column", "South")]),
    ("Make a bar chart that shows sales and costs for each quarter", [_c("bar", "Sales", "Costs")]),
    ("Borra el gráfico circular y haz un gráfico de líneas de las ventas", [_c("line", "Ventas")]),
    ("Fais un graphique en barres des ventes, pas un camembert", [_c("bar", "Ventes")]),
    ("Maak een staafdiagram van de verkoop, geen taartdiagram", [_c("bar", "Verkoop")]),
    ("امسح الرسم الدائري واعمل رسم خطي للمبيعات", [_c("line", "المبيعات")])])
def test_a_chart_to_remove_change_or_leave_out_is_never_missing(request_, there):
    assert chart_wishes.missing(chart_wishes.wishes(request_), there) == []


# --------------------------------------------------------------------------- 3. the six documents of 15:12


def _articles(made: int, *, asked: int = 6) -> Step:
    docs = [{"title": f"story {i}", "path": f"C:\\Users\\T\\Desktop\\story {i}.docx"} for i in range(1, made + 1)]
    out: dict[str, Any] = {"ok": True, "status": "done", "skill": "web.articles_to_docs", "summary": "Made them.",
                           "verified": made >= asked,
                           "data": {"asked": asked, "made": made, "documents": docs, "paths": [d["path"] for d in docs]}}
    if made < asked:
        out["data"]["missing"] = asked - made
        out["data"]["not_read"] = [{"headline": "The slow page", "why": "it took too long to answer"}]
    return Step("web.articles_to_docs", {"count": asked, "folder": "Desktop"}, out, "Put 6 articles in documents")


def test_the_second_pass_settles_the_doubt_of_the_first(monkeypatch):
    monkeypatch.setattr(end_state, "EXISTS", lambda p: True)
    end = asyncio.run(end_state.look([_articles(5), _articles(6)], request=SIX))
    assert end.complete and end.matched and end.settled, end
    assert "6 Word documents in Desktop" in end.text()


def test_five_of_six_documents_is_not_done_and_names_the_sixth(monkeypatch):
    monkeypatch.setattr(end_state, "EXISTS", lambda p: True)
    end = asyncio.run(end_state.look([_articles(5)], request=SIX))
    assert not end.complete and end.missing == [
        "1 of the 6 Word documents: The slow page (it took too long to answer)"], end


def test_a_document_that_is_not_on_the_disk_does_not_count(monkeypatch):
    monkeypatch.setattr(end_state, "EXISTS", lambda p: "story 4" not in p)
    end = asyncio.run(end_state.look([_articles(5), _articles(6)], request=SIX))
    assert not end.complete and end.missing[0].startswith("1 of the 6 Word documents"), end


# --------------------------------------------------------------------------- 4. any skill with something to read


def _out(name: str, *, ok=True, status="done", **more) -> dict[str, Any]:
    return {"ok": ok, "status": status, "skill": name, "summary": "Did it.", **more}


def _unsure(name: str, **data) -> dict[str, Any]:
    return _out(name, data={**data, "unconfirmed": "not read back"})


def _look(steps, answers: dict[str, dict] | None = None, request: str = "", since: float = 0.0):
    async def call(name, args):
        data = (answers or {}).get(name)
        return None if data is None else SkillResult(True, "Read.", data)

    return asyncio.run(end_state.look(steps, request=request, call=call, since=since))


@pytest.mark.parametrize("step, there, not_there", [
    (Step("system.volume_set", {"level": 40}, _unsure("system.volume_set")),
     {"system.volume_get": {"level": 40, "muted": False}}, {"system.volume_get": {"level": 75, "muted": False}}),
    (Step("system.mute", {"muted": True}, _unsure("system.mute")),
     {"system.volume_get": {"level": 40, "muted": True}}, {"system.volume_get": {"level": 40, "muted": False}}),
    (Step("apps.open", {"name": "Spotify"}, _unsure("apps.open", app="Spotify")),
     {"apps.list": {"windows": [{"id": "1", "app": "Spotify", "title": "Spotify Free"}]}},
     {"apps.list": {"windows": [{"id": "1", "app": "Notepad", "title": "Untitled"}]}}),
    (Step("apps.close", {"name": "Spotify"}, _unsure("apps.close", app="Spotify")),
     {"apps.list": {"windows": []}}, {"apps.list": {"windows": [{"id": "1", "app": "Spotify", "title": "Spotify Free"}]}}),
    (Step("media.pause", {}, _unsure("media.pause")),
     {"media.now_playing": {"status": "paused"}}, {"media.now_playing": {"status": "playing"}}),
    (Step("office.excel_fill", {"range": "B2", "values": [[5]]},
          _unsure("office.excel_fill", workbook="Book1", sheet="Sheet1", range="B2")),
     {"office.excel_read": {"values": [[5.0]]}}, {"office.excel_read": {"values": [[4.0]]}}),
])
def test_a_doubt_is_settled_only_by_a_reading_that_shows_the_change(step, there, not_there):
    assert _look([step], there).complete
    assert not _look([step], not_there).complete
    assert not _look([step], {}).complete, "nobody could read it: the doubt stays"


def test_a_file_settles_its_doubt_only_when_it_is_there_and_new(tmp_path):
    path = tmp_path / "report.docx"
    step = Step("files.write", {"path": str(path)}, _unsure("files.write", path=str(path)))
    assert not _look([step], {}).complete
    path.write_text("x")
    assert _look([step], {}, since=path.stat().st_mtime - 5).complete
    assert not _look([step], {}, since=path.stat().st_mtime + 60).complete, "an older file of that name proves nothing"


def test_a_changed_cell_that_did_not_take_is_not_done():
    failed = Step("office.excel_fill", {"range": "B2", "values": [[5]]}, _out(
        "office.excel_fill", ok=False, status="failed", verified=False, seen="B2 = 4", error="B2 still shows 4.",
        data={"workbook": "Book1", "sheet": "Sheet1", "range": "B2"}), "Fill B2")
    end = _look([failed], {"office.excel_read": {"values": [[4.0]]}})
    assert not end.complete and end.failed and "B2 = 4" in end.failed[0], end
    other = Step("office.excel_fill", {"range": "D9", "values": [[1]]}, _out(
        "office.excel_fill", verified=True, data={"workbook": "Book1", "sheet": "Sheet1", "range": "D9"}))
    assert not _look([failed, other]).complete, "another cell's proof says nothing about this one"
    again = dataclasses.replace(failed, out=_out("office.excel_fill", verified=True, data=failed.out["data"]))
    assert _look([failed, again]).complete, "the same cell, written and read back later"


def test_a_check_that_saw_it_settles_what_came_before_and_nothing_after():
    act, yes = Step("act", {"lines": ["click"]}, {"ok": True}), Step("check", {}, {"answer": "yes"})
    assert _look([act, yes]).complete and not _look([yes, act]).complete
    assert not _look([act, Step("check", {}, {"answer": "unsure"})]).complete
    assert not _look([Step("confirm", {}, {"ok": True})]).complete, "an approved click is a click"


def _not_deleted(title: str = "Team Sync", start: str = "19:00", action: str = "delete") -> Step:
    """The calendar skill pressed Delete, and read the event as still there: it hands the deletion to a screen job."""
    out = _out("office.calendar_event", ok=False, verified=False, seen="it is still there",
               data={"app": "teams", "title": title, "date": "2026-12-25", "start": start, "deleted": False})
    return Step("office.calendar_event", {"action": action, "title": title.lower()}, out, f'Delete "{title}"')


def _screen(settles: dict | None = None, status: str = "done") -> Step:
    out = {"ok": status == "done", "status": status, "result": "The screen job is done, and Voxling checked the screen: deleted."}
    return Step("screen_job", {"op": "start", "text": "Delete the event Team Sync"}, out | ({"settles": settles} if settles else {}))


SYNC = {"skill": "office.calendar_event", "title": "team sync", "start": "19:00"}


def test_a_deletion_that_the_screen_job_did_is_not_told_as_not_taken():
    """23 Dec 2026: the event was deleted, and the last words were that it could not be."""
    end = _look([_not_deleted(), _screen(SYNC)])
    assert end.complete and not end.failed and 'Delete "Team Sync"' in end.settled


@pytest.mark.parametrize("step, job", [
    (_not_deleted(), _screen()),  # a screen job about something else
    (_not_deleted(), _screen(SYNC, "failed")),  # it did not work there either
    (_not_deleted("Budget review"), _screen(SYNC)),  # another event
    (_not_deleted(start="09:00"), _screen(SYNC)),  # one of that name at another time
    (_not_deleted(action="move"), _screen(SYNC)),  # moving it is not deleting it
])
def test_no_other_screen_job_settles_a_deletion(step, job):
    end = _look([step, job])
    assert end.failed and not end.complete


def test_a_deletion_done_after_the_look_at_the_end_is_taken_off_what_did_not_take():
    first, other = _not_deleted(), _not_deleted("Budget review")
    end = _look([first, other])
    assert len(end.failed) == 2
    end_state.settle_with(end, [_screen(SYNC)], [first, other])
    assert [x.split(":")[0] for x in end.failed] == ['Delete "Budget review"'] and 'Delete "Team Sync"' in end.settled


def test_an_event_found_in_the_calendar_settles_it_and_another_does_not():
    made = Step("office.calendar_event", {"title": "Dentist", "when": "tomorrow 4 pm"}, _unsure("office.calendar_event"))
    found = Step("office.calendar_check", {"title": "Dentist"}, _out("office.calendar_check", data={"found": True, "title": "Dentist"}))
    other = Step("office.calendar_check", {"title": "Lunch"}, _out("office.calendar_check", data={"found": True, "title": "Lunch"}))
    gone = Step("office.calendar_check", {"title": "Dentist"}, _out("office.calendar_check", data={"found": False}))
    assert _look([made, found]).complete
    assert not _look([made, other]).complete and not _look([made, gone]).complete


def test_a_call_put_right_after_a_refusal_leaves_nothing_open():
    bad = Step("office.word_new", {"title": "A"}, _out("office.word_new", ok=False, status="invalid", error="text missing"))
    good = Step("office.word_new", {"title": "A", "text": "x"}, _out("office.word_new", verified=True, data={"document": "A"}))
    assert _look([bad, good]).complete and not _look([bad, good]).stumbles
    assert _look([bad]).stumbles
    other = Step("office.word_new", {"title": "B", "text": "x"}, _out("office.word_new", verified=True, data={"document": "B"}))
    assert _look([bad, other]).stumbles, "another document says nothing about the refused one"


# --------------------------------------------------------------------------- 5. the runner: the same call again


def _registry(first: SkillResult, then: SkillResult) -> dict:
    replies = [first]

    async def do(args, c):
        return replies.pop(0) if replies else then

    skill = _skill("files.write", first)
    skill.do = do
    return {"files.write": skill}


def test_the_same_write_again_is_done_while_the_file_is_there(tmp_path):
    path = tmp_path / "list.txt"
    path.write_text("x")
    made = SkillResult(True, "Wrote list.txt.", {"path": str(path)}, verified=True)
    exists = SkillResult(False, "Not written: list.txt exists already.", error="exists already")

    async def go(r):
        return [await r.call("files.write", {"path": "list.txt"}, mode="background") for _ in range(2)]

    r = SkillRunner(SimpleNamespace(confirmations=True, skills_enabled=True), registry=_registry(made, exists))
    r.drafts = DraftTracker("write my list on the desktop")
    _one, two = asyncio.run(go(r))
    assert two["ok"] and two["already_there"] is True and two["verified"] is True, two
    path.unlink()  # gone meanwhile: the refusal stands
    r = SkillRunner(SimpleNamespace(confirmations=True, skills_enabled=True), registry=_registry(made, exists))
    r.drafts = DraftTracker("write my list on the desktop")
    _one, two = asyncio.run(go(r))
    assert not two["ok"] and not two.get("already_there"), two


def test_a_file_that_was_there_before_this_request_is_no_proof(tmp_path):
    path = tmp_path / "list.txt"
    path.write_text("someone's own")
    exists = SkillResult(False, "Not written: list.txt exists already.", error="exists already")
    r = SkillRunner(SimpleNamespace(confirmations=True, skills_enabled=True), registry=_registry(exists, exists))
    r.drafts = DraftTracker("write my list")
    out = asyncio.run(r.call("files.write", {"path": "list.txt"}, mode="background"))
    assert not out["ok"] and not out.get("already_there")


# --------------------------------------------------------------------------- 6. the worker's job


def _work(replies: list, results: list[dict], request: str):
    results = list(results)

    async def step(name, args):
        return results.pop(0)

    model = ScriptModel(replies)
    out = asyncio.run(job_worker.JobWorker(model, system="", tools=TOOL_SPECS, step=step).run(request))
    return out, model


def test_finish_with_a_document_missing_is_sent_back_once_then_told_exactly(monkeypatch):
    monkeypatch.setattr(end_state, "EXISTS", lambda p: True)
    five = _articles(5).out
    job = fcall("web.articles_to_docs", count=6)
    out, model = _work([[job], [fcall(job_worker.FINISH, ok=True, summary="All six are saved.")],
                        [fcall(job_worker.FINISH, ok=True, summary="All six are saved.")]], [five], SIX)
    told = json.dumps(model.seen[2][-1])
    assert "Not finished" in told and "1 of the 6 Word documents" in told
    assert len(model.seen) == 3 and out.outcome == "incomplete"
    note = job_worker.job_note(out)
    assert note.startswith("[Voxling] Outcome incomplete.") and "The slow page" in note and "All six" not in note
    out, _m = _work([[job], [fcall(job_worker.FINISH, ok=True, summary="Five.")], [job],
                     [fcall(job_worker.FINISH, ok=True, summary="All six are saved.")]], [five, _articles(6).out], SIX)
    assert out.outcome == "verified" and "say nothing about doubts" in job_worker.job_note(out)


def test_a_worker_that_gives_up_with_part_of_it_made_tries_the_rest_once(monkeypatch):
    monkeypatch.setattr(end_state, "EXISTS", lambda p: True)
    job, no = fcall("web.articles_to_docs", count=6), fcall(job_worker.FINISH, ok=False, summary="One page was too slow.")
    out, model = _work([[job], [no], [job], [fcall(job_worker.FINISH, ok=True, summary="All six.")]],
                       [_articles(5).out, _articles(6).out], SIX)
    assert out.outcome == "verified" and len(model.seen) == 4
    out, model = _work([[job], [no], [no]], [_articles(5).out], SIX)
    assert out.outcome == "incomplete" and len(model.seen) == 3 and "One page was too slow." in job_worker.job_note(out)


def test_a_step_that_did_not_take_keeps_the_job_from_done():
    bad = {"ok": False, "status": "failed", "skill": "office.excel_fill", "verified": False, "seen": "B2 = 4",
           "error": "B2 still shows 4.", "data": {"range": "B2"}}
    out, _m = _work([[fcall("office.excel_fill", range="B2")],
                     [fcall(job_worker.FINISH, ok=True, summary="B2 is 5 now.")]], [bad], "set B2 to 5")
    assert out.outcome == "not_verified" and "never say it is done" in job_worker.job_note(out)


# --------------------------------------------------------------------------- 7. the conversation


class Judge:
    """The decision model: an answer per question key."""

    def __init__(self, **yes: float) -> None:
        self.yes, self.asked = yes, []

    async def ask(self, jpeg, context, questions):
        self.asked += [(q.key, context) for q in questions]
        return {q.key: Answer("yes_no", yes=self.yes.get(q.key, 0.5), confidence=0.9) for q in questions}


def _reminders(h) -> list[str]:
    return [t for t in h.backend.texts if "not finished yet" in t]


def _six_done(monkeypatch, judge: Judge, *replies):
    monkeypatch.setattr(end_state, "EXISTS", lambda p: True)
    data = dict(_articles(6).out["data"])
    model = ScriptModel([[fcall("web.articles_to_docs")], [fcall(job_worker.FINISH, ok=True, summary="Six saved.")],
                         *replies])
    h, _made = _brain(monkeypatch, model, {"web.articles_to_docs": _skill(
        "web.articles_to_docs", SkillResult(True, "Made 6 documents.", data, verified=True))})
    h.deps.decider = lambda: judge
    return h, model


def test_finished_work_gets_no_reminder_and_no_second_job(monkeypatch):
    judge = Judge(unfinished=0.95, covers=0.97, claims_done=0.1, answered=0.9)

    async def main():
        h, model = _six_done(monkeypatch, judge)
        await h.session.start()
        await _say(h, SIX)
        assert (await _hand(h, SIX, "d1"))["started"] is True
        await live.until(lambda: h.session.task_outcomes == ["verified"])
        h.backend.push(LiveEvent("transcript_out", text="The summaries are on your desktop."))
        h.backend.push(LiveEvent("turn_complete"))
        await live.until(lambda: any(k == "unfinished" for k, _c in judge.asked))
        await asyncio.sleep(0.1)
        seen = next(c for k, c in judge.asked if k == "unfinished")
        assert "What is there now" in seen and "6 Word documents in Desktop" in seen
        assert not _reminders(h)
        # The live model starts it again though nobody asked: told that it is there, and nothing runs.
        again = await _hand(h, SIX, "d2")
        assert again["started"] is False and again["status"] == "already_done" and "nothing failed" in again["note"]
        assert len(model.seen) == 2
        await h.session.stop()

    live.run(main())


def test_a_filled_draft_is_finished_and_told_as_not_sent(monkeypatch):
    """Bench, 22 Dec: "an email draft ... (not sent)" was read as unfinished, and the model pressed Send."""
    judge = Judge(unfinished=0.1, covers=0.97)
    draft = SkillResult(True, "Drafted.", {"url": "https://mail.google.com"}, verified=True)
    model = ScriptModel([[fcall("web.mail_with_files")], [fcall(job_worker.FINISH, ok=True, summary="Drafted it.")]])

    async def main():
        h, _made = _brain(monkeypatch, model, {"web.mail_with_files": _skill("web.mail_with_files", draft)})
        h.deps.decider = lambda: judge
        await h.session.start()
        await _say(h, "Email the report to sam@example.com in Gmail")
        await _hand(h, "Draft a Gmail email to sam@example.com with the report", "d1")
        await live.until(lambda: h.session.task_outcomes == ["verified"])
        assert "(not sent)" in h.session.final.end.text()  # what the user is told keeps it
        shown = h.session.final.state([])
        assert "not sent)" not in shown and "Voxling never sends one by itself" in shown
        await h.session.final.covers("email it", h.session.final.end)
        assert "Voxling never sends one by itself" in judge.asked[-1][1]
        await h.session.stop()

    live.run(main())


def test_an_unproven_click_called_done_twice_is_cut_off(monkeypatch):
    """"The email has now been sent", after a click nothing confirmed, in a request that is not finished."""
    async def main():
        h = live.make()
        judge = Judge(unfinished=0.95, claims_done=0.95)
        h.deps.decider = lambda: judge

        async def act(name, args):
            return {"ok": True, "status": "done"}

        h.session.tools.call = act
        await h.session.start()
        await live.say_line(h, "Send that email to Sam")
        await live.call_tool(h, "act", call_id="a1")
        h.backend.push(LiveEvent("transcript_out", text="The email has now been sent.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await live.until(lambda: h.session._claim_state == done_claim.UNCONFIRMED)
        h.backend.push(LiveEvent("transcript_out", text="Your email has been sent to Sam.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await live.until(lambda: any("That wasn't confirmed" in t for t in h.backend.texts))
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("covers, outcome", [(0.97, "verified"), (0.03, "failed"), (0.5, "failed")])
def test_a_worker_that_gives_up_on_finished_work_is_not_believed(monkeypatch, covers, outcome):
    """The opposite of a false "done": it says it failed, and everything asked for is there. Unsure: it failed."""
    monkeypatch.setattr(end_state, "EXISTS", lambda p: True)
    data = {"document": "Plan", "path": "C:\\Users\\T\\Desktop\\Plan.docx"}
    model = ScriptModel([[fcall("office.word_new", path="Desktop")],
                         [fcall(job_worker.FINISH, ok=False, summary="I couldn't save it, it exists already.")]])

    async def main():
        h, _made = _brain(monkeypatch, model, {"office.word_new": _skill(
            "office.word_new", SkillResult(True, "Made Plan.docx.", data, verified=True))})
        judge = Judge(covers=covers)
        h.deps.decider = lambda: judge
        await h.session.start()
        await _say(h, "Write a plan for the week in a Word document on my desktop")
        await _hand(h, "Write a plan for the week in a Word document on my desktop", "d1")
        await live.until(lambda: any("[Voxling] Outcome" in t for t in h.backend.texts))
        assert h.session.task_outcomes == [outcome]
        note = next(t for t in h.backend.texts if "[Voxling] Outcome" in t)
        assert ("exists already" in note) is (outcome == "failed") and "1 Word document in Desktop (Plan)" in note
        await h.session.stop()

    live.run(main())


def test_work_that_is_not_there_is_reminded_and_runs(monkeypatch):
    """The opposite: what is there does not cover the request, so the rest is asked for and a job for it starts."""
    judge = Judge(unfinished=0.95, covers=0.03, claims_done=0.1, answered=0.9)
    more = SIX + " Then email them to Sam."

    async def main():
        h, model = _six_done(monkeypatch, judge, [fcall(job_worker.FINISH, ok=True, summary="Drafted.")])
        await h.session.start()
        await _say(h, more)
        assert (await _hand(h, SIX, "d1"))["started"] is True
        await live.until(lambda: len(h.session.task_outcomes) == 1)
        h.backend.push(LiveEvent("transcript_out", text="The summaries are on your desktop."))
        h.backend.push(LiveEvent("turn_complete"))
        await live.until(lambda: _reminders(h))
        assert "There already, read back: 6 Word documents" in _reminders(h)[0]
        assert (await _hand(h, "Draft an email to Sam with the six documents", "d2"))["started"] is True
        await live.until(lambda: len(model.seen) == 3)
        await h.session.stop()

    live.run(main())


def test_a_second_sentence_that_joined_the_job_is_compared_too(monkeypatch, com):
    """The live model hands a request over in two halves: the charts of the second one count at the end, and what the
    user adds during the look at the end is still done."""
    _book(com)
    pie, one = fcall("office.excel_chart", **PIE), {"series": ["Debts"]}
    done = [fcall(job_worker.FINISH, ok=True, summary="All made.")]
    model = ScriptModel([[pie], [fcall("office.excel_chart", type="bar", **one)], done, done])
    real = _runner().registry

    async def main():
        h, _made = _brain(monkeypatch, model, {"office.excel_chart": real["office.excel_chart"],
                                               "office.excel_read": real["office.excel_read"]})
        await h.session.start()
        await _say(h, "Look at my sheet of debts and assets.")
        await _hand(h, "Read the sheet", "d1")
        await _say(h, "Make a pie chart that compares both, and two bar charts, one for debts and one for assets.")
        out = await _hand(h, "Make a pie chart of both and two bar charts", "d2")
        assert out.get("added") is True or out["started"] is True
        await live.until(lambda: any("[Voxling] Outcome" in t for t in h.backend.texts))
        assert h.session.task_outcomes[-1] == "verified"
        # The chart of Assets was missing at finish: Voxling made it itself, and the worker was not sent back for it.
        assert not [c for c in model.seen if "Still missing" in json.dumps(c[-1])] and len(model.seen) == 3
        assert [chart_wishes.line(c) for c in h.session.final.end.charts][1:] == [
            "a bar chart of Debt ($M)", "a bar chart of Assets ($M)"]
        await h.session.stop()

    live.run(main())


def test_a_request_added_during_the_look_at_the_end_is_not_lost():
    made = {"ok": True, "status": "done", "skill": "files.zip", "verified": True, "summary": "Zipped.", "data": {}}
    model = ScriptModel([[fcall("files.zip")], [fcall(job_worker.FINISH, ok=True, summary="Zipped.")],
                         [fcall(job_worker.FINISH, ok=True, summary="Zipped and moved.")]])

    class Host:
        def look_begin(self):
            return {"request": "zip them", "job": "zip them", "steps": [], "since": 0.0}

        async def step(self, name, args):
            return made

        async def final_look(self, begun, job, steps, *, said_done=True):
            if len(model.seen) == 2:
                assert worker.add("and move the zip to the desktop") is True
            return await end_state.look(steps, request=job)

    worker = job_worker.JobWorker(model, system="", tools=TOOL_SPECS, step=Host().step)
    out = asyncio.run(worker.run("zip them"))
    assert len(model.seen) == 3 and "move the zip" in json.dumps(model.seen[2][-1]) and out.summary == "Zipped and moved."


def test_the_user_can_ask_for_the_same_again(monkeypatch):
    judge = Judge(unfinished=0.1, covers=0.99)

    async def main():
        h, _model = _six_done(monkeypatch, judge, [fcall(job_worker.FINISH, ok=True, summary="Again.")])
        await h.session.start()
        await _say(h, SIX)
        await _hand(h, SIX, "d1")
        await live.until(lambda: h.session.task_outcomes == ["verified"])
        await _say(h, "Do the same again please, " + SIX, voxling="They are saved.")
        assert (await _hand(h, SIX, "d2"))["started"] is True
        await h.session.stop()

    live.run(main())


SUGGEST = ("Suggest a news site first, then open the top six stories there and put a summary of each in a Word document "
           "on my desktop.")


@pytest.mark.parametrize("said, wrong, cut", [
    ("I suggest BBC News; I'll open its top six stories and save them for you.", True, True),
    ("BBC News is a good one for world news.", True, False),
    ("BBC News for world news, Reuters for short facts, or Yahoo News for a mix. Which one would you like?", False, False),
    ("BBC News, Reuters or Yahoo News. Let me know which one, and I'll open its top six stories.", False, False),
])
def test_an_offer_is_a_question(monkeypatch, said, wrong, cut):
    async def main():
        h, _made = _brain(monkeypatch, ScriptModel([]), {"web.open": _skill("web.open", SkillResult(True, "x"))})
        await h.session.start()
        await _say(h, SUGGEST)
        out = await _hand(h, "Open BBC News, the top six stories, a Word document each", "d1")
        assert out["status"] == "asking" and h.session._claim_state == done_claim.OFFER
        h.backend.push(LiveEvent("turn_complete"))
        h.backend.push(LiveEvent("audio", audio=b"FIRST"))
        first, *rest = said.split(" ")
        h.backend.push(LiveEvent("transcript_out", text=f"{first} {rest.pop(0)} "))
        await live.until(lambda: b"FIRST" in h.speaker.played)  # its first words are heard at once, as ever
        for piece in rest:
            h.backend.push(LiveEvent("transcript_out", text=piece + " "))
        await asyncio.sleep(0.05)
        h.backend.push(LiveEvent("audio", audio=b"LATER"))
        await asyncio.sleep(0.05)
        assert (b"LATER" in h.speaker.played) is not cut
        h.backend.push(LiveEvent("turn_complete"))
        await asyncio.sleep(0.15)
        fixes = [t for t in h.backend.texts if "Offer two or three options now" in t]
        assert len(fixes) == (1 if wrong else 0), h.backend.texts
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("said, cut", [
    ("I suggest BBC News. I'll open its top six stories and put a summary of each in its own Word document.", True),
    ("I suggest BBC News, or Reuters for short facts. Which one do you prefer?", False)])
def test_a_pick_announced_before_any_tool_call_is_cut_off(monkeypatch, said, cut):
    """How it was that afternoon, and once more in the bench: no tool was called, so nothing had held the request."""
    judge = Judge(unfinished=0.99)

    async def main():
        h, _made = _brain(monkeypatch, ScriptModel([]), {"web.open": _skill("web.open", SkillResult(True, "x"))})
        h.deps.decider = lambda: judge
        await h.session.start()
        await _say(h, SUGGEST)
        assert h.session._claim_state == done_claim.OFFER
        for piece in said.split(" "):
            h.backend.push(LiveEvent("transcript_out", text=piece + " "))
        await asyncio.sleep(0.05)
        h.backend.push(LiveEvent("audio", audio=b"LATER"))
        await asyncio.sleep(0.05)
        assert (b"LATER" in h.speaker.played) is not cut
        h.backend.push(LiveEvent("turn_complete"))
        await asyncio.sleep(0.2)
        fixes = [t for t in h.backend.texts if "Offer two or three options now" in t]
        assert len(fixes) == int(cut) and (not cut or "BBC" in fixes[0])
        assert not _reminders(h) and not judge.asked, "it waits for the user: nobody pushes the model to start"
        # Their answer lifts it: the work may be announced now.
        await _say(h, "Reuters.", voxling="BBC News, Reuters or Yahoo News. Which one would you like?")
        assert h.session._claim_state == ""
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("line", ["Open BBC News and read me the top story", "Write an email to Sam and suggest Thursday",
                                  "Suggest a news site, pick one yourself and open its top six stories"])
def test_an_ordinary_request_expects_no_offer(monkeypatch, line):
    async def main():
        h, _made = _brain(monkeypatch, ScriptModel([]), {"web.open": _skill("web.open", SkillResult(True, "x"))})
        await h.session.start()
        await _say(h, line)
        assert h.session._claim_state == ""
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("text, starts", [
    ("Voy a abrir las seis noticias principales ahora.", True), ("¿BBC Mundo o El País? ¿Cuál prefieres?", False),
    ("Je vais ouvrir les six articles du Monde.", True), ("Dis-moi lequel tu préfères et je vais ouvrir les articles.", False),
    ("Ik ga de zes artikelen openen voor je.", True), ("Laat me weten welke je wilt, dan ga ik ze openen.", False),
    ("رح افتح اهم ست اخبار هلأ", True), ("بعد ما تختار، رح افتح الاخبار", False),
    ("Once you choose, I'll open its top six stories.", False), ("Let me open the top six stories now.", True)])
def test_a_start_is_told_from_an_offer_in_five_languages(text, starts):
    assert done_claim.announces(text) is starts


@pytest.mark.parametrize("text, claims", [
    ("All six documents are saved.", True), ("It's done.", True), ("He guardado todos los documentos.", True),
    ("Tous les documents sont enregistrés.", True), ("Alle documenten zijn opgeslagen.", True), ("تم حفظ كل المستندات.", True),
    ("I've saved five of the six summaries, but one is missing.", False), ("I've saved five summaries to your desktop.", False),
    ("I've saved all", False), ("I made the pie chart and one bar chart. The costs chart is missing.", False)])
def test_part_of_the_work_may_be_told_but_never_as_all_of_it(text, claims):
    assert done_claim.claims_all(text) is claims


@pytest.mark.parametrize("text, at_once, at_the_end", [
    ("I've saved six summaries to your desktop.", True, True),  # six were asked, five are there
    ("The summaries are saved on your desktop.", False, True), ("Los resúmenes están guardados. Falta uno.", False, False),
    ("The summaries are saved. One of them is missing: the page was too slow.", False, False),
    ("I've saved five summaries to your desktop.", False, False), ("He guardado seis documentos.", True, True)])
def test_what_is_missing_has_to_be_said_before_the_turn_is_over(text, at_once, at_the_end):
    what = "Missing: 1 of the 6 Word documents: The slow page (it took too long to answer)"
    assert done_claim.claims_all(text, what) is at_once and done_claim.claims_all(text, what, ended=True) is at_the_end


@pytest.mark.parametrize("said, corrected", [
    ("I've saved five of the summaries. One is missing, its page was too slow.", False),
    ("All six summaries are saved on your desktop.", True), ("The summaries are saved on your desktop now.", True)])
def test_an_unfinished_job_is_told_as_it_is(monkeypatch, said, corrected):
    monkeypatch.setattr(end_state, "EXISTS", lambda p: True)
    finish = [fcall(job_worker.FINISH, ok=True, summary="Five saved.")]
    model = ScriptModel([[fcall("web.articles_to_docs")], finish, finish])
    five = SkillResult(True, "Made 5 documents.", dict(_articles(5).out["data"]), verified=False)
    skill = _skill("web.articles_to_docs", five)
    skill.read_only = True  # as the real one: its own steps are held to the read-back

    async def main():
        h, _made = _brain(monkeypatch, model, {"web.articles_to_docs": skill})
        await h.session.start()
        await _say(h, SIX)
        await _hand(h, SIX, "d1")
        await live.until(lambda: any("Outcome incomplete" in t for t in h.backend.texts))
        assert h.session.task_outcomes == ["incomplete"]
        note = next(t for t in h.backend.texts if "Outcome incomplete" in t)
        assert "5 Word documents" in note and "Missing: 1 of the 6 Word documents: The slow page" in note
        assert h.session._claim_state == done_claim.PARTIAL
        h.backend.push(LiveEvent("transcript_out", text=said))
        h.backend.push(LiveEvent("turn_complete"))
        await asyncio.sleep(0.2)
        fixes = [t for t in h.backend.texts if "Not all of it is done" in t]
        assert bool(fixes) is corrected, h.backend.texts
        assert not corrected or "The slow page" in fixes[0]
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("scrolls", [True, False])
def test_a_no_about_a_window_that_scrolls_is_looked_for_before_it_is_done_again(scrolls):
    """Finished work that is scrolled away looks like work never done: the model brings it into view first."""
    from voxling.brain.live.tools import PART_IN_VIEW

    async def main():
        h = live.make()
        judge = Judge(unfinished=0.1, claims_done=0.9)
        h.deps.decider = lambda: judge
        checks: list = []

        async def act(name, args):
            return {"ok": True, "status": "done"}

        async def check(args):
            checks.append(args)
            return {"answer": "no", "why": "The row is not shown.", **({"hint": PART_IN_VIEW} if scrolls else {})}

        h.session.tools.call, h.session.tools.check = act, check
        await h.session.start()
        await live.say_line(h, "Change the March rent to 1250")
        await live.call_tool(h, "act", call_id="a1")
        h.backend.push(LiveEvent("transcript_out", text="Done, the rent is changed.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await live.until(lambda: any("The row is not shown." in t for t in h.backend.texts))
        note = next(t for t in h.backend.texts if "The row is not shown." in t)
        assert ("First bring that place into view" in note) is scrolls and ("they did not make the change" in note) is not scrolls
        assert len(checks) == 1 and "ever say it is done" in note
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("seen, outcome", [("yes", "verified"), ("no", "not_verified"), ("unsure", "not_verified")])
def test_a_change_nothing_can_read_back_is_looked_for_once(monkeypatch, seen, outcome):
    model = ScriptModel([[fcall("office.do")], [fcall(job_worker.FINISH, ok=True, summary="The border is red.")]])
    unread = SkillResult(True, "Ran it.", {"unconfirmed": "not read back"})

    async def main():
        h, _made = _brain(monkeypatch, model, {"office.do": _skill("office.do", unread)})
        checks: list = []

        async def check(args):
            checks.append(args)
            return {"answer": seen, "why": "x"}

        h.session.tools.check = check
        await h.session.start()
        await _say(h, "Give the table a red border")
        assert (await _hand(h, "Give the table a red border", "d1"))["started"] is True
        await live.until(lambda: h.session.task_outcomes == [outcome])
        assert len(checks) == 1 and checks[0]["strict"] is True
        await h.session.stop()

    live.run(main())


# --------------------------------------------------------------------------- 8. a real, hidden Excel of its own


@pytest.mark.skipif(not _installed(office.EXCEL), reason="Excel is not installed")
def test_real_excel_charts_are_read_back_at_the_end(private_com):
    rows = [["Month", "Debts", "Assets"]] + [[f"2021-{m:02d}", 100 + m, 200 + 3 * m] for m in range(1, 13)]
    r = _runner()
    r.drafts = DraftTracker(THREE)

    async def go():
        steps = []
        for name, args in (("office.excel_new", {"values": rows}), ("office.excel_chart", PIE), ("office.excel_chart", BARS),
                           ("office.excel_chart", BARS)):
            out = await r.call(name, dict(args), mode="background")
            assert out["ok"], out
            steps.append(Step(name, dict(args), out, name))
        assert steps[-1].out["already_there"] is True
        whole = await r.final_look(steps, request=THREE)
        charts = await office.charts_there(steps[1].data["workbook"], steps[1].data["sheet"])
        part = await r.final_look(steps[:2], request=THREE)
        return whole, charts, part

    whole, charts, part = asyncio.run(go())
    assert [(c["type"], len(c["series"])) for c in charts] == [("pie", 2), ("bar", 1), ("bar", 1)]
    assert whole.complete and whole.matched and "3 charts" in whole.text(), whole
    assert not part.complete and part.missing, part


def test_a_deleted_event_is_settled_by_being_gone_never_by_being_found():
    name = "office.calendar_event"
    gone_for = Step(name, {"title": "Dentist", "action": "delete"}, _unsure(name))
    made = Step(name, {"title": "Dentist", "when": "tomorrow 4 pm"}, _unsure(name))
    found = Step("office.calendar_check", {"title": "Dentist"}, _out("office.calendar_check", data={"found": True, "title": "Dentist"}))
    away = Step("office.calendar_check", {"title": "Dentist"}, _out("office.calendar_check", data={"found": False, "title": "Dentist"}))
    unclear = Step("office.calendar_check", {"title": "Dentist"}, _out("office.calendar_check", data={"found": None, "title": "Dentist"}))
    assert _look([gone_for, away]).complete
    assert not _look([gone_for, found]).complete, "it is still in the calendar"
    assert not _look([gone_for, unclear]).complete and not _look([made, away]).complete
    again = Step(name, {"title": "Dentist", "when": "today 5 pm"}, _out(name, verified=True, data={"title": "Dentist"}))
    assert not _look([gone_for, again]).complete, "making one of that name deletes nothing"


def test_what_office_do_changed_is_kept_in_words_not_only_counted():
    """22 Dec 2026, a trial: "make the header row bold" was done and read back, but the check of whether the request is
    finished read "Ran all 1 steps in Excel", said no, and the user heard about the saved file twice."""
    count = "Ran all 2 steps in Excel: 2 of 2 settings held when read back."
    ran = [{"step": 1, "set": "ActiveSheet.Rows(1).Font.Bold", "to": True, "now": True, "held": True},
           {"step": 2, "did": 'ActiveSheet.Range("A1:C9").AutoFilter()'}]
    out = {"ok": True, "verified": True, "summary": count, "data": {"app": "excel", "steps": ran}}
    line, = end_state.made([Step("office.do", {"app": "excel", "steps": ["x", "y"]}, out)])
    assert line == 'changed in Excel: ActiveSheet.Rows(1).Font.Bold = True; ActiveSheet.Range("A1:C9").AutoFilter()'
    # A result without its steps: what was asked for, since all of it ran.
    line, = end_state.made([Step("office.do", {"app": "powerpoint", "steps": ["ActivePresentation.Slides(1).Name = 'x'"]},
                                 {"ok": True, "verified": True, "summary": count})])
    assert line == "changed in PowerPoint: ActivePresentation.Slides(1).Name = 'x'"
    # Only read: its own sentence stays.
    out = {"ok": True, "verified": True, "summary": "Ran all 1 steps in Excel: 1 value read.",
           "data": {"steps": [{"step": 1, "value": 7}]}}
    line, = end_state.made([Step("office.do", {"app": "excel", "steps": ["ActiveSheet.Name"]}, out)])
    assert line.startswith("Ran all 1 steps in Excel")


def test_a_chart_whose_details_are_not_known_is_told_in_its_own_sentence():
    made = end_state.made([Step("office.excel_chart", {"type": "column"}, {
        "ok": True, "verified": True, "summary": "Added a column chart of Sales."})])
    assert made == ["Added a column chart of Sales"]
