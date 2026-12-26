"""The catalogue, make_provider, fast_spec_for, list_models and the fake/demo provider."""
from __future__ import annotations

import asyncio
import inspect
import sys

import httpx
import pytest

import voxling.brain.providers as providers
from voxling.brain.providers import (
    CATALOG,
    FakeProvider,
    fast_spec_for,
    info,
    list_models,
    make_provider,
    split_spec,
)
from voxling.brain.providers import base
from voxling.brain.providers.compatible import CompatibleProvider
from voxling.brain.providers.fake import demo_script
from voxling.brain.providers.gemini_provider import GeminiProvider
from voxling.brain.providers.openai_provider import OpenAIProvider
from voxling.core.config import Settings
from voxling.core.types import ChatMessage, Provider, ProviderError, ProviderInfo

from .test_providers_helpers import JPEG, KEY, MESSAGES, Secrets, collect, deltas, no_key_anywhere, run

# --------------------------------------------------------------------------- catalogue integrity


def test_catalogue_rows_and_order():
    ids = [row.id for row in CATALOG]
    assert ids == ["gemini", "openai", "anthropic", "openrouter", "groq", "ollama", "lmstudio", "openai-compatible", "demo"]
    assert isinstance(CATALOG, tuple) and all(isinstance(row, ProviderInfo) for row in CATALOG)
    assert len(set(ids)) == len(ids)


def test_every_row_is_usable_in_the_ui():
    for row in CATALOG:
        assert row.label and row.note, row.id
        assert "\n" not in row.note and len(row.note) <= 140, row.id
        # A default model, unless it runs on this PC (whatever is loaded), is the demo,
        # or is the bring-your-own server where the user names the model.
        assert row.default_model or row.local or row.id in ("demo", "openai-compatible"), row.id
        if row.default_model:
            assert row.default_model in row.models, row.id
        if row.fast_model:
            assert row.fast_model in row.models, row.id
        for model in row.models:
            assert model == model.strip() and " " not in model


def test_key_names_and_key_pages():
    for row in CATALOG:
        if row.local or row.id == "demo":
            assert row.key_name is None and row.key_url == "", row.id
        else:
            assert row.key_name == row.id, row.id  # the SecretStore name is the vendor id
        if row.key_name and row.id != "openai-compatible":
            assert row.key_url.startswith("https://"), row.id


def test_flags():
    assert {r.id for r in CATALOG if r.supports_stt} == {"openai", "gemini", "groq", "openrouter"}
    assert {r.id for r in CATALOG if r.local} == {"ollama", "lmstudio", "demo"}


def test_the_catalog_and_the_transcriber_name_the_same_services():
    from voxling.voice.stt import AUTO_ORDER, KEY_VENDORS

    assert {r.id for r in CATALOG if r.supports_stt} == set(KEY_VENDORS) == set(AUTO_ORDER)


def test_gemini_is_the_default_and_matches_settings():
    first = CATALOG[0]
    assert first.id == "gemini" and first.supports_stt  # one key for the screen and for voice
    assert first.default_model == "gemini-4-hydrogen" and first.fast_model == "gemini-3.5-flash-lite"
    assert first.default_model in first.models and first.fast_model in first.models
    assert Settings().provider == f"{first.id}:{first.default_model}"
    assert [row.id for row in CATALOG if row.note.startswith("Recommended")] == ["gemini"]


def test_claude_models_are_exact_ids():
    row = info("anthropic")
    assert row.default_model == "claude-opus-5-5" and row.fast_model == "claude-haiku-5-5"
    assert row.models == ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")
    for model in row.models:
        assert not model[-8:].isdigit()  # exact ids, no date suffix


def test_info_and_aliases():
    assert info("gemini") is CATALOG[0] and info("anthropic").id == "anthropic"
    assert info("fake") is info("demo") and info("demo").id == "demo"
    assert info("google").id == "gemini" and info(" OpenAI ").id == "openai"
    assert info("nope") is None and info("") is None


def test_split_spec():
    assert split_spec("anthropic:claude-opus-5-5") == ("anthropic", "claude-opus-5-5")
    assert split_spec("ollama:qwen3-vl:8b") == ("ollama", "qwen3-vl:8b")  # the model keeps its own colon
    assert split_spec("demo:") == ("demo", "") and split_spec("fake") == ("demo", "")
    assert split_spec("openrouter:google/gemini-4-hydrogen") == ("openrouter", "google/gemini-4-hydrogen")


def test_importing_the_package_does_not_load_an_sdk():
    code = "import sys, voxling.brain.providers as p; assert p.CATALOG; print('anthropic' in sys.modules)"
    import subprocess

    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False"


