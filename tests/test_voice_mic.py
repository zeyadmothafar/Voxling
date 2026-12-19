"""Microphone recorder tests. A fake sounddevice stands in: the real microphone is never opened."""
from __future__ import annotations

import math

import numpy as np
import pytest

from voxling.core.types import Recorder
from voxling.voice import mic
from voxling.voice.mic import MicError, MicRecorder, has_speech, resample, trim_silence


# --------------------------------------------------------------------------- helpers


def tone(seconds: float, rate: int = 16000, freq: float = 220.0, amp: float = 0.3, channels: int = 1) -> bytes:
    t = np.arange(int(seconds * rate)) / rate
    x = (np.sin(2 * math.pi * freq * t) * amp * 32767).astype("<i2")
    return np.repeat(x, channels).tobytes() if channels > 1 else x.tobytes()


def noise(seconds: float, rate: int = 16000, db: float = -60.0, seed: int = 1) -> bytes:
    rng = np.random.default_rng(seed)
    x = rng.standard_normal(int(seconds * rate)) * (10 ** (db / 20)) * 32768
    return np.clip(x, -32768, 32767).astype("<i2").tobytes()


def silence(seconds: float, rate: int = 16000) -> bytes:
    return bytes(int(seconds * rate) * 2)


def peak_hz(pcm: bytes, rate: int) -> float:
    x = np.frombuffer(pcm, dtype="<i2").astype(float)
    spectrum = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    return float(np.argmax(spectrum) * rate / len(x))


