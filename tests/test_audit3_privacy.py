"""Round 2 audit, privacy findings (H1 camera, H2 OCR, H4 YouTube summaries, H10 providers).

Every test here failed before its fix. Stand-ins only: no real webcam, no real screen, no OCR of the
user's screen and nothing sent to Google.
"""
from __future__ import annotations

import asyncio

import pytest

from voxling.core.config import Settings
from tests.test_audit2_controller import MemoBrain, _ask, make_controller, run

GEMINI_KEY = "AIzaSyA-test-key-000000000000000000000"


class Keys:
    def __init__(self, **keys: str) -> None:
        self._keys = keys

    def get(self, name: str) -> str | None:
        return self._keys.get(name)

    def set(self, name: str, value: str) -> None:
        self._keys[name] = value

    def delete(self, name: str) -> None:
        self._keys.pop(name, None)


def _local_server(**kw) -> Settings:
    s = Settings(provider="openai-compatible:llama-vision", **kw)
    s.base_urls = {"openai-compatible": "http://127.0.0.1:8080/v1"}
    return s


# =========================================================================== H10 providers


def test_h10_a_stale_cloud_fast_model_never_gets_another_clouds_screen():
    from voxling.brain.providers import fast_spec_for

    s = Settings(provider="gemini:gemini-4-hydrogen", fast_provider="openai:gpt-6-luna")  # left from OpenAI
    assert fast_spec_for(s.provider, s) == "gemini:gemini-3.5-flash-lite"
    s.fast_provider = "gemini:gemini-3.8-flash"  # the same vendor: the user's choice
    assert fast_spec_for(s.provider, s) == "gemini:gemini-3.8-flash"
    s.fast_provider = "ollama:qwen3-vl:4b"  # on this PC: nothing leaves it
    assert fast_spec_for(s.provider, s) == "ollama:qwen3-vl:4b"


def test_h10_a_local_compatible_server_never_sends_quick_checks_to_the_cloud():
    from voxling.brain.providers import fast_spec_for

    s = _local_server(fast_provider="gemini:gemini-3.5-flash-lite")
    assert fast_spec_for(s.provider, s) == s.provider
    s.fast_provider = "openai-compatible:small-vision"  # the same server
    assert fast_spec_for(s.provider, s) == "openai-compatible:small-vision"


def test_h10_a_local_compatible_server_counts_as_local_for_decisions_and_conversations():
    from voxling.brain import decide
    from voxling.brain.live import engines
    from voxling.core.types import ProviderError

    s = _local_server()
    assert decide._chat_vendor(s) == ("openai-compatible", True)
    s.decider = "google"
    with pytest.raises(ProviderError):
        decide.decision_backend(s, Keys(gemini=GEMINI_KEY))
    assert engines._local(s)
    assert engines.conversation_vendor(s, Keys(gemini=GEMINI_KEY)) == ""
    # A compatible server out on the internet is a cloud service like any other.
    s.base_urls = {"openai-compatible": "https://api.example.com/v1"}
    assert not engines._local(s) and decide._chat_vendor(s) == ("openai-compatible", False)


def test_h10_engines_read_vendor_aliases():
    from voxling.brain.live import engines

    assert engines._local(Settings(provider="fake:")) == engines._local(Settings(provider="demo:")) is False
    assert engines.conversation_vendor(Settings(provider="google:gemini-4-hydrogen"), Keys()) == "gemini"
    assert engines._local(Settings(provider="lm-studio:qwen/qwen3-vl-8b"))
    assert engines.conversation_vendor(Settings(provider="lm-studio:qwen/qwen3-vl-8b"), Keys(gemini=GEMINI_KEY)) == ""


