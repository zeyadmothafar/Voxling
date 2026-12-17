"""Round 2 audit, privacy findings (H1 camera, H2 OCR, H4 YouTube summaries, H10 providers).

Every test here failed before its fix. Stand-ins only: no real webcam, no real screen, no OCR of the
user's screen and nothing sent to Google.
"""
from __future__ import annotations

import asyncio

import pytest

from vayke.core.config import Settings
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
    from vayke.brain.providers import fast_spec_for

    s = Settings(provider="gemini:gemini-4-hydrogen", fast_provider="openai:gpt-6-luna")  # left from OpenAI
    assert fast_spec_for(s.provider, s) == "gemini:gemini-3.5-flash-lite"
    s.fast_provider = "gemini:gemini-3.8-flash"  # the same vendor: the user's choice
    assert fast_spec_for(s.provider, s) == "gemini:gemini-3.8-flash"
    s.fast_provider = "ollama:qwen3-vl:4b"  # on this PC: nothing leaves it
    assert fast_spec_for(s.provider, s) == "ollama:qwen3-vl:4b"


def test_h10_a_local_compatible_server_never_sends_quick_checks_to_the_cloud():
    from vayke.brain.providers import fast_spec_for

    s = _local_server(fast_provider="gemini:gemini-3.5-flash-lite")
    assert fast_spec_for(s.provider, s) == s.provider
    s.fast_provider = "openai-compatible:small-vision"  # the same server
    assert fast_spec_for(s.provider, s) == "openai-compatible:small-vision"


def test_h10_a_local_compatible_server_counts_as_local_for_decisions_and_conversations():
    from vayke.brain import decide
    from vayke.brain.live import engines
    from vayke.core.types import ProviderError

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
    from vayke.brain.live import engines

    assert engines._local(Settings(provider="fake:")) == engines._local(Settings(provider="demo:")) is False
    assert engines.conversation_vendor(Settings(provider="google:gemini-4-hydrogen"), Keys()) == "gemini"
    assert engines._local(Settings(provider="lm-studio:qwen/qwen3-vl-8b"))
    assert engines.conversation_vendor(Settings(provider="lm-studio:qwen/qwen3-vl-8b"), Keys(gemini=GEMINI_KEY)) == ""


def test_h10_memory_reads_aliases_and_local_compatible_servers():
    from vayke.brain import memory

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
    from vayke.brain.providers import base
    from vayke.core import redact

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
    from vayke.brain.providers.base import remember_secret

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

    from vayke.skills.base import SkillContext

    return SkillContext(settings=SimpleNamespace(provider=provider, confirmations=True, **settings),
                        secrets={"gemini": gemini} if gemini else {})


@pytest.mark.parametrize("provider, words", [
    ("gemini:gemini-4-hydrogen", ("Google Gemini", "6,000 tokens", "paid")),
    ("anthropic:claude-opus-5-5", ("not Anthropic (Claude)", "saved Gemini key", "6,000 tokens")),
    ("ollama:qwen3-vl:8b", ("runs on this PC", "saved Gemini key", "6,000 tokens")),
    ("openai-compatible:llama", ("runs on this PC", "saved Gemini key")),
])
def test_h4_a_summary_asks_first_saying_where_it_goes_and_what_it_costs(provider, words):
    from vayke.skills import video
    from vayke.skills.base import REGISTRY, load_all

    load_all()
    ctx = _summary_ctx(provider, base_urls={"openai-compatible": "http://localhost:1234/v1"})
    risk = REGISTRY["web.video_summary"].risk({"url": YT}, ctx)
    assert risk.level == "confirm" and risk.kind == "network", risk
    for w in words:
        assert w in str(risk.reason), (w, str(risk.reason))
    assert video.MAX_CALLS <= 2


def test_h4_without_a_gemini_key_nothing_is_asked_or_sent():
    from vayke.skills import video
    from vayke.skills.base import REGISTRY, load_all

    load_all()
    risk = REGISTRY["web.video_summary"].risk({"url": YT}, _summary_ctx("anthropic:claude-opus-5-5", gemini=""))
    assert risk.level == "deny" and risk.reason == video.NO_KEY


def test_h4_a_summary_said_no_to_sends_nothing(monkeypatch):
    from types import SimpleNamespace

    from vayke.skills import video
    from vayke.skills.base import REGISTRY, load_all
    from vayke.skills.runner import SkillRunner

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
    from vayke.skills import video

    key = "sk-proj-abcdefghijklmnopqrstuvwx0123456789"
    card = "4111 1111 1111 1111"
    _url, body = video.summary_request(video.parse_youtube(YT), focus=f"the part about {key} and {card}",
                                       language=f"English {key}")
    text = repr(body)
    assert key not in text and card not in text


def test_h4_retries_are_capped(monkeypatch):
    from vayke.skills import video
    from vayke.skills.web import Refused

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
    """``vayke.win.ocr`` stand-in that keeps a copy of every picture it is given."""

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
    from vayke.core.types import WindowInfo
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

    from vayke.win import ocr

    for name, value in (("_current", None), ("_stuck", 0)):
        monkeypatch.setattr(ocr, name, value, raising=False)
    release = threading.Event()
    try:
        with pytest.raises(TimeoutError):
            ocr._run(release.wait, 30, timeout=0.2)
        started = time.monotonic()
        assert ocr._run(lambda: 42, timeout=2.0) == 42
        assert time.monotonic() - started < 1.0, "the next call waited behind the stuck one"
        workers = [t for t in threading.enumerate() if t.name.startswith("vayke-ocr")]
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
