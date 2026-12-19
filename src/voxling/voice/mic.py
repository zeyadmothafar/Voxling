"""Push-to-talk microphone capture.

``MicRecorder.start()`` opens the default input device at 16 kHz mono int16
and collects audio until ``stop()``, which returns ``(pcm16_mono, 16000)``.
While recording, ``on_level`` gets a smoothed 0..1 loudness about 20 times a
second (from the audio thread, never the UI thread).

Start-up latency (the user is already talking when ``start`` is called)
-----------------------------------------------------------------------
* Everything slow happens ahead of time: creating a ``MicRecorder`` starts a
  background ``warm_up()`` (importing sounddevice and numpy, starting
  PortAudio), so create it at launch. After that ``start()`` only opens and
  starts the stream.
* By default the microphone is open only while the talk key is held, so there
  is no pre-roll: audio spoken before the stream is running is lost. How long
  opening took is in ``last_open_ms``.
* ``MicRecorder(standby=True)`` trades privacy for speed: after ``arm()`` (or
  the first ``start()``) the stream stays open, audio is thrown away except a
  rolling ``preroll_ms`` (300 ms) buffer, and ``start()`` is instant and begins
  with that pre-roll, so the first syllable is never lost. Windows shows its
  "microphone in use" indicator the whole time, so this is opt-in.
* ``stop()`` keeps listening for ``tail_ms`` (80 ms) before closing, because
  audio reaches us a little late and people let go of the key on the last word.

``trim_silence`` and ``has_speech`` are energy based; use them to skip
transcribing an accidental tap (speech models invent text for silence).

The capture callback and the energy detection (level in dBFS against a
background-noise margin) follow Freefall (MIT), ``audio/sources.py`` and
``audio/vad.py``, rewritten here on numpy.

Manual check (opens the microphone; not run by tests):
    python -m voxling.voice.mic --seconds 3 [--out take.wav]
"""
from __future__ import annotations

import logging
import math
import sys
import threading
import time
from collections import deque
from typing import Any, Callable

from ..core.text import N_, fmt

log = logging.getLogger("voxling.voice.mic")

RATE = 16000  # what stop() always returns
MAX_SECONDS = 120.0
LEVELS_PER_SECOND = 20

# Loudness scale for on_level: dBFS mapped linearly onto 0..1. Normal speech
# (about -40 to -20 dBFS RMS on most microphones) lands around 0.4 to 0.8.
LEVEL_FLOOR_DB = -60.0
LEVEL_CEIL_DB = -10.0

# What the user reads about the microphone (errors, and the status line in Settings > Voice).
NO_MIC = N_("No microphone was found. Plug one in, or check the input device in Windows sound settings.")  # tr: an error, or a status line in Settings > Voice
MIC_BLOCKED = N_(
    "Windows did not let Voxling open the microphone. Check that it is plugged in and that "
    "Settings > Privacy > Microphone allows desktop apps to use it."
)  # tr: an error about the microphone; "Settings > Privacy > Microphone" are the Windows settings
MIC_LOST = N_("The microphone stopped working while recording (was it unplugged?). Check it and try again.")  # tr: an error about the microphone
MIC_SILENT = N_(
    "The microphone is sending only silence. Check that it is not muted and that "
    "Settings > Privacy > Microphone allows desktop apps to use it."
)  # tr: an error about the microphone; "Settings > Privacy > Microphone" are the Windows settings
NO_AUDIO = N_("Audio support could not be loaded, so the microphone cannot be used. Reinstall Voxling.")  # tr: an error about the microphone


class MicError(RuntimeError):
    """The microphone cannot be used. ``str(error)`` is a sentence for the user."""


# --------------------------------------------------------------------------- PortAudio housekeeping
#
# PortAudio lists devices once, when it starts. A microphone plugged in later,
# or a changed Windows default, is invisible until PortAudio is restarted, and
# restarting it closes every open stream. So streams are counted here (the
# speech player in tts.py uses the same counter) and ``refresh_devices`` only
# restarts PortAudio when nothing is open.

_pa_lock = threading.RLock()
_pa_open = 0


def _sounddevice() -> Any:
    try:
        import sounddevice
    except Exception as exc:  # ImportError, or OSError when the PortAudio DLL is missing
        raise MicError(NO_AUDIO) from exc
    return sounddevice


def open_stream(factory: Callable[[], Any]) -> Any:
    """Create and start a PortAudio stream under the shared lock and count it."""
    global _pa_open
    with _pa_lock:
        stream = factory()
        try:
            stream.start()
        except Exception:
            try:
                stream.close()
            except Exception:
                pass
            raise
        _pa_open += 1
        return stream


