"""Open models: the recommendation table, what is installed, Ollama downloads, the catalogue
defaults, and the guide window (offscreen, with fake HTTP and no real downloads)."""
from __future__ import annotations

import asyncio
import json
import re
import threading

import httpx
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication

from voxling.brain.providers import catalog
from voxling.brain.providers import open_models as om
from voxling.core.config import Settings
from voxling.ui import open_models_guide as G
from voxling.ui import widgets as W

from .test_ui_shell import MemSecrets, Spy, app, ctx, english, home, is_shown, keep, pump  # noqa: F401 - fixtures

GROQ_KEY = "gsk-test-THIS-IS-A-SECRET-0123456789"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def http(monkeypatch):
    """Route every client open_models makes through a handler; returns the requests seen."""
    seen: list[httpx.Request] = []
    state = {"handler": lambda request: httpx.Response(404)}

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return state["handler"](request)

    monkeypatch.setattr(om, "new_client", lambda timeout=None: httpx.AsyncClient(transport=httpx.MockTransport(handle)))

    def install(handler):
        state["handler"] = handler
        return seen

    return install


# --------------------------------------------------------------------------- the table

_ID_FORMS = {
    "ollama": re.compile(r"[a-z0-9][a-z0-9.\-]*(:[a-z0-9.\-]+)?"),
    "lmstudio": re.compile(r"[a-z0-9\-]+/[a-z0-9.\-]+"),
    "groq": re.compile(r"[a-z0-9\-]+(/[a-z0-9.\-]+)?"),
}
_WHISPER_SIZES = {"tiny", "base", "small", "medium", "large-v3", "large-v3-turbo", "turbo", "distil-large-v3"}


def test_every_route_and_task_has_one_pick_per_tier():
    for route in om.ROUTES:
        for task in om.PICK_TASKS:
            for tier in om.TIERS:
                found = om.picks(route, task, tier)
                assert len(found) == 1, (route, task, tier)
    assert len(om.PICKS) == len(om.ROUTES) * len(om.PICK_TASKS) * len(om.TIERS)
    assert set(om.PICK_TASKS) < set(om.TASKS)
    assert not om.picks(task="live") and not om.picks(task="images"), "no open model does these"


def test_ids_are_well_formed_and_match_their_kind():
    for p in om.PICKS:
        where = (p.route, p.task, p.tier)
        assert p.kind in om.KINDS, where
        assert p.note and p.hardware and "\n" not in p.note and len(p.note) <= 200, where
        if p.kind in ("chat", "windows"):
            assert p.model == "" and p.size_gb == 0 and p.command == "", where
        elif p.kind == "whisper":
            assert p.model in _WHISPER_SIZES and p.spec == f"local:{p.model}", where
            assert p.command == "pip install voxling[local-voice]"
        else:
            assert p.kind == p.route and _ID_FORMS[p.route].fullmatch(p.model), where
            assert p.label and p.source.startswith("https://"), where
        if p.kind in ("ollama", "lmstudio"):
            assert p.size_gb > 0, where
        if p.kind == "groq":
            assert p.size_gb == 0, "nothing to download from Groq"


def test_the_main_model_can_see_and_grows_with_the_pc():
    sizes = {route: [om.pick(route, "planner", t).size_gb for t in om.TIERS] for route in om.LOCAL_ROUTES}
    for route, row in sizes.items():
        assert row == sorted(row) and len(set(row)) == 3, route
    # Vision models only (Voxling sends screenshots): Qwen3-VL and Qwen3.8 both read images.
    for p in om.picks(task="planner"):
        assert "qwen3-vl" in p.model or "qwen3.8" in p.model, p
    assert {p.model for p in om.picks("groq", "planner")} == {"qwen/qwen3.8-27b"}
    assert {p.model for p in om.picks("groq", "stt")} == {"whisper-large-v3-turbo"}
    assert om.pick("ollama", "decision", "strong").model == "clef-flash"
    assert om.pick("ollama", "stt", "small").spec == "local:base"


def test_commands_for_each_kind():
    assert om.pick("ollama", "planner", "balanced").command == "ollama pull qwen3-vl:8b"
    assert om.pick("lmstudio", "planner", "balanced").command == "lms get qwen/qwen3-vl-8b"
    assert om.pick("groq", "planner", "small").command == ""
    assert om.pick("ollama", "planner", "small").downloadable and not om.pick("lmstudio", "planner", "small").downloadable


def test_every_task_explains_its_limits_on_every_route():
    for route in om.ROUTES:
        for task in om.TASKS:
            assert om.limits(task, route), (route, task)
    for lim in om.LIMITS:
        assert lim.task in om.TASKS and set(lim.routes) <= set(om.ROUTES)
        assert "\n" not in lim.text and len(lim.text) <= 160
    assert any("Gemini" in text for text in om.limits("live", "ollama"))
    assert any("Gemini or OpenAI" in text for text in om.limits("images", "groq"))


