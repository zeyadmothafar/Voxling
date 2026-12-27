"""Spoken-reply tests. Nothing here reaches the speakers: playback goes to a fake player,
and real Windows synthesis is only rendered into memory."""
from __future__ import annotations

import json
import struct
import sys
import threading
import time

import httpx
import pytest

from voxling.core.config import Settings
from voxling.core.types import TTS, ProviderError
from voxling.voice import tts
from voxling.voice.tts import (
    Audio,
    OpenAISynth,
    QueuedTTS,
    SapiSpeaker,
    SilentTTS,
    SoundDevicePlayer,
    Voice,
    clean_for_speech,
    dominant_script,
    make_tts,
    parse_wav,
    pick_voice,
    split_sentences,
    trim_edges,
)

KEY = "sk-test-SECRET-0123456789abcdef"
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows voices")


class Secrets:
    def __init__(self, **values):
        self.values = values

    def get(self, name):
        return self.values.get(name)

    def set(self, name, value):
        self.values[name] = value

    def delete(self, name):
        self.values.pop(name, None)


def wav_bytes(pcm: bytes, rate: int = 16000, channels: int = 1, *, streamed: bool = False) -> bytes:
    size = 0xFFFFFFFF if streamed else len(pcm)
    riff = 0xFFFFFFFF if streamed else 36 + len(pcm)
    return (
        b"RIFF" + struct.pack("<I", riff) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * 2 * channels, 2 * channels, 16)
        + b"data" + struct.pack("<I", size) + pcm
    )


def loud(samples: int, value: int = 5000) -> bytes:
    return struct.pack("<h", value) * samples


# --------------------------------------------------------------------------- fakes


class FakeSynth:
    name = "fake"

    def __init__(self, fail: Exception | None = None, delay: float = 0.0):
        self.fail = fail
        self.delay = delay
        self.texts: list[str] = []

    def synth(self, text: str) -> Audio:
        self.texts.append(text)
        if self.delay:
            time.sleep(self.delay)
        if self.fail is not None:
            raise self.fail
        return Audio(text.encode("utf-8").ljust(64, b"\1"), 16000, 1)


class FakePlayer:
    """Records what would have been played. ``hold`` makes playback last until released."""

    def __init__(self, hold: bool = False, fail: Exception | None = None):
        self.played: list[str] = []
        self.cut: list[str] = []
        self.halts = 0
        self.closes = 0
        self.fail = fail
        self.started = threading.Event()
        self.release = threading.Event()
        if not hold:
            self.release.set()

    def play(self, pcm, rate, channels, cancelled):
        text = pcm.rstrip(b"\1").decode("utf-8")
        self.started.set()
        if self.fail is not None:
            raise self.fail
        while not self.release.wait(0.005):
            if cancelled():
                self.cut.append(text)
                return False
        if cancelled():
            self.cut.append(text)
            return False
        self.played.append(text)
        return True

    def halt(self):
        self.halts += 1

    def close(self):
        self.closes += 1


class FakeSapi:
    def __init__(self):
        self.said: list[str] = []
        self.halts = 0

    def say(self, text, cancelled):
        self.said.append(text)
        return True

    def halt(self):
        self.halts += 1


@pytest.fixture
def engines():
    made: list[QueuedTTS] = []

    def build(synths=None, player=None, **kw):
        engine = QueuedTTS(synths if synths is not None else [FakeSynth()], player or FakePlayer(), **kw)
        made.append(engine)
        return engine

    yield build
    for engine in made:
        engine.close()


# --------------------------------------------------------------------------- text cleaning


@pytest.mark.parametrize(
    "raw,spoken",
    [
        ("See https://example.com/a/b?c=1 for more.", "See link for more."),
        ("Open www.example.com.", "Open link."),
        ("Read [the docs](https://docs.example.com/x) first.", "Read the docs first."),
        ("I **opened** `Notepad` and _typed_ it.", "I opened Notepad and typed it."),
        ("Done. I clicked Send at (512, 300).", "Done. I clicked Send."),
        ("I clicked the button at 512, 300 and waited.", "I clicked the button and waited."),
        ("Dragged from (10, 20) to (300, 400).", "Dragged."),
        ("The field [120,88 300x24] is ready.", "The field is ready."),
        ("Pointer is at x=10, y=20 now.", "Pointer is now."),
        ("I pressed #12.", "I pressed number 12."),
        ("# Summary\n- Opened the file\n- Saved it", "Summary. Opened the file. Saved it"),
        ("1. First step\n2. Second step", "First step. Second step"),
        ("Here are the steps:\nOpen the file", "Here are the steps: Open the file"),
        ("> quoted words", "quoted words"),
        ("Saved to C:\\Users\\me\\Documents\\notes.txt.", "Saved to notes.txt."),
        ("Great job 👍🎉", "Great job"),
        ("File -> Save As", "File, Save As"),
        ("<b>Bold</b> move", "Bold move"),
        ("It costs 1,000 dollars and 50% less.", "It costs 1,000 dollars and 50% less."),
        ("", ""),
        ("   \n  ", ""),
    ],
)
def test_clean_for_speech(raw, spoken):
    assert clean_for_speech(raw) == spoken


