"""Echo cancellation and the smart voice detector. No device is opened: the streams' callbacks are
called by hand, and a fake stands in for WebRTC except in the tests that check the real library."""
from __future__ import annotations

import logging
import math
import types

import numpy as np
import pytest

from voxling.core.config import CHOICES, Settings
from voxling.voice import echo as ec
from voxling.voice.echo import EchoCanceller, SileroVad, SmartDetector, make_detector, make_echo_parts
from voxling.voice.mic import level_from_db, rms_dbfs
from voxling.voice.stream import EchoGuard, MicStream, SpeakerStream, SpeechDetector

RATE = 16000


def has_webrtc() -> bool:
    try:
        ec._webrtc()
        return True
    except Exception:
        return False


needs_webrtc = pytest.mark.skipif(not has_webrtc(), reason="aec-audio-processing is not installed")


class FakeApm:
    """Records the order of calls; the capture output is the input halved."""

    def __init__(self, fail_at: int | None = None) -> None:
        self.calls: list[tuple[str, int]] = []
        self.fail_at = fail_at

    def process_reverse_stream(self, b: bytes) -> None:
        self.calls.append(("render", len(b)))

    def process_stream(self, b: bytes) -> bytes:
        if self.fail_at is not None and len(self.calls) >= self.fail_at:
            raise RuntimeError("broken")
        self.calls.append(("capture", len(b)))
        x = np.frombuffer(b, dtype="<i2") // 2
        return x.astype("<i2").tobytes()


def pcm(x: np.ndarray) -> bytes:
    return np.clip(np.rint(x), -32768, 32767).astype("<i2").tobytes()


def voiced(seconds: float, amp: float = 0.25, f0: float = 140.0, seed: int = 5) -> np.ndarray:
    """A buzzy voice-like sound, -1..1."""
    t = np.arange(int(seconds * RATE)) / RATE
    ph = 2 * np.pi * np.cumsum(f0 + 40 * np.sin(2 * np.pi * 0.7 * t)) / RATE
    return (amp * sum(np.sin(k * ph) / k for k in range(1, 12))).astype("float32")


# --------------------------------------------------------------------------- EchoCanceller with a fake


def test_reference_reaches_webrtc_before_the_chunk_it_echoes_in():
    apm = FakeApm()
    c = EchoCanceller(factory=lambda: apm)
    c.render(np.full(480, 1000.0), 24000)  # 20 ms at 24 kHz -> 320 samples at 16 kHz: two frames
    out = c.process(bytes(640 * 2))
    assert len(out) == 640 * 2
    kinds = [k for k, _ in apm.calls]
    assert kinds[: kinds.index("capture")].count("render") >= 1
    assert kinds.count("capture") == 4  # 40 ms = four 10 ms frames
    assert all(n == 320 for _, n in apm.calls)  # always whole 10 ms frames of PCM16


def test_reference_at_any_rate_becomes_16k_frames_without_losing_samples():
    apm = FakeApm()
    c = EchoCanceller(factory=lambda: apm)
    for _ in range(50):  # one second at 48 kHz, in 20 ms blocks
        c.render(np.full(960, 500.0), 48000)
    c.process(bytes(640 * 2))
    renders = sum(1 for k, _ in apm.calls if k == "render")
    assert 98 <= renders <= 100  # ~1 s of 10 ms frames (the resampler holds back a few samples)


def test_waiting_reference_is_capped_when_the_microphone_stops():
    apm = FakeApm()
    c = EchoCanceller(factory=lambda: apm)
    for _ in range(300):  # 6 s of playback, no microphone chunk taken
        c.render(np.full(320, 500.0), RATE)
    c.process(bytes(640 * 2))
    renders = sum(1 for k, _ in apm.calls if k == "render")
    assert renders <= int(EchoCanceller.MAX_PENDING_S * 100) + 2


