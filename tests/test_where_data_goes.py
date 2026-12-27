"""Where the voice, the screen and a job go, with every service and with keys left over from another one.

All fakes: no model, no server, no key store, nothing over the network."""
from __future__ import annotations

import pytest

from voxling.brain.live import job_worker
from voxling.core import private
from voxling.core.config import Settings
from voxling.skills import command, web, web_links, web_read, winget  # noqa: F401 - they register their skills
from tests import test_live_session as live
from tests.test_ui_shell import app, ctx, english, home, keep  # noqa: F401 - fixtures

VOX = "vox_" + "a" * 40  # shaped like a Voxling key; not one
OTHERS = {
    "ollama": "ollama:qwen3-vl:8b",
    "lmstudio": "lmstudio:qwen/qwen3-vl-8b",
    "openai": "openai:gpt-6.1-terra",
    "anthropic": "anthropic:claude-opus-5-5",
    "groq": "groq:qwen/qwen3.8-27b",
    "openrouter": "openrouter:anthropic/claude-opus-5.5",
    "openrouter-gemini": "openrouter:google/gemini-4-hydrogen",
    "compatible": "openai-compatible:my-model",
}


@pytest.fixture(autouse=True)
def _private_off():
    private.reset_for_tests()
    yield
    private.reset_for_tests()


# --------------------------------------------------------------------------- jobs of several steps


def _conversation(monkeypatch, provider: str, secrets: dict, **settings):
    """A started conversation; what was made of Google's job worker."""
    made: list[tuple] = []

    class Worker:
        def __init__(self, key, name, **kw):
            self.key, self.model = key, name
            made.append((key, name))

        async def warm(self):
            made.append("warm")

    monkeypatch.setattr(job_worker, "GeminiWorkerModel", Worker)
    h = live.make(provider=provider, **settings)
    h.deps.secrets = secrets
    return h, made


@pytest.mark.parametrize("lean", [False, True], ids=["brain", "lean"])
@pytest.mark.parametrize("provider", list(OTHERS.values()), ids=list(OTHERS))
def test_a_left_over_gemini_key_gives_no_other_provider_a_job_worker(monkeypatch, provider, lean):
    async def main():
        h, made = _conversation(monkeypatch, provider, {"gemini": "old-key", "openai": "k"},
                                live_job_brain=not lean, live_job_worker=lean)
        await h.session.start()
        tools = h.session.tools
        assert (tools.job_brain, tools.lean) == (False, False)
        assert not tools.worker_ready("brain") and not tools.worker_ready()
        tools.job_brain = True  # whatever the conversation believes, no model comes out
        assert tools._worker_model() is None
        tools.job_brain = False
        assert made == []  # no connection to Google was opened when the conversation started
        out = await live.call_tool(h, "task", op="delegate", text="count the PDFs in Downloads and write it in a note")
        assert out["started"] is True
        await live.until(lambda: h.brain.runs)  # the planner does it, on the model the user chose
        assert made == [] and not getattr(h.session.tools.job, "_voxling_worker", False)
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("provider, secrets", [
    ("gemini:gemini-4-hydrogen", {"gemini": "key"}),
    ("google:gemini-4-hydrogen", {"gemini": "key"}),
    ("ollama:qwen3-vl:8b", {"gemini": VOX}),  # a Voxling key answers for every service (core.service)
], ids=["gemini", "alias", "voxling-key"])
def test_gemini_and_a_voxling_key_keep_the_job_worker(monkeypatch, provider, secrets):
    async def main():
        h, made = _conversation(monkeypatch, provider, secrets)
        await h.session.start()
        await live.until(lambda: "warm" in made)
        assert h.session.tools.job_brain is True and made[0] == (secrets["gemini"], "gemini-4-hydrogen")
        await h.session.stop()

    live.run(main())


def test_settings_offers_the_job_worker_only_where_it_can_run(app, ctx, keep):  # noqa: F811
    from voxling.ui.settings import SettingsWindow

    ctx.settings.provider = "gemini:gemini-4-hydrogen"
    win = SettingsWindow(ctx)
    keep(win)
    win.open_page("conversation")
    rows = (win.job_brain_row, win.job_model_row, win.job_progress_row, win.job_worker_row)
    assert all(row.isVisibleTo(win) for row in rows)
    ctx.settings.provider = "ollama:qwen3-vl:8b"
    win._load_conversation()
    assert not any(row.isVisibleTo(win) for row in rows)