def test_code_blocks_are_not_read_out():
    out = clean_for_speech("Here it is:\n```python\nprint('x' * 3)\n```\nThat is all.")
    assert "print" not in out and "That is all." in out


def test_tables_are_flattened():
    out = clean_for_speech("| Name | Size |\n|------|------|\n| a.txt | 3 |")
    assert "|" not in out and "-" not in out and "Name" in out and "a.txt" in out


def test_arabic_text_survives_cleaning():
    text = "مرحبا، كيف حالك؟ أنا بخير."
    assert clean_for_speech(text) == text


# --------------------------------------------------------------------------- sentence splitting


def test_split_at_sentence_boundaries():
    text = "I opened the settings window for you just now. Dark mode is on, as you asked me! Anything else you need?"
    assert split_sentences(text) == [
        "I opened the settings window for you just now.",
        "Dark mode is on, as you asked me!",
        "Anything else you need?",
    ]


def test_short_sentences_ride_with_the_next_one():
    assert split_sentences("Done. I opened Notepad and typed your note.") == [
        "Done. I opened Notepad and typed your note."
    ]


def test_no_split_inside_numbers_or_abbreviations():
    text = "Version 3.5 is installed on this computer already. Dr. Smith sent the file at 4 p.m. yesterday afternoon."
    assert split_sentences(text) == [
        "Version 3.5 is installed on this computer already.",
        "Dr. Smith sent the file at 4 p.m. yesterday afternoon.",
    ]


def test_long_sentences_are_cut_at_commas_then_spaces():
    text = ", ".join(["a fairly long clause number %d" % i for i in range(20)]) + "."
    chunks = split_sentences(text, 100)
    assert all(len(c) <= 100 for c in chunks) and len(chunks) > 3
    assert all(c.endswith(",") for c in chunks[:-1])
    assert " ".join(chunks) == text
    words = split_sentences("word " * 80, 50)
    assert all(len(c) <= 50 for c in words) and " ".join(words) == ("word " * 80).strip()
    assert [len(c) for c in split_sentences("x" * 250, 100)] == [100, 100, 50]


def test_split_other_scripts():
    assert split_sentences("هل تريد أن أفتح المتصفح الآن من أجلك؟ نعم، سأفتح المتصفح حالا وأبحث عن ذلك.") == [
        "هل تريد أن أفتح المتصفح الآن من أجلك؟",
        "نعم، سأفتح المتصفح حالا وأبحث عن ذلك.",
    ]
    assert len(split_sentences("你好。" * 30, 60)) > 1


def test_split_nothing():
    assert split_sentences("") == [] and split_sentences("   ") == []


# --------------------------------------------------------------------------- voice language


def test_dominant_script():
    assert dominant_script("Open the browser") == "latin"
    assert dominant_script("افتح المتصفح") == "arabic"
    assert dominant_script("افتح Chrome من فضلك") == "arabic"
    assert dominant_script("Привет, мир") == "cyrillic"
    assert dominant_script("こんにちは世界") == "kana"
    assert dominant_script("你好世界") == "han"
    assert dominant_script("1234 !!") == ""


VOICES = [
    Voice("david", "Microsoft David - English (United States)", "en-US"),
    Voice("hazel", "Microsoft Hazel - English (United Kingdom)", "en-GB"),
    Voice("naayf", "Microsoft Naayf - Arabic (Saudi Arabia)", "ar-SA"),
    Voice("hoda", "Microsoft Hoda - Arabic (Egypt)", "ar-EG"),
    Voice("irina", "Microsoft Irina - Russian (Russia)", "ru-RU"),
]


def test_pick_voice_for_text_the_default_cannot_read():
    assert pick_voice("افتح المتصفح", VOICES, "en-US").id == "naayf"
    assert pick_voice("Привет, мир", VOICES, "en-US").id == "irina"
    assert pick_voice("Open the browser", VOICES, "ar-SA").id == "david"


def test_pick_voice_keeps_the_default_when_it_can_read():
    assert pick_voice("Open the browser", VOICES, "en-US") is None
    assert pick_voice("افتح المتصفح", VOICES, "ar-EG") is None
    assert pick_voice("Ouvre le navigateur", VOICES, "fr-FR") is None
    assert pick_voice("12345", VOICES, "en-US") is None


def test_pick_voice_without_a_suitable_voice_keeps_the_default():
    english_only = VOICES[:2]
    assert pick_voice("افتح المتصفح", english_only, "en-US") is None
    assert pick_voice("こんにちは", VOICES, "en-US") is None


# --------------------------------------------------------------------------- WAV handling


def test_parse_wav():
    audio = parse_wav(wav_bytes(loud(800), 22050, 1))
    assert (audio.rate, audio.channels, len(audio.pcm)) == (22050, 1, 1600)
    assert abs(audio.seconds - 800 / 22050) < 1e-9


