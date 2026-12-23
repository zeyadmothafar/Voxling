"""Live-mode audio tests. A fake sounddevice stands in: no real device is opened, nothing is played."""
from __future__ import annotations

import math
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from voxling.voice import mic
from voxling.voice import stream as st
from voxling.voice.mic import MicError, level_from_db, rms_dbfs
from voxling.voice.stream import EchoGuard, MicStream, SpeakerError, SpeakerStream, SpeechDetector

# --------------------------------------------------------------------------- signals


def tone(seconds: float, rate: int = 16000, freq: float = 220.0, amp: float = 0.3, channels: int = 1) -> bytes:
    t = np.arange(int(round(seconds * rate))) / rate
    x = (np.sin(2 * math.pi * freq * t) * amp * 32767).astype("<i2")
    return np.repeat(x, channels).tobytes() if channels > 1 else x.tobytes()


def noise(seconds: float, rate: int = 16000, db: float = -60.0, seed: int = 1) -> bytes:
    rng = np.random.default_rng(seed)
    x = rng.standard_normal(int(round(seconds * rate))) * (10 ** (db / 20)) * 32768
    return np.clip(x, -32768, 32767).astype("<i2").tobytes()


def dc(seconds: float, rate: int = 24000, value: int = 10000) -> bytes:
    return np.full(int(round(seconds * rate)), value, dtype="<i2").tobytes()


def speechy(seconds: float, amp: float = 0.2, floor_db: float = -62.0, freq: float = 220.0, seed: int = 3) -> bytes:
    """Bursts of tone with gaps, like syllables."""
    out = b""
    i = 0
    while len(out) < seconds * 32000:
        out += tone(0.18, amp=amp, freq=freq) + noise(0.07, db=floor_db, seed=seed + i)
        i += 1
    return out[: int(seconds * 16000) * 2]


def mix(*parts: bytes) -> bytes:
    n = min(len(p) for p in parts) // 2
    acc = sum(np.frombuffer(p[: n * 2], dtype="<i2").astype("int32") for p in parts)
    return np.clip(acc, -32768, 32767).astype("<i2").tobytes()


def chunks(pcm: bytes, ms: int = 40, rate: int = 16000) -> list[bytes]:
    step = rate * ms // 1000 * 2
    return [pcm[i : i + step] for i in range(0, len(pcm) - step + 1, step)]


def peak_hz(x: np.ndarray, rate: int) -> float:
    x = x.astype(float)
    spectrum = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    return float(np.argmax(spectrum) * rate / len(x))


# --------------------------------------------------------------------------- fake sounddevice