def test_tiers_follow_memory_and_graphics_card():
    assert om.tier_for(om.Hardware(8, 0)) == "small"
    assert om.tier_for(om.Hardware(7.8, 2)) == "small"
    assert om.tier_for(om.Hardware(15.8, 0)) == "balanced", "16 GB as Windows reports it"
    assert om.tier_for(om.Hardware(8, 8)) == "balanced"
    assert om.tier_for(om.Hardware(32, 24)) == "strong"
    assert om.tier_for(om.Hardware(64, 12)) == "balanced", "a big memory without a big graphics card"
    assert om.recommended_model("ollama", "small") == "qwen3-vl:4b"
    assert om.recommended_model("lmstudio", "strong") == "qwen/qwen3.8-27b"
    assert om.recommended_model("ollama", "nonsense") == "qwen3-vl:8b"
    assert om.recommended_model("demo") == ""


def test_hardware_detection_is_cheap_and_never_raises(monkeypatch):
    om.detect_hardware.cache_clear()
    monkeypatch.setattr(om, "_gpus", lambda: (_ for _ in ()).throw(OSError("no registry")))
    monkeypatch.setattr(om, "_ram_bytes", lambda: 16 * (1 << 30))
    hw = om.detect_hardware()
    assert hw == om.Hardware(16.0, 0.0, "")
    om.detect_hardware.cache_clear()
    monkeypatch.setattr(om, "_gpus", lambda: [("Basic Display", 0), ("Big GPU", 24 * (1 << 30))])
    assert om.detect_hardware() == om.Hardware(16.0, 24.0, "Big GPU")
    om.detect_hardware.cache_clear()


# --------------------------------------------------------------------------- the catalogue


def test_catalogue_defaults_are_the_balanced_picks():
    for route in om.ROUTES:
        row = catalog.info(route)
        assert row.default_model == om.recommended_model(route, "balanced"), route
        assert row.fast_model == "", "checks reuse the main model"
        planner_ids = {p.model for p in om.picks(route, "planner")}
        assert planner_ids <= set(row.models), route
    assert catalog.info("ollama").default_model == "qwen3-vl:8b"
    assert catalog.info("lmstudio").default_model == "qwen/qwen3-vl-8b"
    assert catalog.info("groq").default_model == "qwen/qwen3.8-27b"


def test_a_saved_choice_is_kept():
    s = Settings(provider="ollama:llava:13b")
    assert s.model() == "llava:13b"  # the catalogue only suggests; nothing rewrites a saved model
    assert catalog.fast_spec_for(s.provider, s) == "ollama:llava:13b"


# --------------------------------------------------------------------------- using a pick


def test_use_pick_sets_each_task():
    s = Settings(provider="gemini:gemini-4-hydrogen", fast_provider="gemini:gemini-3.5-flash-lite")
    planner = om.pick("ollama", "planner", "balanced")
    assert not om.in_use(planner, s)
    assert om.use_pick(planner, s) == ["provider", "fast_provider"]
    assert s.provider == "ollama:qwen3-vl:8b" and s.fast_provider == "" and om.in_use(planner, s)
    assert om.in_use(om.Pick("ollama", "planner", "x", "qwen3-vl:8b", "ollama", "", 0, "", ""),
                     Settings(provider="ollama:QWEN3-VL:8b"))

    screen = om.pick("ollama", "screen", "balanced")
    s.fast_provider = "ollama:qwen3-vl:2b"
    assert not om.in_use(screen, s)
    om.use_pick(screen, s)
    assert s.fast_provider == "" and om.in_use(screen, s)

    chat = om.pick("ollama", "decision", "small")
    clef = om.pick("ollama", "decision", "strong")
    assert om.in_use(chat, s)  # "auto" with a model on this PC: the chat model answers
    om.use_pick(clef, s)
    assert (s.decider, s.decider_model) == ("ollama", "clef-flash") and om.in_use(clef, s) and not om.in_use(chat, s)
    om.use_pick(chat, s)
    assert (s.decider, s.decider_model) == ("generative", "")

    stt = om.pick("ollama", "stt", "balanced")
    om.use_pick(stt, s)
    assert s.stt == "local:small" and om.in_use(stt, s)
    om.use_pick(om.pick("groq", "stt", "small"), s)
    assert s.stt == "groq:whisper-large-v3-turbo"

    s.tts, s.tts_enabled = "openai:alloy", False
    tts = om.pick("lmstudio", "tts", "small")
    assert not om.in_use(tts, s)
    assert set(om.use_pick(tts, s)) == {"tts", "tts_enabled"}
    assert s.tts == "windows" and s.tts_enabled and om.use_pick(tts, s) == []