def test_parse_wav_streamed_and_stereo():
    audio = parse_wav(wav_bytes(loud(801), 24000, 2, streamed=True) + b"\x01")  # an odd trailing byte
    assert (audio.rate, audio.channels) == (24000, 2)
    assert len(audio.pcm) % 4 == 0 and len(audio.pcm) >= 1600


def test_parse_wav_rejects_other_data():
    for junk in (b"", b"ID3\x03mp3 data", b"RIFF\x00\x00\x00\x00AVI "):
        with pytest.raises(ValueError):
            parse_wav(junk)
    eight_bit = wav_bytes(b"\x80" * 100).replace(struct.pack("<HH", 2, 16), struct.pack("<HH", 1, 8))
    with pytest.raises(ValueError):
        parse_wav(eight_bit)


def test_trim_edges():
    audio = Audio(bytes(2 * 1600) + loud(1600) + bytes(2 * 16000), 16000)
    out = trim_edges(audio, lead_ms=10, tail_ms=200)
    assert len(out.pcm) == 2 * (160 + 1600 + 3200)
    assert trim_edges(Audio(bytes(3200), 16000)).pcm == b""
    assert trim_edges(Audio(b"", 16000)).pcm == b""


# --------------------------------------------------------------------------- the queue


def test_speaks_sentences_in_order(engines):
    synth, player = FakeSynth(), FakePlayer()
    engine = engines([synth], player)
    assert isinstance(engine, TTS)
    first = "This is the first long sentence that I will say. This is the second long sentence that follows it."
    engine.speak(first)
    engine.speak("And this one is said after both of them.")
    assert engine.wait_idle(5)
    assert player.played == [
        "This is the first long sentence that I will say.",
        "This is the second long sentence that follows it.",
        "And this one is said after both of them.",
    ]
    assert synth.texts == player.played
    assert not engine.speaking


def test_text_is_cleaned_before_it_is_spoken(engines):
    player = FakePlayer()
    engine = engines(player=player)
    engine.speak("Opened **the page** at https://example.com/x (512, 300).")
    assert engine.wait_idle(5)
    assert player.played == ["Opened the page at link."]


def test_nothing_to_say_is_ignored(engines):
    player = FakePlayer()
    engine = engines(player=player)
    engine.speak("")
    engine.speak("  **  ")
    assert engine.wait_idle(1) and player.played == []


def test_speak_never_blocks(engines):
    rendered = threading.Event()

    class Held(FakeSynth):
        def synth(self, text):
            rendered.wait(10)  # no sound is made until the test says so
            return super().synth(text)

    player = FakePlayer(hold=True)
    engine = engines([Held()], player)
    t0 = time.perf_counter()
    for i in range(20):
        engine.speak(f"This is sentence number {i} and it is long enough to stand alone.")
    took = time.perf_counter() - t0
    speaking = engine.speaking
    rendered.set()
    assert took < 5.0, "speak() waited for no sound to be made: that takes 10 s here"
    assert speaking
    engine.stop()


def test_stop_cuts_speech_at_once_and_drops_the_queue(engines):
    synth, player = FakeSynth(), FakePlayer(hold=True)
    engine = engines([synth], player)
    for i in range(6):
        engine.speak(f"This is sentence number {i} and it is long enough to stand alone.")
    assert player.started.wait(5)
    t0 = time.perf_counter()
    engine.stop()
    assert time.perf_counter() - t0 < 1.0  # stop() itself returns at once: the sound held here would never end
    assert engine.wait_idle(2)
    assert time.perf_counter() - t0 < 2.5
    assert player.played == []
    assert len(player.cut) == 1 and "number 0" in player.cut[0]
    assert player.halts >= 1  # buffered audio was dropped too
    assert len(synth.texts) <= 4  # the rest of the queue was never rendered


def test_speaking_again_after_stop_works(engines):
    player = FakePlayer(hold=True)
    engine = engines(player=player)
    engine.speak("The old reply that the user interrupts by pressing the talk key.")
    assert player.started.wait(5)
    engine.stop()
    player.release.set()
    engine.speak("The new reply.")
    assert engine.wait_idle(5)
    assert player.played == ["The new reply."]


def test_stop_when_idle_is_harmless(engines):
    player = FakePlayer()
    engine = engines(player=player)
    engine.stop()
    engine.stop()
    engine.speak("Still works.")
    assert engine.wait_idle(5) and player.played == ["Still works."]