class FakeStream:
    def __init__(self, owner: "FakeSD", kind: str, **kw):
        self.owner = owner
        self.kind = kind
        self.kw = kw
        self.callback = kw["callback"]
        self.active = False
        self.closed = False
        self.latency = 0.03

    def start(self):
        self.active = True

    def stop(self):
        self.active = False

    def abort(self):
        self.active = False

    def close(self):
        self.closed = True
        self.active = False

    # input
    def feed(self, pcm: bytes, block: int | None = None) -> None:
        """Deliver audio as PortAudio would: one callback per block of ``block`` frames."""
        frame = 2 * self.kw["channels"]
        step = (block or self.kw["blocksize"]) * frame
        for i in range(0, len(pcm), step):
            data = pcm[i : i + step]
            self.callback(data, len(data) // frame, None, None)

    # output
    def pull(self, frames: int | None = None) -> np.ndarray:
        frames = frames or self.kw["blocksize"]
        buf = bytearray(frames * 2 * self.kw["channels"])
        self.callback(memoryview(buf), frames, None, None)
        return np.frombuffer(bytes(buf), dtype="<i2")


class FakeSD:
    """Just enough of sounddevice for the live streams."""

    class PortAudioError(Exception):
        pass

    def __init__(
        self,
        *,
        accept_in=None,
        accept_out=None,
        native_in=48000,
        native_out=48000,
        max_in=2,
        max_out=2,
        has_input=True,
        has_output=True,
        out_name="Speakers (Realtek(R) Audio)",
    ):
        self.accept_in = accept_in or (lambda rate, ch: True)
        self.accept_out = accept_out or (lambda rate, ch: True)
        self.native_in, self.native_out = native_in, native_out
        self.max_in, self.max_out = max_in, max_out
        self.has_input, self.has_output = has_input, has_output
        self.out_name = out_name
        self.streams: list[FakeStream] = []
        self.attempts: list[tuple[str, int, int]] = []

    def RawInputStream(self, **kw):
        if not self.has_input:
            raise self.PortAudioError("Error querying device -1")
        self.attempts.append(("in", kw["samplerate"], kw["channels"]))
        if not self.accept_in(kw["samplerate"], kw["channels"]):
            raise self.PortAudioError("Invalid sample rate [PaErrorCode -9997]")
        s = FakeStream(self, "in", **kw)
        self.streams.append(s)
        return s

    def RawOutputStream(self, **kw):
        if not self.has_output:
            raise self.PortAudioError("Error querying device -1")
        self.attempts.append(("out", kw["samplerate"], kw["channels"]))
        if not self.accept_out(kw["samplerate"], kw["channels"]):
            raise self.PortAudioError("Invalid sample rate [PaErrorCode -9997]")
        s = FakeStream(self, "out", **kw)
        self.streams.append(s)
        return s

    def query_devices(self, device=None, kind=None):
        if kind is None and device is None:
            return [{"name": self.out_name, "max_input_channels": 0, "max_output_channels": self.max_out}]
        if kind == "input":
            if not self.has_input:
                raise self.PortAudioError("Error querying device -1")
            return {"name": "Fake microphone", "max_input_channels": self.max_in, "max_output_channels": 0,
                    "default_samplerate": float(self.native_in)}
        if not self.has_output:
            raise self.PortAudioError("Error querying device -1")
        return {"name": self.out_name, "max_input_channels": 0, "max_output_channels": self.max_out,
                "default_samplerate": float(self.native_out)}

    def check_input_settings(self, device=None, channels=None, dtype=None, samplerate=None):
        if not self.accept_in(samplerate, channels):
            raise self.PortAudioError("Invalid sample rate")

    def check_output_settings(self, device=None, channels=None, dtype=None, samplerate=None):
        if not self.accept_out(samplerate, channels):
            raise self.PortAudioError("Invalid sample rate")


def make_mic(sd: FakeSD, **kw) -> MicStream:
    kw.setdefault("watch_s", 0)
    return MicStream(sd=sd, **kw)


@pytest.fixture(autouse=True)
def no_open_streams_left():
    before = mic._pa_open
    yield
    assert mic._pa_open == before


# --------------------------------------------------------------------------- MicStream


def test_mic_has_the_protocol_surface():
    m = make_mic(FakeSD())
    assert callable(m.start) and callable(m.stop) and m.running is False


@pytest.mark.parametrize(
    "accept,native,channels",
    [
        (lambda r, c: True, 48000, 1),  # 16 kHz mono offered directly
        (lambda r, c: r == 44100 and c == 1, 44100, 1),
        (lambda r, c: r == 48000 and c == 1, 48000, 1),
        (lambda r, c: r == 48000 and c == 2, 48000, 2),
        (lambda r, c: r == 44100 and c == 2, 44100, 2),
    ],
)
def test_mic_chunks_are_exact_at_16k_whatever_the_device(accept, native, channels):
    sd = FakeSD(accept_in=accept, native_in=native)
    got: list[bytes] = []
    m = make_mic(sd)
    m.start(got.append)
    s = sd.streams[0]
    dev_rate, dev_ch = m.device_format
    assert (s.kw["samplerate"], s.kw["channels"]) == (dev_rate, dev_ch)
    assert dev_ch == channels and dev_rate == (16000 if native == 48000 and channels == 1 and accept(16000, 1) else native)
    seconds = 2.0
    audio = tone(seconds, rate=dev_rate, freq=440.0, channels=dev_ch)
    # Uneven block sizes, as some drivers deliver, to exercise the carried remainder.
    rng = np.random.default_rng(7)
    frame = 2 * dev_ch
    i = 0
    while i < len(audio):
        n = int(rng.integers(64, 3000)) * frame
        s.callback(audio[i : i + n], len(audio[i : i + n]) // frame, None, None)
        i += n
    m.stop()
    assert got and all(len(c) == 640 * 2 for c in got)
    total = sum(len(c) for c in got) // 2
    assert 16000 * seconds - 640 - 40 <= total <= 16000 * seconds
    x = np.frombuffer(b"".join(got), dtype="<i2").astype(float)
    assert abs(peak_hz(x, 16000) - 440.0) < 3.0
    # Nothing lost or repeated at callback boundaries: a skipped or doubled sample in a smooth
    # sine shows up as a jump in the second difference (normal here: about 0.024 * amplitude).
    body = x[200:]
    assert np.max(np.abs(np.diff(body, 2))) < 0.05 * 0.3 * 32767


@pytest.mark.parametrize("src,dst", [(48000, 16000), (44100, 16000), (16000, 16000 * 3), (24000, 48000), (22050, 24000)])
def test_streaming_resampler_matches_one_pass(src, dst):
    rng = np.random.default_rng(5)
    x = rng.standard_normal(src).astype("float32") * 1000
    whole = st._Resampler(src, dst).push(x)
    r = st._Resampler(src, dst)
    parts, i = [], 0
    while i < len(x):
        n = int(rng.integers(1, 700))
        parts.append(r.push(x[i : i + n]))
        i += n
    pieces = np.concatenate(parts)
    # Up to one input sample is held back until the next one arrives (it is needed to interpolate).
    assert len(pieces) == len(whole) and 0 <= dst - len(whole) <= dst // src + 2
    assert np.max(np.abs(pieces - whole)) < 0.05


def test_mic_16k_path_is_bit_exact_across_callbacks():
    sd = FakeSD()
    got: list[bytes] = []
    m = make_mic(sd)
    m.start(got.append)
    audio = noise(1.5, db=-20, seed=9)
    rng = np.random.default_rng(1)
    i = 0
    while i < len(audio):
        n = int(rng.integers(1, 1500)) * 2
        sd.streams[0].callback(audio[i : i + n], n // 2, None, None)
        i += n
    m.stop()
    out = b"".join(got)
    assert len(out) == len(audio) // 1280 * 1280
    assert out == audio[: len(out)]


def test_mic_other_chunk_size():
    sd = FakeSD()
    got: list[bytes] = []
    m = make_mic(sd, chunk_ms=20)
    m.start(got.append)
    sd.streams[0].feed(tone(0.5))
    m.stop()
    assert len(got) == 25 and all(len(c) == 640 for c in got)


def test_mic_level_comes_about_twenty_times_a_second():
    sd = FakeSD(accept_in=lambda r, c: r == 48000, native_in=48000)
    levels: list[float] = []
    m = make_mic(sd)
    m.start(lambda c: None, levels.append)
    sd.streams[0].feed(tone(2.0, rate=48000, amp=0.05))
    m.stop()
    assert 38 <= len(levels) <= 40
    assert all(0.0 <= v <= 1.0 for v in levels)
    assert 0.3 <= levels[-1] <= 0.8


def test_mic_failing_callbacks_do_not_stop_capture():
    sd = FakeSD()
    seen = []

    def boom(c):
        seen.append(c)
        raise RuntimeError("consumer went away")

    m = make_mic(sd)
    m.start(boom, lambda v: 1 / 0)
    sd.streams[0].feed(tone(0.4))
    m.stop()
    assert len(seen) == 10


def test_mic_stop_from_another_thread_and_twice():
    sd = FakeSD()
    got: list[bytes] = []
    m = make_mic(sd)
    m.start(got.append)
    s = sd.streams[0]
    s.feed(tone(0.2))
    t = threading.Thread(target=m.stop)
    t.start()
    t.join(2)
    assert not t.is_alive()
    assert s.closed and not m.running
    n = len(got)
    s.feed(tone(0.2))  # a late callback after stop delivers nothing
    assert len(got) == n == 5
    m.stop()  # idempotent
    assert len(sd.streams) == 1


def test_mic_stop_from_inside_on_chunk():
    sd = FakeSD()
    got: list[bytes] = []
    m = make_mic(sd)

    def on_chunk(c):
        got.append(c)
        if len(got) == 2:
            m.stop()

    m.start(on_chunk)
    s = sd.streams[0]
    s.callback(tone(0.4), 6400, None, None)  # ten chunks in one block
    assert len(got) == 2 and not m.running
    deadline = time.monotonic() + 2
    while not s.closed and time.monotonic() < deadline:
        time.sleep(0.005)
    assert s.closed


def test_mic_start_twice_keeps_one_stream_and_updates_callbacks():
    sd = FakeSD()
    a: list[bytes] = []
    b: list[bytes] = []
    m = make_mic(sd)
    m.start(a.append)
    m.start(b.append)
    sd.streams[0].feed(tone(0.08))
    m.stop()
    assert len(sd.streams) == 1 and not a and len(b) == 2


def test_mic_open_errors_are_plain_sentences():
    with pytest.raises(MicError) as err:
        make_mic(FakeSD(has_input=False)).start(lambda c: None)
    assert "No microphone" in str(err.value)
    m = make_mic(FakeSD(accept_in=lambda r, c: False))
    with pytest.raises(MicError) as err:
        m.start(lambda c: None)
    assert "Privacy" in str(err.value) and not m.running


def test_mic_reopens_the_new_default_device_after_loss():
    sd = FakeSD()
    got: list[bytes] = []
    errors: list[str] = []
    m = make_mic(sd, on_error=errors.append)
    m.start(got.append)
    first = sd.streams[0]
    first.feed(tone(0.2))
    assert m._check() is True and len(sd.streams) == 1  # healthy: nothing happens
    first.active = False  # headset unplugged
    assert m._check() is True
    assert first.closed and len(sd.streams) == 2 and m.running and not errors
    sd.streams[1].feed(tone(0.2))
    assert len(got) == 10
    m.stop()


def test_mic_stalled_stream_counts_as_lost():
    sd = FakeSD()
    m = make_mic(sd, stall_s=1.0)
    m.start(lambda c: None)
    assert m._check(now=time.monotonic() + 5) is True  # no audio for 5 s: reopened
    assert len(sd.streams) == 2
    m.stop()


def test_mic_reports_when_it_cannot_reopen():
    sd = FakeSD()
    errors: list[str] = []
    m = make_mic(sd, on_error=errors.append)
    m.start(lambda c: None)
    sd.streams[0].active = False
    sd.has_input = False  # no microphone left at all
    assert m._check() is False
    assert not m.running and len(errors) == 1 and "unplugged" in errors[0]
    m.stop()


def test_mic_gives_up_when_the_reopened_device_stays_silent():
    sd = FakeSD()
    errors: list[str] = []
    m = make_mic(sd, on_error=errors.append, stall_s=1.0)
    m.start(lambda c: None)
    sd.streams[0].active = False
    assert m._check() is True
    assert m._check(now=time.monotonic() + 5) is False  # second loss, nothing ever arrived
    assert errors and not m.running and len(sd.streams) == 2


def test_mic_watchdog_thread_reports_loss():
    sd = FakeSD()
    done = threading.Event()
    errors: list[str] = []

    def on_error(msg):
        errors.append(msg)
        done.set()

    m = MicStream(sd=sd, on_error=on_error, watch_s=0.01, stall_s=0.05)
    m.start(lambda c: None)
    sd.has_input = False
    sd.streams[0].active = False
    assert done.wait(2.0)
    assert errors == [st.MIC_LOST_LIVE] and not m.running
    m.stop()


# --------------------------------------------------------------------------- SpeakerStream


def make_speaker(sd: FakeSD, **kw) -> tuple[SpeakerStream, FakeStream]:
    sp = SpeakerStream(sd=sd, **kw)
    sp.start()
    return sp, sd.streams[-1]


def test_speaker_play_queues_and_drains_in_order():
    sd = FakeSD()
    sp, s = make_speaker(sd)
    assert s.kw["samplerate"] == 24000 and s.kw["channels"] == 1 and s.kw["blocksize"] == 480
    ramp = (np.arange(24000) % 2000 * 10 - 10000).astype("<i2")
    sp.play(ramp[:12000].tobytes())
    sp.play(ramp[12000:].tobytes())
    assert abs(sp.pending_ms() - 1000.0) < 0.01
    out = np.concatenate([s.pull() for _ in range(50)])
    assert sp.pending_ms() == 0
    fade = 24000 * SpeakerStream.FADE_IN_MS // 1000
    tail = 24000 * SpeakerStream.TAIL_FADE_MS // 1000
    assert np.array_equal(out[fade : 24000 - tail], ramp[fade : 24000 - tail])
    assert abs(int(out[0])) < 200  # faded in from silence
    sp.stop()


def test_speaker_underrun_is_silence_without_clicks():
    sd = FakeSD()
    sp, s = make_speaker(sd)
    sp.play(dc(0.03))  # 30 ms, the device asks for 20 ms at a time
    a, b, c = s.pull(), s.pull(), s.pull()
    assert np.all(a[200:] == 10000)
    assert np.all(b[240:] == 0) and np.all(c == 0)
    sp.play(dc(0.1))  # the next piece fades in again
    d = s.pull()
    out = np.concatenate([a, b, c, d]).astype(int)
    assert np.max(np.abs(np.diff(out))) <= 150
    assert abs(int(d[0])) < 200 and d[-1] == 10000
    sp.stop()


def test_speaker_flush_fades_and_is_silent_within_one_callback():
    sd = FakeSD()
    sp, s = make_speaker(sd)
    sp.play(dc(1.0))
    before = [s.pull(), s.pull()]
    assert before[1][0] == 10000
    sp.flush()
    assert sp.pending_ms() <= SpeakerStream.FADE_OUT_MS + 0.01
    after = s.pull()
    fade = 24000 * SpeakerStream.FADE_OUT_MS // 1000
    assert np.all(after[fade:] == 0) and after[0] > 9000
    assert np.all(s.pull() == 0)
    out = np.concatenate(before + [after]).astype(int)
    assert np.max(np.abs(np.diff(out))) <= 150  # a full-scale step would be 10000
    assert sp.pending_ms() == 0
    # Audio queued after a flush plays, fading in.
    sp.play(dc(0.1))
    nxt = s.pull()
    assert abs(int(nxt[0])) < 200 and nxt[-1] == 10000
    sp.stop()


def test_speaker_flush_while_silent_drops_everything():
    sd = FakeSD()
    sp, s = make_speaker(sd)
    sp.play(dc(0.5))
    sp.flush()  # nothing has been heard yet: no fade needed
    assert sp.pending_ms() == 0 and np.all(s.pull() == 0)
    sp.stop()


def _paused_while_playing(sd, seconds=1.0):
    """A speaker 200 ms into a tone, then paused for 200 ms: (speaker, stream, the tone, what came out)."""
    sp, s = make_speaker(sd)
    pcm = tone(seconds, rate=24000, amp=0.3)
    sp.play(pcm)
    out = [s.pull() for _ in range(10)]
    assert sp.hold() and sp.held
    out += [s.pull() for _ in range(10)]
    return sp, s, np.frombuffer(pcm, dtype="<i2").astype(int), out


def test_a_paused_voice_goes_on_from_the_same_sample_with_nothing_lost_or_heard_twice():
    sd = FakeSD()
    sp, s, whole, out = _paused_while_playing(sd)
    assert np.all(np.concatenate(out[11:]) == 0), "silent within one callback, and until it goes on"
    assert sp.pending_ms() == pytest.approx(800, abs=0.1), "what is held back is still to be heard"
    sp.resume()
    assert not sp.held
    rest = np.concatenate([s.pull() for _ in range(40)]).astype(int)
    said = np.concatenate(out[:10]).astype(int)
    faded = out[10].astype(int)
    n, k = len(said), 24000 * SpeakerStream.HOLD_FADE_MS // 1000
    assert np.array_equal(said[200:], whole[200:n])
    tail = 24000 * SpeakerStream.TAIL_FADE_MS // 1000
    assert np.array_equal(rest[k:-tail], whole[n + k : -tail]), "the same sample after the pause as without it"
    # The 20 ms around the pause fade out and in again: together they are the voice once.
    assert np.max(np.abs(faded[:k] + rest[:k] - whole[n : n + k])) < 0.01 * 0.3 * 32767
    assert len(said) + len(rest) == len(whole) and sp.pending_ms() == 0
    sp.stop()


def test_a_paused_voice_is_not_playing_and_the_echo_canceller_hears_silence():
    sd = FakeSD()
    now = [100.0]
    heard: list[np.ndarray] = []
    sp, s = make_speaker(sd, echo_sink=SimpleNamespace(render=lambda x, rate: heard.append(np.array(x))))
    sp._clock = lambda: now[0]
    sp.play(tone(1.0, rate=24000, amp=0.3))
    s.pull()
    assert sp.playing
    sp.hold()
    for _ in range(12):
        s.pull()
        now[0] += 0.02
    assert not sp.playing and sp.level() == 0.0 and sp.pending_ms() > 900
    assert np.max(np.abs(heard[-1])) == 0.0
    sp.play(tone(0.5, rate=24000, amp=0.3))  # the rest of the answer arrives meanwhile: it waits too
    assert sp.held and np.all(s.pull() == 0) and sp.pending_ms() > 1400
    sp.stop()


def test_what_is_paused_is_dropped_when_the_user_was_speaking():
    sd = FakeSD()
    sp, s, _whole, _out = _paused_while_playing(sd)
    sp.flush()
    assert not sp.held and sp.pending_ms() == 0 and np.all(s.pull() == 0)
    sp.play(dc(0.1))  # the next answer is not held back
    assert s.pull()[-1] == 10000
    sp.stop()


def test_a_pause_with_nothing_to_play_is_refused_and_a_forgotten_one_ends_by_itself():
    sd = FakeSD()
    now = [100.0]
    sp, s = make_speaker(sd)
    sp._clock = lambda: now[0]
    assert sp.hold() is False and not sp.held
    sp.play(tone(1.0, rate=24000, amp=0.3))
    s.pull()
    assert sp.hold() is True and sp.hold() is True
    now[0] += SpeakerStream.HOLD_MAX_S - 0.1
    s.pull()
    assert np.all(s.pull() == 0)
    now[0] += 0.2  # the microphone went away: nobody will say that it was a cough
    assert np.any(s.pull() != 0) and not sp.held
    sp.stop()


def test_a_pause_asked_for_again_goes_on_as_long_as_it_is_needed():
    sd = FakeSD()
    now = [100.0]
    sp, s = make_speaker(sd)
    sp._clock = lambda: now[0]
    sp.play(tone(1.0, rate=24000, amp=0.3))
    s.pull()
    for _ in range(4):  # the user speaks for a while, and nothing is written down before the end
        assert sp.hold() is True
        now[0] += SpeakerStream.HOLD_MAX_S - 0.5
        s.pull()
        assert sp.held and np.all(s.pull() == 0)
    sp.resume()
    assert np.any(s.pull() != 0)
    sp.stop()


@pytest.mark.parametrize("accept", [lambda r, c: True, lambda r, c: r == 48000])
def test_the_end_of_the_queue_can_be_dropped_at_a_place_in_the_voice(accept):
    sd = FakeSD(accept_out=accept)
    sp, s = make_speaker(sd)
    sp.play(tone(2.0, rate=24000, amp=0.3))
    for _ in range(25):
        s.pull()  # half a second is heard
    assert sp.hold() is True
    s.pull()
    sp.keep(1.2)
    assert sp.held and sp.pending_ms() == pytest.approx(700, abs=2) and sp.voice_position()[1] == pytest.approx(1.2, abs=0.002)
    sp.keep(5.0)
    assert sp.pending_ms() == pytest.approx(700, abs=2), "there is nothing after it"
    sp.resume()
    out = np.concatenate([s.pull() for _ in range(40)]).astype("float64")
    last = int(np.flatnonzero(np.abs(out) > 20)[-1])
    rate = s.kw["samplerate"] * s.kw["channels"]
    assert last / rate == pytest.approx(0.7, abs=0.01) and np.abs(out[last - rate // 500 : last]).max() < 3000, "it fades out"
    sp.keep(0.1)
    assert sp.pending_ms() == 0, "a place that was heard already: nothing is left"
    sp.play(tone(0.5, rate=24000, amp=0.3))
    assert np.any(s.pull() != 0)
    sp.stop()


def test_speaker_playing_and_level_follow_what_comes_out():
    sd = FakeSD()
    sp, s = make_speaker(sd)
    now = [100.0]
    sp._clock = lambda: now[0]
    assert not sp.playing and sp.level() == 0.0
    sp.play(tone(0.1, rate=24000, amp=0.3))
    assert not sp.playing  # queued, but nothing has come out yet
    s.pull()
    assert sp.playing and 0.6 < sp.level() <= 1.0
    for _ in range(5):
        s.pull()  # drains, then silence
    now[0] += 0.02 + s.latency - 0.001
    assert sp.playing  # still in the output latency
    now[0] += 0.01
    assert not sp.playing and sp.level() == 0.0
    sp.stop()
    assert not sp.playing


def test_speaker_echo_reference_keeps_recent_loud_playback_after_the_meter_falls():
    sp, stream = make_speaker(FakeSD())
    now = [100.0]
    sp._clock = lambda: now[0]
    sp.play(tone(0.020, rate=24000, amp=0.9) + bytes(960))
    stream.pull()
    playing, loud = sp.echo_reference()
    assert playing and loud > 1.0  # the visual meter clips at 1.0
    now[0] += 0.020
    stream.pull()
    assert sp.level() < loud
    now[0] += stream.latency
    assert not sp.playing
    assert sp.echo_reference() == (True, loud)
    now[0] += sp.ECHO_REFERENCE_S
    assert sp.echo_reference() == (False, 0.0)
    sp.stop()


def test_speaker_queue_is_capped():
    sd = FakeSD()
    sp, s = make_speaker(sd, max_seconds=1.0)
    for _ in range(4):
        sp.play(tone(1.0, rate=24000))
    assert sp.pending_ms() == 1000.0
    sp.stop()
    assert sp.pending_ms() == 0


def test_the_voice_position_follows_what_has_really_played():
    sd = FakeSD()
    sp, s = make_speaker(sd)
    now = [100.0]
    sp._clock = lambda: now[0]
    sp._latency = 0.05

    def pull() -> None:  # the device takes the next 20 ms, 20 ms later
        s.pull()
        now[0] += 0.02

    assert sp.voice_position() == (0.0, 0.0)
    sp.play(dc(0.2))
    assert sp.voice_position() == (0.0, pytest.approx(0.2)), "queued, not heard"
    now[0] += 5.0
    assert sp.voice_position()[0] == 0.0, "the clock alone moves nothing"
    pull()
    pull()
    pull()
    heard, end = sp.voice_position()
    assert heard == pytest.approx(0.01, abs=0.001) and end == pytest.approx(0.2), "60 ms given out, 50 of them on their way"
    for _ in range(20):
        pull()
    assert sp.voice_position() == (pytest.approx(0.2), pytest.approx(0.2)), "it stands still when nothing is queued"
    sp.play(dc(1.0))
    pull()
    heard, end = sp.voice_position()
    assert end == pytest.approx(1.2) and heard < 0.21, "a pause is not counted"
    sp.stop()


def test_the_voice_position_forgets_what_a_flush_dropped():
    sd = FakeSD()
    sp, s = make_speaker(sd)
    sp.play(dc(1.0))
    s.pull()
    before = sp.voice_position()[1]
    sp.flush()
    end = sp.voice_position()[1]
    assert before == pytest.approx(1.0) and end <= 0.02 + SpeakerStream.FADE_OUT_MS / 1000 + 0.001
    s.pull()
    s.pull()
    sp.play(dc(0.5))
    assert sp.voice_position()[1] == pytest.approx(end + 0.5, abs=0.001), "what comes next goes on from there"
    sp.stop()


def test_speaker_resamples_for_a_48k_stereo_device():
    sd = FakeSD(accept_out=lambda r, c: r == 48000 and c == 2, native_out=48000, max_out=2)
    sp, s = make_speaker(sd)
    assert sp.device_format == (48000, 2) and s.kw["blocksize"] == 960
    for piece in chunks(tone(1.0, rate=24000, freq=440.0), ms=40, rate=24000):
        sp.play(piece)
    assert abs(sp.pending_ms() - 1000.0) < 1.0
    out = np.concatenate([s.pull() for _ in range(50)]).reshape(-1, 2)
    assert np.array_equal(out[:, 0], out[:, 1])
    left = out[:, 0].astype(float)
    assert abs(peak_hz(left, 48000) - 440.0) < 3.0
    body = left[500:47000]
    assert np.max(np.abs(np.diff(body, 2))) < 0.02 * 0.3 * 32767  # smooth across play() pieces
    sp.stop()


def test_speaker_stop_is_idempotent_and_closes():
    sd = FakeSD()
    sp, s = make_speaker(sd)
    sp.play(tone(0.5, rate=24000))
    sp.stop()
    sp.stop()
    assert s.closed and sp.pending_ms() == 0
    sp.start()  # can start again
    assert len(sd.streams) == 2
    sp.stop()


def test_speaker_errors_are_plain_sentences():
    with pytest.raises(SpeakerError) as err:
        SpeakerStream(sd=FakeSD(has_output=False)).start()
    assert "No speakers" in str(err.value)
    with pytest.raises(MicError) as err:  # one except catches both
        SpeakerStream(sd=FakeSD(accept_out=lambda r, c: False)).start()
    assert "play sound" in str(err.value)


# --------------------------------------------------------------------------- SpeechDetector


def run_detector(det: SpeechDetector, pcm: bytes) -> list[tuple[str, float]]:
    events = []
    for i, c in enumerate(chunks(pcm)):
        ev = det.feed(c)
        if ev:
            events.append((ev, (i + 1) * 0.04))
    return events


def test_detector_finds_speech_like_bursts():
    det = SpeechDetector()
    events = run_detector(det, noise(1.0) + speechy(1.5) + noise(1.5, seed=2))
    assert [e for e, _ in events] == ["start", "end"]
    assert 1.0 < events[0][1] <= 1.3
    assert 2.5 + 0.4 <= events[1][1] <= 2.5 + 0.8
    assert not det.speaking


def test_detector_ignores_steady_noise_even_loud():
    for db in (-60.0, -45.0, -30.0):
        det = SpeechDetector()
        assert run_detector(det, noise(5.0, db=db)) == []


def test_detector_follows_a_rising_noise_floor():
    rate = 16000
    n = 5 * rate
    rng = np.random.default_rng(4)
    gain_db = np.linspace(-65.0, -38.0, n)
    x = rng.standard_normal(n) * 10 ** (gain_db / 20) * 32768
    pcm = np.clip(x, -32768, 32767).astype("<i2").tobytes()
    det = SpeechDetector()
    assert run_detector(det, pcm) == []
    # ... and still hears speech over the louder room afterwards.
    events = run_detector(det, noise(0.5, db=-38) + speechy(1.0, amp=0.25, floor_db=-38))
    assert events and events[0][0] == "start"


def test_detector_settles_after_a_fan_switches_on():
    det = SpeechDetector()
    events = run_detector(det, noise(1.0, db=-65) + noise(4.0, db=-38, seed=5))
    assert [e for e, _ in events] in ([], ["start", "end"])
    assert not det.speaking


def test_detector_ignores_short_clicks():
    base = bytearray(noise(3.0, db=-62))
    click = tone(0.01, freq=3000.0, amp=0.9)
    for t in np.arange(0.5, 2.9, 0.3):
        i = int(t * 16000) * 2
        base[i : i + len(click)] = click
    assert run_detector(SpeechDetector(), bytes(base)) == []


def test_detector_hears_a_quiet_speaker_in_a_quiet_room():
    det = SpeechDetector()
    events = run_detector(det, noise(1.0, db=-72) + speechy(1.2, amp=0.008, floor_db=-72))
    assert events and events[0][0] == "start"


def test_detector_does_not_flutter_in_word_gaps():
    det = SpeechDetector()
    pcm = noise(1.0) + speechy(1.0) + noise(0.3, seed=8) + speechy(1.0) + noise(1.5, seed=9)
    assert [e for e, _ in run_detector(det, pcm)] == ["start", "end"]


def test_detector_accepts_odd_sized_pieces():
    det = SpeechDetector()
    pcm = noise(1.0) + speechy(1.0)
    events = [det.feed(pcm[i : i + 333 * 2]) for i in range(0, len(pcm), 333 * 2)]
    assert "start" in events and det.speaking


# --------------------------------------------------------------------------- EchoGuard


def conversation(seconds: float, *, coupling_db: float = -18.0, delay_chunks: int = 2, seed: int = 11):
    """Speaker chunks (16 kHz for simplicity) and the echo the microphone hears of them."""
    spk = speechy(seconds, amp=0.3, floor_db=-90, seed=seed)
    spk_chunks = chunks(spk)
    g = 10 ** (coupling_db / 20)
    echo = []
    room = chunks(noise(seconds, db=-62, seed=seed + 100))
    for i in range(len(spk_chunks)):
        src = spk_chunks[i - delay_chunks] if i >= delay_chunks else bytes(1280)
        e = (np.frombuffer(src, dtype="<i2") * g).astype("<i2").tobytes()
        echo.append(mix(e, room[i]))
    levels = [level_from_db(rms_dbfs(c)) for c in spk_chunks]
    return spk_chunks, echo, levels


def test_echo_alone_never_opens_the_gate():
    guard = EchoGuard("speakers")
    _, echo, levels = conversation(8.0)
    outs = [guard.process(m, True, lv) for m, lv in zip(echo, levels)]
    assert all(o == bytes(len(o)) for o in outs)
    assert not guard.open
    assert -24.0 < guard.coupling_db < -8.0  # it learned how loud the echo is


def test_quiet_mic_during_playback_does_not_make_the_next_echo_sound_like_speech():
    guard = EchoGuard("speakers")
    speaker = tone(0.040, amp=0.3)
    level = level_from_db(rms_dbfs(speaker))
    echo = tone(0.040, amp=0.05)
    silence = bytes(len(echo))
    for pcm in [echo] * 25 + [silence] * 20 + [echo] * 5:
        assert guard.process(pcm, True, level) == silence
    assert -18.0 < guard.coupling_db < -12.0


@pytest.mark.parametrize("coupling", [-25.0, -12.0])
def test_loud_speech_over_echo_opens_fast_and_stays_open_to_the_end(coupling):
    guard = EchoGuard("speakers")
    _, echo, levels = conversation(7.0, coupling_db=coupling)
    learn = 75  # 3 s of echo alone first
    for m, lv in zip(echo[:learn], levels[:learn]):
        guard.process(m, True, lv)
    user = chunks(speechy(1.6, amp=0.3, freq=330.0, floor_db=-90, seed=40))
    opened_at = None
    states = []
    for k, u in enumerate(user):
        i = learn + k
        out = guard.process(mix(echo[i], u), True, levels[i])
        states.append(guard.open)
        if guard.open and opened_at is None:
            opened_at = k
            assert out != bytes(len(out))  # the chunk itself is let through
    assert opened_at is not None and opened_at <= 4
    assert all(states[opened_at:])  # syllable gaps do not close it
    # The user stops; Voxling keeps talking: the gate closes again within about half a second.
    after = []
    for i in range(learn + len(user), learn + len(user) + 25):
        out = guard.process(echo[i], True, levels[i])
        after.append(out == bytes(len(out)))
    assert after[-1] and sum(after) >= 25 - 15


def test_echo_tail_after_playback_stops():
    guard = EchoGuard("speakers")
    _, echo, levels = conversation(3.0)
    for m, lv in zip(echo, levels):
        guard.process(m, True, lv)
    # Reverb dying away, then a quiet room, with the speaker silent.
    reverb = [mix((np.frombuffer(tone(0.04, amp=0.05), dtype="<i2") * 0.5**k).astype("<i2").tobytes(),
                  noise(0.04, db=-62, seed=k)) for k in range(4)]
    room = chunks(noise(0.6, db=-62, seed=77))
    outs = [guard.process(c, False, 0.0) for c in reverb + room]
    opens = [o != bytes(len(o)) for o in outs]
    assert not any(opens[:6])  # 240 ms of tail: guarded
    assert all(opens[7:])
    assert guard.open


def test_speakers_mode_passes_audio_when_nothing_plays():
    guard = EchoGuard("speakers")
    pcm = speechy(0.4)
    for c in chunks(pcm):
        assert guard.process(c, False, 0.0) == c
    assert guard.open


def test_headphones_mode_always_passes():
    guard = EchoGuard("headphones")
    _, echo, levels = conversation(2.0)
    for m, lv in zip(echo, levels):
        assert guard.process(m, True, lv) == m
    assert guard.open and guard.effective_mode == "headphones"


@pytest.mark.parametrize(
    "name,mode",
    [
        ("Headphones (Realtek(R) Audio)", "headphones"),
        ("Headset Earphone (Jabra Evolve2)", "headphones"),
        ("Galaxy Buds2 Pro", "headphones"),
        ("AirPods Pro Hands-Free AG Audio", "headphones"),
        ("Speakers (Realtek(R) Audio)", "speakers"),
        ("LG HDR 4K (NVIDIA High Definition Audio)", "speakers"),
        ("", "speakers"),
    ],
)
def test_auto_mode_reads_the_device_name(name, mode):
    guard = EchoGuard("auto", output_name=name)
    assert guard.effective_mode == mode
    sentence = guard.describe()
    assert sentence.endswith(".")
    assert ("speak up" in sentence) == (mode == "speakers")


def test_auto_mode_asks_the_default_output():
    sd = FakeSD(out_name="Headset (WH-1000XM4 Hands-Free)")
    guard = EchoGuard(sd=sd)
    assert guard.effective_mode == "headphones" and guard.output_name.startswith("Headset")
    sd.out_name = "Speakers (USB Audio)"
    guard.refresh()
    assert guard.effective_mode == "speakers"
    assert sd.streams == []


def test_explicit_modes_describe_themselves():
    assert "Using speakers" in EchoGuard("speakers").describe()
    assert "Using headphones" in EchoGuard("headphones").describe()
    with pytest.raises(ValueError):
        EchoGuard("loud")


@pytest.mark.parametrize("mode", ["headphones", "speakers"])
def test_echo_guard_output_length_always_matches(mode):
    guard = EchoGuard(mode)
    rng = np.random.default_rng(2)
    for k in range(60):
        n = int(rng.integers(0, 2000))
        pcm = rng.integers(-20000, 20000, n, dtype=np.int16).astype("<i2").tobytes()
        if k % 7 == 0:
            pcm += b"\x01"  # an odd byte count
        out = guard.process(pcm, bool(k % 3), float(rng.random()))
        assert len(out) == len(pcm)


# --------------------------------------------------------------------------- device queries


def test_output_device_name():
    assert st.output_device_name(FakeSD(out_name="Speakers (USB)")) == "Speakers (USB)"
    assert st.output_device_name(FakeSD(has_output=False)) == ""
    assert st.output_device_name(FakeSD(max_out=0)) == ""


def test_stream_status_opens_nothing():
    sd = FakeSD()
    ok, msg = st.stream_status(sd)
    assert ok and "Fake microphone" in msg and "Speakers" in msg
    assert sd.streams == [] and sd.attempts == []


def test_stream_status_says_what_is_missing():
    assert st.stream_status(FakeSD(has_input=False)) == (False, mic.NO_MIC)
    assert st.stream_status(FakeSD(accept_in=lambda r, c: False)) == (False, mic.MIC_BLOCKED)
    assert st.stream_status(FakeSD(has_output=False)) == (False, st.NO_SPEAKER)
    assert st.stream_status(FakeSD(accept_out=lambda r, c: False)) == (False, st.SPEAKER_BLOCKED)
    ok, _ = st.stream_status(FakeSD(accept_out=lambda r, c: r == 48000))  # converts at play time
    assert ok


def _rescan_while(sd, during):
    """Run a device re-scan on another thread; ``during`` runs while the speakers are paused for it."""
    from voxling.voice import stream as voice_stream

    paused, go_on = threading.Event(), threading.Event()

    def refresh():
        paused.set()
        assert go_on.wait(5)
        return True

    worker = threading.Thread(target=voice_stream._refresh_pausing_speakers, args=(refresh,), daemon=True)
    worker.start()
    assert paused.wait(5)
    during()
    go_on.set()
    worker.join(5)
    assert not worker.is_alive()


def test_a_speaker_paused_for_a_device_rescan_opens_again():
    sd = FakeSD()
    sp, first = make_speaker(sd)
    _rescan_while(sd, lambda: None)
    outs = [s for s in sd.streams if s.kind == "out"]
    assert first.closed and len(outs) == 2 and outs[-1].active and sp._stream is outs[-1]
    sp.stop()


def test_a_speaker_stopped_during_a_device_rescan_stays_stopped():
    sd = FakeSD()
    sp, first = make_speaker(sd)
    _rescan_while(sd, sp.stop)  # the conversation ended while the devices were re-scanned
    outs = [s for s in sd.streams if s.kind == "out"]
    assert len(outs) == 1 and first.closed, "stop wins: the re-scan never opens the device again"
    assert sp._stream is None
    sp.start()  # it can still be started on purpose
    assert len([s for s in sd.streams if s.kind == "out"]) == 2
    sp.stop()