def test_public_api_matches_the_architecture_contract():
    for name in ("make_provider", "fast_spec_for", "CATALOG", "info", "list_models", "FakeProvider"):
        assert hasattr(providers, name)
    assert list(inspect.signature(make_provider).parameters) == ["spec", "settings", "secrets"]
    assert list(inspect.signature(fast_spec_for).parameters) == ["spec", "settings"]
    assert list(inspect.signature(list_models).parameters) == ["vendor", "settings", "secrets", "key"]
    assert inspect.signature(list_models).parameters["key"].default == ""
    assert inspect.iscoroutinefunction(list_models)


# --------------------------------------------------------------------------- fast_spec_for


def test_fast_spec_for():
    s = Settings()
    assert fast_spec_for("anthropic:claude-opus-5-5", s) == "anthropic:claude-haiku-5-5"
    assert fast_spec_for("openai:gpt-6.3-astra", s) == "openai:gpt-6-luna"
    assert fast_spec_for("gemini:gemini-4-carbon", s) == "gemini:gemini-3.5-flash-lite"
    assert fast_spec_for("openrouter:openai/gpt-6.1-terra", s) == "openrouter:anthropic/claude-haiku-5.5"
    # No fast model for the vendor: the same model does the quick checks.
    assert fast_spec_for("ollama:qwen3-vl:8b", s) == "ollama:qwen3-vl:8b"
    assert fast_spec_for("groq:qwen/qwen3.8-27b", s) == "groq:qwen/qwen3.8-27b"
    assert fast_spec_for("demo:", s) == "demo:"
    assert fast_spec_for("mystery:x", s) == "mystery:x"
    s.fast_provider = "anthropic:claude-sonnet-5-5"  # the user's own pick, of the same vendor
    assert fast_spec_for("anthropic:claude-opus-5-5", s) == "anthropic:claude-sonnet-5-5"
    s.fast_provider = "gemini:gemini-3.5-flash-lite"  # another cloud: never gets the screen
    assert fast_spec_for("anthropic:claude-opus-5-5", s) == "anthropic:claude-haiku-5-5"


# --------------------------------------------------------------------------- make_provider


def test_make_provider_for_every_vendor():
    s = Settings()
    s.base_urls["openai-compatible"] = "https://gateway.example.com/v1"
    secrets = Secrets(anthropic=KEY, openai=KEY, gemini=KEY, openrouter=KEY, groq=KEY)
    expect = {
        "anthropic": "pixels", "openai": "pixels", "gemini": "norm1000", "openrouter": "pixels",
        # LM Studio's default is Qwen3-VL (qwen/qwen3-vl-8b), trained on 0..1000 coordinates.
        "groq": "pixels", "ollama": "norm1000", "lmstudio": "norm1000", "openai-compatible": "pixels", "demo": "pixels",
    }
    for row in CATALOG:
        spec = f"{row.id}:{row.default_model or ('some-model' if row.id == 'openai-compatible' else '')}"
        p = make_provider(spec, s, secrets)
        assert isinstance(p, Provider), row.id
        assert p.coordinate_space == expect[row.id], row.id
        assert p.coordinate_space in ("pixels", "norm1000")
        assert p.last_usage.input_tokens == 0
        if row.default_model:
            assert p.name == f"{row.id}:{row.default_model}"


def test_make_provider_types_and_default_models():
    secrets = Secrets(openai=KEY, gemini=KEY, openrouter=KEY)
    p = make_provider("openai", Settings(), secrets)
    assert isinstance(p, OpenAIProvider) and p.model == "gpt-6.1-terra" and p.base_url == "https://api.openai.com/v1"
    p = make_provider("gemini:", Settings(), secrets)
    assert isinstance(p, GeminiProvider) and p.model == "gemini-4-hydrogen"
    p = make_provider("openrouter:google/gemini-4-hydrogen", Settings(), secrets)
    assert isinstance(p, CompatibleProvider) and p.coordinate_space == "norm1000"
    assert isinstance(make_provider("demo:", Settings(), Secrets()), FakeProvider)
    assert isinstance(make_provider("fake:", Settings(), Secrets()), FakeProvider)


@pytest.mark.parametrize("vendor", ["openai", "gemini", "openrouter", "groq"])
def test_missing_key_raises_with_a_hint(vendor):
    with pytest.raises(ProviderError) as ei:
        make_provider(f"{vendor}:some-model", Settings(), Secrets())
    err = ei.value
    assert "key" in str(err).lower()
    assert "Settings > Your key" in err.hint and info(vendor).key_url in err.hint


def test_unknown_vendor_and_empty_spec():
    with pytest.raises(ProviderError) as ei:
        make_provider("mystery:model", Settings(), Secrets())
    assert "mystery" in str(ei.value) and "anthropic" in ei.value.hint
    with pytest.raises(ProviderError):
        make_provider("", Settings(), Secrets())