def test_h10_memory_reads_aliases_and_local_compatible_servers():
    from voxling.brain import memory

    assert memory._local_run([{"provider": "lm-studio:qwen/qwen3-vl-8b"}])
    assert memory._local_run([{"provider": "LMStudio:qwen"}])
    assert memory._local_run([{"provider": "openai-compatible:llama"}])  # its address then is unknown
    assert not memory._local_run([{"provider": "google:gemini-4-hydrogen"}])
    assert not memory._local_run([{"provider": "ollama:gpt-oss:120b-cloud"}])
    s = _local_server()
    s.memory_enabled, s.memory_cloud = True, False
    assert memory.allowed(s, s.provider) and memory._local_spec(s, s.provider)
    assert memory.allowed(s, "lm-studio:qwen") and not memory.allowed(s, "google:gemini-4-hydrogen")


@pytest.fixture
def _restore_secrets():
    """Secrets remembered in a test are forgotten after it."""
    from voxling.brain.providers import base
    from voxling.core import redact

    saved = (set(base._SECRETS), base._SECRETS_ORDERED, set(redact._secrets), redact._ordered)
    yield
    with base._SECRETS_LOCK:
        base._SECRETS.clear()
        base._SECRETS.update(saved[0])
        base._SECRETS_ORDERED = saved[1]
    with redact._lock:
        redact._secrets.clear()
        redact._secrets.update(saved[2])
        redact._ordered = saved[3]


def test_h10_the_memory_of_earlier_requests_holds_no_secrets(_restore_secrets):
    from voxling.brain.providers.base import remember_secret

    key = "sk-proj-abcdefghijklmnopqrstuvwx0123456789"

    async def main():
        c, _rec = make_controller(memory_enabled=True, history_enabled=True)
        c.brain = MemoBrain()
        remember_secret("Tr0ub4dor&3-horse")
        await _ask(c, f"use the key {key} for the script")
        await _ask(c, "type my password Tr0ub4dor&3-horse in the login box")
        await _ask(c, "log in with Tr0ub4dor&3-horse")
        earlier = await _ask(c, "and now open the report")
        text = repr(earlier) + repr(c._memory)
        assert key not in text and "Tr0ub4dor&3-horse" not in text, text
        assert len(earlier) == 3  # still remembered, without the secret

    run(main())


# =========================================================================== H4 YouTube summaries

YT = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


def _summary_ctx(provider: str, gemini: str = GEMINI_KEY, **settings):
    from types import SimpleNamespace

    from voxling.skills.base import SkillContext

    return SkillContext(settings=SimpleNamespace(provider=provider, confirmations=True, **settings),
                        secrets={"gemini": gemini} if gemini else {})


@pytest.mark.parametrize("provider, words", [
    ("gemini:gemini-4-hydrogen", ("Google Gemini", "6,000 tokens", "paid")),
    ("anthropic:claude-opus-5-5", ("not Anthropic (Claude)", "saved Gemini key", "6,000 tokens")),
    ("ollama:qwen3-vl:8b", ("runs on this PC", "saved Gemini key", "6,000 tokens")),
    ("openai-compatible:llama", ("runs on this PC", "saved Gemini key")),
])
def test_h4_a_summary_asks_first_saying_where_it_goes_and_what_it_costs(provider, words):
    from voxling.skills import video
    from voxling.skills.base import REGISTRY, load_all

    load_all()
    ctx = _summary_ctx(provider, base_urls={"openai-compatible": "http://localhost:1234/v1"})
    risk = REGISTRY["web.video_summary"].risk({"url": YT}, ctx)
    assert risk.level == "confirm" and risk.kind == "network", risk
    for w in words:
        assert w in str(risk.reason), (w, str(risk.reason))
    assert video.MAX_CALLS <= 2


def test_h4_without_a_gemini_key_nothing_is_asked_or_sent():
    from voxling.skills import video
    from voxling.skills.base import REGISTRY, load_all

    load_all()
    risk = REGISTRY["web.video_summary"].risk({"url": YT}, _summary_ctx("anthropic:claude-opus-5-5", gemini=""))
    assert risk.level == "deny" and risk.reason == video.NO_KEY