def test_library_that_cannot_load_passes_audio_and_logs_once(caplog):
    def broken():
        raise OSError("webrtc-audio-processing-2-1.dll not found")

    c = EchoCanceller(factory=broken)
    chunk = pcm(voiced(0.04) * 20000)
    with caplog.at_level(logging.WARNING, logger="voxling.voice.echo"):
        assert c.start() is False
        assert c.process(chunk) == chunk
        c.render(np.ones(320), RATE)
        assert c.process(chunk) == chunk
    assert not c.active
    assert sum("echo cancellation" in r.message for r in caplog.records) == 1


def test_failure_mid_conversation_falls_back_for_good(caplog):
    apm = FakeApm(fail_at=6)
    c = EchoCanceller(factory=lambda: apm)
    chunk = pcm(voiced(0.04) * 20000)
    c.render(np.full(160, 3000.0), RATE)  # Voxling is speaking
    c.process(chunk)  # the switch to the cancelled sound fades in over this one
    apm.calls.clear()
    with caplog.at_level(logging.WARNING, logger="voxling.voice.echo"):
        first = c.process(chunk)
        assert first != chunk  # processed (the fake halves it)
        second = c.process(chunk)
        third = c.process(chunk)
    assert second == chunk and third == chunk  # the failing chunk itself goes out unchanged
    assert not c.active
    assert sum("echo cancellation" in r.message for r in caplog.records) == 1