def test_stop_and_speak_from_many_threads(engines):
    player = FakePlayer()
    engine = engines(player=player)

    def hammer(n):
        for i in range(30):
            engine.speak(f"Thread {n} line {i}.")
            if i % 7 == 0:
                engine.stop()

    threads = [threading.Thread(target=hammer, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert engine.wait_idle(10)
    engine.speak("Final words.")
    assert engine.wait_idle(5) and player.played[-1] == "Final words."


def test_falls_back_to_the_next_voice_when_one_fails(engines):
    cloud, windows, player = FakeSynth(fail=RuntimeError("503")), FakeSynth(), FakePlayer()
    engine = engines([cloud, windows], player)
    engine.speak("First reply.")
    engine.speak("Second reply.")
    engine.speak("Third reply.")
    assert engine.wait_idle(5)
    assert player.played == ["First reply.", "Second reply.", "Third reply."]
    assert len(cloud.texts) == 2  # after two failures it is left alone for a while
    assert "503" in engine.last_error


def test_sapi_speaks_when_synthesis_fails(engines):
    sapi, player = FakeSapi(), FakePlayer()
    engine = engines([FakeSynth(fail=OSError("WinRT is broken"))], player, sapi=sapi)
    engine.speak("Hello there.")
    assert engine.wait_idle(5)
    assert sapi.said == ["Hello there."] and player.played == []


def test_sapi_speaks_when_playback_fails(engines):
    sapi, player = FakeSapi(), FakePlayer(fail=OSError("no output device"))
    engine = engines(player=player, sapi=sapi)
    engine.speak("Hello there.")
    assert engine.wait_idle(5)
    assert sapi.said == ["Hello there."]
    assert player.closes >= 1  # the broken stream was released


def test_errors_are_scrubbed(engines):
    engine = engines([FakeSynth(fail=RuntimeError(f"bad key {KEY}"))], FakePlayer(), secrets_to_scrub=(KEY,))
    engine.speak("Hello.")
    assert engine.wait_idle(5)
    assert KEY not in engine.last_error and "[key]" in engine.last_error


def test_empty_audio_is_skipped(engines):
    class Mute:
        name = "mute"

        def synth(self, text):
            return Audio(b"", 16000)

    sapi, player = FakeSapi(), FakePlayer()
    engine = engines([Mute()], player, sapi=sapi)
    engine.speak("نص لا يستطيع الصوت قراءته")
    assert engine.wait_idle(5) and player.played == [] and sapi.said == []


def test_output_device_is_released_when_idle(engines, monkeypatch):
    monkeypatch.setattr(tts, "IDLE_CLOSE_S", 0.05)
    player = FakePlayer()
    engine = engines(player=player)
    engine.speak("Hello.")
    assert engine.wait_idle(5)
    deadline = time.time() + 2
    while player.closes == 0 and time.time() < deadline:
        time.sleep(0.01)
    assert player.closes == 1


def test_close_ends_the_threads():
    engine = QueuedTTS([FakeSynth()], FakePlayer(hold=True))
    engine.speak("Something long enough to be playing when we close.")
    engine.close()
    assert all(not t.is_alive() for t in engine._threads)
    engine.speak("ignored")  # no error after close
    engine.stop()


def test_first_audio_latency_is_recorded(engines):
    engine = engines([FakeSynth(delay=0.05)], FakePlayer())
    engine.speak("Hello there.")
    assert engine.wait_idle(5)
    assert 40 <= engine.last_latency_ms < 2000


# --------------------------------------------------------------------------- make_tts


def test_silent_when_disabled_or_off():
    for settings in (Settings(tts_enabled=False), Settings(tts="off"), Settings(tts="OFF")):
        engine = make_tts(settings, Secrets())
        assert isinstance(engine, SilentTTS) and isinstance(engine, TTS)
        engine.speak("nothing happens")
        engine.stop()
        assert engine.wait_idle(0) and not engine.speaking


def test_make_tts_uses_the_injected_parts():
    synth, player = FakeSynth(), FakePlayer()
    engine = make_tts(Settings(), Secrets(), synth=synth, player=player, sapi=FakeSapi())
    try:
        assert isinstance(engine, TTS) and engine.name == "windows"
        engine.speak("Hello from the test.")
        assert engine.wait_idle(5)
        assert player.played == ["Hello from the test."]
    finally:
        engine.close()


def test_openai_without_a_key_falls_back_to_windows():
    synth, player = FakeSynth(), FakePlayer()
    engine = make_tts(Settings(tts="openai:nova"), Secrets(), synth=synth, player=player, sapi=FakeSapi())
    try:
        assert engine.name == "windows" and engine._synths == [synth]
    finally:
        engine.close()


def test_openai_with_a_key_goes_first_and_keeps_windows_behind_it():
    synth = FakeSynth()
    settings = Settings(tts="openai:nova@tts-1", tts_rate=1.25, base_urls={"openai": "https://proxy.example/v1/"})
    engine = make_tts(settings, Secrets(openai=KEY), synth=synth, player=FakePlayer(hold=True), sapi=FakeSapi())
    try:
        cloud = engine._synths[0]
        assert engine.name == "openai" and engine._synths[1] is synth
        assert (cloud.voice, cloud.model, cloud.base_url) == ("nova", "tts-1", "https://proxy.example/v1")
    finally:
        engine.close()


def test_unknown_engine_speaks_with_windows():
    engine = make_tts(Settings(tts="martian"), Secrets(), synth=FakeSynth(), player=FakePlayer(), sapi=FakeSapi())
    try:
        assert engine.name == "windows"
    finally:
        engine.close()


# --------------------------------------------------------------------------- OpenAI voice (mock transport)


def openai_synth(handler, **kw):
    return OpenAISynth(KEY, transport=httpx.MockTransport(handler), **kw)


def test_openai_speech_request_shape():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, content=wav_bytes(bytes(2 * 2400) + loud(4800) + bytes(2 * 24000), 24000, streamed=True))

    audio = openai_synth(handler, voice="nova", rate=1.5).synth("Hello there.")
    assert audio.rate == 24000 and 0.2 <= audio.seconds <= 0.5  # edges trimmed
    req = seen[0]
    assert req.method == "POST" and str(req.url) == "https://api.openai.com/v1/audio/speech"
    assert req.headers["authorization"] == f"Bearer {KEY}"
    assert json.loads(req.content) == {
        "model": "gpt-4o-mini-tts",
        "voice": "nova",
        "input": "Hello there.",
        "response_format": "wav",
        "speed": 1.5,
    }


def test_openai_speech_defaults():
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, content=wav_bytes(loud(2400), 24000))

    openai_synth(handler).synth("Hi.")
    assert seen[0]["voice"] == "alloy" and "speed" not in seen[0]