def test_h4_a_summary_said_no_to_sends_nothing(monkeypatch):
    from types import SimpleNamespace

    from voxling.skills import video
    from voxling.skills.base import REGISTRY, load_all
    from voxling.skills.runner import SkillRunner

    load_all()
    posted: list = []

    async def post(*a, **kw):
        posted.append(a)
        raise AssertionError("Gemini was called")

    monkeypatch.setattr(video, "_post", post)
    r = SkillRunner(SimpleNamespace(confirmations=True, provider="ollama:qwen3-vl:8b"), secrets={"gemini": GEMINI_KEY},
                    registry=REGISTRY)
    asked: list = []

    async def no(request):
        asked.append(request)
        return False

    out = asyncio.run(r.call("web.video_summary", {"url": YT}, mode="background", confirm=no))
    assert asked and not out["ok"] and posted == []


def test_h4_focus_and_language_are_scrubbed():
    from voxling.skills import video

    key = "sk-proj-abcdefghijklmnopqrstuvwx0123456789"
    card = "4111 1111 1111 1111"
    _url, body = video.summary_request(video.parse_youtube(YT), focus=f"the part about {key} and {card}",
                                       language=f"English {key}")
    text = repr(body)
    assert key not in text and card not in text


def test_h4_retries_are_capped(monkeypatch):
    from voxling.skills import video
    from voxling.skills.web import Refused

    replies = [(400, b'{"error": {"message": "Thinking level is not supported", "status": "INVALID_ARGUMENT"}}'),
               (404, b'{"error": {"message": "models/x is not found", "status": "NOT_FOUND"}}'),
               (400, b'{"error": {"message": "The input token count exceeds the maximum number of tokens", '
                     b'"status": "INVALID_ARGUMENT"}}'),
               (404, b'{"error": {"message": "models/y is not found", "status": "NOT_FOUND"}}')]
    calls: list = []

    async def post(url, key, body, timeout):
        calls.append(url)
        return replies[min(len(calls) - 1, len(replies) - 1)]

    monkeypatch.setattr(video, "_post", post)
    with pytest.raises(Refused):
        asyncio.run(video.summarize(video.parse_youtube(YT), GEMINI_KEY))
    assert len(calls) <= 2, calls


# =========================================================================== H2 OCR

PASSWORD_RECT = (200, 300, 200, 30)  # screen px (and frame px: the fake display is 1280 x 720 at 1:1)


def _password_rows():
    from tests.test_live_tools import el

    return [el(1, "field", "Email", value="ada@example.com", rect=(200, 200, 200, 30)),
            el(4, "field", "Password", rect=PASSWORD_RECT, secure=True)]


class KeepingOcr:
    """``voxling.win.ocr`` stand-in that keeps a copy of every picture it is given."""

    def __init__(self):
        self.images = []

    def recognize(self, image, languages=()):
        from tests.test_live_check_vision import Result

        self.images.append(image.copy())
        return Result([], *image.size)


def _dark(img, xy) -> bool:
    px = img.convert("RGB").getpixel(xy)
    return max(px) < 40


def test_h2_check_paints_over_password_fields_before_ocr_and_before_the_model():
    from tests.test_live_check_vision import WIN, TableElements, call_tool, decode, picture, run, started

    async def main():
        ocr = KeepingOcr()
        h = await started(["yes: fine"], img=picture((250, 250, 250)), elements=TableElements(_password_rows()),
                          ocr=ocr)
        await call_tool(h, "check", question="Is the password filled in?")
        await h.session.stop()
        inside = (PASSWORD_RECT[0] + 100 - WIN[0], PASSWORD_RECT[1] + 15 - WIN[1])  # in the window crop
        outside = (200 + 100 - WIN[0], 200 + 15 - WIN[1])  # the Email field
        assert ocr.images, "OCR read nothing"
        assert _dark(ocr.images[0], inside) and not _dark(ocr.images[0], outside)
        sent = decode(h.provider.messages[0][1].images[0])
        sx, sy = sent.width / WIN[2], sent.height / WIN[3]
        assert _dark(sent, (int(inside[0] * sx), int(inside[1] * sy)))

    run(main())