def test_base_url_override_is_used():
    s = Settings()
    s.base_urls["openai"] = "https://proxy.example.com/v1/"
    assert make_provider("openai:gpt-6.1-terra", s, Secrets(openai=KEY)).base_url == "https://proxy.example.com/v1"


def test_hosted_vendors_refuse_cleartext(monkeypatch):
    monkeypatch.delenv("VOXLING_ALLOW_CLEARTEXT", raising=False)
    for vendor in ("openai", "gemini", "openrouter", "groq"):
        s = Settings()
        s.base_urls[vendor] = "http://proxy.example.com/v1"
        with pytest.raises(ProviderError) as ei:
            make_provider(f"{vendor}:m", s, Secrets(**{vendor: KEY}))
        assert "unencrypted" in str(ei.value) and no_key_anywhere(ei.value)


def test_a_secret_store_that_fails_is_treated_as_no_key():
    class Broken:
        def get(self, name):
            raise OSError("credential manager unavailable")

    with pytest.raises(ProviderError) as ei:
        make_provider("openai:gpt-6.1-terra", Settings(), Broken())
    assert "Settings > Your key" in ei.value.hint


def test_keys_read_by_make_provider_are_scrubbed_from_later_text():
    secret = "sk-unique-make-provider-key-777"
    make_provider("openai:gpt-6.1-terra", Settings(), Secrets(openai=secret))
    assert secret not in base.scrub(f"Incorrect API key provided: {secret}")


# --------------------------------------------------------------------------- list_models


def _patch_client(monkeypatch, handler):
    """Route the pooled httpx client through a mock transport."""
    made: dict[str, httpx.AsyncClient] = {}

    def shared(base_url: str) -> httpx.AsyncClient:
        if base_url not in made:
            made[base_url] = base.new_client(transport=httpx.MockTransport(handler))
        return made[base_url]

    monkeypatch.setattr(base, "shared_client", shared)


def test_list_models_uses_the_given_key_and_puts_recommended_first(monkeypatch):
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"data": [
            {"id": "gpt-6.3-astra", "created": 400}, {"id": "gpt-6.1-terra", "created": 300},
            {"id": "gpt-7-nova", "created": 900}, {"id": "gpt-image-2.6-flare", "created": 950},
        ]})

    _patch_client(monkeypatch, handler)
    out = run(list_models("openai", Settings(), Secrets(openai="saved-key-000"), key=KEY))
    assert seen["auth"] == f"Bearer {KEY}" and seen["url"] == "https://api.openai.com/v1/models"
    assert out == ["gpt-6.1-terra", "gpt-6.3-astra", "gpt-7-nova"]  # catalogue picks first, then newest


def test_list_models_uses_the_saved_key_when_none_is_given(monkeypatch):
    seen = {}

    def handler(request):
        seen["key"] = request.headers.get("x-goog-api-key")
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"models": [
            {"name": "models/gemini-4-hydrogen", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-5-ultra", "supportedGenerationMethods": ["generateContent"]},
        ]})

    _patch_client(monkeypatch, handler)
    out = run(list_models("gemini", Settings(), Secrets(gemini=KEY)))
    assert seen["key"] == KEY and KEY not in seen["url"]
    assert out == ["gemini-4-hydrogen", "gemini-5-ultra"]


def test_list_models_local_server(monkeypatch):
    def handler(request):
        assert str(request.url) == "http://localhost:11434/v1/models"
        return httpx.Response(200, json={"object": "list", "data": [{"id": "llava:13b", "created": 5}, {"id": "qwen3-vl:8b", "created": 9}]})

    _patch_client(monkeypatch, handler)
    assert run(list_models("ollama", Settings(), Secrets())) == ["qwen3-vl:8b", "llava:13b"]


@pytest.mark.parametrize("failure", ["status", "network", "garbage", "empty"])
def test_list_models_falls_back_to_suggestions(monkeypatch, failure):
    def handler(request):
        if failure == "status":
            return httpx.Response(401, json={"error": {"message": "bad key"}})
        if failure == "network":
            raise httpx.ConnectError("down", request=request)
        if failure == "garbage":
            return httpx.Response(200, content=b"<html>not json</html>")
        return httpx.Response(200, json={"data": []})

    _patch_client(monkeypatch, handler)
    assert run(list_models("openai", Settings(), Secrets(openai=KEY))) == list(info("openai").models)


def test_list_models_without_a_key_or_for_unknown_vendors():
    assert run(list_models("openai", Settings(), Secrets())) == list(info("openai").models)
    assert run(list_models("demo", Settings(), Secrets())) == []
    assert run(list_models("mystery", Settings(), Secrets())) == []
    s = Settings()  # no address set for the generic server: nothing to ask
    assert run(list_models("openai-compatible", s, Secrets())) == []


# --------------------------------------------------------------------------- FakeProvider