def test_the_main_model_picks_belong_to_their_route():
    s = Settings(provider="openai:gpt-6.1-terra")
    assert not om.in_use(om.pick("ollama", "decision", "small"), s)
    assert not om.in_use(om.pick("ollama", "screen", "small"), s)


# --------------------------------------------------------------------------- what is installed


def test_detect_ollama_reads_its_tags_and_follows_the_address(http):
    seen = http(lambda r: httpx.Response(200, json={"models": [
        {"name": "qwen3-vl:8b", "model": "qwen3-vl:8b", "size": 6_200_000_000},
        {"name": "clef-flash:latest"}, {"bad": 1}, "junk"]}))
    found = run(om.detect_ollama(Settings()))
    assert str(seen[-1].url) == "http://localhost:11434/api/tags"
    assert found.reachable and found.has("qwen3-vl:8b") and found.has("clef-flash") and found.has("clef-flash:latest")
    assert not found.has("qwen3-vl:4b") and not found.has("")
    s = Settings()
    s.base_urls["ollama"] = "http://127.0.0.1:9999/v1"  # the OpenAI-compatible address Settings shows
    run(om.detect_ollama(s))
    assert str(seen[-1].url) == "http://127.0.0.1:9999/api/tags"


@pytest.mark.parametrize("failure", ["refused", "status", "garbage"])
def test_detect_ollama_when_it_is_not_running(http, failure):
    def handler(request):
        if failure == "refused":
            raise httpx.ConnectError("refused", request=request)
        if failure == "status":
            return httpx.Response(500)
        return httpx.Response(200, content=b"<html>")

    http(handler)
    found = run(om.detect_ollama(Settings()))
    assert not found.reachable and found.problem == om.OLLAMA_DOWN and found.hint == om.OLLAMA_DOWN_HINT


def test_detect_ollama_refuses_cleartext_to_another_machine(http, monkeypatch):
    monkeypatch.delenv("VOXLING_ALLOW_CLEARTEXT", raising=False)
    seen = http(lambda r: httpx.Response(200, json={"models": []}))
    s = Settings()
    s.base_urls["ollama"] = "http://192.168.1.20:11434"
    assert not run(om.detect_ollama(s)).reachable and not seen


def test_detect_lmstudio(http):
    seen = http(lambda r: httpx.Response(200, json={"object": "list", "data": [
        {"id": "qwen/qwen3-vl-8b@q4_k_m"}, {"id": "qwen3-vl-4b"}, {"id": "text-embedding-nomic"}]}))
    found = run(om.detect_lmstudio(Settings()))
    assert str(seen[-1].url) == "http://localhost:1234/v1/models"
    assert found.reachable and found.has("qwen/qwen3-vl-8b") and found.has("qwen/qwen3-vl-4b")
    assert not found.has("qwen/qwen3.8-27b")
    s = Settings()
    s.base_urls["lmstudio"] = "http://localhost:4321"
    run(om.detect_lmstudio(s))
    assert str(seen[-1].url) == "http://localhost:4321/v1/models"
    http(lambda r: (_ for _ in ()).throw(httpx.ConnectError("down", request=r)))
    down = run(om.detect_lmstudio(Settings()))
    assert not down.reachable and down.problem == om.LMSTUDIO_DOWN


def test_detect_groq_uses_the_saved_key_in_a_header_only(http):
    seen = http(lambda r: httpx.Response(200, json={"data": [{"id": "qwen/qwen3.8-27b"}, {"id": "whisper-large-v3-turbo"}]}))
    secrets = MemSecrets()
    none = run(om.detect_groq(Settings(), secrets))
    assert not none.reachable and none.problem == om.GROQ_NO_KEY and not seen, "no key: nothing is asked"
    secrets.set("groq", GROQ_KEY)
    found = run(om.detect("groq", Settings(), secrets))
    assert seen[-1].headers["authorization"] == f"Bearer {GROQ_KEY}"
    assert str(seen[-1].url) == "https://api.groq.com/openai/v1/models" and GROQ_KEY not in str(seen[-1].url)
    assert found.reachable and found.has("qwen/qwen3.8-27b") and not found.has("meta-llama/llama-4-scout-17b-16e-instruct")
    http(lambda r: httpx.Response(401, json={"error": {"message": f"Invalid API Key {GROQ_KEY}"}}))
    bad = run(om.detect_groq(Settings(), secrets))
    assert not bad.reachable and bad.problem == om.GROQ_FAILED
    assert GROQ_KEY not in repr(bad)


def test_detect_an_unknown_route():
    assert not run(om.detect("demo", Settings())).reachable


# --------------------------------------------------------------------------- downloading