@pytest.mark.parametrize("status", [400, 401, 404, 429, 500])
def test_openai_speech_errors_hide_the_key(status):
    def handler(request):
        return httpx.Response(status, json={"error": {"message": f"key {KEY} is no good"}})

    with pytest.raises(ProviderError) as err:
        openai_synth(handler).synth("Hi.")
    assert KEY not in f"{err.value} {err.value.hint}" and err.value.status == status


def test_openai_speech_network_down():
    def handler(request):
        raise httpx.ConnectError("offline")

    with pytest.raises(ProviderError) as err:
        openai_synth(handler).synth("Hi.")
    assert "Could not reach" in str(err.value)


def test_cloud_voice_failure_is_spoken_by_the_windows_voice(engines):
    def handler(request):
        return httpx.Response(404, json={"error": {"message": "The model gpt-4o-mini-tts has been shut down"}})

    windows, player = FakeSynth(), FakePlayer()
    engine = engines([openai_synth(handler), windows], player)
    engine.speak("You still hear me.")
    assert engine.wait_idle(5)
    assert player.played == ["You still hear me."]


# --------------------------------------------------------------------------- the real player, on a fake device


class FakeOutStream:
    def __init__(self, sd, **kw):
        self.sd, self.kw = sd, kw
        self.active = False
        self.written: list[bytes] = []
        self.events: list[str] = []

    def start(self):
        self.active = True
        self.events.append("start")

    def stop(self):
        self.active = False
        self.events.append("stop")

    def abort(self):
        self.active = False
        self.events.append("abort")

    def close(self):
        self.events.append("close")

    def write(self, data):
        assert self.active
        self.written.append(bytes(data))


class FakeOutSD:
    class PortAudioError(Exception):
        pass

    def __init__(self, accept=lambda rate, ch: True, native=48000):
        self.accept, self.native = accept, native
        self.streams: list[FakeOutStream] = []

    def RawOutputStream(self, **kw):
        if not self.accept(kw["samplerate"], kw["channels"]):
            raise self.PortAudioError("Invalid sample rate")
        stream = FakeOutStream(self, **kw)
        self.streams.append(stream)
        return stream

    def query_devices(self, device=None, kind=None):
        return {"default_samplerate": float(self.native), "max_output_channels": 2}


def test_player_writes_small_blocks_and_reuses_the_stream():
    sd = FakeOutSD()
    player = SoundDevicePlayer(sd=sd)
    pcm = loud(16000)
    assert player.play(pcm, 16000, 1, lambda: False) is True
    stream = sd.streams[0]
    assert stream.kw["samplerate"] == 16000 and stream.kw["channels"] == 1 and stream.kw["dtype"] == "int16"
    assert b"".join(stream.written) == pcm
    assert max(len(b) for b in stream.written) == 640  # 20 ms: a stop is noticed within one block
    assert player.play(pcm, 16000, 1, lambda: False) is True
    assert len(sd.streams) == 1
    player.close()
    assert stream.events[-2:] == ["stop", "close"]


def test_player_stops_mid_sentence_and_drops_the_buffer():
    sd = FakeOutSD()
    player = SoundDevicePlayer(sd=sd)
    calls = {"n": 0}

    def cancelled():
        calls["n"] += 1
        return calls["n"] > 5

    assert player.play(loud(16000), 16000, 1, cancelled) is False
    stream = sd.streams[0]
    assert len(stream.written) == 5 and stream.events[-1] == "abort"
    # The next sentence restarts the same stream.
    assert player.play(loud(320), 16000, 1, lambda: False) is True
    assert stream.events[-1] == "start" and len(sd.streams) == 1
    player.close()


