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
