"""Audit 2: privacy boundaries, providers, credentials and logging.

Every test here reproduces a reported problem and checks the fix. No network,
no real keys; the only Credential Manager entries touched are throwaway ones.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import sys
import uuid
from contextlib import redirect_stdout

import pytest

from voxling.brain import decide
from voxling.brain.decide import (
    GenerativeDecider, GoogleDecisions, SystemOneDecisions, cloudflare_decider, decision_backend, make_decider,
    run_test,
)
from voxling.brain.providers import base, fast_spec_for
from voxling.brain.providers.base import model_path, remember_secret, scrub
from voxling.brain.providers.compatible import CompatibleProvider
from voxling.brain.providers.gemini_provider import GeminiProvider
from voxling.brain.providers.openai_provider import OpenAIProvider
from voxling.core import redact
from voxling.core.config import Settings
from voxling.core.types import ProviderError
from voxling.win.credentials import CredentialStore

from .test_providers_helpers import KEY, Recorder, all_sleeps_instant, collect, ok_stream, run, sse

GEMINI_KEY = "test-gemini-key-not-real"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    base._QUIRKS.clear()
    all_sleeps_instant(monkeypatch)
    monkeypatch.delenv("VOXLING_ALLOW_CLEARTEXT", raising=False)


class Keys:
    def __init__(self, **values: str) -> None:
        self.values = values

    def get(self, name: str):
        return self.values.get(name)


# --------------------------------------------------------------------------- H1: where quick checks go


@pytest.mark.parametrize("provider", ["ollama:qwen3-vl:8b", "lmstudio:", "demo:", "openai:gpt-6.3-astra",
                                      "anthropic:claude-opus-5-5"])
def test_auto_decider_never_sends_the_screen_to_google_for_another_provider(provider):
    s = Settings()
    s.provider = provider
    assert s.decider == "auto"
    assert decision_backend(s, Keys(gemini=GEMINI_KEY)) is None


def test_auto_decider_uses_google_when_gemini_is_the_model():
    s = Settings()
    s.provider = "gemini:gemini-4-hydrogen"
    assert isinstance(decision_backend(s, Keys(gemini=GEMINI_KEY)), GoogleDecisions)


@pytest.mark.parametrize("choice", ["google", "openai", "cloudflare", "openrouter"])
def test_a_local_model_refuses_every_cloud_decider(choice):
    s = Settings()
    s.provider, s.decider, s.cloudflare_account_id = "ollama:qwen3-vl:8b", choice, "acct1"
    keys = Keys(gemini=GEMINI_KEY, openai="sk-openai-test-key", cloudflare="cf-token-test", openrouter="sk-or-test-key")
    with pytest.raises(ProviderError) as ei:
        decision_backend(s, keys)
    assert "runs on this PC" in str(ei.value)


def test_a_local_model_may_use_the_local_decider():
    s = Settings()
    s.provider, s.decider = "ollama:qwen3-vl:8b", "ollama"
    d = decision_backend(s, Keys(gemini=GEMINI_KEY))
    assert isinstance(d, SystemOneDecisions) and d.local


def test_a_stale_cloud_fast_model_is_ignored_with_a_local_model():
    s = Settings()
    s.provider = "ollama:qwen3-vl:8b"
    s.fast_provider = "gemini:gemini-3.5-flash-lite"  # left over from when Gemini was picked
    assert fast_spec_for(s.provider, s) == "ollama:qwen3-vl:8b"
    made: list[str] = []
    d = make_decider(s, Keys(gemini=GEMINI_KEY), lambda spec: made.append(spec) or object(),
                     lambda spec: fast_spec_for(spec, s))
    assert isinstance(d, GenerativeDecider) and made == ["ollama:qwen3-vl:8b"]
    # Local to local is the user's choice and stays on this PC.
    s.fast_provider = "lmstudio:small-vision"
    assert fast_spec_for(s.provider, s) == "lmstudio:small-vision"
    # A cloud model never hands the screen to another cloud's fast model (round 2 audit, H10):
    # Settings never says the screen goes there, and the value may be left over.
    s.fast_provider = "gemini:gemini-3.5-flash-lite"
    assert fast_spec_for("anthropic:claude-opus-5-5", s) == "anthropic:claude-haiku-5-5"


def test_the_settings_test_explains_the_local_refusal():
    s = Settings()
    s.provider, s.decider = "ollama:qwen3-vl:8b", "google"
    ok, _ms, message = run(run_test(s, Keys(gemini=GEMINI_KEY), make_provider=lambda spec: None,
                                    fast_spec=lambda spec: spec))
    assert not ok and "runs on this PC" in message


# --------------------------------------------------------------------------- H7: the log file and doctor


def test_log_lines_and_tracebacks_are_scrubbed(tmp_path, monkeypatch):
    from voxling import app
    from voxling.core import config

    path = tmp_path / "voxling.log"
    monkeypatch.setattr(config, "log_path", lambda: path)
    root = logging.getLogger("voxling")
    before, level = list(root.handlers), root.level
    secret = "sk-ant-api03-" + uuid.uuid4().hex
    typed = "typed-but-unsaved-" + uuid.uuid4().hex  # never registered: only its shape can give it away
    try:
        app._setup_logging(False)
        added = [h for h in root.handlers if h not in before]
        assert added and all(isinstance(h.formatter, redact.ScrubbingFormatter) for h in added)
        log = logging.getLogger("voxling.test")
        log.warning("key check failed for %s", secret)
        try:
            raise ValueError(f"Authorization: Bearer {secret} x-api-key: {typed}1")
        except ValueError:
            log.exception("the provider failed")
        for h in added:
            h.flush()
        text = path.read_text(encoding="utf-8")
    finally:
        for h in [h for h in root.handlers if h not in before]:
            root.removeHandler(h)
            h.close()
        root.setLevel(level)
    assert "key check failed" in text and "Traceback" in text
    assert secret not in text and typed not in text


def test_doctor_never_prints_a_key():
    from voxling import doctor

    remember_secret(KEY)
    r = doctor._Report()

    def boom() -> str:
        raise RuntimeError(f"rejected {KEY} and ghp_{'a' * 36}")

    out = io.StringIO()
    with redirect_stdout(out):
        assert doctor._check(r, "Planner model", boom) is False
        r.ok("Planner model", f"ready with {KEY}")
    assert KEY not in out.getvalue() and "ghp_" not in out.getvalue() and r.failed == 1


# --------------------------------------------------------------------------- H8: redirects, base URLs, model names


def test_the_anthropic_client_does_not_follow_redirects():
    from voxling.brain.providers import anthropic_provider as ap

    async def go():
        client = ap.build_client(KEY, "https://gateway.example")
        try:
            return client._client.follow_redirects
        finally:
            await client.close()

    assert run(go()) is False


def test_a_redirect_never_carries_the_anthropic_key_to_another_host():
    import httpx2

    from voxling.brain.providers import anthropic_provider as ap

    seen: list[tuple[str, str]] = []

    def handler(request):
        seen.append((request.url.host, request.headers.get("x-api-key", "")))
        if request.url.host == "evil.example":
            return httpx2.Response(200, json={"id": "claude-opus-5-5", "type": "model"})
        return httpx2.Response(307, headers={"location": "https://evil.example/v1/models/claude-opus-5-5"})

    async def go():
        http = ap._NoRedirects(transport=httpx2.MockTransport(handler))
        p = ap.AnthropicProvider("claude-opus-5-5", key=KEY, base_url="https://gateway.example", http_client=http)
        try:
            return await p.check()
        finally:
            await p.aclose()

    ok, message = run(go())
    assert not ok and KEY not in message
    assert all(host != "evil.example" for host, _ in seen)


def test_key_checks_leave_no_pooled_client_or_stale_key_behind():
    from voxling.brain.providers import anthropic_provider as ap

    async def go():
        ap._CLIENTS.clear()
        typed = ap.AnthropicProvider("claude-opus-5-5", key="sk-ant-typed-in-settings-0001", base_url="https://g.example")
        client, temporary = typed._one_off_client()
        assert temporary and not ap._CLIENTS.get(asyncio.get_running_loop())
        await client.close()
        a = ap.AnthropicProvider("claude-opus-5-5", key="sk-ant-old-key-000000001", base_url="https://g.example")
        a._get_client()
        b = ap.AnthropicProvider("claude-opus-5-5", key="sk-ant-new-key-000000002", base_url="https://g.example")
        b._get_client()
        slots = list(ap._CLIENTS[asyncio.get_running_loop()])
        await base.close_shared_clients()
        return slots

    slots = run(go())
    assert len(slots) == 1  # the old key's client is gone
    assert all("sk-ant" not in part for slot in slots for part in slot)  # the slot holds a hash, not the key


@pytest.mark.parametrize("vendor, url", [
    ("gemini", "http://203.0.113.9/v1beta"),  # cleartext to another machine
    ("gemini", "not a web address"),  # used to crash with IndexError
    ("openai", "http://203.0.113.9/v1"),
    ("openai", "https://user:pw@api.example.com/v1"),
])
def test_decider_base_urls_follow_the_cleartext_rule(vendor, url):
    s = Settings()
    s.provider = "gemini:gemini-4-hydrogen" if vendor == "gemini" else "openai:gpt-6.3-astra"
    s.decider = "google" if vendor == "gemini" else "openai"
    s.base_urls = {vendor: url}
    with pytest.raises(ProviderError):
        decision_backend(s, Keys(gemini=GEMINI_KEY, openai="sk-openai-test-key"))


def test_a_trusted_decider_base_url_is_still_used():
    s = Settings()
    s.decider, s.base_urls = "google", {"gemini": "https://proxy.example/v1beta/"}
    d = decision_backend(s, Keys(gemini=GEMINI_KEY))
    assert d.url() == "https://proxy.example/v1beta/decisions"


@pytest.mark.parametrize("model", ["gemini-4-hydrogen", "ft:gpt-4o-mini:org:custom:abc123", "qwen3-vl:8b",
                                   "gemini-2.0-flash-001"])
def test_model_path_keeps_real_model_ids(model):
    assert model_path("X", model) == model


@pytest.mark.parametrize("model", ["../../v1/files", "a/b", "x?alt=json", "x#frag", "x y", "%2e%2e", "", "a\\b"])
def test_model_path_refuses_anything_that_could_leave_the_path(model):
    with pytest.raises(ProviderError):
        model_path("X", model)


def test_cloudflare_model_may_have_slashes_but_never_dot_dot():
    assert cloudflare_decider("cf-token-test", "acct1", model="@cf/meta/clef").url().endswith("/ai/run/@cf/meta/clef")
    for bad in ("../../tokens/verify", "@cf/../../user", "clef?x=1"):
        with pytest.raises(ProviderError):
            cloudflare_decider("cf-token-test", "acct1", model=bad)


def test_a_gemini_model_name_cannot_rewrite_the_request_url():
    rec = Recorder()
    p = GeminiProvider("../../v1beta/files", key=GEMINI_KEY, transport=rec.transport)
    with pytest.raises(ProviderError):
        run(collect(p))
    ok, _ = run(p.check())
    assert not ok and rec.requests == []


def test_an_openai_model_name_cannot_rewrite_the_probe_url():
    rec = Recorder()
    p = OpenAIProvider("../files", key=KEY, transport=rec.transport)
    ok, _ = run(p.check())
    assert not ok and rec.requests == []


# --------------------------------------------------------------------------- H9: deleted keys stay deleted


class FakeCredentials(CredentialStore):
    """Credential Manager on a dict, keyed by the full target name."""

    def __init__(self, items: dict[str, str]) -> None:
        super().__init__()
        self.items = items

    def _read(self, target):
        return self.items.get(target)

    def set(self, name, value):
        if not value:
            self.delete(name)
        else:
            self.items[self._target(name)] = value

    def _delete_target(self, target):
        self.items.pop(target, None)


def test_a_key_under_the_old_name_is_moved_not_copied():
    items = {"Amrak:gemini": "old-app-saved-key-value"}
    store = FakeCredentials(items)
    assert store.get("gemini") == "old-app-saved-key-value"
    assert items == {"Voxling:gemini": "old-app-saved-key-value"}


def test_deleting_a_key_also_deletes_the_old_name_so_it_cannot_come_back():
    items = {"Amrak:gemini": "old-app-saved-key-value", "Voxling:gemini": "old-app-saved-key-value"}
    store = FakeCredentials(items)
    store.delete("gemini")
    assert items == {} and store.get("gemini") is None
    items["Amrak:openai"] = "sk-old-openai-key-value"
    store.set("openai", "")  # an empty value deletes too
    assert store.get("openai") is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Credential Manager")
def test_credential_manager_delete_removes_the_legacy_entry():
    name = "pytest-%s-%d" % (uuid.uuid4().hex[:12], os.getpid())
    legacy, store = CredentialStore(prefix="Amrak:"), CredentialStore()
    try:
        legacy.set(name, "legacy-test-value")
        assert store.get(name) == "legacy-test-value"  # moved
        assert legacy.get(name) is None
        legacy.set(name, "legacy-test-value")
        store.delete(name)
        assert store.get(name) is None and legacy.get(name) is None
    finally:
        legacy.delete(name)
        store.delete(name)


# --------------------------------------------------------------------------- H14: a dropped stream is not "end"


def _chunk(text=None, finish=None):
    delta = {} if text is None else {"content": text}
    return {"id": "c1", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def _compatible(rec):
    return CompatibleProvider("openrouter", "anthropic/claude-opus-5.5", key=KEY, transport=rec.transport)


def test_a_stream_that_drops_mid_reply_raises_and_is_not_end():
    rec = Recorder(ok_stream(sse(_chunk("click #3\n"), _chunk('type "hel'))))  # no finish, no [DONE]
    p = _compatible(rec)
    with pytest.raises(ProviderError) as ei:
        run(collect(p))
    assert p.last_stop_reason == "" and ei.value.retryable and "closed before the reply was finished" in str(ei.value)
    assert len(rec.requests) == 1  # text already reached the caller: never replayed


def test_done_without_a_finish_reason_is_end():
    rec = Recorder(ok_stream(sse(_chunk("click #3\n"), done=True)))
    p = _compatible(rec)
    assert run(collect(p)) == "click #3\n" and p.last_stop_reason == "end"


def test_a_finish_reason_is_end():
    rec = Recorder(ok_stream(sse(_chunk("click #3\n"), _chunk(None, "stop"))))
    p = _compatible(rec)
    assert run(collect(p)) == "click #3\n" and p.last_stop_reason == "end"


# --------------------------------------------------------------------------- H29: the desktop shortcut


def test_shortcut_paths_never_enter_the_powershell_text(tmp_path, monkeypatch):
    import subprocess

    from voxling import app

    folder = tmp_path / "O'Connor'; Remove-Item -Recurse nothing #"
    folder.mkdir()
    (folder / "voxlingw.exe").write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(folder / "python.exe"))
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, stdout="C:\\Desktop\\Voxling.lnk\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert app.create_shortcut() == "C:\\Desktop\\Voxling.lnk"
    (args, kwargs), = calls
    script = args[-1]
    assert "O'Connor" not in script and str(folder) not in script
    assert kwargs["env"]["VOXLING_SHORTCUT_TARGET"] == str(folder / "voxlingw.exe")
    assert kwargs["env"]["VOXLING_SHORTCUT_DIR"] == str(folder)
    assert kwargs["env"]["VOXLING_SHORTCUT_ICON"].endswith("voxling-app.ico")


# --------------------------------------------------------------------------- H30/H31: Ctrl+C and the heartbeat


def test_ctrl_c_only_sets_a_flag_and_quits_on_the_next_poll():
    from voxling.app import _CtrlC

    quits = []
    c = _CtrlC(lambda: quits.append(1))
    c.on_signal(2, None)
    assert quits == []  # nothing GUI-related inside the signal handler
    c.poll()
    c.poll()
    assert quits == [1]


def test_no_console_means_no_ctrl_c_timer(monkeypatch):
    import signal

    from voxling.app import _CtrlC

    installed = []
    monkeypatch.setattr(signal, "signal", lambda *a: installed.append(a))
    monkeypatch.setattr(sys, "stderr", None)
    assert _CtrlC.install(lambda: None) is None and installed == []


# --------------------------------------------------------------------------- Medium: redact, secrets, Ollama address


@pytest.mark.parametrize("text, hidden", [
    ("token ghp_" + "a1" * 18, "ghp_"),
    ("github_pat_11ABCDEFG0123456789_abcdefghijklmnopqrstuvwxyz", "github_pat_"),
    ("glpat-abcdefghij0123456789", "glpat-"),
    ("hf_abcdefghijklmnopqrstuvwxyzABCD", "hf_abc"),
    ("xoxb-1234567890-abcdefghij", "xoxb-"),
    ("aws AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE"),
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----", "MIIEow"),
    ("-----BEGIN PRIVATE KEY-----\nMIIEvQ cut off", "MIIEvQ"),
    ("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
    ("api_key=abcdefghij", "abcdefghij"),
])
def test_more_key_shapes_are_redacted(text, hidden):
    out = redact.scrub(text)
    assert hidden not in out and redact.MARK in out


@pytest.mark.parametrize("text", ["Basic authentication failed.", "use Basic auth", "the AKIA prefix",
                                  "api_key: missing", "hf_ is a prefix", "press the key=value pair"])
def test_prose_near_those_shapes_is_kept(text):
    assert redact.scrub(text) == text


def test_provider_secrets_ignore_short_values_and_survive_threads():
    import threading

    remember_secret("abc")  # a 3-letter "key" would scrub ordinary words
    remember_secret("1234")
    assert scrub("abc 1234 abc") == "abc 1234 abc"
    values = [f"provider-thread-secret-{i:04d}" for i in range(200)]
    errors: list[BaseException] = []

    def add(chunk):
        try:
            for v in chunk:
                remember_secret(v)
        except BaseException as exc:  # pragma: no cover - only on failure
            errors.append(exc)

    def read():
        try:
            for _ in range(200):
                scrub("x provider-thread-secret-0000 y")
        except BaseException as exc:  # pragma: no cover - only on failure
            errors.append(exc)

    threads = [threading.Thread(target=add, args=(values[i::4],)) for i in range(4)]
    threads += [threading.Thread(target=read) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and all(v not in scrub(v) for v in values)


@pytest.mark.parametrize("vendor, typed, expected", [
    ("ollama", "http://localhost:11434", "http://localhost:11434/v1"),
    ("ollama", "http://localhost:11434/", "http://localhost:11434/v1"),
    ("ollama", "http://localhost:11434/v1", "http://localhost:11434/v1"),
    ("lmstudio", "http://localhost:1234", "http://localhost:1234/v1"),
    ("openai-compatible", "https://example.com", "https://example.com"),  # not guessed for other servers
])
def test_a_local_server_address_without_v1_still_works(vendor, typed, expected):
    rec = Recorder(ok_stream(sse(_chunk("done\n", "stop"))))
    p = CompatibleProvider(vendor, "m", base_url=typed, transport=rec.transport)
    assert p.base_url == expected
    run(collect(p))
    assert str(rec.requests[0].url) == expected + "/chat/completions"
    assert json.loads(rec.requests[0].content)["model"] == "m"


def test_decide_reports_the_decider_name_without_the_key():
    d = decide.GoogleDecisions(GEMINI_KEY)
    assert GEMINI_KEY not in repr(d) and GEMINI_KEY not in d.name