# --------------------------------------------------------------------------- what the app says

KEYS = {"groq": "gsk_x", "openai": "sk-x", "gemini": "AIza-x"}
HERE = "Ollama: screen and voice stay on this PC."
ONLINE = "Ollama runs this model online, so your screen goes to its servers while Voxling works."
AWAY = "Ollama runs on another computer, so your screen goes there while Voxling works."


@pytest.fixture
def whisper(monkeypatch):
    monkeypatch.setattr("voxling.voice.stt.local_available", lambda: True)


@pytest.mark.parametrize("settings, says", [
    (dict(provider="ollama:qwen3-vl:8b"), HERE),
    (dict(provider="ollama:qwen3-vl:8b", base_urls={"ollama": "http://127.0.0.1:11434"}), HERE),
    (dict(provider="ollama:qwen3.5:cloud"), ONLINE + " Voice stays on this PC."),
    (dict(provider="ollama:gpt-oss:120b-cloud"), ONLINE + " Voice stays on this PC."),
    (dict(provider="ollama:qwen3-vl:8b", base_urls={"ollama": "http://192.0.2.7:11434"}), AWAY + " Voice stays on this PC."),
    (dict(provider="ollama:qwen3.5:cloud", live_hear="groq"), ONLINE + " Voice goes to Groq."),
    # The conversation hears with Whisper here; the saved cloud keys belong to hold-to-talk only.
    (dict(provider="ollama:qwen3-vl:8b", interaction="push"), "Ollama: your screen stays on this PC. Voice goes to OpenAI."),
    (dict(provider="ollama:qwen3-vl:8b", live_hear="groq"), "Ollama: your screen stays on this PC. Voice goes to Groq."),
    (dict(provider="ollama:qwen3-vl:8b", live_speak="openai"), HERE + " The answers go to OpenAI to be read aloud."),
    (dict(provider="lmstudio:qwen/qwen3-vl-8b"), "LM Studio: screen and voice stay on this PC."),
    # Whisper chosen for hold-to-talk does not hear a conversation with Gemini Live.
    (dict(provider="gemini:gemini-4-hydrogen", stt="local:small"), "Screen and voice go to Google while Voxling works."),
    (dict(provider="gemini:gemini-4-hydrogen", stt="local:small", interaction="push"),
     "Your screen goes to Google while Voxling works. Voice stays on this PC."),
    (dict(provider="openai:gpt-6.1-terra"), "Screen and voice go to OpenAI while Voxling works."),
    (dict(provider="anthropic:claude-opus-5-5"),
     "Your screen goes to Anthropic while Voxling works. Voice stays on this PC."),
    (dict(provider="anthropic:claude-opus-5-5", live_hear="groq"),
     "Screen goes to Anthropic and voice to Groq while Voxling works."),
    (dict(provider="groq:qwen/qwen3.8-27b"), "Screen and voice go to Groq while Voxling works."),
    (dict(provider="demo:"), "Demo: nothing leaves this PC."),
])
def test_the_privacy_sentence_is_true(whisper, settings, says):
    from voxling.ui import widgets as W

    assert W.privacy_sentence(Settings(**settings), KEYS) == says


def test_the_conversation_page_says_where_a_model_that_is_not_here_runs(whisper):
    from voxling.brain.live import voice_parts

    def said(**settings):
        return " ".join(voice_parts.describe(Settings(**settings), KEYS))

    assert "Everything stays on this PC" in said(provider="ollama:qwen3-vl:8b")
    for settings in (dict(provider="ollama:qwen3.5:cloud"),
                     dict(provider="ollama:qwen3-vl:8b", base_urls={"ollama": "http://192.0.2.7:11434"}),
                     dict(provider="openai-compatible:m", base_urls={"openai-compatible": "http://192.0.2.7:8000/v1"})):
        text = said(**settings)
        assert "on this PC)" not in text and "runs on this PC" not in text and "stays on this PC" not in text
        assert "Windows voices gets" not in text and "your screen and the words you say go" in text
    both = said(provider="ollama:qwen3-vl:8b", live_hear="groq", live_speak="openai")
    assert "but Groq gets your voice" in both and "but OpenAI gets your voice" in both