def close_stream(stream: Any, *, drain: bool = False) -> None:
    """Close a stream opened with ``open_stream``. Never raises.

    The shared lock is not held while closing: a hung Bluetooth or USB device can block here, and
    that must not block every other microphone and speaker. The stream still counts as open until
    it is closed, so ``refresh_devices`` cannot restart PortAudio under it.
    """
    global _pa_open
    try:
        try:
            if drain:
                stream.stop()
            else:
                stream.abort()
        except Exception:
            pass
        try:
            stream.close()
        except Exception:
            pass
    finally:
        with _pa_lock:
            _pa_open = max(0, _pa_open - 1)


def refresh_devices() -> bool:
    """Re-scan audio devices (about 30 ms). Skipped, returning False, while a stream is open."""
    with _pa_lock:
        if _pa_open:
            return False
        try:
            sd = _sounddevice()
            sd._terminate()
        except Exception:
            log.debug("audio device refresh failed", exc_info=True)
            return False
        for _ in range(2):  # PortAudio must not be left stopped
            try:
                sd._initialize()
                return True
            except Exception:
                log.debug("PortAudio did not restart", exc_info=True)
        return False


def _refresh_soon() -> None:
    threading.Thread(target=refresh_devices, name="voxling-audio-refresh", daemon=True).start()


# --------------------------------------------------------------------------- signal helpers


def _np() -> Any:
    import numpy

    return numpy


def _samples(pcm: bytes) -> Any:
    np = _np()
    return np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2")


def rms_dbfs(pcm: bytes) -> float:
    """RMS level of PCM16 audio in dBFS (-120 for empty or digital silence)."""
    s = _samples(pcm)
    if not len(s):
        return -120.0
    f = s.astype("float32")
    mean_sq = float(_np().dot(f, f)) / len(f)
    if mean_sq <= 0.0:
        return -120.0
    return max(-120.0, 10.0 * math.log10(mean_sq / (32768.0 * 32768.0)))


def level_from_db(db: float) -> float:
    """dBFS -> 0..1 on a perceptual (logarithmic) scale."""
    return min(1.0, max(0.0, (db - LEVEL_FLOOR_DB) / (LEVEL_CEIL_DB - LEVEL_FLOOR_DB)))