def _lines(*events) -> bytes:
    return b"".join(json.dumps(e).encode() + b"\n" for e in events)


PULL_EVENTS = (
    {"status": "pulling manifest"},
    {"status": "pulling aaa", "digest": "sha256:aaa", "total": 4_000_000_000, "completed": 0},
    {"status": "pulling aaa", "digest": "sha256:aaa", "total": 4_000_000_000, "completed": 2_000_000_000},
    {"status": "pulling bbb", "digest": "sha256:bbb", "total": 1_000_000_000, "completed": 1_000_000_000},
    {"status": "pulling aaa", "digest": "sha256:aaa", "total": 4_000_000_000, "completed": 4_000_000_000},
    {"status": "verifying sha256 digest"},
    {"status": "writing manifest"},
    {"status": "success"},
)


def test_pull_tracker_adds_up_the_layers():
    t = om.PullTracker()
    assert t.feed("") is None and t.feed("not json") is None and t.feed("[1, 2]") is None
    p = t.feed(json.dumps(PULL_EVENTS[0]))
    assert p.status == "pulling manifest" and p.fraction is None
    t.feed(json.dumps(PULL_EVENTS[1]))
    assert t.progress.fraction == 0.0
    t.feed(json.dumps(PULL_EVENTS[2]).encode())
    assert t.progress.fraction == pytest.approx(0.5)
    t.feed(json.dumps(PULL_EVENTS[3]))
    assert (t.progress.completed, t.progress.total) == (3_000_000_000, 5_000_000_000)
    t.feed(json.dumps({"status": "pulling aaa", "digest": "sha256:aaa", "total": 4_000_000_000, "completed": 9e12}))
    assert t.progress.completed == 5_000_000_000, "completed never passes the total"
    t.feed(json.dumps({"status": "success"}))
    assert t.progress.done and t.progress.fraction == 1.0 and not t.progress.error
    e = om.PullTracker()
    assert e.feed('{"error": "pull model manifest: file does not exist"}').error.startswith("pull model manifest")


def test_pull_streams_progress_and_finishes(http):
    seen = http(lambda r: httpx.Response(200, content=_lines(*PULL_EVENTS),
                                         headers={"content-type": "application/x-ndjson"}))
    reports: list[float | None] = []
    result = run(om.pull_ollama("qwen3-vl:8b", Settings(), on_progress=lambda p: reports.append(p.fraction)))
    assert result.done and not result.error and not result.cancelled
    req = seen[-1]
    assert req.method == "POST" and str(req.url) == "http://localhost:11434/api/pull"
    assert json.loads(req.content) == {"model": "qwen3-vl:8b", "stream": True}
    assert reports[0] is None and reports[-1] == 1.0 and len(reports) == len(PULL_EVENTS)
    numbers = [r for r in reports if r is not None]
    assert numbers == sorted(numbers)


def test_pull_can_be_cancelled(http):
    http(lambda r: httpx.Response(200, content=_lines(*PULL_EVENTS)))
    cancel = threading.Event()
    reports = []

    def on_progress(p):
        reports.append(p.fraction)
        if len(reports) == 2:
            cancel.set()

    result = run(om.pull_ollama("qwen3-vl:8b", Settings(), on_progress=on_progress, cancel=cancel))
    assert result.cancelled and not result.done and not result.error and len(reports) == 2


def test_pull_reports_failures_without_raising(http):
    seen = http(lambda r: httpx.Response(404, content=b'{"error":"pull model manifest: file does not exist"}'))
    result = run(om.pull_ollama("no-such-model:1b", Settings()))
    assert result.error == "pull model manifest: file does not exist" and not result.done
    http(lambda r: httpx.Response(200, content=_lines(PULL_EVENTS[0], {"error": "disk full"})))
    assert run(om.pull_ollama("qwen3-vl:8b", Settings())).error == "disk full"
    http(lambda r: httpx.Response(200, content=_lines(PULL_EVENTS[0])))  # the stream ended early
    assert run(om.pull_ollama("qwen3-vl:8b", Settings())).error == om.PULL_FAILED
    http(lambda r: (_ for _ in ()).throw(httpx.ConnectError("refused", request=r)))
    assert run(om.pull_ollama("qwen3-vl:8b", Settings())).error == om.OLLAMA_DOWN
    before = len(seen)
    for bad in ("", "../etc", "a b", "-flag", "x" * 300):
        assert run(om.pull_ollama(bad, Settings())).error == om.PULL_BAD_MODEL
    assert len(seen) == before, "a bad name is never sent"