def test_microphone_passes_unchanged_unless_voxling_played_in_the_last_second():
    now = [0.0]
    apm = FakeApm()
    c = EchoCanceller(factory=lambda: apm, clock=lambda: now[0])
    chunk = pcm(voiced(0.04) * 20000)
    halved = (np.frombuffer(chunk, dtype="<i2") // 2).astype("<i2").tobytes()
    for _ in range(5):  # nothing played: the microphone exactly as it came, though WebRTC saw it
        c.render(np.zeros(640), RATE)
        assert c.process(chunk) == chunk
    assert sum(1 for k, _ in apm.calls if k == "capture") == 20
    c.render(np.full(640, 3000.0), RATE)  # Voxling speaks
    first = c.process(chunk)
    assert len(first) == len(chunk) and first[320:] == halved[320:]  # faded in over the first 10 ms
    assert c.process(chunk) == halved
    now[0] += EchoCanceller.QUIET_S - 0.1
    assert c.process(chunk) == halved  # the echo may still ring
    now[0] += 0.2
    back = c.process(chunk)
    assert len(back) == len(chunk) and back[320:] == chunk[320:]
    assert c.process(chunk) == chunk


def test_odd_chunk_length_passes_unchanged():
    apm = FakeApm()
    c = EchoCanceller(factory=lambda: apm)
    odd = bytes(333 * 2)
    assert c.process(odd) == odd
    assert apm.calls == [] or all(k == "render" for k, _ in apm.calls)


def test_warm_after_seconds_of_audible_playback_only():
    c = EchoCanceller(factory=FakeApm)
    for _ in range(int(EchoCanceller.WARM_S * 50)):  # silence does not count
        c.render(np.zeros(320), RATE)
    assert not c.warm
    for _ in range(int(EchoCanceller.WARM_S * 50) + 1):
        c.render(np.full(320, 3000.0), RATE)
    assert c.warm


# --------------------------------------------------------------------------- the streams' hooks


def test_microphone_runs_each_chunk_through_the_processor():
    seen = []

    class Proc:
        def process(self, b: bytes) -> bytes:
            seen.append(len(b))
            return bytes(len(b))

    got: list[bytes] = []
    mic = MicStream(processor=Proc(), watch_s=0)
    mic._running = True
    mic._on_chunk = got.append
    mic._carry = np.zeros(0, dtype="<i2")
    mic._level_buf = np.zeros(0, dtype="float32")
    mic._callback(pcm(voiced(0.08) * 20000), 1280, None, None)
    assert seen == [1280, 1280]
    assert got == [bytes(1280)] * 2


def test_a_failing_processor_does_not_lose_the_chunk():
    class Proc:
        def process(self, b: bytes) -> bytes:
            raise RuntimeError("no")

    got: list[bytes] = []
    mic = MicStream(processor=Proc(), watch_s=0)
    mic._running = True
    mic._on_chunk = got.append
    mic._carry = np.zeros(0, dtype="<i2")
    mic._level_buf = np.zeros(0, dtype="float32")
    data = pcm(voiced(0.04) * 20000)
    mic._callback(data, 640, None, None)
    assert got == [data]


def _speaker(sink) -> SpeakerStream:
    sp = SpeakerStream(rate=24000, echo_sink=sink)
    sp._stream = object()  # as if open; the callback is called by hand
    return sp


def test_speaker_hands_every_played_block_to_the_echo_sink():
    blocks = []

    class Sink:
        def render(self, x, rate):
            blocks.append((np.array(x), rate))

    sp = _speaker(Sink())
    sp.play(pcm(voiced(0.1, f0=200.0) * 32767 * 0.5)[: 2400 * 2])
    out = bytearray(480 * 2)
    for _ in range(6):
        sp._callback(out, 480, None, None)
    assert len(blocks) == 6 and all(rate == 24000 for _, rate in blocks)
    assert np.max(np.abs(blocks[2][0])) > 1000  # what was played, not silence
    assert np.max(np.abs(blocks[-1][0])) == 0  # the queue ran dry: silence is handed over too


def test_a_failing_echo_sink_does_not_silence_the_speaker():
    class Sink:
        def render(self, x, rate):
            raise RuntimeError("no")

    sp = _speaker(Sink())
    sp.play(pcm(voiced(0.1) * 30000)[: 2400 * 2])
    out = bytearray(480 * 2)
    sp._callback(out, 480, None, None)
    sp._callback(out, 480, None, None)
    assert np.max(np.abs(np.frombuffer(bytes(out), dtype="<i2"))) > 1000


# --------------------------------------------------------------------------- the echo guard with cancellation


class OnCanceller:
    def __init__(self, active: bool = True, warm: bool = True) -> None:
        self.active = active
        self.warm = warm


def _chunks(x: bytes, ms: int = 40) -> list[bytes]:
    step = RATE * ms // 1000 * 2
    return [x[i : i + step] for i in range(0, len(x) - step + 1, step)]


def _noise(seconds: float, db: float, seed: int) -> np.ndarray:
    return np.random.default_rng(seed).standard_normal(int(seconds * RATE)) * 32768 * 10 ** (db / 20)


def test_guard_uses_cancellation_only_with_speakers_and_an_active_canceller():
    c = OnCanceller()
    assert EchoGuard("speakers", canceller=c).cancelling
    assert not EchoGuard("headphones", canceller=c).cancelling
    assert not EchoGuard("speakers").cancelling
    c.active = False
    assert not EchoGuard("speakers", canceller=c).cancelling
    assert "echo cancellation" in EchoGuard("speakers", canceller=OnCanceller()).describe()


def test_guard_lets_a_normal_voice_through_over_the_residual_with_its_first_words():
    """After cancellation Voxling's voice is near the room's noise: the user at a normal level opens the
    gate, and the chunks held back while it decided go out with the one that opened it."""
    guard = EchoGuard("speakers", canceller=OnCanceller())
    speaker_level = level_from_db(-16.0)
    residual = _chunks(pcm(_noise(4.0, -64.0, 1)))
    for c in residual[:75]:
        assert guard.process(c, True, speaker_level) == bytes(len(c))
    user = _chunks(pcm(voiced(1.0, amp=0.03) * 32768 + _noise(1.0, -64.0, 2)))
    sent = b""
    opened = None
    for k, c in enumerate(user):
        out = guard.process(c, True, speaker_level)
        if guard.heard_user:
            opened = k
        sent += out
    assert opened is not None and opened <= EchoGuard.AEC_OPEN_CHUNKS
    # Everything the user said is in what went out (nothing replaced by silence), plus held-back lead-in.
    voice = b"".join(user)
    assert voice in sent
    assert len(sent) > len(voice)


def test_guard_keeps_voxlings_own_voice_out_when_cancellation_is_poor():
    """Echo only 10 dB below what was played, steady: never mistaken for the user."""
    guard = EchoGuard("speakers", canceller=OnCanceller(warm=False))
    spk = voiced(6.0, amp=0.3) * 32768
    echo = _chunks(pcm(spk * 10 ** (-10 / 20) + _noise(6.0, -62.0, 3)))
    levels = [level_from_db(rms_dbfs(c)) for c in _chunks(pcm(spk))]
    outs = [guard.process(e, True, lv) for e, lv in zip(echo, levels)]
    assert all(o == bytes(len(o)) for o in outs)
    assert not any(guard.heard_user for _ in [0])


def test_guard_goes_back_to_the_old_rules_when_the_canceller_fails():
    c = OnCanceller()
    guard = EchoGuard("speakers", canceller=c)
    level = level_from_db(-16.0)
    quiet = pcm(_noise(0.04, -64.0, 4))
    guard.process(quiet, True, level)
    c.active = False
    assert not guard.cancelling
    out = guard.process(quiet, True, level)
    assert len(out) == len(quiet)  # old rules: same length, nothing held back


# --------------------------------------------------------------------------- the real WebRTC library


@needs_webrtc
def test_real_webrtc_removes_most_of_a_delayed_echo():
    rng = np.random.default_rng(7)
    seconds = 6.0
    ref = voiced(seconds, amp=0.3) * 32768 * (np.sin(np.arange(int(seconds * RATE)) / RATE * 2 * np.pi * 1.3) > -0.3)
    h = np.zeros(800)
    h[0] = 0.4
    h[1:] = rng.standard_normal(799) * 0.02 * np.exp(-np.arange(799) / 200)
    delay = int(0.07 * RATE)
    echo = np.concatenate([np.zeros(delay), np.convolve(ref, h)[: len(ref) - delay]])
    mic = echo + _noise(seconds, -66.0, 8)
    c = EchoCanceller()
    assert c.start()
    out = []
    for i in range(0, len(ref) - 640 + 1, 640):
        for j in range(i, i + 640, 320):  # the speaker's 20 ms blocks come first
            c.render(ref[j : j + 320], RATE)
        out.append(c.process(pcm(mic[i : i + 640])))
    y = np.frombuffer(b"".join(out), dtype="<i2").astype("float64")
    late = slice(int(3.0 * RATE), len(y))
    removed = 10 * math.log10(np.mean(mic[late] ** 2) / max(1e-9, np.mean(y[late] ** 2)))
    assert removed > 20.0, removed
    assert c.active


@needs_webrtc
def test_real_webrtc_keeps_the_users_voice_when_nothing_plays():
    c = EchoCanceller()
    assert c.start()
    voice = voiced(2.0, amp=0.2) * 32768
    out = []
    for i in range(0, len(voice), 640):
        c.render(np.zeros(320), RATE)
        c.render(np.zeros(320), RATE)
        out.append(c.process(pcm(voice[i : i + 640])))
    y = np.frombuffer(b"".join(out), dtype="<i2").astype("float64")
    a, b = int(0.5 * RATE), int(1.9 * RATE)
    level = 10 * math.log10(np.mean(y[a:b] ** 2) / np.mean(voice[a:b] ** 2))
    assert abs(level) < 1.5, level  # same loudness (only below ~100 Hz is filtered)


# --------------------------------------------------------------------------- Silero VAD in numpy


# Silero's published ONNX model (silero_vad_16k_op15.onnx, silero-vad 6.3) on _vad_signal(): the numpy
# port must give the same probabilities.
ONNX_PROBS = [0.10575, 0.03597, 0.02512, 0.01967, 0.02936, 0.04577, 0.02576, 0.0282, 0.02196, 0.0236, 0.02199,
              0.02163, 0.01779, 0.01683, 0.01787, 0.20908, 0.03142, 0.01155, 0.00956, 0.0091, 0.35756, 0.96791,
              0.9629, 0.97033, 0.95996, 0.94719, 0.63195, 0.13519, 0.05925, 0.02995, 0.14804, 0.86767, 0.81759,
              0.78742, 0.80851, 0.76171, 0.73073, 0.00337, 0.00098, 0.00158, 0.00544, 0.42194, 0.51209, 0.35553,
              0.36484, 0.08936, 0.08173, 0.03526, 0.058, 0.04015, 0.03805, 0.02733, 0.01827, 0.01142, 0.01076,
              0.01129, 0.01151, 0.00911, 0.01018, 0.00858, 0.00704, 0.00711]


def _vad_signal() -> np.ndarray:
    t = np.arange(16000 * 2) / 16000
    f0 = 140 + 40 * np.sin(2 * np.pi * 0.7 * t)
    ph = 2 * np.pi * np.cumsum(f0) / 16000
    v = sum(np.sin(k * ph) / k for k in range(1, 12))
    env = (np.sin(2 * np.pi * 3.0 * t) > -0.2) * (t > 0.5) * (t < 1.6)
    rng = np.random.default_rng(5)
    return (0.25 * v * env + 0.003 * rng.standard_normal(len(t))).astype("float32")


def test_numpy_silero_matches_the_onnx_model():
    vad = SileroVad()
    x = _vad_signal()
    got = [vad(x[k * 512 : (k + 1) * 512]) for k in range(len(x) // 512)]
    assert len(got) == len(ONNX_PROBS)
    assert max(abs(a - b) for a, b in zip(got, ONNX_PROBS)) < 1e-4
    vad.reset()
    assert abs(vad(x[:512]) - ONNX_PROBS[0]) < 1e-4  # reset starts over


def test_model_file_ships_with_the_package():
    assert ec.MODEL_PATH.is_file() and 1_000_000 < ec.MODEL_PATH.stat().st_size < 2_000_000


class ScriptedVad:
    def __init__(self, probs: list[float]) -> None:
        self.probs = list(probs)

    def reset(self) -> None:
        pass

    def __call__(self, window) -> float:
        return self.probs.pop(0) if self.probs else 0.0


def _windows(n: int, db: float = -30.0) -> bytes:
    return pcm(_noise(n * 512 / RATE, db, 9))


def test_smart_detector_starts_and_ends_with_two_thresholds():
    probs = [0.1] * 5 + [0.9] * 6 + [0.4] * 10 + [0.1] * 20
    det = SmartDetector(vad=ScriptedVad(probs), start_ms=96, end_ms=550)
    events = []
    data = _windows(len(probs))
    for i in range(0, len(data), 1280):
        e = det.feed(data[i : i + 1280])
        if e:
            events.append(e)
    assert events == ["start", "end"]  # 0.4 is above OFF: no end until it drops below
    assert not det.speaking


def test_smart_detector_ignores_whisper_quiet_sound():
    det = SmartDetector(vad=ScriptedVad([0.99] * 40))
    assert det.feed(_windows(40, db=-70.0)) is None and not det.speaking


def test_smart_detector_tells_a_voice_from_steady_noise():
    det = SmartDetector()
    noise = pcm(_noise(2.0, -40.0, 11))
    assert det.feed(noise) is None and not det.speaking
    voice = pcm(_vad_signal() * 32768)
    events = [det.feed(voice[i : i + 1280]) for i in range(0, len(voice), 1280)]
    assert "start" in events


# --------------------------------------------------------------------------- building the parts


def _settings(**kw) -> Settings:
    s = Settings()
    for k, v in kw.items():
        setattr(s, k, v)
    return s


class FakeSD:
    def __init__(self, name: str) -> None:
        self.name = name

    def query_devices(self, device=None, kind=None):
        if device is None and kind == "output":
            return {"name": self.name, "max_output_channels": 2}
        return [{"name": self.name, "max_output_channels": 2}]


def test_defaults():
    s = Settings()
    assert s.live_echo_cancel is True
    assert s.live_voice_detection == "standard"
    assert CHOICES["live_voice_detection"] == ("standard", "smart")


def test_parts_with_speakers_are_joined_by_one_canceller(monkeypatch):
    monkeypatch.setattr(ec, "_webrtc", FakeApm)
    mic, speaker, guard = make_echo_parts(_settings(live_speaker="speakers"))
    assert isinstance(guard.canceller, EchoCanceller)
    assert mic.processor is guard.canceller and speaker.echo_sink is guard.canceller
    assert guard.cancelling


@pytest.mark.parametrize("kw", [dict(live_speaker="headphones"), dict(live_speaker="speakers", live_echo_cancel=False)])
def test_no_canceller_with_headphones_or_when_turned_off(monkeypatch, kw):
    monkeypatch.setattr(ec, "_webrtc", FakeApm)
    mic, speaker, guard = make_echo_parts(_settings(**kw))
    assert guard.canceller is None and mic.processor is None and speaker.echo_sink is None


def test_headset_found_by_name_turns_cancellation_off(monkeypatch):
    monkeypatch.setattr(ec, "_webrtc", FakeApm)
    _, _, guard = make_echo_parts(_settings(live_speaker="auto"), sd=FakeSD("Headset Earphone (Jabra Evolve2)"))
    assert guard.effective_mode == "headphones" and guard.canceller is None
    _, _, guard = make_echo_parts(_settings(live_speaker="auto"), sd=FakeSD("Speakers (Realtek(R) Audio)"))
    assert guard.effective_mode == "speakers" and guard.canceller is not None


def test_a_canceller_that_cannot_load_leaves_the_old_guard(monkeypatch):
    def broken():
        raise OSError("missing")

    monkeypatch.setattr(ec, "_webrtc", broken)
    mic, speaker, guard = make_echo_parts(_settings(live_speaker="speakers"))
    assert guard.canceller is None and not guard.cancelling and mic.processor is None


def test_detector_follows_the_setting_and_falls_back(monkeypatch):
    assert isinstance(make_detector(_settings()), SpeechDetector)
    assert isinstance(make_detector(_settings(live_voice_detection="smart")), SmartDetector)

    def broken(*a, **k):
        raise FileNotFoundError("model")

    monkeypatch.setattr(ec, "SmartDetector", broken)
    assert isinstance(make_detector(_settings(live_voice_detection="smart"), end_ms=750), SpeechDetector)


def test_own_model_conversation_uses_the_smart_detector_when_chosen(monkeypatch):
    from voxling.brain.live import voice_parts

    made = {}

    class Backend:
        def __init__(self, *a, **kw):
            made.update(kw)

    monkeypatch.setattr(voice_parts, "problem", lambda s, k: ("", ""))
    monkeypatch.setattr("voxling.brain.live.cascade.CascadeBackend", Backend)
    hear = types.SimpleNamespace(engine="windows", model="")
    monkeypatch.setattr(voice_parts, "hear_part", lambda s, k: hear)
    monkeypatch.setattr(voice_parts, "speak_part", lambda s, k: hear)
    for name in ("hear_cost", "speak_cost", "chat_cost", "stays_on_pc", "chat_vendor"):
        monkeypatch.setattr(voice_parts, name, lambda *a, **k: None)
    s = _settings(live_voice_detection="smart", provider="gemini:gemini-3.5-flash")
    voice_parts.make_cascade_backend(s, None, chat=object(), hearing=object(), voice=object(), windows=None)
    assert isinstance(made["detector"], SmartDetector)
    made.clear()
    voice_parts.make_cascade_backend(_settings(provider="gemini:gemini-3.5-flash"), None, chat=object(),
                                     hearing=object(), voice=object(), windows=None)
    assert made["detector"] is None  # the backend makes its standard one