def test_h2_look_and_find_paint_over_password_fields_before_ocr():
    from tests.test_live_check_vision import WIN, TableElements, call_tool, picture, run, started

    async def main():
        ocr = KeepingOcr()
        h = await started(img=picture((250, 250, 250)), elements=TableElements(_password_rows()), ocr=ocr)
        await call_tool(h, "find", target="Create account")
        await h.session.stop()
        assert ocr.images, "find did not read the window"
        inside = (PASSWORD_RECT[0] + 100 - WIN[0], PASSWORD_RECT[1] + 15 - WIN[1])
        assert all(_dark(img, inside) for img in ocr.images)

    run(main())


@pytest.mark.parametrize("flag", ["elevated", "own"])
def test_h2_administrator_and_own_windows_are_never_read(flag):
    from voxling.core.types import WindowInfo
    from tests.test_live_check_vision import WIN, call_tool, picture, run, started

    async def main():
        ocr = KeepingOcr()
        h = await started(["no: nothing"], img=picture((250, 250, 250)), ocr=ocr)
        h.shell.window = WindowInfo(hwnd=100, pid=1, app="admin", title="Admin", rect=WIN, **{flag: True})
        await call_tool(h, "check", question="Is a dialog open?")
        await call_tool(h, "find", target="Uninstall")
        await call_tool(h, "look")
        await h.session.stop()
        assert ocr.images == [], f"OCR read a window that is {flag}"

    run(main())


def test_h2_the_resolver_paints_over_password_fields_and_skips_own_and_admin_windows():
    from dataclasses import replace

    from tests.test_live_resolve_vision import el, make, obs

    r, _provider, _ocr, _specs = make()
    field = replace(el(1, "field", "Password", rect=(150, 100, 100, 20)), secure=True)
    o = obs([field])
    view = r._make_view(o, False)
    ix, iy = (200 - view.area[0]) * view.image.width / view.area[2], (110 - view.area[1]) * view.image.height / view.area[3]
    assert _dark(view.image, (int(ix), int(iy)))
    assert not _dark(view.image, (2, 2))
    for flag in ("own", "elevated"):
        o2 = obs([field])
        o2.window = replace(o2.window, **{flag: True})
        assert r._make_view(o2, False) is None, flag


def test_h2_a_stuck_windows_ocr_call_neither_wedges_ocr_nor_holds_up_exit(monkeypatch):
    import threading
    import time

    from voxling.win import ocr

    for name, value in (("_current", None), ("_stuck", 0)):
        monkeypatch.setattr(ocr, name, value, raising=False)
    release = threading.Event()
    try:
        with pytest.raises(TimeoutError):
            ocr._run(release.wait, 30, timeout=0.2)
        started = time.monotonic()
        assert ocr._run(lambda: 42, timeout=2.0) == 42
        assert time.monotonic() - started < 1.0, "the next call waited behind the stuck one"
        workers = [t for t in threading.enumerate() if t.name.startswith("voxling-ocr")]
        assert workers and all(t.daemon for t in workers), "an OCR thread would hold up exit"
        # Windows stuck again and again: OCR gives up instead of starting threads forever.
        for _ in range(getattr(ocr, "MAX_STUCK", 2)):
            try:
                ocr._run(release.wait, 30, timeout=0.1)
            except (TimeoutError, RuntimeError):
                pass
        with pytest.raises(RuntimeError):
            ocr._run(lambda: 1, timeout=0.5)
    finally:
        release.set()


# =========================================================================== H1 camera


def test_h1_the_camera_is_off_until_the_user_turns_it_on(tmp_path):
    import json

    from voxling.core.config import load_settings, save_settings

    assert Settings().camera_allowed is False
    old = tmp_path / "old.json"  # saved by an older Voxling, with the old default written out
    old.write_text(json.dumps({"camera_allowed": True, "settings_version": 2}), encoding="utf-8")
    assert load_settings(old).camera_allowed is False
    s = Settings()
    s.camera_allowed = True  # the user's own choice, saved by this Voxling
    save_settings(s, tmp_path / "new.json")
    assert load_settings(tmp_path / "new.json").camera_allowed is True