def test_player_converts_when_the_device_refuses_the_format():
    sd = FakeOutSD(accept=lambda rate, ch: (rate, ch) == (48000, 2))
    player = SoundDevicePlayer(sd=sd)
    assert player.play(loud(16000), 16000, 1, lambda: False) is True
    stream = sd.streams[0]
    assert (stream.kw["samplerate"], stream.kw["channels"]) == (48000, 2)
    assert abs(len(b"".join(stream.written)) - 48000 * 4) <= 16
    player.close()


def test_player_halt_and_close_are_safe_when_nothing_is_open():
    player = SoundDevicePlayer(sd=FakeOutSD())
    player.halt()
    player.close()


# --------------------------------------------------------------------------- SAPI fallback


class FakeSapiVoice:
    def __init__(self, polls_until_done: int = 3):
        self.spoken: list[tuple[str, int]] = []
        self.polls = polls_until_done
        self.Rate = 0

    def Speak(self, text, flags):
        self.spoken.append((text, flags))

    def WaitUntilDone(self, ms):
        self.polls -= 1
        return self.polls <= 0


def test_sapi_speaks_async_and_waits():
    voice = FakeSapiVoice()
    speaker = SapiSpeaker(rate=2.0, factory=lambda: voice)
    assert speaker.say("Hello.", lambda: False) is True
    assert voice.spoken == [("Hello.", tts.SVS_ASYNC)]
    assert voice.Rate == 6
    assert SapiSpeaker(rate=0.5, factory=FakeSapiVoice)._get().Rate == -6
    assert SapiSpeaker(rate=1.0, factory=FakeSapiVoice)._get().Rate == 0


def test_sapi_stop_purges():
    voice = FakeSapiVoice(polls_until_done=1000)
    speaker = SapiSpeaker(factory=lambda: voice)
    assert speaker.say("A very long reply.", lambda: True) is False
    assert voice.spoken[-1] == ("", tts.SVS_ASYNC | tts.SVS_PURGE)
    assert tts.SVS_ASYNC == 1 and tts.SVS_PURGE == 2


@windows_only
def test_real_sapi_renders_silently_into_memory():
    """The real SAPI calls, with the audio sent to a memory stream instead of the speakers."""
    result: dict = {}

    def work():
        try:
            import comtypes.client

            streams = []

            def factory():
                voice = tts._new_sapi_voice()
                memory = comtypes.client.CreateObject("SAPI.SpMemoryStream")
                memory.Format.Type = 18  # 16 kHz 16-bit mono
                voice.AudioOutputStream = memory  # set before anything is spoken
                streams.append(memory)
                return voice

            speaker = SapiSpeaker(factory=factory)
            result["done"] = speaker.say("Hello from the fallback voice.", lambda: False)
            result["bytes"] = len(bytes(streams[0].GetData()))
            result["cut"] = speaker.say("word " * 2000, lambda: True)
        except Exception as exc:  # no SAPI voice on this machine
            result["skip"] = repr(exc)

    thread = threading.Thread(target=work)
    thread.start()
    thread.join(30)
    if "skip" in result:
        pytest.skip(f"SAPI is not usable here: {result['skip']}")
    assert result["done"] is True and result["bytes"] > 1000 and result["cut"] is False


# --------------------------------------------------------------------------- real Windows voices, in memory only


@pytest.fixture(scope="module")
def winrt():
    if sys.platform != "win32":
        pytest.skip("Windows voices")
    synth = tts.WinRTSynth()
    try:
        synth.prewarm()
    except Exception as exc:
        pytest.skip(f"no Windows voice is installed or WinRT is unavailable: {exc!r}")
    return synth


def test_winrt_renders_a_valid_wav_in_memory(winrt):
    data = winrt._render("Hello, this is Voxling.")
    assert data[:4] == b"RIFF" and data[8:12] == b"WAVE" and len(data) > 1000
    audio = parse_wav(data)
    assert audio.rate >= 8000 and audio.channels >= 1 and len(audio.pcm) > 1000


def test_winrt_synth_is_trimmed_and_quick(winrt):
    t0 = time.perf_counter()
    audio = winrt.synth("Done. I opened Notepad and typed your note.")
    elapsed = time.perf_counter() - t0
    assert 1.0 < audio.seconds < 10.0
    assert elapsed < 2.0
    raw = parse_wav(winrt._render("Done. I opened Notepad and typed your note."))
    assert audio.seconds < raw.seconds  # the padding was cut


def test_winrt_rate_changes_the_length(winrt):
    text = "The quick brown fox jumps over the lazy dog."
    normal = tts.WinRTSynth(rate=1.0).synth(text).seconds
    fast = tts.WinRTSynth(rate=2.0).synth(text).seconds
    slow = tts.WinRTSynth(rate=0.5).synth(text).seconds
    assert fast < normal < slow


def test_winrt_honours_the_chosen_voice(winrt):
    voices = tts.installed_voices()
    chosen = voices[-1]
    synth = tts.WinRTSynth(voice_id=chosen.id)
    assert synth.voice_for("Any text") == chosen.id
    assert synth.voice_for("نص عربي") == chosen.id  # a chosen voice is never overridden
    assert synth.synth("Hello.").seconds > 0.1