class _Firehose:
    """An async body that counts what was read: ``chunks`` of ``size`` bytes, ``pause`` seconds apart."""

    def __init__(self, piece: bytes, size: int = 1 << 20, chunks: int = 64, pause: float = 0.0):
        self.piece, self.size, self.chunks, self.pause, self.sent = piece, size, chunks, pause, 0

    async def __aiter__(self):
        block = (self.piece * (self.size // len(self.piece) + 1))[: self.size]
        for _ in range(self.chunks):
            if self.pause:
                await asyncio.sleep(self.pause)
            self.sent += len(block)
            yield block


def test_a_huge_model_list_is_not_read_whole(http):
    body = _Firehose(b'{"models": [' + b'{"name": "x"},' * 100)
    http(lambda r: httpx.Response(200, content=body))
    found = run(om.detect_ollama(Settings()))
    assert not found.reachable
    assert body.sent <= om.MAX_LIST_BYTES + (1 << 20), "64 MB were offered; only the cap is read"


def test_a_slow_trickle_of_a_model_list_gives_up(http, monkeypatch):
    monkeypatch.setattr(om, "CHECK_DEADLINE_S", 0.3)
    body = _Firehose(b" ", size=16, chunks=200, pause=0.05)  # 10 s of whitespace, each byte in time
    http(lambda r: httpx.Response(200, content=body))
    found = run(om.detect_ollama(Settings()))
    assert not found.reachable and body.sent < 200 * 16


def test_a_pull_line_without_an_end_is_not_read_whole(http):
    body = _Firehose(b'{"status": "pulling ' + b"a" * 1000)
    http(lambda r: httpx.Response(200, content=body))
    result = run(om.pull_ollama("qwen3-vl:8b", Settings()))
    assert result.error == om.PULL_FAILED and not result.done
    assert body.sent <= om.MAX_LINE_BYTES + (1 << 20)


def test_a_huge_pull_error_body_is_not_read_whole(http):
    body = _Firehose(b"x")
    http(lambda r: httpx.Response(500, content=body))
    result = run(om.pull_ollama("qwen3-vl:8b", Settings()))
    assert result.error == om.PULL_FAILED and body.sent <= om.MAX_LINE_BYTES + (1 << 20)


def test_an_error_from_the_server_is_scrubbed(http):
    from voxling.brain.providers.base import remember_secret

    remember_secret(GROQ_KEY)
    http(lambda r: httpx.Response(200, content=_lines(PULL_EVENTS[0], {"error": f"bad header {GROQ_KEY} rejected"})))
    result = run(om.pull_ollama("qwen3-vl:8b", Settings()))
    assert result.error and GROQ_KEY not in result.error and "rejected" in result.error
    http(lambda r: httpx.Response(400, content=json.dumps({"error": f"no: {GROQ_KEY}"}).encode()))
    result = run(om.pull_ollama("qwen3-vl:8b", Settings()))
    assert result.error and GROQ_KEY not in result.error


# --------------------------------------------------------------------------- the guide window


@pytest.fixture
def at_once(monkeypatch):
    """Checks and downloads run at once on this thread; ``held`` keeps them for later instead."""
    state = {"hold": False, "held": []}

    def runner(work):
        if state["hold"]:
            state["held"].append(work)
        else:
            work()

    monkeypatch.setattr(G, "run_in_background", runner)
    return state


@pytest.fixture
def balanced_pc(monkeypatch):
    monkeypatch.setattr(om, "detect_hardware", lambda: om.Hardware(16.0, 8.0, "Test GPU"))


def ollama_server(installed=("qwen3-vl:8b",), pull_events=PULL_EVENTS):
    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": n} for n in installed]})
        if request.url.path == "/api/pull":
            return httpx.Response(200, content=_lines(*pull_events))
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "qwen/qwen3-vl-8b"}]})
        return httpx.Response(404)

    return handler


def make_guide(ctx, keep, route=""):
    guide = G.OpenModelsGuide(ctx, route)
    keep(guide)
    return guide


def test_guide_shows_each_task_for_ollama(app, ctx, keep, http, at_once, balanced_pc):
    seen = http(ollama_server())
    ctx.settings.provider = "ollama:qwen3-vl:8b"
    guide = make_guide(ctx, keep)
    pump(app)
    assert guide.route == "ollama" and guide.tier == "balanced" and guide.route_choice.value() == "ollama"
    assert [r.url.path for r in seen] == ["/api/tags"], "only a check: nothing is downloaded on opening"
    assert guide.route_status.state == "ok" and "1 model downloaded" in guide.route_status.text.text()
    assert set(guide.cards) == set(om.TASKS)

    planner = guide.cards["planner"]
    assert planner.name.text() == "Qwen3-VL 8B" and "qwen3-vl:8b" in planner.details.text()
    assert planner.status.state == "ok" and planner.status.text.text() == "Downloaded."
    assert planner.download.isHidden() and planner.copy.isHidden()
    assert planner.use.text() == "In use" and not planner.use.isEnabled()
    assert "Small local models misread screens more often and are slower." in planner.limit_texts()

    assert guide.cards["screen"].name.text() == "The main model"
    assert guide.cards["decision"].status.state == "ok"
    stt = guide.cards["stt"]
    assert stt.name.text() == "Whisper small"
    assert is_shown(stt.copy) == (not om.whisper_installed()), "the add-on's command only while it is missing"
    assert guide.cards["live"].pick_box.isHidden()
    assert any("Gemini" in t for t in guide.cards["live"].limit_texts())
    assert any("Gemini or OpenAI" in t for t in guide.cards["images"].limit_texts())
    assert not W.render(guide, 1.0).toImage().isNull()


