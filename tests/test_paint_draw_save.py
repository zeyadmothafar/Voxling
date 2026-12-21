"""Drawing in Paint never asks where to save, "don't save it" is an answer, and the question never loops.

User test, 21 Dec 2026: "Open Paint and draw three circles: a red, a blue and a black circle." draw.picture
asked "Where should I save it?" five times (every drawing was a saving skill), "Don't save it, just draw
the circles" was no answer (a new request that asked again), the model then claimed the tool "insists on
a location", and fell back to a 70 s screen job that drew nothing.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from voxling.core import private, save_place
from voxling.core.save_place import NO_FILE, Place, SaveJob, answer_of, asks_to_save, understand
from voxling.skills import draw
from voxling.skills import files as _files  # noqa: F401 - registers files.write
from voxling.skills.base import REGISTRY
from voxling.skills.runner import DraftTracker, SkillRunner
from voxling.win import paint as live_paint

THREE_CIRCLES = [
    {"type": "circle", "center": [200, 500], "radius": 120, "fill": "red"},
    {"type": "circle", "center": [500, 500], "radius": 120, "fill": "blue"},
    {"type": "circle", "center": [800, 500], "radius": 120, "fill": "black"},
]
THE_REQUEST = "I want you to open Paint. And draw three circles. A red circle, blue circle, and a black circle."


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "profile"
    for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"):
        (h / name).mkdir(parents=True)
    return h


@pytest.fixture(autouse=True)
def live(monkeypatch):
    """Drawing live in Paint is recorded, never done: it reports every step drawn."""
    state = SimpleNamespace(calls=[], report=live_paint.LiveReport(
        ok=True, started=False, resized=True, canvas=(1600, 1000), area=(0, 0, 1600, 1000), ops=40, done=40,
        seconds=4.0))

    def fake(args, picture, stop):
        state.calls.append(args)
        return state.report

    monkeypatch.setattr(draw, "_live_route", fake)
    return state


@pytest.fixture(autouse=True)
def opened(monkeypatch):
    paths: list[Path] = []

    def fake(path):
        paths.append(Path(path))
        return True

    monkeypatch.setattr(draw, "_launch_paint", fake)
    return paths


def _settings(**kw):
    values = {"save_ask": True, "save_folder": "", "confirmations": True, "provider": "gemini:chat"}
    values.update(kw)
    return SimpleNamespace(**values)


def _runner(home: Path, **settings) -> SkillRunner:
    return SkillRunner(_settings(**settings), home=home,
                       registry={"draw.picture": REGISTRY["draw.picture"], "files.write": REGISTRY["files.write"]})


def _call(r: SkillRunner, name: str, args: dict) -> dict:
    async def approve(_request):
        return True

    return asyncio.run(r.call(name, args, mode="background", confirm=approve))


def _files_in(home: Path) -> list[Path]:
    return [p for p in home.rglob("*") if p.is_file()]


# =========================================================================== "don't save it", in every language


@pytest.mark.parametrize("said", [
    # English
    "Don't save it, just draw the circles.", "don't save it", "no need to save it", "just draw it", "no",
    "nowhere", "do not save it", "you don't need to save it",
    # Arabic
    "لا تحفظها، بس ارسم الدوائر", "لا تحفظه", "مش لازم تحفظها", "بدون حفظ", "بس ارسم", "لا",
    # Spanish
    "no lo guardes, solo dibuja los círculos", "no hace falta guardarlo", "solo dibújalo", "sin guardar",
    # French
    "ne l'enregistre pas, dessine juste les cercles", "pas besoin de l'enregistrer", "dessine-le juste",
    "nulle part",
    # Dutch
    "sla het niet op, teken gewoon de cirkels", "niet opslaan", "teken het gewoon", "hoeft niet",
])
def test_dont_save_it_answers_the_question_as_no_file(said):
    assert answer_of(said) == Place(NO_FILE)


@pytest.mark.parametrize("said, kind", [
    ("desktop", "known"), ("no need, on the desktop", "known"), ("على سطح المكتب", "known"),
    ("en el escritorio", "known"), ("sur le bureau", "known"), ("op het bureaublad", "known"),
    ("wherever you like", "default"),
])
def test_a_real_place_still_wins(said, kind):
    assert answer_of(said).kind == kind


def test_a_line_that_is_no_answer_stays_no_answer():
    assert answer_of("I don't know") is None and answer_of("what?") is None


@pytest.mark.parametrize("request_text, wants", [
    (THE_REQUEST, False),
    ("Open Paint and draw three circles", False), ("draw a cat", False), ("ارسم ثلاث دوائر في الرسام", False),
    ("dibuja tres círculos en Paint", False), ("dessine trois cercles dans Paint", False),
    ("teken drie cirkels in Paint", False),
    ("draw a cat and save it", True), ("draw a house and export it as a PNG", True),
    ("ارسم قطة واحفظها", True), ("dibuja un gato y guárdalo", True), ("dessine un chat et enregistre-le", True),
    ("teken een kat en sla hem op", True),
    ("draw a cat, don't save it", False), ("ارسم قطة ولا تحفظها", False), ("dibuja un gato y no lo guardes", False),
    ("dessine un chat mais ne l'enregistre pas", False), ("teken een kat en sla het niet op", False),
    ("draw a cat and put it on the desktop", True),
])
def test_a_request_asks_for_a_file_only_in_so_many_words(request_text, wants):
    assert SaveJob(request_text).wants_file() is wants


def test_dont_save_in_a_request_is_no_file_whatever_place_it_names():
    assert understand("draw a cat but don't save it on the desktop") == [Place(NO_FILE)]
    assert not asks_to_save("draw a cat but don't save it")


# =========================================================================== drawing on Paint's canvas


def test_drawing_on_the_canvas_never_asks_and_saves_nothing(home, live, opened):
    r = _runner(home)
    r.drafts = DraftTracker(THE_REQUEST)
    out = _call(r, "draw.picture", {"shapes": THREE_CIRCLES})
    assert out["status"] == "done" and out["ok"], out
    assert "needs_place" not in out.get("data", {})
    assert _files_in(home) == [], "nothing is saved in Desktop, Documents or Pictures"
    assert out["data"]["saved"] is False and "path" not in out["data"] and "saved_to" not in out["data"]
    assert out["data"]["drawn_in_paint"] is True and out["data"]["shapes_drawn"] == 3
    assert "No file was saved" in out["summary"] and "Tell the user where" not in out["summary"]
    assert len(live.calls) == 1 and live.calls[0]["shapes"] == THREE_CIRCLES
    assert opened == [], "drawn live, never opened as a file"


def test_a_path_the_model_made_up_is_dropped_when_the_user_asked_for_no_file(home):
    r = _runner(home)
    r.drafts = DraftTracker(THE_REQUEST)
    out = _call(r, "draw.picture", {"shapes": THREE_CIRCLES, "path": "Desktop"})
    assert out["ok"] and _files_in(home) == [], "\"I'll put it on the desktop\" is not the user's choice"


def test_when_paint_cannot_be_drawn_in_live_the_picture_opens_unsaved_outside_the_users_folders(home, live, opened):
    live.report = live_paint.LiveReport(ok=False, reason="no classic Paint here")
    r = _runner(home)
    r.drafts = DraftTracker(THE_REQUEST)
    out = _call(r, "draw.picture", {"shapes": THREE_CIRCLES})
    assert out["ok"] and out["data"]["opened"] is True and _files_in(home) == []
    (shown,) = opened
    assert home not in shown.parents and shown.suffix == ".png", "a throwaway copy in the temp folder"
    assert "unsaved picture" in out["summary"]


def test_open_in_clipboard_needs_no_file_either(home, monkeypatch):
    monkeypatch.setattr(draw, "_copy_picture", lambda img: True)
    r = _runner(home)
    r.drafts = DraftTracker("draw a house so I can paste it into Paint")
    out = _call(r, "draw.picture", {"shapes": [{"type": "house", "box": [100, 100, 900, 900]}],
                                    "open_in": "clipboard"})
    assert out["ok"] and out["data"]["copied"] is True and _files_in(home) == []


def test_draw_and_save_it_asks_where_and_dont_save_it_then_draws_without_a_file(home, live):
    r = _runner(home)
    r.drafts = DraftTracker("draw three circles in Paint and save it")
    out = _call(r, "draw.picture", {"shapes": THREE_CIRCLES})
    assert out["status"] == "asking" and out["data"]["question"] == save_place.QUESTION
    assert live.calls == [], "nothing drawn before the answer"
    assert r.drafts.save.hear("Don't save it, just draw the circles."), "the answer, not a new request"
    out = _call(r, "draw.picture", {"shapes": THREE_CIRCLES})
    assert out["ok"] and _files_in(home) == [] and len(live.calls) == 1


def test_draw_and_save_it_on_the_desktop_saves_there_without_asking(home):
    r = _runner(home)
    r.drafts = DraftTracker("draw three circles in Paint and save it on the desktop")
    out = _call(r, "draw.picture", {"shapes": THREE_CIRCLES})
    assert out["ok"], out
    saved = Path(out["data"]["path"])
    assert saved.parent == home / "Desktop" and saved.is_file() and out["data"]["saved_to"] == str(saved)


def test_only_save_it_is_a_file_so_it_asks(home):
    r = _runner(home)
    r.drafts = DraftTracker("draw a cat")
    out = _call(r, "draw.picture", {"shapes": [{"type": "cat", "box": [100, 100, 900, 900]}], "open_in": "none"})
    assert out["status"] == "asking"


# =========================================================================== a file that must be a file


def test_dont_save_it_for_a_real_file_says_why_once_then_stops(home):
    r = _runner(home)
    r.drafts = DraftTracker("write a poem in a text file")
    out = _call(r, "files.write", {"path": "poem.txt", "text": "roses"})
    assert out["status"] == "asking" and out["data"]["question"] == save_place.QUESTION
    assert r.drafts.save.hear("don't save it")
    out = _call(r, "files.write", {"path": "poem.txt", "text": "roses"})
    assert out["status"] == "asking" and out["data"]["question"] == save_place.MUST_SAVE, "one plain why"
    assert "only be made as a file" in save_place.MUST_SAVE
    assert r.drafts.save.hear("no")
    out = _call(r, "files.write", {"path": "poem.txt", "text": "roses"})
    assert out["status"] == "denied" and not out["ok"], "settled: not asked a third time"
    assert "the user said not to save it" in out["summary"]
    assert _files_in(home) == []


def test_dont_save_it_for_a_real_file_then_a_place_saves_it_there(home):
    r = _runner(home)
    r.drafts = DraftTracker("make a note, don't save it")
    out = _call(r, "files.write", {"path": "note.txt", "text": "x"})
    assert out["data"]["question"] == save_place.MUST_SAVE
    assert r.drafts.save.hear("ok, on the desktop")
    out = _call(r, "files.write", {"path": "note.txt", "text": "x"})
    assert out["ok"] and (home / "Desktop" / "note.txt").is_file()


# =========================================================================== no loop


def test_calling_again_with_nothing_new_from_the_user_asks_nothing_new(home):
    r = _runner(home)
    r.drafts = DraftTracker("draw a cat and save it")
    first = _call(r, "draw.picture", {"shapes": THREE_CIRCLES})
    assert first["status"] == "asking" and not first["data"].get("already_asked")
    for _ in range(4):
        again = _call(r, "draw.picture", {"shapes": THREE_CIRCLES, "path": "Desktop"})
        assert again["status"] == "asking" and again["data"]["already_asked"] is True
        assert "still waiting" in again["summary"] and "never choose one yourself" in again["summary"]
        assert "Do not ask again" in again["summary"]
    assert _files_in(home) == [], "the model's own \"desktop\" is no answer"


@pytest.mark.parametrize("text", [save_place.asking_result(save_place.QUESTION, "draw.picture")["summary"],
                                  save_place.asking_result(save_place.QUESTION, "draw.picture", again=True)["summary"]])
def test_the_result_never_tells_the_model_the_tool_insists_on_a_place(text):
    assert "insists on a place" not in text.replace("never say the tool needs or insists on a place", "")
    assert "yourself" in text


def test_an_answer_that_is_not_understood_gets_one_plainer_question_then_it_is_settled(home):
    r = _runner(home)
    r.drafts = DraftTracker("write a poem in a text file")
    assert _call(r, "files.write", {"path": "poem.txt", "text": "a"})["data"]["question"] == save_place.QUESTION
    assert not r.drafts.save.hear("hmm what?")
    job = r.drafts.save.after_unanswered("hmm what?")
    r.drafts = DraftTracker("hmm what?")
    r.drafts.save = job
    out = _call(r, "files.write", {"path": "poem.txt", "text": "a"})
    assert out["data"]["question"] == save_place.ASK_AGAIN
    assert not r.drafts.save.hear("blah")
    job = r.drafts.save.after_unanswered("blah")
    r.drafts = DraftTracker("blah")
    r.drafts.save = job
    out = _call(r, "files.write", {"path": "poem.txt", "text": "a"})
    assert out["ok"] and (home / "Documents" / "Voxling" / "poem.txt").is_file(), "settled: the Settings folder"


def test_in_a_private_conversation_an_unanswered_question_saves_nothing(home, monkeypatch):
    monkeypatch.setattr(private, "active", lambda: True)
    r = _runner(home, save_ask=False)
    r.drafts = DraftTracker("write a poem in a text file")
    r.drafts.save = SaveJob("write a poem in a text file", unanswered=2)
    out = _call(r, "files.write", {"path": "poem.txt", "text": "a"})
    assert out["status"] == "denied" and "nothing was saved" in out["summary"] and _files_in(home) == []


def test_a_job_that_was_waiting_keeps_the_earlier_request(home):
    job = SaveJob("draw a cat and save it")
    job.asked = True
    nxt = job.after_unanswered("uh, what?")
    assert nxt.unanswered == 1 and nxt.wants_file() and not nxt.waiting


# =========================================================================== the live conversation


async def _skill(h, call_id: str, name: str, args: dict) -> dict:
    from voxling.brain.live.base import LiveEvent
    from tests.test_live_session import until

    h.backend.push(LiveEvent("tool_call", call_id=call_id, name="skill", args={"name": name, "args": json.dumps(args)}))
    await until(lambda: h.backend.result(call_id) is not None)
    return h.backend.result(call_id)


def test_live_open_paint_and_draw_three_circles_draws_at_once(home, live):
    from tests.test_live_session import make, run, say_line

    async def main():
        h = make(skills={"draw.picture": REGISTRY["draw.picture"]}, save_ask=True)
        h.session.tools.skills.home = home
        await h.session.start()
        try:
            await say_line(h, THE_REQUEST)
            out = await _skill(h, "d1", "draw.picture", {"shapes": THREE_CIRCLES})
            assert out["ok"] and out.get("status") != "asking", out
            assert save_place.QUESTION not in h.ev.said
            assert _files_in(home) == [] and len(live.calls) == 1
        finally:
            await h.session.stop()

    run(main())


def test_live_dont_save_it_continues_the_same_request_and_repeats_show_no_new_question(home, live):
    from tests.test_live_session import make, run, say_line

    async def main():
        h = make(skills={"draw.picture": REGISTRY["draw.picture"]}, save_ask=True)
        h.session.tools.skills.home = home
        await h.session.start()
        try:
            await say_line(h, "draw three circles in Paint and save it")
            out = await _skill(h, "d1", "draw.picture", {"shapes": THREE_CIRCLES})
            assert out["status"] == "asking"
            assert h.ev.said.count(save_place.QUESTION) == 1
            again = await _skill(h, "d2", "draw.picture", {"shapes": THREE_CIRCLES})
            assert again["data"]["already_asked"] is True
            assert h.ev.said.count(save_place.QUESTION) == 1, "a repeat shows no new question"
            await say_line(h, "Don't save it, just draw the circles.")
            out = await _skill(h, "d3", "draw.picture", {"shapes": THREE_CIRCLES})
            assert out["ok"], out
            assert _files_in(home) == [] and len(live.calls) == 1
        finally:
            await h.session.stop()

    run(main())


def test_live_an_answer_that_is_not_understood_asks_once_more_plainly(home, live):
    from tests.test_live_session import make, run, say_line

    async def main():
        h = make(skills={"draw.picture": REGISTRY["draw.picture"]}, save_ask=True)
        h.session.tools.skills.home = home
        await h.session.start()
        try:
            await say_line(h, "draw three circles in Paint and save it")
            assert (await _skill(h, "d1", "draw.picture", {"shapes": THREE_CIRCLES}))["status"] == "asking"
            await say_line(h, "hmm, what did you say?")
            out = await _skill(h, "d2", "draw.picture", {"shapes": THREE_CIRCLES})
            assert out["status"] == "asking" and out["data"]["question"] == save_place.ASK_AGAIN, out
            await say_line(h, "on the desktop")
            out = await _skill(h, "d3", "draw.picture", {"shapes": THREE_CIRCLES})
            assert out["ok"] and Path(out["data"]["path"]).parent == home / "Desktop"
        finally:
            await h.session.stop()

    run(main())


@pytest.mark.parametrize("job", [
    "Draw three circles in Paint: a red, a blue and a black circle", "ارسم ثلاث دوائر في الرسام",
    "dibuja tres círculos en Paint", "dessine trois cercles dans Paint", "teken drie cirkels in Paint",
])
def test_live_a_drawing_screen_job_is_sent_to_draw_picture(job):
    from tests.test_live_session import call_tool, make, run

    async def main():
        h = make(skills={"draw.picture": REGISTRY["draw.picture"]})
        await h.session.start()
        try:
            out = await call_tool(h, "screen_job", "j1", op="start", text=job)
            assert out["started"] is False and "draw.picture" in out["error"]
            assert "plainly" in out["error"]
        finally:
            await h.session.stop()

    run(main())


@pytest.mark.parametrize("job", ["drag the chart title below the chart", "draw a shape on the slide in PowerPoint",
                                 "set the slider to 75"])
def test_other_screen_jobs_are_not_drawings(job):
    from voxling.brain.live.tools import draws_a_picture

    assert not draws_a_picture(job)


# =========================================================================== the screen worker's keys


@pytest.mark.parametrize("args, keys", [
    ({"key": "shift"}, ["shift"]), ({"keys": ["shift"]}, ["shift"]), ({"keys": "ctrl+c"}, ["ctrl", "c"]),
    ({"key": "+"}, ["+"]), ({"key_combination": ["ctrl", "s"]}, ["ctrl", "s"]), ({}, []),
])
def test_the_worker_reads_key_or_keys_for_every_key_action(args, keys):
    from voxling.brain.screen_worker import _keys_arg

    assert _keys_arg(args) == keys