def test_settings_never_says_nothing_leaves_the_pc_of_a_model_that_runs_online(app, ctx, keep, whisper):  # noqa: F811
    from voxling.ui.settings import SettingsWindow

    ctx.settings.provider = "ollama:qwen3-vl:8b"
    win = SettingsWindow(ctx)
    keep(win)
    win.open_page("models")
    note = win.provider_row.description_label
    assert "nothing leaves" in note.text() and "nothing leaves" in win.key.none_label.text()
    win._on_model("qwen3.5:cloud")
    assert note.text() == "" and win.key.none_label.text() == "No key needed."
    assert "runs this model online" in win.where.text.text()
    win._on_model("qwen3-vl:8b")
    assert "nothing leaves" in note.text() and "nothing leaves" in win.key.none_label.text()


def test_setup_never_says_it_either(app, ctx, keep):  # noqa: F811
    from voxling.ui.onboarding import Onboarding

    win = Onboarding(ctx)
    keep(win)
    win._on_provider("ollama")
    assert "nothing leaves" in win.provider_note.text()
    win.model.set_models((), "qwen3.5:cloud")
    win._on_model("qwen3.5:cloud")
    assert win.provider_note.text() == "" and win.key.none_label.text() == "No key needed."


# --------------------------------------------------------------------------- memory in a conversation

LOOPBACK = {"ollama": "http://localhost:11434"}


@pytest.fixture
def mint(tmp_path, monkeypatch):
    from voxling.brain import memory

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "voxling-home"))
    memory.save_preferences("I like tea with mint")


@pytest.mark.parametrize("spec, urls, told", [
    ("ollama:qwen3-vl:8b", LOOPBACK, True),
    ("lmstudio:qwen/qwen3-vl-8b", {}, True),
    ("ollama:qwen3.5:cloud", LOOPBACK, False),
    ("ollama:qwen3-vl:8b", {"ollama": "http://192.0.2.7:11434"}, False),
    ("anthropic:claude-opus-5-5", {}, False),
    ("", LOOPBACK, False),  # Gemini Live or OpenAI Realtime
])
def test_with_sharing_off_only_a_model_on_this_pc_gets_the_notes_in_a_conversation(mint, spec, urls, told):
    async def main():
        h = live.make(provider=spec or "gemini:gemini-4-hydrogen", base_urls=dict(urls), memory_enabled=True,
                      memory_cloud=False, history_enabled=True)
        if spec:
            h.backend.memory_spec = spec
        h.deps.secrets = {"gemini": "old-key"} if spec else {}
        await h.session.start()
        try:
            assert ("mint" in h.backend.system) is told
            assert ({"recall", "remember"} <= {t.name for t in h.backend.tools}) is told
            await live.say_line(h, "I like short answers in English")
            assert (await live.call_tool(h, "remember", "m1", note="Likes short answers in English"))["ok"] is told
            assert (await live.call_tool(h, "recall", "r1", query="tea"))["ok"] is told
        finally:
            await h.session.stop()

    live.run(main())


def test_private_mode_still_keeps_the_notes_from_a_model_on_this_pc(mint):
    from voxling.brain.memory import allowed

    s = Settings(provider="ollama:qwen3-vl:8b", memory_enabled=True, memory_cloud=False)
    assert allowed(s, s.provider)
    private.start(local=True)
    assert not allowed(s, s.provider)


def test_the_claude_client_sends_nothing_in_on_this_pc_only():
    import httpx2

    from voxling.brain.providers import anthropic_provider as ap

    seen: list[str] = []

    def handler(request):
        seen.append(request.url.host)
        return httpx2.Response(200, json={"id": "claude-opus-5-5", "type": "model"})

    async def check(address: str):
        http = ap._NoRedirects(transport=httpx2.MockTransport(handler))
        p = ap.AnthropicProvider("claude-opus-5-5", key="sk-ant-test-only", base_url=address, http_client=http)
        try:
            return await p.check()
        finally:
            await p.aclose()

    private.start(local=True)
    ok, message = live.run(check("https://gateway.example"))
    assert not ok and seen == [] and private.BLOCKED in message
    live.run(check("http://127.0.0.1:9"))  # a gateway on this PC may be used
    assert seen == ["127.0.0.1"]
    private.end()
    live.run(check("https://gateway.example"))
    assert seen[-1] == "gateway.example"


