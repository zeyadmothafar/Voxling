"""Release 0.1.1 audit: memory kept off the cloud, Practice saves nothing, and runs end as they really did.

Every test here failed before its fix. Stand-ins only: a temporary VOXLING_HOME, fake providers, a fake
live service; nothing reaches a real model, the real settings or the user's history.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest

from voxling.brain import history, memory
from voxling.brain.live.base import LiveEvent
from voxling.brain.live.fake import FakeLiveBackend
from voxling.core.config import Settings, data_dir, runs_dir
from tests.test_audit2_controller import MemoBrain, _ask, make_controller
from tests.test_brain_loop import make as make_brain
from tests.test_live_session import call_tool, make as make_live, run, say_line, until

CLOUD = "gemini:gemini-4-hydrogen"
LOCAL = "openai-compatible:llama-vision"
LOOPBACK = {"openai-compatible": "http://127.0.0.1:8080/v1"}


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))


def _runs() -> list[list[dict]]:
    """Every saved run, oldest first."""
    runs = [history.read_run(p) for p in runs_dir().glob("*.jsonl")]
    return sorted(runs, key=lambda rows: rows[0]["t"])


def _end_state(rows: list[dict]) -> str:
    return next(r for r in reversed(rows) if r.get("kind") == "end")["state"]


# =========================================================================== 1. cloud memory off

EARLIER = [("write the zebra plan", "Wrote the zebra plan")]


def _planner_text(planner) -> str:
    return "\n".join(m.text for msgs in planner.messages for m in msgs if getattr(m, "text", None))


def test_the_typed_planner_never_sees_earlier_requests_when_memory_stays_off_the_cloud():
    memory.save_preferences("I like tea with mint")
    brain, *_, planner, _ = make_brain([['done "Opened it"']], mode_settings=dict(
        provider=CLOUD, memory_enabled=True, memory_cloud=False, history_enabled=True, planner_speed="careful"))
    out = run(brain.run("open the report", "background", earlier=list(EARLIER)))
    assert out.state == "done"
    text = _planner_text(planner)
    assert "zebra" not in text and "Earlier in this conversation" not in text, text
    assert "mint" not in text


def test_a_model_on_this_pc_still_gets_earlier_requests_with_cloud_memory_off():
    brain, *_, planner, _ = make_brain([['done "Opened it"']], mode_settings=dict(
        provider=LOCAL, base_urls=dict(LOOPBACK), memory_enabled=True, memory_cloud=False, history_enabled=True,
        planner_speed="careful"))
    run(brain.run("open the report", "background", earlier=list(EARLIER)))
    assert "zebra plan" in _planner_text(planner)


def test_earlier_requests_need_history_on_even_for_the_cloud_with_sharing_on():
    brain, *_, planner, _ = make_brain([['done "Opened it"']], mode_settings=dict(
        provider=CLOUD, memory_enabled=True, memory_cloud=True, history_enabled=False, planner_speed="careful"))
    run(brain.run("open the report", "background", earlier=list(EARLIER)))
    assert "zebra" not in _planner_text(planner)


def test_a_fast_cloud_model_gets_no_earlier_requests_the_local_main_model_may_have():
    """The gate is asked for each turn's model: a fast cloud model planning the first turn of a job
    for a model on this PC gets nothing, the local model it hands over to does."""
    brain, *_, planner, checker = make_brain([['done "Opened it"']], mode_settings=dict(
        provider="ollama:qwen3-vl:8b", memory_enabled=True, memory_cloud=False, history_enabled=True))
    cloud_fast = "ollama:gpt-oss:120b-cloud"  # one of Ollama's cloud models
    brain.d.fast_spec = lambda spec: cloud_fast
    brain.d.make_provider = lambda spec: checker if spec == cloud_fast else planner
    checker.turns = [[""]]  # the fast model says nothing: the main model takes over
    run(brain.run("open the report", "background", earlier=list(EARLIER), speed="fast"))
    assert checker.messages, "the fast model planned first"
    assert "zebra" not in _planner_text(checker)
    assert "zebra plan" in _planner_text(planner)


def test_the_controller_keeps_no_earlier_requests_for_a_cloud_model_with_cloud_memory_off():
    async def main():
        c, _rec = make_controller(memory_enabled=True, history_enabled=True, memory_cloud=False)
        c.brain = MemoBrain()
        await _ask(c, "write the zebra plan")
        assert await _ask(c, "and now open the report") == [] and c._memory == []
        c.settings.provider = LOCAL
        c.settings.base_urls = dict(LOOPBACK)
        await _ask(c, "write the lion plan")
        earlier = await _ask(c, "and now open that")
        assert len(earlier) == 1 and "lion" in earlier[0][0]

    run(main())


def test_one_gate_decides_what_each_model_may_be_told():
    s = Settings(provider=CLOUD)
    s.memory_enabled, s.memory_cloud, s.history_enabled = True, False, True
    assert not memory.allowed(s, CLOUD) and not memory.allowed(s, CLOUD, history=True)
    assert not memory.allowed(s, memory.LIVE_SPEC, history=True)
    s.base_urls = dict(LOOPBACK)
    assert memory.allowed(s, LOCAL) and memory.allowed(s, LOCAL, history=True)
    s.history_enabled = False
    assert memory.allowed(s, LOCAL) and not memory.allowed(s, LOCAL, history=True)
    s.memory_cloud, s.history_enabled = True, True
    assert memory.allowed(s, CLOUD, history=True) and memory.allowed(s, memory.LIVE_SPEC, history=True)
    s.memory_enabled = False
    assert not memory.allowed(s, LOCAL) and not memory.allowed(s, CLOUD)


def test_a_conversation_with_cloud_memory_off_gets_no_preferences_index_recall_or_remember():
    async def main():
        memory.save_preferences("I like tea with mint")
        h = make_live(memory_enabled=True, memory_cloud=False, history_enabled=True)
        await h.session.start()
        try:
            assert "mint" not in h.backend.system and "call recall first" not in h.backend.system
            assert not {"recall", "remember"} & {t.name for t in h.backend.tools}
            await say_line(h, "what did we discuss last time about the zebra")
            assert not (await call_tool(h, "recall", "r1", query="zebra"))["ok"]
            assert not (await call_tool(h, "remember", "m1", note="likes zebras"))["ok"]
        finally:
            await h.session.stop()

    run(main())


def test_only_the_gated_places_read_what_voxling_keeps_about_the_user():
    """Every place that reads the saved preferences or past conversations, so that a new one (the
    screen worker, office.do, image generation) cannot start sending them to a model unnoticed."""
    root = Path(__file__).resolve().parents[1] / "src" / "voxling"
    readers = set()
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if re.search(r"\b(read_preferences|model_context|memory\.(?:recall|past))\b|import [^\n]*\b(?:recall|past)\b",
                     text):
            readers.add(path.relative_to(root).as_posix())
    readers -= {"brain/memory.py", "core/text.py", "ui/i18n.py", "ui/connections_page.py"}  # core.text.recall: a message
    assert readers == {
        "brain/loop.py",  # through memory.allowed, for each turn's model
        "brain/live/session.py",  # through memory.allowed, at the start of a conversation
        "brain/live/tools.py",  # recall: through memory.allowed
        "brain/live/asked.py",  # a preferred news site, through memory.allowed, used on this PC only
        "skills/runner.py",  # a deck theme from the preferences, used on this PC only
        "ui/settings.py",  # the Settings page shows them
    }, readers


# =========================================================================== 2. Practice saves nothing


def test_practice_never_saves_a_preference_the_live_model_noticed():
    async def main():
        h = make_live(mode="dry-run", history_enabled=True)
        await h.session.start()
        try:
            await say_line(h, "I like short answers in English")
            out = await call_tool(h, "remember", "m1", note="Likes short answers in English")
            assert out["ok"] is False and "Practice" in out["error"] and "would have" in out["error"]
            assert memory.read_preferences() == ""
            assert not (data_dir() / "voxling-memory.json").exists()
        finally:
            await h.session.stop()

    run(main())


def test_practice_never_saves_a_preference_the_user_dictated():
    s = Settings()
    s.mode = "dry-run"
    said = memory.local_command("Remember that I prefer Arabic slides", s)
    assert said and "Practice" in said and memory.read_preferences() == ""
    s.mode = "background"
    assert memory.local_command("Remember that I prefer Arabic slides", s) == "Preference saved on this PC."
    assert memory.read_preferences() == "I prefer Arabic slides"


def test_practice_reads_preferences_but_still_saves_nothing():
    memory.save_preferences("I prefer Arabic slides")
    s = Settings()
    s.mode = "dry-run"
    assert memory.local_command("Show my preferences", s) == "I prefer Arabic slides"


def test_practice_mode_tool_changes_and_saves_no_setting(monkeypatch):
    from voxling.core import config

    saved = []
    monkeypatch.setattr(config, "save_settings", lambda s: saved.append(s.mode))

    async def main():
        h = make_live(mode="dry-run")
        switched = []
        h.ev.set_mode = switched.append
        await h.session.start()
        try:
            await say_line(h, "please switch to background mode")
            out = await call_tool(h, "mode", "m1", to="background")
            assert out["ok"] is False and "Practice" in out["error"]
            assert h.s.mode == "dry-run" and switched == [] and saved == []
        finally:
            await h.session.stop()

    run(main())


def test_a_conversation_held_in_practice_is_never_recorded_as_real_actions():
    s = Settings()
    s.mode = "dry-run"
    log = memory.LiveHistory(s, engine="gemini-live:test")
    log.record("heard", "rename the report")
    log.record("say", "In Practice I would rename it.")
    s.mode = "background"  # switched only as the conversation ended
    log.save()
    (rows,) = _runs()
    assert rows[0]["mode"] == "dry-run"


def test_a_conversation_that_acted_for_real_keeps_its_real_mode():
    s = Settings()
    s.mode = "dry-run"
    log = memory.LiveHistory(s, engine="gemini-live:test")
    log.record("heard", "rehearse renaming the report")
    s.mode = "background"
    log.record("heard", "now rename it for real")
    log.record("say", "Renamed it.")
    log.save()
    (rows,) = _runs()
    assert rows[0]["mode"] == "background"


def test_practice_runs_no_skill_that_would_save_a_file():
    from types import SimpleNamespace

    from voxling.skills.base import FunctionSkill, SkillResult
    from voxling.skills.runner import SkillRunner

    wrote = []

    async def write(args, ctx):
        wrote.append(args)
        return SkillResult(True, "Saved.")

    skill = FunctionSkill(name="files.save_note", summary="Save a note", params={"type": "object", "properties": {}},
                          do=write, describe_fn=lambda a: "save a note")
    r = SkillRunner(SimpleNamespace(confirmations=True, provider=CLOUD, mode="dry-run"),
                    registry={"files.save_note": skill})
    out = run(r.call("files.save_note", {}, mode="dry-run"))
    assert out["ok"] and "Practice" in out["summary"] and wrote == []


# =========================================================================== 3. how runs end


def test_a_typed_job_the_user_stopped_is_recorded_as_interrupted():
    brain, cap, shell, els, inp, ev, planner, _ = make_brain(
        [["wait 5"], ['done "never"']], mode_settings=dict(history_enabled=True, planner_speed="careful"))
    planner.on_turn = lambda n: brain.stop()
    out = run(brain.run("open the report", "background"))
    assert out.state == "stopped"
    (rows,) = _runs()
    assert _end_state(rows) == "interrupted"


def test_a_typed_job_that_ran_out_of_steps_is_recorded_as_gave_up():
    brain, *_, planner, _ = make_brain(
        [["wait 0.01"]], mode_settings=dict(history_enabled=True, max_turns=2, planner_speed="careful"))
    out = run(brain.run("open the report", "background"))
    assert out.state == "failed"
    (rows,) = _runs()
    assert _end_state(rows) == "gave_up"


def test_a_typed_job_that_finished_is_recorded_as_done_and_an_error_as_failed():
    from voxling.core.types import ProviderError

    brain, *_ = make_brain([['done "Opened it"']], mode_settings=dict(history_enabled=True, planner_speed="careful"))
    assert run(brain.run("open the report", "background")).state == "done"

    class Broken:
        name, coordinate_space = "broken:x", "pixels"

        async def stream(self, messages, **kw):
            raise ProviderError("The key was refused.")
            yield ""

        async def aclose(self):
            pass

    brain.d.make_provider = lambda spec: Broken()
    assert run(brain.run("open it again", "background")).state == "failed"
    # By request, not by order: on Windows two runs a few milliseconds apart can share a start time.
    assert {r[0]["title"]: _end_state(r) for r in _runs()} == {"open the report": "done", "open it again": "failed"}


def test_a_typed_job_whose_connection_dropped_is_recorded_as_interrupted():
    from voxling.brain.providers.base import make_error

    brain, *_ = make_brain([['done "Opened it"']], mode_settings=dict(history_enabled=True, planner_speed="careful"))

    class Dropped:
        name, coordinate_space = "dropped:x", "pixels"

        async def stream(self, messages, **kw):
            raise make_error("The connection to Gemini dropped.", retryable=True, kind="stream")
            yield ""

        async def aclose(self):
            pass

    brain.d.make_provider = lambda spec: Dropped()
    assert run(brain.run("open the report", "background")).state == "failed"
    (rows,) = _runs()
    assert _end_state(rows) == "interrupted"


async def _live_with_history(**settings):
    h = make_live(history_enabled=True, **settings)
    await h.session.start()
    return h


def test_a_conversation_that_finished_its_request_is_recorded_as_done():
    async def main():
        h = await _live_with_history()
        await say_line(h, "what time is it")
        h.backend.push(LiveEvent("transcript_out", text="It is noon.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: any(c[0] == "voxling" and c[2] for c in h.ev.captions))
        await h.session.stop("ended")
        (rows,) = _runs()
        assert _end_state(rows) == "done"

    run(main())


def test_a_conversation_stopped_with_esc_mid_action_is_recorded_as_interrupted():
    async def main():
        h = await _live_with_history()
        release = asyncio.Event()

        async def slow(name, args):
            await release.wait()
            return {"ok": True}

        h.session.tools.call = slow
        await say_line(h, "rename every file in Downloads")
        h.backend.push(FakeLiveBackend.tool_call("a1", "act"))
        await until(lambda: h.session._busy)
        h.session.stop_actions()  # Esc twice / Stop
        await until(lambda: not h.session._busy)
        await h.session.stop("ended")
        (rows,) = _runs()
        assert _end_state(rows) == "interrupted"

    run(main())


def test_a_conversation_ended_while_an_action_still_ran_is_recorded_as_interrupted():
    async def main():
        h = await _live_with_history()

        async def slow(name, args):
            await asyncio.sleep(30)

        h.session.tools.call = slow
        await say_line(h, "rename every file in Downloads")
        h.backend.push(FakeLiveBackend.tool_call("a1", "act"))
        await until(lambda: h.session._busy)
        await h.session.stop("ended")
        (rows,) = _runs()
        assert _end_state(rows) == "interrupted"

    run(main())


def test_a_barge_in_that_withdrew_the_running_action_is_recorded_as_interrupted():
    async def main():
        h = await _live_with_history()

        async def slow(name, args):
            await asyncio.sleep(30)

        h.session.tools.call = slow
        await say_line(h, "rename every file in Downloads")
        h.backend.push(FakeLiveBackend.tool_call("a1", "act"))
        await until(lambda: h.session._busy)
        h.backend.push(LiveEvent("interrupted"))
        h.backend.push(LiveEvent("tool_cancel", ids=["a1"]))
        await until(lambda: not h.session._busy)
        await h.session.stop("ended")
        (rows,) = _runs()
        assert _end_state(rows) == "interrupted"

    run(main())


def test_a_conversation_whose_connection_dropped_is_recorded_as_interrupted():
    async def main():
        h = await _live_with_history()
        await say_line(h, "rename every file in Downloads")
        h.backend.push(LiveEvent("closed"))
        await until(lambda: not h.session.running and not h.session._stopping)
        (rows,) = _runs()
        assert _end_state(rows) == "interrupted"

    run(main())


def test_a_conversation_that_ended_on_an_error_is_recorded_as_failed():
    async def main():
        h = await _live_with_history()
        await say_line(h, "rename every file in Downloads")
        h.backend.push(LiveEvent("error", text="The service stopped answering.", retryable=False))
        h.backend.push(LiveEvent("closed"))
        await until(lambda: not h.session.running and not h.session._stopping)
        (rows,) = _runs()
        assert _end_state(rows) == "failed"

    run(main())


def test_a_conversation_whose_reminders_ran_out_is_recorded_as_gave_up():
    from voxling.brain.live.session import JOB_REMINDERS
    from tests.test_live_session import _AnnouncedDecider

    async def main():
        h = await _live_with_history()
        judge = _AnnouncedDecider(0.9)  # "the request is not finished"
        h.deps.decider = lambda: judge
        await say_line(h, "Summarise the deck and email it")
        h.session._job_reminders = JOB_REMINDERS  # every reminder was used already
        h.backend.push(LiveEvent("transcript_out", text="Creating the email draft.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: judge.asked)
        await asyncio.sleep(0.05)
        assert not [t for t in h.backend.texts if "not finished" in t]  # no fifth reminder
        await h.session.stop("ended")
        (rows,) = _runs()
        assert _end_state(rows) == "gave_up"

    run(main())


def test_a_delegated_job_that_failed_is_what_the_conversation_ended_with():
    async def main():
        h = await _live_with_history()
        from voxling.brain.loop import Outcome

        h.brain.outcome = Outcome("failed", "Outlook would not open.")
        await say_line(h, "send the report to Sam")
        await call_tool(h, "task", "j1", op="delegate", text="send the report to Sam")
        await until(lambda: h.brain._finish is not None)
        h.brain.finish()
        await until(lambda: not h.session.tools.job_running)
        await h.session.stop("ended")
        (rows,) = _runs()
        assert _end_state(rows) == "failed"

    run(main())


# --------------------------------------------------------------------------- old records, the History window


def _write_run(name: str, rows: list[dict]) -> Path:
    path = runs_dir() / name
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def test_old_records_still_load_with_a_state_the_window_knows():
    _write_run("20250101-090000-aaaaaaaa.jsonl", [
        {"kind": "start", "title": "old stopped", "mode": "background", "provider": CLOUD, "t": 1.0},
        {"kind": "end", "state": "stopped", "summary": "Stopped.", "duration_s": 1}])
    _write_run("20250101-090100-bbbbbbbb.jsonl", [
        {"kind": "start", "title": "old, no state", "mode": "background", "provider": CLOUD, "t": 2.0},
        {"kind": "end", "summary": "Said hello", "duration_s": 1}])
    _write_run("20250101-090200-cccccccc.jsonl", [
        {"kind": "start", "title": "cut off by a crash", "mode": "background", "provider": CLOUD, "t": 3.0}])
    _write_run("20250101-090300-dddddddd.jsonl", [
        {"kind": "start", "title": "old done", "mode": "background", "provider": CLOUD, "t": 4.0},
        {"kind": "end", "state": "done", "summary": "Done.", "duration_s": 1}])
    states = {r.title: r.state for r in history.list_runs()}
    assert states == {"old stopped": "interrupted", "old, no state": "done", "cut off by a crash": "interrupted",
                      "old done": "done"}


def test_the_history_window_names_every_state_in_each_language():
    from voxling.ui import history as H
    from voxling.ui import i18n

    states = ("done", "interrupted", "failed", "gave_up", "waiting", "running")
    english = {s: H.state_word(s) for s in states}
    assert english == {"done": "Finished", "interrupted": "Interrupted", "failed": "Failed", "gave_up": "Gave up",
                       "waiting": "Waiting for your answer", "running": "Running"}
    assert set(states) <= set(H._STATE_GLYPHS)
    for lang in ("ar", "es", "fr", "nl"):
        i18n.set_language(lang)
        try:
            for s in states:
                assert H.state_word(s) != english[s], (lang, s)
        finally:
            i18n.set_language("en")
