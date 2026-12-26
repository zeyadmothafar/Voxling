"""The doctor's "Service and key" line asks the service itself whether a key is needed. No network, no real key."""
from __future__ import annotations

import pytest

from voxling import doctor
from voxling.brain.providers.compatible import CompatibleProvider
from voxling.core.config import Settings

from tests.test_providers_helpers import Recorder, Secrets, json_response


def test_a_compatible_server_without_a_key_is_ready(monkeypatch):
    rec = Recorder(json_response(200, {"data": [{"id": "my-model"}]}))
    monkeypatch.setattr("voxling.brain.providers.compatible.CompatibleProvider", lambda vendor, model, **kw: CompatibleProvider(
        vendor, model, **{**kw, "transport": rec.transport}))
    s = Settings(provider="openai-compatible:my-model", base_urls={"openai-compatible": "https://api.example.com/v1"})
    assert "ready with my-model" in doctor._service(s, Secrets())
    assert "authorization" not in rec.requests[0].headers


def test_claude_with_a_key_from_the_environment_is_asked(monkeypatch):
    class Claude:
        async def check(self):
            return True, "Claude is ready."

        async def aclose(self):
            pass

    asked = []
    monkeypatch.setattr("voxling.brain.providers.anthropic_provider.AnthropicProvider",
                        lambda model, *, key, base_url: asked.append(key) or Claude())
    assert doctor._service(Settings(provider="anthropic:claude-opus-5-5"), Secrets()).endswith("Claude is ready.")
    assert asked == [""]  # no saved key: the SDK looks in the environment


@pytest.mark.parametrize("provider", ["gemini:gemini-4-hydrogen", "openai:gpt-6.1-terra", "groq:qwen/qwen3.8-27b"])
def test_a_service_that_needs_a_key_still_says_so(provider):
    with pytest.raises(Exception, match="No .* key is saved"):
        doctor._service(Settings(provider=provider), Secrets())


def test_the_fix_for_a_compatible_server_does_not_insist_on_a_key():
    assert "if it needs one" in doctor.key_fix("openai-compatible")
