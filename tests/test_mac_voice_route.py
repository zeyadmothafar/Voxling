"""From "Start voice" to Voxling's service: the certificates, what is said when it fails, and in which language.

The first test on a real Mac (29 Dec 2026): voice said that the connection was lost, while typed questions worked. The
built app is tried against the real service by packaging/macos/voice_check.py; here the service is a stand-in on this
computer.
"""
from __future__ import annotations

import asyncio
import re
import ssl
from types import SimpleNamespace

import certifi
import pytest

from voxling.brain.live import gemini, openai_realtime
from voxling.core import service
from voxling.core.types import ProviderError
from voxling.mac import app, live, trust
from voxling.ui import i18n
from voxling.ui.i18n import tr
from voxling.voice.stream import EchoGuard

from . import voxling_service_fake as F
from .test_mac_live import FakeMic, Speaker, until


@pytest.fixture(scope="module")
def running():
    with F.FakeService() as fake:
        yield fake


@pytest.fixture
def voice(running, monkeypatch):
    """The Mac's voice with its real WebSocket client, the stand-in service, and no microphone or speaker."""
    running.refuse, running.close_with, running.page = "", None, None
    running.seen.clear()
    running.bodies.clear()
    service.configure(SimpleNamespace(base_urls={"voxling": running.url}))
    held = SimpleNamespace(mic=FakeMic(), events=[], running=running)
    monkeypatch.setattr(live, "MicStream", lambda *, on_error: held.mic)
    monkeypatch.setattr(live, "SpeakerStream", Speaker)
    monkeypatch.setattr(live, "EchoGuard", lambda: EchoGuard(mode="headphones"))
    monkeypatch.setattr(live, "make_judge", lambda: None)
    monkeypatch.setattr(live.spending, "record", lambda *args, **kw: None)

    def start(key=F.KEY, provider="voxling"):
        held.guide = live.LiveGuide(key, lambda *event: held.events.append(event), provider=provider)
        return held.guide.run()

    held.start = start
    held.error = lambda: next((text for kind, text in held.events if kind == "error"), "")
    yield held
    service.configure(SimpleNamespace(base_urls={}))
    i18n.set_language("en")


# --------------------------------------------------------------------------- the certificates


