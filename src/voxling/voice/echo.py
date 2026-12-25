"""Echo cancellation and the "Smart" voice detector for Live mode.

* ``EchoCanceller`` removes Voxling's own voice from the microphone. It is
  WebRTC's audio processing (AEC3, from the ``aec-audio-processing`` package:
  freedesktop's webrtc-audio-processing 2.x built for Windows), the echo
  canceller browsers use for calls. The speaker hands it every block it
  plays (``render``, on the speaker's audio thread); the microphone runs each
  chunk through it (``process``, on the microphone's audio thread). WebRTC
  finds the delay between the two itself (the output and input latency and
  the room), so nothing here has to measure it.

  It never blocks audio: if the library is missing or fails, it logs once and
  passes the microphone through unchanged from then on (``active`` turns
  False, and the echo guard goes back to its old rules).

* ``SmartDetector`` answers "is a person speaking?" with Silero VAD (MIT, the
  16 kHz model, 1.2 MB of weights in ``models/``), run here in numpy: no
  onnxruntime. Same interface as ``stream.SpeechDetector``.

Measured on synthetic speech mixed with Voxling's voice through simulated
speakers and rooms (docs/fix-log.md, 2026-12-21 "Echo cancellation"): about
34 dB of echo removed once it has heard a few seconds of Voxling, 10 ms of CPU
per second of audio (at most 0.7 ms per 40 ms chunk on the microphone's
thread), 8 ms of delay while Voxling speaks and none otherwise: with nothing
played for a second the microphone goes out exactly as it came.
"""
from __future__ import annotations

import json
import logging
import math
import struct
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from .mic import _np

log = logging.getLogger("voxling.voice.echo")

RATE = 16_000
FRAME = RATE // 100  # WebRTC works on 10 ms frames
MODEL_PATH = Path(__file__).with_name("models") / "silero_vad_16k.safetensors"


def _webrtc() -> Any:
    """A new WebRTC audio processor with only echo cancellation on (no noise suppression, no gain
    control: those change the voice the service hears)."""
    import warnings

    with warnings.catch_warnings():  # its SWIG wrapper warns on import under Python 3.11+
        warnings.simplefilter("ignore", DeprecationWarning)
        from aec_audio_processing import AudioProcessor  # imported here: the DLL loads only when used

    ap = AudioProcessor(enable_aec=True, enable_ns=False, ns_level=1, enable_agc=False, agc_mode=1, enable_vad=False)
    ap.set_stream_format(RATE, 1, RATE, 1)
    ap.set_reverse_stream_format(RATE, 1)
    ap.set_stream_delay(0)  # AEC3 estimates the delay itself
    return ap


def echo_cancel_available() -> bool:
    """Can the echo canceller load on this PC? Loads the library; opens no device."""
    try:
        _webrtc()
        return True
    except Exception:
        return False