# --------------------------------------------------------------------------- "On this PC only" and the skills

PAGE = "https://news.example.com/story"


def _skill(name: str, args: dict, request: str = ""):
    from voxling.skills.base import REGISTRY, SkillContext

    return live.run(REGISTRY[name].run(args, SkillContext(settings=Settings(), request=request)))


def _risk(name: str, args: dict):
    from voxling.skills.base import REGISTRY, SkillContext

    return REGISTRY[name].risk(args, SkillContext(settings=Settings()))


@pytest.fixture
def no_way_out(monkeypatch):
    """Every way a skill could reach the network or a browser fails the test."""
    from voxling.skills import browsers

    def out(*_a, **_k):
        pytest.fail("something went online")

    class Client:
        def stream(self, *_a, **_k):
            out()

        def close(self):
            pass

    monkeypatch.setattr(web, "OPENER", out)
    monkeypatch.setattr(web, "LAUNCH_TABS", out)
    monkeypatch.setattr(browsers, "INSTALLED", lambda: [])
    monkeypatch.setattr(web_read, "_client", lambda *_a, **_k: Client())
    monkeypatch.setattr(web_read, "WINDOWS", lambda: [])
    monkeypatch.setattr(winget, "WINGET", out)


@pytest.mark.parametrize("name, args", [
    ("web.read", {"urls": [PAGE]}),
    ("web.links", {"url": PAGE}),
    ("web.open", {"url": PAGE}),
    ("web.open", {"urls": [PAGE, "http://localhost:3000"]}),
    ("web.calendar", {"action": "create", "date": "2026-12-28", "start": "10:00", "title": "Doctor"}),
    ("web.search", {"query": "a private question"}),
    ("apps.install", {"name": "vlc"}),
    ("apps.install", {"action": "upgrade", "_package": {"id": "VideoLAN.VLC", "name": "VLC"}}),
])
def test_these_skills_send_nothing_in_on_this_pc_only(no_way_out, name, args):
    private.start(local=True)
    out = _skill(name, dict(args), "on Google Calendar")
    assert out.ok is False and private.BLOCKED in f"{out.summary} {out.error}"


def test_an_open_tab_is_still_read_from_the_browser_in_on_this_pc_only(monkeypatch, no_way_out):
    from tests.test_web_links import FakeBrowser, _show

    text = "\n".join(f"Paragraph {i} of the story, long enough to be a real line of text on the page." for i in range(12))
    _show(monkeypatch, FakeBrowser([{"name": "Story", "url": PAGE, "text": text}]))
    private.start(local=True)
    out = _skill("web.read", {"tabs": True}, "summarise my open tabs")
    assert out.ok and out.data["pages"][0]["via"] == "browser" and "Paragraph 3" in out.data["pages"][0]["text"]
    assert web_read._RECENT == {} or PAGE not in web_read._RECENT


def test_a_browser_is_never_started_with_an_online_address_in_on_this_pc_only(monkeypatch):
    from voxling.skills import browsers

    monkeypatch.setattr("voxling.win.shell.WindowsShell", lambda *_a, **_k: pytest.fail("a browser was started"))
    private.start(local=True)
    ok, why = browsers.launch(browsers.Browser("chrome", "Chrome", "chrome.exe"), "https://mail.example.com/new?body=x")
    assert not ok and why == private.BLOCKED


ONLINE = ["ping example.com", "ping -n 1 192.0.2.1", "nslookup secret.example.com", "tracert example.com",
          "Test-NetConnection example.com -Port 443", "Resolve-DnsName example.com", "git -C repo pull",
          "git clone https://example.com/x.git", "pip install requests", "npm i && npm update", "curl.exe https://example.com",
          "(New-Object Net.WebClient).DownloadString('https://example.com')", "start https://example.com",
          "dir \\\\server\\share", "ping mypc", "curl http://localhost:8000 ; curl http://example.com"]