def test_voice_trusts_what_typed_questions_trust(monkeypatch):
    """OpenSSL's own place may be empty, as on a Mac without the Python the app was built with."""
    monkeypatch.setattr(ssl, "create_default_context", lambda *args, **kw: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    trusted = trust.context()
    theirs = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    theirs.load_verify_locations(certifi.where())
    assert trusted.verify_mode == ssl.CERT_REQUIRED and trusted.check_hostname
    assert len(trusted.get_ca_certs()) == len(theirs.get_ca_certs()) > 50


@pytest.mark.parametrize("url, checked", [("wss://api.voxling.app/x", True), ("ws://127.0.0.1:1/x", False)])
def test_every_secure_voice_connection_gets_the_certificates(url, checked):
    seen = {}

    async def connect(url, **options):
        seen.update(options)
        return "socket"

    assert asyncio.run(trust.checked(connect, "Voxling")(url, open_timeout=3)) == "socket"
    assert seen.pop("open_timeout") == 3
    assert bool(seen) == checked and (not checked or seen["ssl"].get_ca_certs())


@pytest.mark.parametrize("provider, module, backend, key", [
    ("voxling", gemini, "GeminiLiveBackend", F.KEY), ("gemini", gemini, "GeminiLiveBackend", "inert-test-key"),
    ("openai", openai_realtime, "OpenAIRealtimeBackend", "inert-test-key")])
def test_all_three_voices_open_their_connection_with_them(monkeypatch, provider, module, backend, key):
    options, events = [], []

    async def connect(url, **given):
        options.append((url, given))
        raise ssl.SSLCertVerificationError("unable to get local issuer certificate")

    monkeypatch.setattr(module, "ws_connect", connect)
    asyncio.run(live.LiveGuide(key, lambda *event: events.append(event), provider=provider).run())
    (url, given), = options
    assert url.startswith("wss:") and given["ssl"].get_ca_certs()
    said = next(text for kind, text in events if kind == "error")
    assert said.startswith("The secure connection to ") and "date and time" in said and "lost" not in said
    assert key not in said


# --------------------------------------------------------------------------- what is said


def test_a_conversation_with_a_voxling_key_starts_and_answers(voice):
    async def main():
        task = asyncio.create_task(voice.start())
        await until(lambda: ("status", "Listening…") in voice.events)
        await voice.guide._backend.send_text("Hello")
        await until(lambda: any(kind == "reply" and "It works" in text for kind, text in voice.events))
        voice.guide.stop()
        await asyncio.wait_for(task, 5)

    asyncio.run(main())
    assert not voice.error()
    assert [(way, key) for way, _path, key in voice.running.seen] == [("LIVE", F.KEY)]
    assert '"tools"' not in voice.running.bodies[0]  # the Mac's voice can only talk


@pytest.mark.parametrize("code, what, hint", [
    ("voxling_key_unknown", "Voxling does not know this key.", "choose API key and paste it"),
    ("voxling_key_inactive", "Your Voxling plan is not active.", "Choose API key and press Manage subscription"),
    ("voxling_allowance_used", "You have used all of this month's Voxling allowance.", "Choose API key to see the day"),
    ("voxling_first_days", "You have used as much of your Voxling plan as you can in its first days.", "Choose API key"),
    ("voxling_too_many_live", "Too many conversations are open with your Voxling key.", "wait a minute"),
    ("voxling_busy", "Voxling's service is busy right now.", "Try again in a moment."),
])
def test_each_refusal_is_told_apart_and_in_the_windows_language(voice, code, what, hint):
    voice.running.refuse = code
    asyncio.run(voice.start())
    said = voice.error()
    assert said.startswith(what) and hint in said and not voice.mic.running
    in_arabic(said)


def in_arabic(said):
    i18n.set_language("ar")
    shown = tr(said)
    assert re.search("[\u0600-\u06ff]", shown)
    assert not re.search(r"[A-Za-z]{2,}", re.sub(r"Voxling|API|VPN|Mac|Gemini", "", shown)), shown


def test_a_service_that_cannot_be_reached_is_not_a_lost_connection(voice, monkeypatch):
    async def connect(url, **options):
        raise OSError("no route")

    monkeypatch.setattr(gemini, "ws_connect", connect)
    asyncio.run(voice.start())
    assert voice.error() == "Voxling could not reach its service. Check your internet connection and try again."
    in_arabic(voice.error())


def test_a_microphone_that_does_not_open_is_not_told_as_the_connection(voice):
    def broken(_on_chunk):
        raise OSError("no input")

    voice.mic.start = broken
    asyncio.run(voice.start())
    assert voice.error() == live.MIC_ERROR
    in_arabic(voice.error())


def test_the_certificate_message_follows_the_windows_language(voice, monkeypatch):
    async def connect(url, **options):
        raise ssl.SSLCertVerificationError("no issuer")

    monkeypatch.setattr(gemini, "ws_connect", connect)
    asyncio.run(voice.start())
    in_arabic(voice.error())


def test_an_error_never_shows_the_key():
    said = []
    guide = live.LiveGuide(F.KEY, lambda *event: said.append(event), provider="voxling")
    guide._provider_error(f"No entry for {F.KEY}", "Try again in a moment.")
    guide._provider_error("", "")
    assert F.KEY not in said[0][1] and "Try again in a moment." in said[0][1]
    assert said[1][1] == "The Voxling connection closed."


# --------------------------------------------------------------------------- the check of the built app


def test_the_voice_check_passes_only_when_the_service_refuses_the_made_up_key(voice, monkeypatch, capsys):
    assert app.main(["--voice-check"]) == 0
    out = capsys.readouterr().out
    assert "Without them: InvalidStatus" in out and "The voice service answered." in out
    assert not voice.mic.running

    async def connect(url, **options):
        raise OSError("no route")

    monkeypatch.setattr(gemini, "ws_connect", connect)
    assert app.main(["--voice-check"]) == 1
    assert "could not reach its service" in capsys.readouterr().out


def test_a_refusal_from_the_wrapper_is_final():
    """A certificate that cannot be checked is not a dropped line: no reconnecting for half a minute."""
    async def connect(url, **options):
        raise ssl.SSLCertVerificationError("no issuer")

    with pytest.raises(ProviderError) as caught:
        asyncio.run(trust.checked(connect, "Voxling")("wss://api.voxling.app"))
    assert caught.value.kind not in gemini._RECONNECTABLE and not caught.value.retryable