def test_guide_downloads_with_progress_and_marks_it_downloaded(app, ctx, keep, http, at_once, balanced_pc):
    seen = http(ollama_server())
    guide = make_guide(ctx, keep, "ollama")
    guide.set_tier("strong")
    planner = guide.cards["planner"]
    assert planner.pick.model == "qwen3.8:27b"
    assert planner.status.text.text() == "Not downloaded yet." and is_shown(planner.download) and is_shown(planner.copy)
    assert "ollama pull qwen3.8:27b" in planner.command.text()
    assert "Voxling suggested Balanced" in guide.tier_note.text()

    progress = []
    guide.worker.progress.connect(lambda model, p: progress.append((model, p.fraction)))
    planner.download.click()
    pump(app)
    pulls = [r for r in seen if r.url.path == "/api/pull"]
    assert len(pulls) == 1 and json.loads(pulls[0].content)["model"] == "qwen3.8:27b"
    assert progress and progress[-1] == ("qwen3.8:27b", 1.0)
    assert not guide.cancels and planner.progress_box.isHidden()
    assert planner.status.text.text() == "Downloaded." and planner.download.isHidden()


def test_guide_download_progress_and_cancel(app, ctx, keep, http, at_once, balanced_pc):
    http(ollama_server(installed=()))
    guide = make_guide(ctx, keep, "ollama")
    planner = guide.cards["planner"]
    at_once["hold"] = True
    planner.download.click()
    assert "qwen3-vl:8b" in guide.cancels and is_shown(planner.progress_box) and planner.download.isHidden()
    assert planner.progress_text.text() == "Starting…"
    guide._on_progress("qwen3-vl:8b", om.PullProgress(completed=3_100_000_000, total=6_200_000_000))
    assert planner.bar.value == pytest.approx(0.5) and planner.progress_text.text() == "3.1 of 6.2 GB"
    planner.download.click()  # a second click while it runs starts nothing
    assert len(at_once["held"]) == 1
    planner.cancel.click()
    assert guide.cancels["qwen3-vl:8b"].is_set() and planner.progress_text.text() == "Stopping…"
    at_once["held"].pop()()  # the worker sees the cancel at the first line
    pump(app)
    assert not guide.cancels and planner.progress_box.isHidden()
    assert planner.status.state == "info" and "continues where it left off" in planner.status.text.text()
    assert is_shown(planner.download), "it can be started again"


def test_guide_use_this_changes_the_setting(app, ctx, keep, http, at_once, balanced_pc):
    http(ollama_server())
    saved = Spy(ctx.bridge.settingsSaved)
    guide = make_guide(ctx, keep, "ollama")
    assert ctx.settings.provider.startswith("anthropic:")
    decision = guide.cards["decision"]
    assert not decision.use.isEnabled() and decision.use.toolTip(), "the main model must be on this service first"
    planner = guide.cards["planner"]
    planner.use.click()
    assert ctx.settings.provider == "ollama:qwen3-vl:8b" and len(saved) == 1
    assert planner.use.text() == "In use" and not planner.use.isEnabled()
    guide.set_tier("strong")
    decision.use.click()
    assert (ctx.settings.decider, ctx.settings.decider_model) == ("ollama", "clef-flash")
    guide.cards["stt"].use.click()
    assert ctx.settings.stt == "local:large-v3-turbo"


def test_guide_lm_studio_copies_the_command(app, ctx, keep, http, at_once, balanced_pc):
    http(ollama_server())
    guide = make_guide(ctx, keep, "lmstudio")
    planner = guide.cards["planner"]
    assert planner.status.text.text() == "Downloaded."  # the server lists qwen/qwen3-vl-8b
    guide.set_tier("small")
    assert planner.pick.model == "qwen/qwen3-vl-4b" and planner.download.isHidden(), "never downloads for LM Studio"
    assert "lms get qwen/qwen3-vl-4b" in planner.command.text() and "Discover" in planner.command.text()
    planner.copy.click()
    assert QGuiApplication.clipboard().text() == "lms get qwen/qwen3-vl-4b"
    assert planner.copy.text() == "Copied"