def to_mono(pcm: bytes, channels: int) -> bytes:
    """Interleaved PCM16 -> mono by averaging the channels."""
    if channels <= 1:
        return pcm
    s = _samples(pcm)
    s = s[: len(s) // channels * channels].reshape(-1, channels)
    return s.astype("int32").mean(axis=1).astype("<i2").tobytes()


def resample(pcm: bytes, src: int, dst: int) -> bytes:
    """Resample mono PCM16. Low-pass filtered when going down, so no aliasing."""
    if src == dst or not pcm:
        return pcm
    np = _np()
    x = _samples(pcm).astype("float32")
    if dst < src:
        cutoff = 0.45 * dst / src  # cycles per input sample, just under the new Nyquist
        taps = int(8 * src / dst) * 4 + 1
        n = np.arange(taps) - (taps - 1) / 2
        h = 2 * cutoff * np.sinc(2 * cutoff * n) * np.hamming(taps)
        h /= h.sum()
        x = np.convolve(x, h.astype("float32"), mode="same")
    n_out = int(round(len(x) * dst / src))
    if n_out <= 0:
        return b""
    pos = np.arange(n_out, dtype="float64") * (src / dst)
    y = np.interp(pos, np.arange(len(x)), x)
    return np.clip(np.rint(y), -32768, 32767).astype("<i2").tobytes()


FRAME_MS = 20
SPEECH_FLOOR_DB = -50.0  # nothing quieter than this counts as speech
SPEECH_CEIL_DB = -30.0  # however noisy the room, speech this loud counts
NOISE_MARGIN_DB = 10.0  # speech must be this far above the background
MIN_VOICED_FRAMES = 5  # 100 ms in total
MIN_VOICED_RUN = 3  # 60 ms in a row: a key click or a tap is shorter


def _voiced_frames(pcm: bytes, rate: int) -> Any:
    """Boolean array, one entry per 20 ms frame: is this frame louder than the background."""
    np = _np()
    s = _samples(pcm).astype("float32")
    step = max(1, rate * FRAME_MS // 1000)
    n = len(s) // step
    if n == 0:
        return np.zeros(0, dtype=bool)
    frames = s[: n * step].reshape(n, step)
    mean_sq = (frames * frames).mean(axis=1) / (32768.0 * 32768.0)
    db = 10.0 * np.log10(np.maximum(mean_sq, 1e-12))
    noise = float(np.percentile(db, 10))
    threshold = min(SPEECH_CEIL_DB, max(SPEECH_FLOOR_DB, noise + NOISE_MARGIN_DB))
    return db > threshold


def _longest_run(mask: Any) -> int:
    best = run = 0
    for v in mask.tolist():
        run = run + 1 if v else 0
        best = max(best, run)
    return best


def has_speech(pcm: bytes, rate: int = RATE) -> bool:
    """True when the audio holds something speech-like: not silence, hiss or a single click."""
    voiced = _voiced_frames(pcm, rate)
    if int(voiced.sum()) < MIN_VOICED_FRAMES:
        return False
    return _longest_run(voiced) >= MIN_VOICED_RUN


def trim_silence(pcm: bytes, rate: int = RATE, *, pad_ms: int = 160) -> bytes:
    """Cut leading and trailing silence, keeping ``pad_ms`` around the speech. b"" if none."""
    if not has_speech(pcm, rate):
        return b""
    voiced = _voiced_frames(pcm, rate)
    idx = voiced.nonzero()[0]
    step = max(1, rate * FRAME_MS // 1000)
    pad = rate * pad_ms // 1000
    first = max(0, int(idx[0]) * step - pad)
    last = min(len(pcm) // 2, (int(idx[-1]) + 1) * step + pad)
    return pcm[first * 2 : last * 2]


# --------------------------------------------------------------------------- recorder


def _mic_error(exc: BaseException) -> MicError:
    text = str(exc).lower()
    if "querying device" in text or "no default" in text or "invalid device" in text or "device unavailable" in text:
        return MicError(NO_MIC)
    return MicError(MIC_BLOCKED)


class MicRecorder:
    """Records while the talk key is held. Implements ``voxling.core.types.Recorder``.

    Thread-safe: ``start``/``stop``/``cancel`` may be called from any thread
    (not from the audio callback). ``on_level`` runs on the audio thread.
    """

    def __init__(
        self,
        *,
        device: int | str | None = None,
        max_seconds: float = MAX_SECONDS,
        standby: bool = False,
        preroll_ms: int = 300,
        tail_ms: int = 80,
        sd: Any = None,
    ) -> None:
        self._device = device
        self._max_seconds = max_seconds
        self._standby = standby
        self._preroll_ms = preroll_ms
        self._tail_ms = tail_ms
        self._sd_injected = sd
        self._api = threading.RLock()  # serialises start / stop / cancel / arm / disarm
        self._lock = threading.Lock()  # guards the buffers shared with the audio callback
        self._stream: Any = None
        self._rate = RATE  # the rate and channel count the open stream delivers
        self._channels = 1
        self._good: tuple[int, int] | None = None  # the format that worked last time
        self._recording = False
        self._on_level: Callable[[float], None] | None = None
        self._chunks: list[bytes] = []
        self._bytes = 0
        self._cap_bytes = 0
        self._ring: deque[bytes] = deque()
        self._level = 0.0
        self._started_at = 0.0
        self._last_block_at = 0.0
        self.truncated = False  # the last recording hit the length cap
        self._callback_failed = False
        self.last_open_ms = 0.0  # how long opening the microphone took last time
        if sd is None:  # get the slow imports out of the way before the first key press
            threading.Thread(target=self.warm_up, name="voxling-mic-warm", daemon=True).start()

    # ---- cheap queries

    @staticmethod
    def available() -> tuple[bool, str]:
        """Is there a microphone? Looks at the device list only; never opens it."""
        try:
            sd = _sounddevice()
        except MicError as exc:
            return False, str(exc)
        try:
            with _pa_lock:  # not while another thread is re-scanning
                refresh_devices()  # see a microphone that was plugged in after launch
                info = sd.query_devices(kind="input")
                if not info or int(info.get("max_input_channels", 0)) < 1:
                    return False, NO_MIC
                name = _full_name(sd, str(info.get("name", "")))
        except Exception:
            return False, NO_MIC
        return True, fmt("Microphone: {name}", name=name)  # tr: a status line in Settings > Voice; {name} is the device's name

    @staticmethod
    def warm_up() -> None:
        """Do the slow one-time work (imports, starting PortAudio). Opens nothing."""
        try:
            _sounddevice()
            _np()
        except Exception:
            log.debug("mic warm-up failed", exc_info=True)

    @property
    def recording(self) -> bool:
        return self._recording

    # ---- recording

    def start(self, on_level: Callable[[float], None] | None = None) -> None:
        """Begin recording. Raises ``MicError`` (a sentence for the user) if the mic cannot open."""
        with self._api:
            if self._recording:
                self._on_level = on_level
                return
            if self._stream is not None and not self._alive():
                self._close()  # a standby stream whose device went away
            if self._stream is None:
                self._open()
            with self._lock:
                # Standby: begin with what was heard just before the key went down.
                self._chunks = list(self._ring)
                self._ring.clear()
                self._bytes = sum(len(c) for c in self._chunks)
                self._cap_bytes = int(self._max_seconds * self._rate) * 2 * self._channels
                self._on_level = on_level
                self._level = 0.0
                self.truncated = False
                self._started_at = self._last_block_at = time.monotonic()
                self._recording = True

    def stop(self) -> tuple[bytes, int]:
        """Finish recording and return ``(pcm16_mono, 16000)``; ``(b"", 16000)`` if not recording."""
        with self._api:
            if not self._recording:
                return b"", RATE
            alive = self._alive()
            if alive and self._tail_ms > 0:
                time.sleep(self._tail_ms / 1000.0)
            with self._lock:
                self._recording = False
                self._on_level = None
                chunks, self._chunks = self._chunks, []
                self._bytes = 0
                rate, channels = self._rate, self._channels
            now = time.monotonic()
            stalled = now - self._last_block_at > 1.0
            if not self._standby or not alive or stalled:
                self._close()
                if self._sd_injected is None:
                    _refresh_soon()  # pick up a newly plugged or newly chosen device for next time
            pcm = b"".join(chunks)
            duration = now - self._started_at
            if not pcm and duration >= 0.5:
                raise MicError(MIC_LOST if not alive or stalled else MIC_BLOCKED)
            if (not alive or stalled) and pcm:
                log.warning("microphone stopped delivering audio mid-recording")
            if len(pcm) >= rate * channels and pcm.count(0) == len(pcm):
                raise MicError(MIC_SILENT)  # half a second or more of exact zeros
            if channels > 1:
                pcm = to_mono(pcm, channels)
            if rate != RATE:
                pcm = resample(pcm, rate, RATE)
            return pcm, RATE

    def cancel(self) -> None:
        """Stop and throw the recording away. Never raises."""
        with self._api:
            with self._lock:
                was = self._recording
                self._recording = False
                self._on_level = None
                self._chunks = []
                self._bytes = 0
            if was and not self._standby:
                self._close()

    # ---- standby (opt-in pre-roll)

    def arm(self) -> None:
        """Standby only: open the microphone now so the next ``start`` is instant."""
        with self._api:
            if self._standby and self._stream is None:
                self._open()

    def disarm(self) -> None:
        """Close the microphone (ends standby until the next ``arm`` or ``start``)."""
        with self._api:
            with self._lock:
                self._recording = False
                self._chunks = []
                self._ring.clear()
            self._close()

    close = disarm

    # ---- internals

    def _sd(self) -> Any:
        return self._sd_injected if self._sd_injected is not None else _sounddevice()

    def _alive(self) -> bool:
        try:
            return self._stream is not None and bool(self._stream.active)
        except Exception:
            return False

    def _open(self) -> None:
        t0 = time.perf_counter()
        sd = self._sd()
        with _pa_lock:  # not while another thread is re-scanning devices
            try:
                self._open_any(sd)
            except Exception as first:
                # The device list may be stale (mic plugged in after launch): re-scan once.
                if self._sd_injected is None and refresh_devices():
                    try:
                        self._open_any(sd)
                    except Exception as second:
                        raise _mic_error(second) from second
                else:
                    raise _mic_error(first) from first
        self.last_open_ms = (time.perf_counter() - t0) * 1000.0
        log.debug("microphone open in %.0f ms (%d Hz, %d ch)", self.last_open_ms, self._rate, self._channels)

    def _open_any(self, sd: Any) -> None:
        """Try 16 kHz mono, then the device's own rate, then its own channel count."""
        formats: list[tuple[int, int]] = [self._good] if self._good else []
        if (RATE, 1) not in formats:
            formats.append((RATE, 1))
        last: BaseException | None = None
        probed = False
        i = 0
        while i < len(formats):
            rate, channels = formats[i]
            i += 1
            try:
                self._open_as(sd, rate, channels)
                self._good = (rate, channels)
                return
            except Exception as exc:
                last = exc
                if not probed:
                    probed = True
                    try:
                        info = sd.query_devices(self._device, "input")
                    except Exception as query_error:
                        raise query_error from exc  # no input device at all
                    native = int(round(float(info.get("default_samplerate") or RATE)))
                    max_ch = int(info.get("max_input_channels") or 0)
                    if max_ch < 1:
                        raise
                    for fmt in ((native, 1), (native, min(2, max_ch))):
                        if fmt not in formats:
                            formats.append(fmt)
        assert last is not None
        raise last

    def _open_as(self, sd: Any, rate: int, channels: int) -> None:
        block = max(1, rate // LEVELS_PER_SECOND)
        ring_blocks = max(1, math.ceil(self._preroll_ms * LEVELS_PER_SECOND / 1000)) if self._standby else 0
        with self._lock:
            self._rate, self._channels = rate, channels
            self._ring = deque(maxlen=ring_blocks) if ring_blocks else deque(maxlen=0)
        self._stream = open_stream(
            lambda: sd.RawInputStream(
                samplerate=rate,
                channels=channels,
                dtype="int16",
                blocksize=block,
                device=self._device,
                latency="low",
                callback=self._callback,
            )
        )

    def _close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            close_stream(stream)

    def _callback(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:
        """Runs on the PortAudio thread for every block (about 50 ms). Must stay quick and never raise:
        an exception here would make sounddevice abort the stream mid-recording."""
        try:
            data = bytes(indata)
            with self._lock:  # held for a few list operations only
                if not self._recording:
                    if self._ring.maxlen:
                        self._ring.append(data)
                    return
                self._last_block_at = time.monotonic()
                if self._bytes < self._cap_bytes:
                    self._chunks.append(data)
                    self._bytes += len(data)
                else:
                    self.truncated = True
                on_level = self._on_level
            if on_level is None:
                return
            raw = level_from_db(rms_dbfs(data))
            # Fast attack, slow release: jumps up with the voice, eases back down.
            self._level = raw if raw >= self._level else self._level * 0.65 + raw * 0.35
            on_level(self._level)
        except Exception:  # noqa: BLE001 - logged once, not on every block
            if not self._callback_failed:
                self._callback_failed = True
                log.debug("microphone callback failed", exc_info=True)


def _full_name(sd: Any, name: str) -> str:
    """The MME API cuts device names at 31 characters; find the full one if another API has it."""
    if len(name) < 31:
        return name
    try:
        for dev in sd.query_devices():
            other = str(dev.get("name", ""))
            if len(other) > len(name) and other.startswith(name) and int(dev.get("max_input_channels", 0)) > 0:
                return other
    except Exception:
        pass
    return name


# --------------------------------------------------------------------------- manual check


def _main(argv: list[str] | None = None) -> int:
    import argparse
    import wave

    parser = argparse.ArgumentParser(
        prog="python -m voxling.voice.mic",
        description="Check the microphone. Without --seconds this only reports whether one exists.",
    )
    parser.add_argument("--seconds", type=float, default=0.0, help="record for this long (opens the microphone)")
    parser.add_argument("--out", default="", help="save the recording to this WAV file")
    args = parser.parse_args(argv)

    ok, message = MicRecorder.available()
    print(message)
    if not ok:
        return 1
    if args.seconds <= 0:
        print("Add --seconds 3 to record a test (this opens the microphone).")
        return 0

    rec = MicRecorder()
    rec.warm_up()

    def show(level: float) -> None:
        bar = "#" * int(level * 40)
        sys.stdout.write(f"\r{bar:<40} {level:4.2f}")
        sys.stdout.flush()

    try:
        rec.start(show)
        time.sleep(min(args.seconds, MAX_SECONDS))
        pcm, rate = rec.stop()
    except MicError as exc:
        print(f"\n{exc}")
        return 1
    trimmed = trim_silence(pcm, rate)
    print(
        f"\nopened in {rec.last_open_ms:.0f} ms, {len(pcm) / 2 / rate:.2f} s recorded, "
        f"{rms_dbfs(pcm):.1f} dBFS, speech: {'yes' if has_speech(pcm, rate) else 'no'}, "
        f"{len(trimmed) / 2 / rate:.2f} s after trimming"
    )
    if args.out:
        with wave.open(args.out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm)
        print(f"saved {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