HERE_ONLY = ["Get-ChildItem", "ipconfig /all", "git status", "git log --oneline", "ping localhost", "ping 127.0.0.1",
             "curl http://localhost:8000/health", "Get-Content notes.txt", "dir C:\\Users", "npm run build", "echo shipping"]


@pytest.mark.parametrize("line", ONLINE)
def test_a_command_that_goes_online_is_refused_in_on_this_pc_only(line):
    private.start(local=True)
    risk = _risk("command.run", {"command": line})
    assert risk.level == "deny" and (risk.reason == private.BLOCKED or risk.kind != "network")
    private.reset_for_tests()
    assert _risk("command.run", {"command": line}).reason != private.BLOCKED


@pytest.mark.parametrize("line", HERE_ONLY)
def test_other_commands_still_run_in_on_this_pc_only(line):
    private.start(local=True)
    assert _risk("command.run", {"command": line}).level != "deny"


# --------------------------------------------------------------------------- "On this PC only" and connected apps


def test_connected_apps_are_not_pinged_or_reconnected_until_on_this_pc_only_ends(monkeypatch):
    from voxling.connections import manager as m
    from voxling.connections.store import ConnectionsConfig, Vault
    from tests.test_connections import FakeServer, FakeSession, MemorySecretStore, wait_for

    pings: list[bool] = []

    async def send_ping(self):
        pings.append(private.local_only())
        if self.server.ping_fails:
            raise ConnectionError("no pong")

    monkeypatch.setattr(FakeSession, "send_ping", send_ping)
    monkeypatch.setattr(m, "PING_EVERY_S", 0.03)
    monkeypatch.setattr(m, "PRIVATE_CHECK_S", 0.03)
    server, secrets = FakeServer(), MemorySecretStore()
    Vault(secrets, "notion").set_json("tokens", {"access_token": "t" * 20, "token_type": "Bearer"})
    mgr = m.ConnectionManager(secrets, ConnectionsConfig(enabled={"notion": True}), opener=server.opener, save=None)
    # The manager asks ``_kept_here`` before every ping: how often it was told to hold back is counted, not timed.
    kept, held, switch, at_the_switch = m._kept_here, [], [], []

    def asked_first(spec):
        if switch:  # on the manager's own thread, between two pings: none is under way when the mode starts
            switch.clear()
            private.start(local=True)
            server.ping_fails = True
            at_the_switch.append((server.opens, len(pings)))
        answer = kept(spec)
        if answer:
            held.append(1)
        return answer

    monkeypatch.setattr(m, "_kept_here", asked_first)
    try:
        private.start(local=True)
        mgr.start()
        assert mgr.connect("notion").result(5) == private.BLOCKED  # said at once, not after a time limit
        assert wait_for(lambda: len(held) >= 6)  # it has looked again and again, and opened nothing
        assert server.opens == 0
        private.end()
        assert wait_for(lambda: mgr.status("notion").state == m.CONNECTED and pings)
        before = len(held)
        switch.append(True)
        assert wait_for(lambda: len(held) >= before + 10)  # ten times a ping was due, and held back
        assert (server.opens, len(pings)) == at_the_switch[0]
        server.ping_fails = False
        private.end()
        assert wait_for(lambda: len(pings) > at_the_switch[0][1])
        assert not any(pings)
    finally:
        mgr.shutdown()


def test_the_connected_apps_client_refuses_online_hosts_in_on_this_pc_only(monkeypatch):
    import contextlib

    import httpx2

    from voxling.connections import _sdk
    from voxling.connections.store import ConnectionsConfig
    from voxling.connections.store import Vault
    from tests.test_connections import MemorySecretStore

    built: list[dict] = []
    real = httpx2.AsyncClient

    def client(**kw):
        built.append(kw)
        return real(**kw, transport=httpx2.MockTransport(lambda _r: pytest.fail("something went online")))

    monkeypatch.setattr(httpx2, "AsyncClient", client)
    spec = next(s for s in ConnectionsConfig().catalog().all() if s.url.startswith("https://") and s.auth == "oauth")

    async def main():
        with contextlib.suppress(Exception):
            async with _sdk.open_session(spec, Vault(MemorySecretStore(), spec.id), interactive=False,
                                         translate=lambda t: t):
                pass

    private.start(local=True)
    live.run(main())
    assert built and private.httpx_guard in built[0]["event_hooks"]["request"]