def test_guide_groq_hides_the_pc_and_reports_a_missing_key(app, ctx, keep, http, at_once, balanced_pc):
    seen = http(lambda r: httpx.Response(200, json={"data": [{"id": "qwen/qwen3.8-27b"}]}))
    guide = make_guide(ctx, keep, "groq")
    assert guide.tier_row.isHidden()
    assert guide.route_status.state == "warn" and "No Groq key" in guide.route_status.text.text()
    assert is_shown(guide.get_link) and not seen
    ctx.secrets.set("groq", GROQ_KEY)
    guide.recheck.click()
    assert guide.route_status.state == "ok" and guide.cards["planner"].status.text.text() == "Ready on Groq."
    assert guide.cards["stt"].pick.spec == "groq:whisper-large-v3-turbo"
    guide.set_route("ollama")
    assert is_shown(guide.tier_row) and guide.route_choice.value() == "ollama"


def test_guide_when_ollama_is_not_running(app, ctx, keep, http, at_once, balanced_pc):
    http(lambda r: (_ for _ in ()).throw(httpx.ConnectError("refused", request=r)))
    guide = make_guide(ctx, keep, "ollama")
    assert guide.route_status.state == "warn" and "not running" in guide.route_status.text.text()
    assert is_shown(guide.get_link) and guide.get_link.url == "https://ollama.com/download"
    planner = guide.cards["planner"]
    assert planner.download.isHidden() and is_shown(planner.copy), "nothing to download to: the command is offered"


def test_guide_reads_right_to_left_in_arabic(app, ctx, keep, http, at_once, balanced_pc):
    from voxling.ui import i18n

    http(ollama_server())
    i18n.set_language("ar")
    guide = make_guide(ctx, keep, "ollama")
    guide.present()
    W.settle_layouts(guide)
    pump(app)
    assert guide.isRightToLeft()
    x = lambda w: w.mapTo(guide, QPoint(0, 0)).x() + w.width() / 2  # noqa: E731
    assert x(guide.close_button) < guide.width() / 2, "caption buttons on the left"
    seg = guide.route_choice
    assert seg.isRightToLeft() and seg._seg_rect(0).center().x() > seg._seg_rect(2).center().x()
    planner = guide.cards["planner"]
    assert x(planner.use) < x(planner.name), "buttons on the left, words on the right"

    bar = G.ProgressBar()
    keep(bar)
    bar.resize(200, 10)
    bar.set_value(0.25)
    assert bar.isRightToLeft() and bar.fill_rect().right() > 190 and bar.fill_rect().left() > 140
    assert not W.render(guide, 1.0).toImage().isNull()
    i18n.set_language("en")
    ltr = G.ProgressBar()
    keep(ltr)
    ltr.resize(200, 10)
    ltr.set_value(0.25)
    assert ltr.fill_rect().left() < 10


def _start_held_download(app, guide, at_once):
    at_once["hold"] = True
    guide.cards["planner"].download.click()
    event = guide.cancels["qwen3-vl:8b"]
    assert not event.is_set()
    return event


def test_closing_the_guide_stops_its_downloads(app, ctx, keep, http, at_once, balanced_pc):
    http(ollama_server(installed=()))
    guide = make_guide(ctx, keep, "ollama")
    event = _start_held_download(app, guide, at_once)
    guide.close()
    assert event.is_set(), "an 18 GB download must not go on after its window closed"


def test_a_guide_deleted_without_closing_still_stops_its_downloads(app, ctx, http, at_once, balanced_pc):
    import shiboken6

    http(ollama_server(installed=()))
    guide = G.OpenModelsGuide(ctx, "ollama")
    event = _start_held_download(app, guide, at_once)
    shiboken6.delete(guide)
    pump(app)
    assert event.is_set()
    at_once["held"].pop()()  # the worker finishes after the window is gone: nothing breaks
    pump(app)


def test_the_guide_closes_and_stops_downloads_when_voxling_quits(app, ctx, keep, http, at_once, balanced_pc):
    http(ollama_server(installed=()))
    guide = make_guide(ctx, keep, "ollama")
    guide.present()
    event = _start_held_download(app, guide, at_once)
    ctx.bridge.quitRequested.emit()
    pump(app)
    assert event.is_set() and not guide.isVisible()