def test_winrt_unknown_voice_falls_back_to_the_default(winrt):
    synth = tts.WinRTSynth(voice_id="no-such-voice")
    assert synth.synth("Hello.").seconds > 0.1


def test_list_voices(winrt):
    voices = tts.list_voices()
    assert voices and all(isinstance(i, str) and isinstance(n, str) and i and n for i, n in voices)
    assert voices[0][0] == winrt._default_id  # the system default comes first
    assert len({i for i, _ in voices}) == len(voices)


def test_rate_is_clamped():
    assert tts._clamp_rate(9) == 2.0 and tts._clamp_rate(0.1) == 0.5
    assert tts._clamp_rate("fast") == 1.0 and tts._clamp_rate(float("nan")) == 1.0


def test_full_pipeline_with_the_real_voice_and_a_fake_player(winrt):
    class Sink:
        def __init__(self):
            self.seconds = 0.0

        def play(self, pcm, rate, channels, cancelled):
            self.seconds += len(pcm) / (2 * channels * rate)
            return True

        def halt(self):
            pass

        def close(self):
            pass

    sink = Sink()
    engine = make_tts(Settings(), Secrets(), player=sink, sapi=FakeSapi())
    try:
        engine.speak("Done. I opened Notepad and typed your note.")
        assert engine.wait_idle(20)
        assert sink.seconds > 1.0 and engine.last_error == ""
    finally:
        engine.close()


# --------------------------------------------------------------------------- the conversation's voice (match)


GEMINI = "gemini:gemini-4-hydrogen"


def gemini_reply(pcm: bytes, *, wav: bool = True, rate: int = 24000) -> dict:
    import base64

    data = wav_bytes(pcm, rate) if wav else pcm
    mime = "audio/wav" if wav else f"audio/L16;codec=pcm;rate={rate}"
    return {"candidates": [{"content": {"role": "model", "parts": [
        {"inlineData": {"mimeType": mime, "data": base64.b64encode(data).decode()}}]}}]}


def gemini_synth(handler, **kw):
    return tts.GeminiSynth(KEY, transport=httpx.MockTransport(handler), **kw)


def test_match_is_the_default_and_follows_the_conversation_provider():
    assert Settings().tts == "match"
    assert tts.speech_engine(Settings(provider=GEMINI, live_voice="Kore"), Secrets(gemini=KEY)) == ("gemini", "Kore")
    assert tts.speech_engine(Settings(provider="openai:gpt-6.1-terra"), Secrets(openai=KEY)) == ("openai", "marin")
    assert tts.speech_engine(Settings(provider="openai:gpt-6.1-terra", live_voice="cedar"),
                             Secrets(openai=KEY)) == ("openai", "cedar")
    # Another cloud provider talks through its own model now, so the Windows voice reads, unless Gemini Live
    # (with the saved key) is chosen for conversations: then the voice is Gemini's.
    assert tts.speech_engine(Settings(provider="anthropic:claude-opus-5-5"), Secrets(gemini=KEY))[0] == "windows"
    assert tts.speech_engine(Settings(provider="anthropic:claude-opus-5-5", live_engine="gemini"),
                             Secrets(gemini=KEY))[0] == "gemini"
    # A model on this PC holds no conversation: the Windows voice reads.
    assert tts.speech_engine(Settings(provider="ollama:qwen3-vl:8b"), Secrets(gemini=KEY)) == ("windows", "")
    for explicit in ("windows", "openai:nova", "off"):
        assert tts.speech_engine(Settings(provider=GEMINI, tts=explicit), Secrets(gemini=KEY))[0] == explicit.split(":")[0]


def test_new_install_with_a_gemini_key_speaks_with_the_conversation_voice():
    synth = FakeSynth()
    settings = Settings(provider=GEMINI, live_voice="Kore", tts_rate=0.6)
    engine = make_tts(settings, Secrets(gemini=KEY), synth=synth, player=FakePlayer(hold=True), sapi=FakeSapi())
    try:
        cloud = engine._synths[0]
        assert engine.name == "gemini" and isinstance(cloud, tts.GeminiSynth) and engine._synths[1] is synth
        assert (cloud.voice, cloud.model, cloud.pace) == ("Kore", tts.GEMINI_TTS_MODEL, "speaking very slowly")
        assert KEY in engine._scrub_values
    finally:
        engine.close()


def test_match_without_the_key_speaks_with_windows():
    synth = FakeSynth()
    engine = make_tts(Settings(provider=GEMINI), Secrets(), synth=synth, player=FakePlayer(), sapi=FakeSapi())
    try:
        assert engine.name == "windows" and engine._synths == [synth]
    finally:
        engine.close()