class EchoCanceller:
    """Acoustic echo cancellation between ``SpeakerStream`` (the reference) and ``MicStream``.

    ``render(block, rate)``: what the speaker is about to play, float mono at ``rate`` (any rate; it is
    brought to 16 kHz here). ``process(pcm)``: a microphone chunk (PCM16 mono 16 kHz, a whole number of
    10 ms frames) in, the same length out with the echo removed. Both are quick (well under a
    millisecond for 40 ms) and never raise.

    The reference waits in a queue until the microphone's next chunk takes it, so the order WebRTC sees
    is the real one: everything played before a chunk was captured comes before it.

    When Voxling has not played anything for ``QUIET_S`` (its echo has died away), ``process`` hands back
    the microphone exactly as it came: WebRTC still sees every frame (so it stays in step), but what it
    would change there (a high-pass below ~100 Hz, 8 ms of delay) is left out. The user's voice reaches
    the service unchanged whenever there is no echo to remove. The switch fades over one 10 ms frame.
    """

    MAX_PENDING_S = 1.0  # reference waiting for a microphone that stopped: keep only the last second
    AUDIBLE = 33.0  # about -60 dBFS, as SpeakerStream.AUDIBLE
    # WebRTC needs a few seconds of Voxling's voice to learn the room; until then some echo gets
    # through (measured: chunks only 2-12 dB quieter 1.5-3 s after the first word).
    WARM_S = 4.0
    QUIET_S = 1.0  # this long after the last audible block, there is no echo left: pass the microphone through

    def __init__(self, *, factory: Callable[[], Any] | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self._factory = factory or _webrtc
        self._clock = clock
        self._ap: Any = None
        self._failed = False
        self._lock = threading.Lock()  # the pending reference: appended by the speaker, taken by the mic
        self._pending: deque[Any] = deque()
        self._pending_n = 0
        self._resampler: Any = None
        self._render_rest: Any = None  # reference samples short of a whole 10 ms frame
        self._played_at = -math.inf  # the last audible block handed over
        self._audible_s = 0.0  # seconds of audible reference handed over (from the speaker's thread)
        self._cancelling_out = False  # the last chunk handed back was the cancelled one (not the microphone's)
        self.frames = 0  # microphone frames processed (for the log)

    # ---- state

    @property
    def active(self) -> bool:
        """Echo is being cancelled (the library loaded and has not failed)."""
        return not self._failed

    def start(self) -> bool:
        """Load the library now (it is loaded on first use otherwise). False if it cannot be used."""
        if self._failed:
            return False
        if self._ap is None:
            try:
                self._ap = self._factory()
            except Exception as exc:  # noqa: BLE001 - missing DLL, old CPU, anything: fall back
                self._fail("could not load", exc)
                return False
        return True

    @property
    def warm(self) -> bool:
        """It has heard enough of Voxling's voice to have learned the room."""
        return self._audible_s >= self.WARM_S

    def playing_recently(self, within_s: float = 1.0) -> bool:
        return self._clock() - self._played_at < within_s

    def _fail(self, what: str, exc: BaseException) -> None:
        if not self._failed:
            self._failed = True
            log.warning("echo cancellation %s (%s: %s); using the echo guard alone", what, type(exc).__name__, exc)

    # ---- the speaker's side (its audio thread)

    def render(self, block: Any, rate: int) -> None:
        """The block the speaker is about to play: float samples (PCM16 scale), mono, at ``rate``."""
        if self._failed:
            return
        try:
            np = _np()
            x = np.asarray(block, dtype="float32")
            if rate != RATE:
                r = self._resampler
                if r is None or r.src != rate:
                    from .stream import _Resampler

                    r = self._resampler = _Resampler(rate, RATE)
                x = r.push(x)
            if not len(x):
                return
            if float(np.max(np.abs(x))) > self.AUDIBLE:
                self._played_at = self._clock()
                self._audible_s += len(x) / RATE
            with self._lock:
                self._pending.append(x)
                self._pending_n += len(x)
                while self._pending_n > self.MAX_PENDING_S * RATE and len(self._pending) > 1:
                    self._pending_n -= len(self._pending.popleft())
        except Exception as exc:  # noqa: BLE001
            self._fail("failed on the speaker's audio", exc)

    # ---- the microphone's side (its audio thread)

    def process(self, pcm: bytes) -> bytes:
        """A microphone chunk with Voxling's voice taken out; the chunk unchanged if that cannot be done."""
        if self._failed or len(pcm) % (FRAME * 2):
            return pcm
        if self._ap is None and not self.start():
            return pcm
        try:
            np = _np()
            with self._lock:
                parts = list(self._pending)
                self._pending.clear()
                self._pending_n = 0
            if self._render_rest is not None and len(self._render_rest):
                parts.insert(0, self._render_rest)
            ap = self._ap
            if parts:
                ref = np.concatenate(parts) if len(parts) > 1 else parts[0]
                n = len(ref) // FRAME
                if n:
                    frames = np.clip(np.rint(ref[: n * FRAME]), -32768, 32767).astype("<i2").tobytes()
                    for i in range(n):
                        ap.process_reverse_stream(frames[i * FRAME * 2 : (i + 1) * FRAME * 2])
                self._render_rest = ref[n * FRAME :].copy()
            out = []
            for i in range(0, len(pcm), FRAME * 2):
                got = ap.process_stream(pcm[i : i + FRAME * 2])
                if not isinstance(got, (bytes, bytearray)) or len(got) != FRAME * 2:
                    raise RuntimeError(f"unexpected output ({type(got).__name__})")
                out.append(bytes(got))
            self.frames += len(out)
            cancel = self._clock() - self._played_at < self.QUIET_S
            was, self._cancelling_out = self._cancelling_out, cancel
            if cancel == was:
                return b"".join(out) if cancel else pcm
            # Switching: fade from the one to the other over the first frame (they are 8 ms apart).
            fade = np.linspace(0.0, 1.0, FRAME, dtype="float32")
            raw = np.frombuffer(pcm[: FRAME * 2], dtype="<i2").astype("float32")
            done = np.frombuffer(out[0], dtype="<i2").astype("float32")
            first = done * fade + raw * (1 - fade) if cancel else raw * fade + done * (1 - fade)
            rest = b"".join(out[1:]) if cancel else pcm[FRAME * 2 :]
            return np.clip(np.rint(first), -32768, 32767).astype("<i2").tobytes() + rest
        except Exception as exc:  # noqa: BLE001
            self._fail("failed on the microphone's audio", exc)
            return pcm


# --------------------------------------------------------------------------- Silero VAD in numpy


def _load_weights(path: Path) -> dict[str, Any]:
    """A safetensors file (float32 only) as numpy arrays."""
    np = _np()
    data = path.read_bytes()
    (n,) = struct.unpack("<Q", data[:8])
    header = json.loads(data[8 : 8 + n])
    base = 8 + n
    out = {}
    for name, info in header.items():
        if name == "__metadata__":
            continue
        if info.get("dtype") != "F32":
            raise ValueError(f"{name}: unsupported type {info.get('dtype')}")
        a, b = info["data_offsets"]
        out[name] = np.frombuffer(data[base + a : base + b], dtype="<f4").reshape(info["shape"])
    return out


def _conv1d(x: Any, w: Any, b: Any, stride: int = 1, pad: int = 1) -> Any:
    np = _np()
    if pad:
        x = np.pad(x, ((0, 0), (pad, pad)))
    k = w.shape[2]
    n = (x.shape[1] - k) // stride + 1
    cols = np.stack([x[:, i * stride : i * stride + k] for i in range(n)])  # n, in, k
    y = np.tensordot(cols, w, axes=([1, 2], [1, 2])).T  # out, n
    return y if b is None else y + b[:, None]


class SileroVad:
    """Silero VAD v6, 16 kHz: probability of speech for each 32 ms window (512 samples).

    The network: an STFT as a fixed convolution, four convolutions, an LSTM cell, one output. It
    matches the published ONNX model to 4e-6 (checked when this was written)."""

    WINDOW = 512
    CONTEXT = 64

    def __init__(self, path: Path = MODEL_PATH) -> None:
        self._w = _load_weights(path)
        np = _np()
        self._w = {k: np.ascontiguousarray(v) for k, v in self._w.items()}
        self.reset()

    def reset(self) -> None:
        np = _np()
        self._h = np.zeros(128, "float32")
        self._c = np.zeros(128, "float32")
        self._ctx = np.zeros(self.CONTEXT, "float32")

    @property
    def memory(self) -> Any:
        """What the network keeps from one window to the next (128 numbers), after the last one: ``judge`` reads
        from it what kind of sound it hears."""
        return self._h

    def __call__(self, window: Any) -> float:
        """``window``: 512 float samples in -1..1. Returns 0..1."""
        np = _np()
        w = self._w
        x = np.concatenate([self._ctx, np.asarray(window, "float32")])
        self._ctx = x[-self.CONTEXT :]
        x = np.pad(x, (0, self.CONTEXT), mode="reflect")
        s = _conv1d(x[None, :], w["stft_conv.weight"], None, stride=128, pad=0)
        y = np.sqrt(s[:129] ** 2 + s[129:] ** 2)
        y = np.maximum(_conv1d(y, w["conv1.weight"], w["conv1.bias"], 1), 0)
        y = np.maximum(_conv1d(y, w["conv2.weight"], w["conv2.bias"], 2), 0)
        y = np.maximum(_conv1d(y, w["conv3.weight"], w["conv3.bias"], 2), 0)
        y = np.maximum(_conv1d(y, w["conv4.weight"], w["conv4.bias"], 1), 0)
        v = y[:, 0]
        g = w["lstm_cell.weight_ih"] @ v + w["lstm_cell.bias_ih"] + w["lstm_cell.weight_hh"] @ self._h + w["lstm_cell.bias_hh"]
        i, f, gg, o = np.split(g, 4)
        self._c = _sigmoid(f) * self._c + _sigmoid(i) * np.tanh(gg)
        self._h = _sigmoid(o) * np.tanh(self._c)
        z = float(w["final_conv.weight"][0, :, 0] @ np.maximum(self._h, 0) + w["final_conv.bias"][0])
        return float(1.0 / (1.0 + math.exp(-z)))


def _sigmoid(z: Any) -> Any:
    np = _np()
    return 1.0 / (1.0 + np.exp(-z))


class SmartDetector:
    """Is a person speaking? Silero VAD, with the same interface as ``stream.SpeechDetector``.

    Speech starts after ``start_ms`` of windows at ``ON`` or above, and ends after ``end_ms`` below
    ``OFF``: two thresholds and two timers, as in Silero's own iterator. A window quieter than
    ``FLOOR_DB`` is never speech (Silero hears speech in a whisper of a sound). A fan, typing or a
    TV in the next room score low, which the energy detector cannot tell from a voice.
    """

    ON = 0.5
    OFF = 0.35
    FLOOR_DB = -55.0

    def __init__(self, rate: int = RATE, *, start_ms: int = 96, end_ms: int = 550, vad: Any = None) -> None:
        if rate != RATE:
            raise ValueError("SmartDetector works at 16 kHz")
        self._vad = vad if vad is not None else SileroVad()
        ms = SileroVad.WINDOW * 1000 // RATE
        self._start = max(1, -(-start_ms // ms))
        self._end = max(1, -(-end_ms // ms))
        self.reset()

    def reset(self) -> None:
        np = _np()
        reset = getattr(self._vad, "reset", None)
        if reset is not None:
            reset()
        self._rest = np.zeros(0, "float32")
        self._speaking = False
        self._run = 0
        self._quiet = 0
        self.probability = 0.0
        self.noise_db = -120.0  # kept for SpeechDetector's interface

    @property
    def speaking(self) -> bool:
        return self._speaking

    def feed(self, pcm: bytes) -> str | None:
        """Add audio (PCM16 mono 16 kHz). "start" or "end" when that happened in this audio, else None."""
        np = _np()
        x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype("float32") / 32768.0
        buf = np.concatenate((self._rest, x)) if len(self._rest) else x
        n = len(buf) // SileroVad.WINDOW
        self._rest = buf[n * SileroVad.WINDOW :]
        event: str | None = None
        for i in range(n):
            win = buf[i * SileroVad.WINDOW : (i + 1) * SileroVad.WINDOW]
            ms = float(np.dot(win, win)) / len(win)
            db = 10.0 * math.log10(ms) if ms > 1e-12 else -120.0
            p = self._vad(win)
            if db < self.FLOOR_DB:
                p = min(p, self.OFF - 0.01)
            self.probability = p
            if not self._speaking:
                self._run = self._run + 1 if p >= self.ON else 0
                if self._run >= self._start:
                    self._speaking, self._quiet, event = True, 0, "start"
            else:
                self._quiet = 0 if p >= self.OFF else self._quiet + 1
                if self._quiet >= self._end:
                    self._speaking, self._run, event = False, 0, "end"
        return event


# --------------------------------------------------------------------------- building a conversation's audio parts


def make_echo_parts(settings: Any, *, sd: Any = None) -> tuple[Any, Any, Any]:
    """(MicStream, SpeakerStream, EchoGuard) for a conversation, joined by an echo canceller when
    ``settings.live_echo_cancel`` is on and the output is not headphones (``settings.live_speaker``, or the
    device's name for "auto"). The guard carries the conversation's ``judge.SpeechJudge``. The canceller loads
    here, so a library that cannot load is logged once and the conversation goes on with the echo guard alone.
    Opens no device."""
    from .stream import EchoGuard, MicStream, SpeakerStream

    guard = EchoGuard(getattr(settings, "live_speaker", "auto"), sd=sd)
    canceller = None
    if bool(getattr(settings, "live_echo_cancel", True)) and guard.effective_mode == "speakers":
        canceller = EchoCanceller()
        if not canceller.start():
            canceller = None
    guard.canceller = canceller
    from .judge import make_judge

    guard.judge = make_judge()  # words or a cough: what the guard lets through is judged before it counts
    if canceller is not None:
        log.info("echo cancellation on (output: %s)", guard.output_name or "default")
    else:
        log.info("echo cancellation off (%s)", "headphones" if guard.effective_mode == "headphones" else
                 "turned off in Settings" if not getattr(settings, "live_echo_cancel", True) else "not available")
    return MicStream(processor=canceller), SpeakerStream(echo_sink=canceller), guard


def make_detector(settings: Any, **kwargs: Any) -> Any:
    """The speech detector Settings > Conversation > Voice detection asks for; the standard one if the smart one
    cannot load."""
    from .stream import SpeechDetector

    if getattr(settings, "live_voice_detection", "standard") == "smart":
        try:
            return SmartDetector(**kwargs)
        except Exception as exc:  # noqa: BLE001 - a missing or damaged model file: fall back
            log.warning("the smart voice detector could not load (%s: %s); using the standard one",
                        type(exc).__name__, exc)
    return SpeechDetector(**kwargs)