@pytest.mark.parametrize("line, asks", [
    ("look at this email", False),
    ("see this?", False),
    ("can you look at this for me", False),
    ("don't turn on my camera", False),
    ("do not use the webcam", False),
    ("turn the camera off", False),
    ("stop the camera", False),
    ("متشغلش الكاميرا", False),
    ("no enciendas la cámara", False),
    ("n'allume pas la caméra", False),
    ("zet de camera niet aan", False),
    ("turn on the camera", True),
    ("turn on the camera, I'm not sure what this is", True),
    ("what am I holding?", True),
    ("look at me", True),
    ("شغل الكاميرا", True),
    ("enciende la cámara", True),
    ("¿qué tengo en la mano?", True),
    ("wat heb ik in mijn hand", True),
    ("allume la caméra", True),
    ("zet de camera aan", True),
])
def test_h1_only_explicit_camera_words_count_and_negation_is_read(line, asks):
    from voxling.brain.live.tools import asks_for_camera

    assert asks_for_camera(line) is asks


class FakeCamera:
    """CameraSource stand-in: never touches a real webcam."""

    made: list = []
    slow_open = False  # open() waits until the test lets it finish

    def __init__(self, index=0, **kw):
        import threading

        self.open_calls = self.closed = 0
        self.opening = threading.Event()  # set while open() runs
        self.let_open = threading.Event()
        if not FakeCamera.slow_open:
            self.let_open.set()
        self.let_close = threading.Event()
        self.let_close.set()
        self.fail_grab = None
        FakeCamera.made.append(self)

    def open(self):
        self.open_calls += 1
        self.opening.set()
        self.let_open.wait(10)

    def grab(self):
        from types import SimpleNamespace

        if self.fail_grab is not None:
            raise self.fail_grab
        return SimpleNamespace(jpeg=b"camera", width=64, height=36, thumb=bytes([128] * 64), region=(0, 0, 64, 36))

    def close(self):
        self.let_close.wait(10)
        self.closed += 1


@pytest.fixture
def fake_camera(monkeypatch):
    import voxling.win.camera as camera_mod

    FakeCamera.made = []
    monkeypatch.setattr(camera_mod, "CameraSource", FakeCamera)
    monkeypatch.setattr(FakeCamera, "slow_open", False)
    yield FakeCamera
    for cam in FakeCamera.made:  # nothing is left waiting
        cam.let_open.set()
        cam.let_close.set()


def _cam_session(**settings):
    from tests.test_live_session import make

    h = make(camera_allowed=True, **settings)
    h.cams = []
    h.ev.live_camera = h.cams.append
    return h


def test_h1_each_line_turns_the_camera_on_once(fake_camera):
    from tests.test_live_session import call_tool, run, say_line

    async def main():
        h = _cam_session()
        await h.session.start()
        await say_line(h, "turn on the camera please")
        assert (await call_tool(h, "camera", "c1", on=True))["ok"]
        assert (await call_tool(h, "camera", "c2", on=False))["ok"]
        again = await call_tool(h, "camera", "c3", on=True)  # the same line, a few seconds later
        assert not again["ok"] and len(fake_camera.made) == 1
        await say_line(h, "turn the camera on again")
        assert (await call_tool(h, "camera", "c4", on=True))["ok"]
        await h.session.stop()

    run(main())


def test_h1_a_badge_shows_for_the_whole_time_camera_frames_go_out(fake_camera):
    from tests.test_live_session import call_tool, run, say_line

    async def main():
        h = _cam_session()
        await h.session.start()
        await say_line(h, "use my webcam")
        await call_tool(h, "camera", "c1", on=True)
        assert h.cams == [True]
        await call_tool(h, "camera", "c2", on=False)
        assert h.cams == [True, False]
        await say_line(h, "camera on please")
        await call_tool(h, "camera", "c3", on=True)
        await h.session.stop()  # the conversation ends with the camera on
        assert h.cams == [True, False, True, False]

    run(main())


