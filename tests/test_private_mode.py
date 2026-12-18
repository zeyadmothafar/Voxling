"""Private conversation mode (core.private): a conversation that leaves no trace on this PC and uses no
personal memory, and "on this PC only", which also refuses every online service.

Every write path is checked against a temporary VAYKE_HOME, compared before and after. Nothing here
reaches a real model, the network, the real settings, memory or history, or the real screen.
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
import uuid
from pathlib import Path

import httpx
import pytest

from vayke.brain import history, memory
from vayke.core import private
from vayke.core.config import Settings, data_dir, runs_dir
from tests.test_audit2_controller import MemoBrain, make_controller
from tests.test_brain_loop import make as make_brain
from tests.test_live_session import call_tool, make as make_live, run, say_line, until

LOCAL = "ollama:qwen3.5-vl"


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VAYKE_HOME", str(tmp_path / "home"))


def snapshot() -> dict[str, tuple[int, int]]:
    """Every file and folder under VAYKE_HOME: path -> (size, modified)."""
    root = Path(os.environ["VAYKE_HOME"])
    out: dict[str, tuple[int, int]] = {}
    if not root.exists():
        return out
    for path in root.rglob("*"):
        st = path.stat()
        out[path.relative_to(root).as_posix()] = (0 if path.is_dir() else st.st_size, st.st_mtime_ns)
    return out


def lived_in() -> dict[str, tuple[int, int]]:
    """A data folder as a user has it: a saved preference and an earlier conversation. Returns its snapshot."""
    assert memory.save_preferences("I like tea with mint")
    log = history.RunLog("plan the zebra trip", "background", "gemini:test")
    log.event("heard", text="plan the zebra trip")
    log.close("done", "Planned it")
    return snapshot()


SECRET = "the-request-" + uuid.uuid4().hex  # what the user said: it must be nowhere on disk


def disk_text() -> str:
    root = Path(os.environ["VAYKE_HOME"])
    return "".join(p.read_bytes().decode("utf-8", "replace") for p in root.rglob("*") if p.is_file())


# =========================================================================== the switch and its phrases


@pytest.mark.parametrize("said, want", [
    ("private mode", "on"), ("Private mode.", "on"), ("please go private", "on"), ("Hey Vayke, private mode", "on"),
    ("وضع خاص", "on"), ("الوضع الخاص", "on"), ("شغّل الوضع الخاص", "on"),
    ("modo privado", "on"), ("Activa el modo privado, por favor", "on"),
    ("mode privé", "on"), ("Active le mode privé", "on"),
    ("privémodus", "on"), ("Privé modus aan", "on"),
    ("private mode on this PC only", "local"), ("وضع خاص على هذا الجهاز فقط", "local"),
    ("modo privado solo en este equipo", "local"), ("mode privé sur ce PC uniquement", "local"),
    ("privémodus alleen op deze pc", "local"),
    ("private mode off", "off"), ("End private mode", "off"), ("أوقف الوضع الخاص", "off"),
    ("desactiva el modo privado", "off"), ("quitter le mode privé", "off"), ("privémodus uit", "off"),
])
def test_the_phrases_in_every_language(said, want):
    assert private.match_phrase(said) == want


@pytest.mark.parametrize("said", [
    "what is private mode", "open a private browsing window", "is this conversation private?",
    "write an email about our private mode feature", "مرحبا", "private", "",
    "private mode " * 10,
])
def test_a_sentence_that_only_mentions_it_does_not_switch_it(said):
    assert private.match_phrase(said) is None


def test_it_ends_with_the_conversation_unless_every_conversation_is_private():
    seen = []
    private.subscribe(lambda on, local: seen.append((on, local)))
    cleared = []
    private.on_end(lambda: cleared.append(1))
    private.start()
    assert private.active() and not private.local_only()
    private.conversation_ended()
    assert not private.active() and cleared == [1]
    private.set_always(True)
    assert private.active()
    private.end()  # the user turns it off for this conversation
    private.conversation_ended()
    assert private.active(), "with every conversation private, the next one starts private again"
    private.set_always(False)
    private.conversation_ended()
    assert not private.active()
    assert seen[0] == (True, False) and seen[-1] == (False, False)


def test_what_tr_remembers_of_the_conversation_is_cleared_when_it_ends():
    from vayke.core import text

    private.start()
    text.fmt("Opened {name}.", name=SECRET)
    assert text.recall(f"Opened {SECRET}.") is not None
    private.conversation_ended()
    assert text.recall(f"Opened {SECRET}.") is None


# =========================================================================== memory: nothing read, nothing written


def test_memory_is_not_read_in_a_private_conversation():
    s = Settings(memory_enabled=True, memory_cloud=True, history_enabled=True)
    lived_in()
    assert memory.allowed(s, "gemini:x")
    private.start()
    assert not memory.allowed(s, "gemini:x") and not memory.allowed(s, LOCAL, history=True)
    assert memory.read_preferences() == ""
    assert memory.recall("zebra trip last time") == [] and memory.recent_index() == []
    assert memory.model_context(s, "gemini:x", "what did we discuss last time about the zebra", index=True) == ""
    assert memory.read_preferences(user=True) == "I like tea with mint", "Settings still shows the user their own notes"


def test_memory_is_not_written_in_a_private_conversation():
    s = Settings(memory_enabled=True, history_enabled=True)
    before = lived_in()
    private.start()
    assert memory.local_command("remember that I like green tea", s) == memory.PRIVATE_MEMORY
    assert memory.local_command("show my preferences", s) == memory.PRIVATE_MEMORY
    assert memory.local_command("search my history for zebra", s) == memory.PRIVATE_MEMORY
    ok, _ = memory.remember_from_user("likes green tea", ["I like green tea"])
    assert not ok and not memory.save_preferences("I like green tea")
    assert snapshot() == before


def test_the_typed_planner_gets_no_memory_and_the_run_writes_nothing():
    before = lived_in()
    brain, cap, *_, planner, _ = make_brain([['done "Opened it"']], mode_settings=dict(
        memory_enabled=True, memory_cloud=True, history_enabled=True, keep_screenshots=True, planner_speed="careful"))
    private.start()
    out = run(brain.run(f"open {SECRET} like last time", "background", earlier=[("plan the zebra trip", "done")]))
    assert out.state == "done"
    seen = "\n".join(m.text for msgs in planner.messages for m in msgs if getattr(m, "text", None))
    assert "mint" not in seen and "zebra" not in seen, seen
    assert snapshot() == before, "no run file, no screenshot folder"
    assert SECRET not in disk_text()


def test_a_live_conversation_gets_no_memory_and_saves_no_history():
    async def main():
        before = lived_in()
        h = make_live(memory_enabled=True, memory_cloud=True, history_enabled=True)
        private.start()
        await h.session.start()
        try:
            assert "mint" not in h.backend.system and "recent_conversations" not in h.backend.system
            assert not {"recall", "remember"} & {t.name for t in h.backend.tools}
            await say_line(h, f"remember that I like {SECRET}")
            assert not (await call_tool(h, "remember", "m1", note=f"likes {SECRET}"))["ok"]
            assert not (await call_tool(h, "recall", "r1", query="zebra"))["ok"]
        finally:
            await h.session.stop()
        assert snapshot() == before
        assert SECRET not in disk_text()

    run(main())


def test_saying_private_mode_in_a_conversation_keeps_all_of_it_off_the_disk():
    async def main():
        before = lived_in()
        h = make_live(memory_enabled=True, history_enabled=True)
        await h.session.start()
        try:
            await say_line(h, f"open {SECRET}")
            await say_line(h, "modo privado")
            await until(private.active)
            await until(lambda: any("private mode" in t for t in h.backend.texts))  # the model is told
            await say_line(h, "what else is open")
        finally:
            await h.session.stop()
        assert private.active()
        assert snapshot() == before, "the lines said before it was turned on are not kept either"

    run(main())


# =========================================================================== run history, screenshots


def test_a_run_log_writes_no_file_and_no_screenshot():
    before = lived_in()
    private.start()
    log = history.RunLog(SECRET, "background", "gemini:x")
    log.event("heard", text=SECRET)
    log.screenshot(_jpeg())
    log.close("done", SECRET)
    assert not log.enabled and snapshot() == before


def test_turning_private_on_while_a_run_is_recording_removes_it():
    before = lived_in()
    log = history.RunLog(SECRET, "background", "gemini:x")
    log.event("heard", text=SECRET)
    log.screenshot(_jpeg())
    assert SECRET in disk_text()
    private.start()
    log.event("say", text="more")
    log.close("done")
    assert SECRET not in disk_text()
    assert set(snapshot()) == set(before)


def test_live_history_keeps_nothing_in_a_private_conversation():
    before = lived_in()
    s = Settings(memory_enabled=True, history_enabled=True)
    log = memory.LiveHistory(s, engine="gemini-live:test")
    private.start()
    log.record("heard", SECRET)
    log.record("say", "ok")
    assert not log.lines
    log.save()
    assert snapshot() == before


def _jpeg() -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (8, 8), "orange").save(out, "JPEG")
    return out.getvalue()


# =========================================================================== the app log


def test_the_app_log_keeps_technical_events_but_no_request_text(tmp_path, monkeypatch):
    from vayke import app
    from vayke.core import config

    path = tmp_path / "home" / "vayke.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "log_path", lambda: path)
    root = logging.getLogger("vayke")
    before, level = list(root.handlers), root.level
    try:
        app._setup_logging(False)
        added = [h for h in root.handlers if h not in before]
        assert added and all(isinstance(h.formatter, private.PrivateLogFormatter) for h in added)
        log = logging.getLogger("vayke.test")
        log.info("heard before: %s", "not private")
        private.start()
        log.info("live: heard %s (%d words)", SECRET, 3)
        log.warning("could not open %r", SECRET)
        try:
            raise ValueError(f"no file named {SECRET}")
        except ValueError:
            log.exception("open failed for %s", SECRET)
        for h in added:
            h.flush()
        text = path.read_text(encoding="utf-8")
        assert SECRET not in text
        assert "live: heard [private] (3 words)" in text and "ValueError (details left out in private mode)" in text
        assert "heard before: not private" in text, "outside private mode the log is as before"
    finally:
        for h in [h for h in root.handlers if h not in before]:
            root.removeHandler(h)
            h.close()
        root.setLevel(level)


# =========================================================================== generated pictures


def _png() -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (3, 2), "orange").save(out, "PNG")
    return out.getvalue()


def _image_runner(tmp_path, monkeypatch, calls):
    from types import SimpleNamespace

    from vayke.skills import images
    from vayke.skills.base import REGISTRY
    from vayke.skills.runner import SkillRunner

    png = base64.b64encode(_png()).decode("ascii")

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={"data": [{"b64_json": png}]})

    monkeypatch.setattr(images, "new_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    user = tmp_path / "user"
    for name in ("Desktop", "Documents", "Pictures"):
        (user / name).mkdir(parents=True, exist_ok=True)
    r = SkillRunner(SimpleNamespace(provider="openai:chat", confirmations=False), secrets={"openai": "mock-key"},
                    home=user, registry=REGISTRY)
    return r, user


async def _yes(_request):
    return True


def test_a_generated_picture_is_saved_only_where_the_user_asked(tmp_path, monkeypatch):
    calls: list = []
    r, user = _image_runner(tmp_path, monkeypatch, calls)
    private.start()
    nothing = asyncio.run(r.call("images.generate", {"prompt": "a fox"}, mode="background", confirm=_yes))
    assert not nothing["ok"] and "only where you ask" in nothing["summary"] and not calls
    assert not (user / "Pictures" / "Vayke").exists()
    asked = asyncio.run(r.call("images.generate", {"prompt": "a fox", "path": r"Desktop\fox.png"},
                               mode="background", confirm=_yes))
    assert asked["ok"] and (user / "Desktop" / "fox.png").exists() and len(calls) == 1


# =========================================================================== on this PC only: every online service is refused


def _local_only():
    private.start(local=True)
    assert private.local_only()


def test_the_http_clients_refuse_online_hosts_and_allow_this_pc():
    from vayke.brain.providers.base import new_client

    hits = []
    transport = httpx.MockTransport(lambda req: hits.append(str(req.url)) or httpx.Response(200, json={}))

    async def get(url):
        async with new_client(transport=transport) as client:
            return (await client.get(url)).status_code

    _local_only()
    with pytest.raises(private.CloudBlocked):
        run(get("https://generativelanguage.googleapis.com/v1beta/models"))
    assert run(get("http://127.0.0.1:11434/api/tags")) == 200
    assert hits == ["http://127.0.0.1:11434/api/tags"]
    private.end()
    assert run(get("https://api.openai.com/v1/models")) == 200


def test_on_this_pc_only_refuses_the_models_checks_and_decisions_online():
    async def main():
        c, _ = make_controller(provider=LOCAL, decider="google")
        _local_only()
        with pytest.raises(private.CloudBlocked):
            c._make_provider("gemini:gemini-4-hydrogen")
        assert c._make_provider(LOCAL) is not None
        c.settings.fast_provider = "gemini:gemini-4-flash"
        assert c._fast_spec(LOCAL) == LOCAL, "the quick checks use the model on this PC"
        assert c._decider() is None

    run(main())


def test_on_this_pc_only_starts_no_conversation_online():
    async def main():
        c, _ = make_controller(provider=LOCAL)
        notices = []
        c.bridge.notice.connect(lambda level, message, hint: notices.append(message))
        _local_only()
        await c._start_live()
        assert c.live is None and any("stays on this PC" in n for n in notices)

        h = make_live()
        with pytest.raises(private.CloudBlocked):
            await h.session.start()
        assert not h.backend.connected if hasattr(h.backend, "connected") else True

    run(main())


def test_on_this_pc_only_uses_no_online_screen_worker():
    from vayke.brain import computer_use

    s = Settings(provider="gemini:gemini-4-hydrogen")
    keys = {"gemini": "mock", "openai": "mock"}

    class Keys:
        def get(self, name):
            return keys.get(name)

    assert isinstance(computer_use.make_client(s, Keys()), computer_use.GeminiComputerUse)
    _local_only()
    assert computer_use.make_client(s, Keys()) is None
    worker = computer_use.make_client(s, Keys(), lambda spec: None)
    assert isinstance(worker, computer_use.PlannerComputerUse)


def test_on_this_pc_only_makes_no_picture(tmp_path, monkeypatch):
    calls: list = []
    r, user = _image_runner(tmp_path, monkeypatch, calls)
    _local_only()
    result = asyncio.run(r.call("images.generate", {"prompt": "a fox", "path": r"Desktop\fox.png"},
                                mode="background", confirm=_yes))
    assert not result["ok"] and result["summary"] == private.BLOCKED and not calls


def test_on_this_pc_only_searches_nothing_online(monkeypatch):
    from types import SimpleNamespace

    from vayke.skills import web

    opened = []
    monkeypatch.setattr(web, "_launch", lambda url, what: opened.append(url))
    _local_only()
    result = web._search({"query": SECRET}, SimpleNamespace(settings=Settings()))
    assert not result.ok and not opened


def test_on_this_pc_only_turns_no_speech_into_text_online_and_speaks_with_windows():
    from vayke.voice import stt, tts

    online = stt.OpenAITranscription("openai", "", "mock", "https://api.openai.com/v1")
    own = stt.OpenAITranscription("openai-compatible", "", "", "http://127.0.0.1:8000/v1")
    assert not stt.runs_here(online) and stt.runs_here(own)

    async def transcribe():
        return await online.transcribe(b"\x10\x27" * 32000, 16000, "en")

    _local_only()
    with pytest.raises(private.CloudBlocked):
        run(transcribe())

    hits = []
    synth = tts.OpenAISynth("mock", transport=httpx.MockTransport(lambda r: hits.append(r) or httpx.Response(500)))
    with pytest.raises(private.CloudBlocked):
        synth.synth("hello")
    assert not hits


def test_hold_to_talk_with_online_speech_to_text_asks_to_type_instead():
    async def main():
        c, _ = make_controller(provider=LOCAL)
        notices = []
        c.bridge.notice.connect(lambda level, message, hint: notices.append(message))

        class Online:
            base_url = "https://api.openai.com/v1"

            async def transcribe(self, *a):
                raise AssertionError("nothing may be sent")

        c._get_stt = lambda: Online()
        _local_only()
        await c._transcribe(b"\x10\x27" * 16000, 16000)
        assert any("speech is turned into text online" in n for n in notices)

    run(main())


def test_on_this_pc_only_checks_no_update_and_calls_no_app_connection():
    from vayke.core import updates

    _local_only()
    with pytest.raises(updates.UpdateCheckError):
        updates.check("0.1.0", client=None)


def test_on_this_pc_only_summarizes_no_video():
    from vayke.skills import video

    _local_only()
    with pytest.raises(video.Refused):
        run(video._post("https://generativelanguage.googleapis.com/x", "mock", {}, httpx.Timeout(5)))


# =========================================================================== the controller: turning it on and off


def test_saying_or_typing_private_mode_turns_it_on_and_is_never_a_request():
    async def main():
        c, _ = make_controller()
        c.brain = MemoBrain()
        notices = []
        c.bridge.notice.connect(lambda level, message, hint: notices.append(message))
        await c._handle_request("وضع خاص")
        assert private.active() and not private.local_only()
        assert not c.brain.runs, "the phrase itself is not sent to a model"
        assert notices and notices[-1] == private.CLOUD_LINE, "one clear line: it still goes online"
        await c._handle_request("mode privé désactivé")
        assert not private.active()

    run(main())


def test_on_this_pc_only_without_an_ai_here_explains_and_offers_the_guide():
    async def main():
        c, _ = make_controller(provider="gemini:gemini-4-hydrogen")
        guides, notices = [], []
        c.bridge.showOpenModelsRequested.connect(lambda: guides.append(1))
        c.bridge.notice.connect(lambda level, message, hint: notices.append(message))
        c._set_private("local")
        assert not private.active() and guides == [1] and "needs an AI on this PC" in notices[-1]
        c.settings.provider = LOCAL
        c._set_private("local")
        assert private.local_only() and notices[-1] == private.LOCAL_LINE

    run(main())


def test_the_conversation_ending_ends_private_mode_and_clears_what_it_kept():
    async def main():
        c, _ = make_controller()
        c._set_private("on")
        c._memory = [("a", "b")]
        c._pending_question = ("q", "which one?")

        class Live:
            running = False

            async def stop(self, reason=""):
                pass

        await c._end_live(Live(), None)
        assert not private.active() and c._memory == [] and c._pending_question is None

        c.settings.private_always = True
        c._apply_private_setting(quiet=True)
        assert private.active()
        await c._end_live(Live(), None)
        assert private.active(), "every conversation is private"
        c.settings.private_always = False
        c._apply_private_setting()
        assert not private.active(), "turned off with no conversation under way: off now"

    run(main())


def test_a_typed_private_conversation_ends_after_a_quiet_spell(monkeypatch):
    import vayke.controller as controller

    monkeypatch.setattr(controller, "PRIVATE_IDLE_S", 0.05)

    async def main():
        c, _ = make_controller()
        c.brain = MemoBrain()
        c._set_private("on")
        await c._handle_request("open my notes")
        await asyncio.wait_for(c._task, 2)
        assert private.active()
        await until(lambda: not private.active(), 2.0)

    run(main())


def test_on_this_pc_only_the_talk_shortcut_is_held_to_talk():
    async def main():
        c, _ = make_controller(provider=LOCAL, interaction="live")
        toggles, listens = [], []
        c.on_live_toggle = lambda: toggles.append(1)

        async def listen():
            listens.append(1)

        c._begin_listen = listen
        c.on_talk_pressed()
        _local_only()
        c.on_talk_pressed()
        await asyncio.sleep(0.01)
        assert toggles == [1] and listens == [1]

    run(main())


def test_private_mode_combines_with_practice_and_keeps_every_safety_check():
    from vayke.core.safety import SafetyGate

    s = Settings(mode="dry-run", confirmations=True)
    private.start()
    assert memory.practicing(s)
    gate = SafetyGate(confirmations=True)
    assert gate.confirmations, "private mode changes nothing about what asks first"


# =========================================================================== the indicator


def test_the_panel_tray_and_orb_show_it(tmp_path):
    from PySide6.QtWidgets import QApplication

    from vayke.ui import i18n
    from vayke.ui.bridge import AppContext, Bridge
    from vayke.ui.panel import Panel
    from tests.test_ui_overlay import PRIMARY, Rig, _talk
    from tests.test_ui_shell import MemSecrets

    app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
    if app.platformName() != "offscreen":
        pytest.skip("only on Qt's offscreen platform")
    i18n.set_language("en")
    ctx = AppContext(settings=Settings(theme="light", onboarded=True, disclosure_accepted=True),
                     secrets=MemSecrets(), bridge=Bridge(), register_window=lambda hwnd: None)
    panel = Panel(ctx)
    try:
        assert panel.private_chip.isHidden() and not panel.private_button.isChecked()
        requests = []
        ctx.bridge.privateRequested.connect(requests.append)
        panel.private_button.click()
        assert requests == ["toggle"] and not panel.private_button.isChecked(), "the look follows the controller"
        ctx.bridge.privateChanged.emit(True, False)
        app.processEvents()
        assert not panel.private_chip.isHidden() and panel.private_button.isChecked()
        assert panel.private_chip.text() == "Private" and panel.privacy.text() == private.CLOUD_LINE
        panel.submit(SECRET)
        assert not panel.live.isHidden() and panel.mic.isHidden()
        ctx.bridge.privateChanged.emit(True, True)
        assert panel.private_chip.text() == "Private, this PC only" and panel.privacy.text() == private.LOCAL_LINE
        assert panel.live.isHidden() and not panel.mic.isHidden(), "kept on this PC: hold to talk, no conversation"
        ctx.bridge.privateChanged.emit(False, False)
        assert panel.private_chip.isHidden() and SECRET not in panel._recent, "what it kept is forgotten"
    finally:
        panel.close()
        panel.deleteLater()

    rig = Rig()
    try:
        _talk(rig)
        assert not rig.overlay.private_shown()
        rig.bridge.privateChanged.emit(True, False)
        rig.run(200)
        assert rig.overlay.private_shown()
        key, box = rig.overlay._private_place
        assert key == PRIMARY.key and box[2] >= 16
        assert "private" in rig.overlay._items(PRIMARY, rig.clock.t)
        camera = rig.overlay._camera_place
        rig.bridge.liveCamera.emit(True)
        rig.run(200)
        from vayke.ui.overlay_geometry import boxes_overlap

        assert not boxes_overlap(rig.overlay._private_place[1], rig.overlay._camera_place[1]), \
            "the shield and the camera badge sit on either side"
        assert camera is None
        rig.bridge.privateChanged.emit(False, False)
        rig.run(200)
        assert not rig.overlay.private_shown()
    finally:
        rig.close()