class FakeStream:
    def __init__(self, owner: "FakeSD", **kw):
        self.owner = owner
        self.kw = kw
        self.callback = kw["callback"]
        self.active = False
        self.closed = False

    def start(self):
        self.active = True

    def stop(self):
        self.active = False

    def abort(self):
        self.active = False

    def close(self):
        self.closed = True
        self.active = False

    def feed(self, pcm: bytes) -> None:
        """Deliver audio the way PortAudio would: one callback per block."""
        frame = 2 * self.kw["channels"]
        step = self.kw["blocksize"] * frame
        for i in range(0, len(pcm), step):
            block = pcm[i : i + step]
            self.callback(block, len(block) // frame, None, None)


class FakeSD:
    """Just enough of sounddevice for MicRecorder."""

    class PortAudioError(Exception):
        pass

    def __init__(self, *, accept=None, native=48000, max_in=2, has_input=True):
        self.accept = accept or (lambda rate, channels: True)
        self.native = native
        self.max_in = max_in
        self.has_input = has_input
        self.streams: list[FakeStream] = []
        self.attempts: list[tuple[int, int]] = []

    def RawInputStream(self, **kw):
        if not self.has_input:
            raise self.PortAudioError("Error querying device -1")
        self.attempts.append((kw["samplerate"], kw["channels"]))
        if not self.accept(kw["samplerate"], kw["channels"]):
            raise self.PortAudioError("Invalid sample rate [PaErrorCode -9997]")
        stream = FakeStream(self, **kw)
        self.streams.append(stream)
        return stream

    def query_devices(self, device=None, kind=None):
        if not self.has_input:
            raise self.PortAudioError("Error querying device -1")
        return {"name": "Fake microphone", "max_input_channels": self.max_in, "default_samplerate": float(self.native)}


def recorder(sd: FakeSD, **kw) -> MicRecorder:
    kw.setdefault("tail_ms", 0)
    return MicRecorder(sd=sd, **kw)


# --------------------------------------------------------------------------- recording


def test_implements_recorder_protocol():
    assert isinstance(MicRecorder(sd=FakeSD()), Recorder)


def test_records_16k_mono_and_closes_the_stream():
    sd = FakeSD()
    rec = recorder(sd)
    rec.start()
    stream = sd.streams[0]
    assert stream.kw["samplerate"] == 16000 and stream.kw["channels"] == 1 and stream.kw["dtype"] == "int16"
    assert stream.kw["blocksize"] == 800  # 20 level updates a second
    assert rec.recording
    audio = tone(1.0)
    stream.feed(audio)
    pcm, rate = rec.stop()
    assert rate == 16000 and pcm == audio
    assert stream.closed and not rec.recording


def test_stop_without_start_is_empty():
    assert recorder(FakeSD()).stop() == (b"", 16000)


def test_levels_are_smooth_and_in_the_speech_range():
    sd = FakeSD()
    rec = recorder(sd)
    levels: list[float] = []
    rec.start(levels.append)
    sd.streams[0].feed(tone(1.0, amp=0.05))  # about -29 dBFS: ordinary speech loudness
    assert len(levels) == 20
    assert all(0.0 <= v <= 1.0 for v in levels)
    assert 0.3 <= levels[-1] <= 0.8
    loud = levels[-1]
    sd.streams[0].feed(noise(0.5, db=-70))
    assert levels[-1] < 0.2 and levels[20] > levels[-1]  # eases down, does not drop to zero at once
    assert levels[20] < loud
    rec.stop()


def test_a_failing_level_callback_does_not_break_recording():
    sd = FakeSD()
    rec = recorder(sd)

    def boom(_):
        raise RuntimeError("ui went away")

    rec.start(boom)
    sd.streams[0].feed(tone(0.2))
    pcm, _ = rec.stop()
    assert len(pcm) == len(tone(0.2))


def test_falls_back_to_native_rate_and_resamples():
    sd = FakeSD(accept=lambda rate, ch: rate == 48000, native=48000)
    rec = recorder(sd)
    rec.start()
    assert sd.attempts == [(16000, 1), (48000, 1)]
    sd.streams[0].feed(tone(1.0, rate=48000, freq=440.0))
    pcm, rate = rec.stop()
    assert rate == 16000
    assert abs(len(pcm) // 2 - 16000) <= 2
    assert abs(peak_hz(pcm, 16000) - 440.0) < 3.0
    # The format that worked is remembered, so the next start does not fumble.
    rec.start()
    assert sd.attempts[-1] == (48000, 1) and len(sd.attempts) == 3
    rec.cancel()


def test_falls_back_to_stereo_and_downmixes():
    sd = FakeSD(accept=lambda rate, ch: ch == 2 and rate == 44100, native=44100, max_in=2)
    rec = recorder(sd)
    rec.start()
    assert sd.attempts[-1] == (44100, 2)
    sd.streams[0].feed(tone(1.0, rate=44100, freq=300.0, channels=2))
    pcm, rate = rec.stop()
    assert rate == 16000 and abs(len(pcm) // 2 - 16000) <= 2
    assert abs(peak_hz(pcm, 16000) - 300.0) < 3.0


def test_no_microphone_gives_a_clear_error():
    rec = recorder(FakeSD(has_input=False))
    with pytest.raises(MicError) as err:
        rec.start()
    assert "No microphone" in str(err.value)
    assert not rec.recording


def test_refused_microphone_gives_a_clear_error():
    rec = recorder(FakeSD(accept=lambda rate, ch: False))
    with pytest.raises(MicError) as err:
        rec.start()
    assert "Privacy" in str(err.value)


def test_recording_is_capped():
    sd = FakeSD()
    rec = recorder(sd, max_seconds=1.0)
    rec.start()
    sd.streams[0].feed(tone(3.0))
    assert rec.truncated
    pcm, _ = rec.stop()
    assert len(pcm) == 16000 * 2


def test_default_cap_is_two_minutes():
    assert mic.MAX_SECONDS == 120


def test_microphone_that_delivers_nothing_raises():
    sd = FakeSD()
    rec = recorder(sd)
    rec.start()
    rec._started_at -= 2.0  # two seconds have passed and not one block arrived
    rec._last_block_at -= 2.0
    with pytest.raises(MicError) as err:
        rec.stop()
    assert "stopped working" in str(err.value)
    assert sd.streams[0].closed


def test_unplugged_mid_recording_returns_what_was_heard():
    sd = FakeSD()
    rec = recorder(sd)
    rec.start()
    sd.streams[0].feed(tone(0.5))
    sd.streams[0].active = False  # the device went away
    pcm, rate = rec.stop()
    assert len(pcm) == len(tone(0.5)) and rate == 16000


def test_digital_silence_means_muted_or_blocked():
    sd = FakeSD()
    rec = recorder(sd)
    rec.start()
    sd.streams[0].feed(silence(1.0))
    with pytest.raises(MicError) as err:
        rec.stop()
    assert "silence" in str(err.value)


def test_a_quick_tap_returns_quietly():
    sd = FakeSD()
    rec = recorder(sd)
    rec.start()
    pcm, rate = rec.stop()
    assert pcm == b"" and rate == 16000


def test_cancel_discards_and_closes():
    sd = FakeSD()
    rec = recorder(sd)
    rec.start()
    sd.streams[0].feed(tone(0.3))
    rec.cancel()
    assert sd.streams[0].closed and not rec.recording
    assert rec.stop() == (b"", 16000)


def test_start_twice_keeps_one_stream():
    sd = FakeSD()
    rec = recorder(sd)
    rec.start()
    rec.start()
    assert len(sd.streams) == 1
    rec.cancel()


def test_standby_keeps_a_preroll_and_the_stream():
    sd = FakeSD()
    rec = recorder(sd, standby=True, preroll_ms=300)
    rec.arm()
    stream = sd.streams[0]
    stream.feed(tone(2.0, freq=200.0))  # thrown away, except the last 300 ms
    marker = tone(0.3, freq=900.0)
    stream.feed(marker)
    rec.start()
    spoken = tone(0.5, freq=400.0)
    stream.feed(spoken)
    pcm, _ = rec.stop()
    assert pcm == marker + spoken
    assert not stream.closed  # still armed for the next press
    rec.start()
    assert len(sd.streams) == 1
    rec.disarm()
    assert stream.closed


def test_without_standby_nothing_is_kept_between_recordings():
    sd = FakeSD()
    rec = recorder(sd)
    rec.start()
    sd.streams[0].feed(tone(0.2))
    rec.stop()
    rec.start()
    assert len(sd.streams) == 2
    assert rec.stop() == (b"", 16000)


# --------------------------------------------------------------------------- speech detection


def speechy(seconds: float = 1.0) -> bytes:
    """Bursts of tone with gaps, like syllables."""
    out = b""
    while len(out) < seconds * 32000:
        out += tone(0.18, amp=0.2) + noise(0.07, db=-62)
    return out


def test_has_speech_rejects_silence_hiss_and_clicks():
    assert not has_speech(b"", 16000)
    assert not has_speech(silence(1.0), 16000)
    assert not has_speech(noise(1.0, db=-62), 16000)
    assert not has_speech(noise(1.0, db=-40), 16000)  # steady room noise is not speech
    click = bytearray(noise(1.0, db=-62))
    click[16000:16320] = tone(0.01, freq=3000.0, amp=0.9)  # a 10 ms key click
    assert not has_speech(bytes(click), 16000)


def test_has_speech_accepts_speech_like_audio():
    assert has_speech(noise(0.4) + speechy(1.0) + noise(0.4), 16000)
    assert has_speech(noise(0.3) + tone(0.15, amp=0.02) + noise(0.3), 16000)  # a quiet short word
    assert has_speech(tone(1.0), 16000)  # wall-to-wall sound with no pauses


def test_trim_silence_keeps_the_speech_and_a_little_padding():
    lead, body, tail = noise(1.0), speechy(1.0), noise(1.5, seed=2)
    out = trim_silence(lead + body + tail, 16000)
    seconds = len(out) / 32000
    assert len(body) / 32000 <= seconds <= len(body) / 32000 + 0.4
    assert has_speech(out, 16000)
    assert len(out) % 2 == 0


def test_trim_silence_returns_nothing_for_silence():
    assert trim_silence(noise(1.0), 16000) == b""
    assert trim_silence(b"", 16000) == b""


def test_resample_removes_what_would_alias():
    high = tone(0.5, rate=48000, freq=11000.0, amp=0.5)  # above the 8 kHz the result can hold
    out = np.frombuffer(resample(high, 48000, 16000), dtype="<i2").astype(float)
    assert np.sqrt(np.mean(out**2)) < 0.02 * 32768 * 0.5


def test_resample_same_rate_is_untouched():
    audio = tone(0.1)
    assert resample(audio, 16000, 16000) is audio
    assert resample(b"", 48000, 16000) == b""


def test_level_scale():
    assert mic.level_from_db(-120) == 0.0
    assert mic.level_from_db(0) == 1.0
    assert 0.3 <= mic.level_from_db(-40) <= 0.5
    assert 0.6 <= mic.level_from_db(-25) <= 0.8
    assert abs(mic.rms_dbfs(tone(0.5, amp=1.0)) - (-3.0)) < 0.2
    assert mic.rms_dbfs(b"") == -120.0


# --------------------------------------------------------------------------- device queries (no stream is opened)


def test_available_reports_without_opening():
    ok, message = MicRecorder.available()
    assert isinstance(ok, bool) and message
    assert mic._pa_open == 0


def test_available_when_audio_cannot_load(monkeypatch):
    def broken():
        raise MicError(mic.NO_AUDIO)

    monkeypatch.setattr(mic, "_sounddevice", broken)
    ok, message = MicRecorder.available()
    assert not ok and "Audio support" in message


def test_refresh_is_skipped_while_a_stream_is_open(monkeypatch):
    calls: list[str] = []

    class SD:
        def _terminate(self):
            calls.append("terminate")

        def _initialize(self):
            calls.append("initialize")

    monkeypatch.setattr(mic, "_sounddevice", lambda: SD())
    stream = mic.open_stream(lambda: FakeStream(None, callback=None))
    assert mic.refresh_devices() is False and calls == []
    mic.close_stream(stream)
    assert mic.refresh_devices() is True and calls == ["terminate", "initialize"]