def test_match_with_openai_uses_the_openai_voice_path():
    engine = make_tts(Settings(provider="openai:gpt-6.1-terra", live_voice="cedar"), Secrets(openai=KEY),
                      synth=FakeSynth(), player=FakePlayer(hold=True), sapi=FakeSapi())
    try:
        cloud = engine._synths[0]
        assert engine.name == "openai" and isinstance(cloud, OpenAISynth) and cloud.voice == "cedar"
    finally:
        engine.close()


def test_gemini_speech_request_shape():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=gemini_reply(bytes(2 * 2400) + loud(4800) + bytes(2 * 24000)))

    audio = gemini_synth(handler, voice="Kore", rate=1.5).synth("Hello there.")
    assert audio.rate == 24000 and 0.2 <= audio.seconds <= 0.5  # edges trimmed
    req = seen[0]
    assert req.method == "POST"
    assert str(req.url) == f"https://generativelanguage.googleapis.com/v1beta/models/{tts.GEMINI_TTS_MODEL}:generateContent"
    assert req.headers["x-goog-api-key"] == KEY and KEY not in str(req.url)
    assert json.loads(req.content) == {
        "contents": [{"role": "user", "parts": [{"text": "Hello there.", "speech_metadata": {"style": "speaking quickly"}}]}],
        "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {"voiceConfig": {"voice": "Kore"}}},
    }


def test_gemini_speech_defaults_and_raw_pcm():
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=gemini_reply(loud(1600), wav=False, rate=16000))

    audio = gemini_synth(handler, voice="Not-a-voice").synth("Hi.")
    assert audio.rate == 16000 and audio.pcm
    assert "speechConfig" not in seen[0]["generationConfig"]  # Google chooses, as in a conversation
    assert "speech_metadata" not in seen[0]["contents"][0]["parts"][0]


def test_gemini_speech_reads_arabic():
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=gemini_reply(loud(4800)))

    text = "تم. فتحت المفكرة."
    assert gemini_synth(handler, voice="Puck").synth(text).pcm
    assert seen[0]["contents"][0]["parts"][0]["text"] == text  # Google detects the language itself


def test_gemini_base_url_override_gets_the_api_version():
    assert gemini_synth(lambda r: None, base_url="https://proxy.example/").base_url == "https://proxy.example/v1beta"
    assert gemini_synth(lambda r: None, base_url="https://proxy.example/v1").base_url == "https://proxy.example/v1"


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500])
def test_gemini_speech_errors_hide_the_key(status):
    def handler(request):
        return httpx.Response(status, json={"error": {"message": f"API key {KEY} not valid"}})

    with pytest.raises(ProviderError) as err:
        gemini_synth(handler).synth("Hi.")
    assert KEY not in f"{err.value} {err.value.hint}" and err.value.status == status


def test_gemini_speech_without_audio_or_offline_raises():
    with pytest.raises(ProviderError) as err:
        gemini_synth(lambda r: httpx.Response(200, json={"candidates": [{"finishReason": "OTHER"}]})).synth("Hi.")
    assert "no audio" in str(err.value) and "OTHER" in str(err.value)

    def offline(request):
        raise httpx.ConnectError("offline")

    with pytest.raises(ProviderError) as err:
        gemini_synth(offline).synth("Hi.")
    assert "Could not reach Google" in str(err.value)


@pytest.mark.parametrize("status", [429, 500])
def test_gemini_failure_is_spoken_by_the_windows_voice(engines, caplog, status):
    def handler(request):
        return httpx.Response(status, json={"error": {"message": "quota"}})

    windows, player = FakeSynth(), FakePlayer()
    engine = engines([gemini_synth(handler), windows], player, name="gemini")
    with caplog.at_level("WARNING", logger="voxling.voice.tts"):
        engine.speak("You still hear me.")
        assert engine.wait_idle(5)
    assert player.played == ["You still hear me."] and windows.texts == ["You still hear me."]
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 1 and "gemini speech failed; the Windows voice speaks instead" in lines[0]
    assert KEY not in lines[0] and engine.last_error


def test_gemini_offline_is_spoken_by_the_windows_voice(engines):
    def offline(request):
        raise httpx.ConnectError("offline")

    windows, player = FakeSynth(), FakePlayer()
    engine = engines([gemini_synth(offline), windows], player)
    engine.speak("Still here.")
    assert engine.wait_idle(5) and player.played == ["Still here."]


def test_a_cloud_voice_gets_the_rest_of_a_reply_in_fewer_pieces():
    sentences = [f"This is sentence number {i} of the reply." for i in range(8)]
    grouped = tts.group_after_first(sentences, 120)
    assert grouped[0] == sentences[0] and " ".join(grouped) == " ".join(sentences)
    assert len(grouped) < len(sentences) and all(len(g) <= 120 for g in grouped)
    assert tts.group_after_first(sentences, 0) == sentences


def test_gemini_pace_follows_the_speed_setting():
    assert [tts.gemini_pace(r) for r in (0.5, 0.8, 1.0, 1.25, 1.5, 2.0)] == [
        "speaking very slowly", "speaking slowly", "", "speaking a little faster than usual",
        "speaking quickly", "speaking very quickly"]