def test_fake_plays_one_list_per_call_and_records_messages():
    fake = FakeProvider(script=[["click #1", 'type "hello"'], ['done "Sent"']])
    assert isinstance(fake, Provider)
    assert run(collect(fake)) == 'click #1\ntype "hello"\n'
    second = [ChatMessage("user", "turn two", images=[JPEG])]
    assert run(collect(fake, second)) == 'done "Sent"\n'
    assert len(fake.calls) == 2
    assert fake.calls[0] == MESSAGES and fake.calls[1] == second and fake.messages == second
    assert fake.last_usage.output_tokens > 0 and fake.last_stop_reason == "end"
    # A script that has run out ends the task instead of looping forever.
    assert run(collect(fake)).startswith("done ")


def test_fake_can_stream_in_small_pieces():
    fake = FakeProvider(script=[["click #12", 'done "ok"']], chunk=3)
    pieces = run(deltas(fake))
    assert len(pieces) > 4 and "".join(pieces) == 'click #12\ndone "ok"\n'


def test_fake_stops_when_the_caller_stops():
    fake = FakeProvider(script=[["say \"one\"", "say \"two\"", "say \"three\""]])

    async def go():
        gen = fake.stream(MESSAGES)
        first = await gen.__anext__()
        await gen.aclose()
        return first

    assert run(go()) == 'say "one"\n'


def test_fake_check_close_and_options():
    fake = FakeProvider(script=[], name="fake:planner", coordinate_space="norm1000")
    assert fake.name == "fake:planner" and fake.coordinate_space == "norm1000"
    assert run(fake.check())[0] is True
    run(fake.aclose())
    assert fake.closed


# --------------------------------------------------------------------------- the demo


def _demo_messages(mode_line: str, size: str = "1280 x 720") -> list[ChatMessage]:
    return [
        ChatMessage("system", f"You are Voxling.\nCommands\n...\n{mode_line}\n"),
        ChatMessage("user", f"Request: show me\n\nScreenshot: attached, {size} pixels.\n", images=[JPEG]),
    ]


def _commands(text: str):
    from voxling.core.commands import parse_line

    return [parse_line(line) for line in text.splitlines() if line.strip()]


def test_demo_script_shape():
    demo = make_provider("demo:", Settings(), Secrets())
    assert demo.name == "demo:" and demo.demo
    demo.delay = 0
    text = run(collect(demo, _demo_messages("Mode: Dry run. Nothing is really clicked.")))
    lines = text.splitlines()
    verbs = [line.split()[0] for line in lines]
    assert verbs[0] == "say" and verbs[-1] == "done"
    assert "point" in verbs and "click" in verbs and "type" in verbs
    assert 4 <= len(lines) <= 8
    for line in lines:
        if line.split()[0] in ("point", "click"):
            x, y = int(line.split()[1]), int(line.split()[2])
            assert 500 <= x <= 780 and 250 <= y <= 470  # near the centre of a 1280 x 720 frame


def test_demo_follows_the_frame_size():
    lines = demo_script(1920, 1080)
    click = next(line for line in lines if line.startswith("click "))
    assert click == "click 960 540"
    demo = FakeProvider(delay=0)
    text = run(collect(demo, _demo_messages("Mode: Dry run.", size="800 x 1280")))
    assert "click 400 640" in text


def test_demo_never_acts_outside_dry_run():
    for mode in ("Mode: Drive. Your commands use the real mouse.", "Mode: Background. You act inside the window.", "Mode: Guide."):
        demo = FakeProvider(delay=0)
        verbs = [line.split()[0] for line in run(collect(demo, _demo_messages(mode))).splitlines()]
        assert set(verbs) <= {"say", "point", "done"} and verbs[-1] == "done"


def test_demo_answers_a_yes_no_check():
    demo = FakeProvider(delay=0)
    msgs = [ChatMessage("system", "You check whether a task was completed."), ChatMessage("user", "is it done?")]
    assert run(collect(demo, msgs)).startswith("yes")


def test_demo_streams_in_small_pieces_with_delays():
    demo = FakeProvider()
    assert demo.delay > 0 and demo.chunk > 0

    async def go():
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        n = 0
        gen = demo.stream(_demo_messages("Mode: Dry run."))
        async for _ in gen:
            n += 1
            if n == 6:
                break
        await gen.aclose()
        return n, loop.time() - t0

    n, elapsed = run(go())
    assert n == 6 and elapsed >= 0.03  # paced, not dumped at once
    ok, text = run(demo.check())
    assert ok and "no key" in text.lower()


def test_demo_lines_parse_with_the_real_grammar():
    pytest.importorskip("voxling.core.commands")  # written by another module; skip until it lands
    for acting in (True, False):
        cmds = _commands("\n".join(demo_script(1280, 720, acting=acting)))
        assert cmds[0].verb == "say" and cmds[-1].verb == "done"
        assert all(c.text for c in cmds if c.verb in ("say", "done", "type"))
