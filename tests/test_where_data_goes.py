"""Where the voice, the screen and a job go, with every service and with keys left over from another one.

All fakes: no model, no server, no key store, nothing over the network."""
from __future__ import annotations

import pytest

from voxling.brain.live import job_worker
from voxling.core import private
from voxling.core.config import Settings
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