def test_h1_the_overlay_shows_a_camera_badge_by_the_orb():
    from PySide6.QtWidgets import QApplication

    from tests.test_ui_overlay import PRIMARY, Rig, _talk

    QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
    rig = Rig()
    try:
        _talk(rig)
        assert not rig.overlay.camera_shown()
        rig.bridge.liveCamera.emit(True)
        rig.run(200)
        assert rig.overlay.camera_shown()
        key, box = rig.overlay._camera_place
        assert key == PRIMARY.key and box[2] >= 16
        assert "camera" in rig.overlay._items(PRIMARY, rig.clock.t)
        rig.bridge.liveCamera.emit(False)
        rig.run(200)
        assert not rig.overlay.camera_shown()
        rig.bridge.liveCamera.emit(True)
        _talk(rig, "off", 600)  # the conversation ended: no camera
        assert not rig.overlay.camera_shown()
    finally:
        rig.close()


def test_h1_cancelling_while_the_camera_opens_still_turns_it_off(fake_camera):
    from tests.test_live_session import run, say_line, until

    async def main():
        h = _cam_session()
        await h.session.start()
        await say_line(h, "turn on the camera")
        from tests.test_live_session import FakeLiveBackend

        fake_camera.slow_open = True  # the driver takes its time
        h.backend.push(FakeLiveBackend.tool_call("c1", "camera", on=True))
        await until(lambda: fake_camera.made and fake_camera.made[0].opening.is_set())
        cam = fake_camera.made[0]
        await h.session.stop()  # Esc twice, or the conversation ending, while it opens
        cam.let_open.set()  # the driver finishes opening: the light would come on...
        await until(lambda: cam.closed >= 1, timeout=3.0)  # ...and goes straight off
        assert not h.session.camera_on()

    run(main())


def test_h1_a_camera_that_never_opens_is_closed_without_waiting_on_it(fake_camera, monkeypatch):
    import time

    from voxling.brain.live import tools as tools_mod
    from tests.test_live_session import call_tool, run, say_line

    monkeypatch.setattr(tools_mod, "CAMERA_OPEN_S", 0.2, raising=False)

    async def main():
        h = _cam_session()
        await h.session.start()
        await say_line(h, "turn on the webcam")
        orig_init = FakeCamera.__init__

        def wedged(self, *a, **kw):
            orig_init(self, *a, **kw)
            self.let_open.clear()  # never opens...
            self.let_close.clear()  # ...and closing waits on the driver too

        monkeypatch.setattr(FakeCamera, "__init__", wedged)
        started = time.monotonic()
        out = await asyncio.wait_for(call_tool(h, "camera", "c1", on=True), 5.0)
        assert not out["ok"] and time.monotonic() - started < 3.0
        cam = fake_camera.made[0]
        cam.let_open.set()
        cam.let_close.set()
        from tests.test_live_session import until

        await until(lambda: cam.closed >= 1, timeout=3.0)
        await h.session.stop()

    run(main())


def test_h1_an_unplugged_camera_is_let_go_once_not_a_traceback_per_frame(fake_camera, caplog):
    import logging

    from voxling.win.camera import LOST, CameraError
    from tests.test_live_session import call_tool, run, say_line

    async def main():
        h = _cam_session()
        await h.session.start()
        await say_line(h, "look at me through the camera")
        await call_tool(h, "camera", "c1", on=True)
        cam = fake_camera.made[0]
        cam.fail_grab = CameraError(LOST)
        with caplog.at_level(logging.INFO, logger="voxling"):
            for _ in range(5):
                await h.session._send_frame_now()
        assert not h.session.camera_on() and cam.closed >= 1
        assert h.cams == [True, False]
        assert not [r for r in caplog.records if r.exc_info], "a traceback was logged"
        assert sum("stopped sending pictures" in n[1] for n in h.ev.notices) == 1
        await h.session._send_frame_now()  # the screen again
        await h.session.stop()

    run(main())