def test_the_guide_follows_a_new_language_and_keeps_its_downloads(app, ctx, keep, http, at_once, balanced_pc):
    from voxling.ui import i18n

    http(ollama_server(installed=()))
    guide = make_guide(ctx, keep, "ollama")
    guide.set_tier("strong")
    at_once["hold"] = True
    guide.cards["planner"].download.click()
    english_use = guide.cards["planner"].use.text()
    i18n.set_language("ar")
    pump(app)
    arabic_use = i18n.tr("Use this")
    assert arabic_use != "Use this", "the Arabic catalogue translates this button"
    planner = guide.cards["planner"]
    assert planner.use.text() == arabic_use != english_use
    assert guide.isRightToLeft() and guide.windowTitle() == i18n.tr("Open models")
    assert guide.tier == "strong" and "qwen3.8:27b" in guide.cancels and is_shown(planner.progress_box)
    planner.cancel.click()  # the new buttons work
    assert guide.cancels["qwen3.8:27b"].is_set()


def test_the_guide_follows_the_windows_theme(app, ctx, keep, http, at_once, balanced_pc):
    http(ollama_server())
    guide = make_guide(ctx, keep, "ollama")
    applied = []
    guide.apply_theme = lambda: applied.append(ctx.settings.theme)
    hints = QGuiApplication.styleHints()
    ctx.settings.theme = "system"
    hints.colorSchemeChanged.emit(Qt.ColorScheme.Dark)
    assert applied == ["system"]
    ctx.settings.theme = "light"  # the user's own choice: Windows changing does not matter
    hints.colorSchemeChanged.emit(Qt.ColorScheme.Dark)
    assert applied == ["system"]


def test_one_guide_stays_one_when_settings_is_built_again(app, ctx, keep, http, at_once, balanced_pc):
    from voxling.ui.settings import SettingsWindow

    http(ollama_server())
    ctx.settings.provider = "ollama:qwen3-vl:8b"
    first_settings = SettingsWindow(ctx)
    keep(first_settings)
    first_settings.open_models_guide()
    guide = first_settings._guide
    keep(guide)
    again = SettingsWindow(ctx)  # the tray builds Settings again for a new language
    keep(again)
    again.open_models_guide("groq")
    assert again._guide is guide and guide.route == "groq"


# --------------------------------------------------------------------------- entry points


def test_settings_offers_the_guide_for_open_model_services(app, ctx, keep, http, at_once, monkeypatch):
    from voxling.ui.settings import SettingsWindow

    monkeypatch.setattr(om, "detect_hardware", lambda: om.Hardware(8.0, 0.0, ""))  # a small PC
    http(ollama_server())
    win = SettingsWindow(ctx)
    keep(win)
    win.open_page("models")
    assert win.open_models_row.isHidden(), "not for Claude"
    win.provider.setCurrentIndex(win.provider.findData("ollama"))
    assert ctx.settings.provider == "ollama:qwen3-vl:4b", "the pick that suits a small PC"
    assert is_shown(win.open_models_row) and "qwen3-vl:4b" in win.open_models_row.description_label.text()
    win.open_models_button.click()
    assert isinstance(win._guide, G.OpenModelsGuide) and win._guide.route == "ollama" and win._guide.tier == "small"
    keep(win._guide)
    first = win._guide
    win.provider.setCurrentIndex(win.provider.findData("groq"))
    assert ctx.settings.provider == "groq:qwen/qwen3.8-27b"
    win.open_models_guide()
    assert win._guide is first and first.route == "groq", "one guide, showing the service in use"
    win.provider.setCurrentIndex(win.provider.findData("openai"))
    assert win.open_models_row.isHidden()


def test_settings_keeps_a_model_the_user_chose(app, ctx, keep, monkeypatch):
    from voxling.ui.settings import SettingsWindow

    monkeypatch.setattr(om, "detect_hardware", lambda: om.Hardware(8.0, 0.0, ""))
    ctx.settings.provider = "ollama:llava:13b"
    win = SettingsWindow(ctx)
    keep(win)
    assert ctx.settings.provider == "ollama:llava:13b" and win.model.text() == "llava:13b"
    assert is_shown(win.open_models_row)
    ctx.settings.stt = "local:large-v3-turbo"
    win.refresh()
    assert win.stt.data() == "local:large-v3-turbo" and win.stt.currentText() != "local:large-v3-turbo"


def test_setup_links_to_the_guide(app, ctx, keep, http, at_once, balanced_pc):
    from voxling.ui.onboarding import MODEL_STEP, Onboarding

    http(ollama_server())
    ob = Onboarding(ctx)
    keep(ob)
    ob._show_step(MODEL_STEP)
    assert ob.open_models_link.isHidden(), "not for Claude"
    ob.provider.setCurrentIndex(ob.provider.findData("lmstudio"))
    assert is_shown(ob.open_models_link) and ctx.settings.provider == "lmstudio:qwen/qwen3-vl-8b"
    ob.open_models_link.click()
    assert isinstance(ob._guide, G.OpenModelsGuide) and ob._guide.route == "lmstudio"
    keep(ob._guide)
    ob.provider.setCurrentIndex(ob.provider.findData("gemini"))
    assert ob.open_models_link.isHidden()
