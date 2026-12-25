"""Continuous audio for Live mode: microphone in, speaker out, and two small helpers.

* ``MicStream`` (implements ``voxling.brain.live.base.Microphone``) captures the
  default input without pause and hands out mono PCM16 at exactly 16 kHz in
  chunks of exactly 40 ms, whatever rate and channel count the device runs at.
* ``SpeakerStream`` (implements ``Speaker``) plays 24 kHz PCM16 that arrives
  faster than real time. ``play`` only queues; a PortAudio callback drains the
  queue. ``flush`` (the user interrupted) fades out over 8 ms and is silent
  within one callback. ``hold`` pauses it while the conversation decides
  whether a sound is the user speaking; ``resume`` goes on from the same sample.
* ``SpeechDetector`` is a small energy-based voice detector for the interface
  (the service runs its own).
* ``EchoGuard`` keeps Voxling from hearing itself through the speakers: a gate
  on the microphone while Voxling speaks. With echo cancellation
  (``voxling.voice.echo.EchoCanceller``: the microphone runs each chunk
  through it, the speaker hands it what it plays) the gate works on what is
  left of the echo, which is far quieter, so the user can talk over Voxling at
  a normal voice.

Threads: every callback given to these classes runs on the PortAudio thread
(or, for ``MicStream``'s ``on_error``, on its watchdog thread), never on the
UI thread. Nothing here waits on the audio thread for longer than a list
append, and the audio thread never waits on a slow lock.

Device opening, error wording, downmixing, resampling filters and level
metering come from ``voxling.voice.mic``. Its ``resample`` works on a whole
recording; streaming needs the filter and the read position carried from one
block to the next, so ``_Resampler`` below does the same filtering
incrementally.

Nothing here is run by the tests against real hardware: they inject a fake
``sounddevice`` (``sd=``) and call the stream callbacks by hand.
"""
from __future__ import annotations

import logging
import threading
import time
import weakref
from collections import deque
from typing import Any, Callable

from ..core.text import N_
from .mic import (
    LEVEL_CEIL_DB,
    LEVEL_FLOOR_DB,
    MIC_BLOCKED,
    NO_AUDIO,
    NO_MIC,
    MicError,
    _mic_error,
    _np,
    _pa_lock,
    _sounddevice,
    close_stream,
    level_from_db,
    open_stream,
    refresh_devices,
    rms_dbfs,
    to_mono,
)

log = logging.getLogger("voxling.voice.stream")

INPUT_RATE = 16_000  # what the live model hears (same as voxling.brain.live.base)
OUTPUT_RATE = 24_000  # what the live model speaks
LEVELS_PER_SECOND = 20

MIC_LOST_LIVE = N_(
    "The microphone stopped working (was it unplugged?). Plug it back in or choose another one "
    "in Windows sound settings, then start the conversation again."
)  # tr: an error during a conversation
NO_SPEAKER = N_("No speakers or headphones were found. Plug some in, or check the output device in Windows sound "
                "settings.")  # tr: an error, or a status line
SPEAKER_BLOCKED = N_(
    "Windows did not let Voxling play sound. Check that your speakers or headphones are plugged in "
    "and chosen in Windows sound settings."
)  # tr: an error, or a status line
NO_AUDIO_SPEAKER = N_("Audio support could not be loaded, so sound cannot be used. Reinstall Voxling.")  # tr: an error about the speakers

HEADSET_WORDS = ("headphone", "headset", "earphone", "earbud", "airpods", "buds", "hands-free")


class SpeakerError(MicError):
    """The speakers cannot be used. A ``MicError`` too, so one ``except`` catches both."""


# Open speakers, so a lost microphone can still be recovered: PortAudio only sees a newly plugged or
# newly chosen device after a restart, and it cannot restart while any stream is open.
_speakers: "weakref.WeakSet[SpeakerStream]" = weakref.WeakSet()


def _refresh_pausing_speakers(refresh: Callable[[], bool] | None = None) -> bool:
    """Re-scan audio devices even while a speaker plays: close it for the re-scan, then open it again
    (on the new default output if the old one went away). What it had queued is kept."""
    paused = [sp for sp in list(_speakers) if sp._pause()]
    try:
        return bool((refresh or refresh_devices)())
    finally:
        for sp in paused:
            try:
                sp._resume()  # not one that was stopped meanwhile: stop wins
            except Exception:
                log.warning("could not reopen the speaker after a device change", exc_info=True)


# --------------------------------------------------------------------------- streaming resampler


class _Resampler:
    """Mono resampling that keeps its place between blocks: nothing lost, nothing repeated.

    The same method as ``mic.resample`` (windowed-sinc low-pass when going
    down, then linear interpolation), with the filter history and the exact
    read position (an integer fraction, so no drift over hours) carried over.
    """

    def __init__(self, src: int, dst: int) -> None:
        np = _np()
        self.src, self.dst = int(src), int(dst)
        self._h: Any = None
        if self.dst < self.src:
            cutoff = 0.45 * self.dst / self.src
            taps = int(8 * self.src / self.dst) * 4 + 1
            n = np.arange(taps) - (taps - 1) / 2
            h = 2 * cutoff * np.sinc(2 * cutoff * n) * np.hamming(taps)
            self._h = (h / h.sum()).astype("float32")
            self._hist = np.zeros(taps - 1, dtype="float32")
        self._buf = np.zeros(0, dtype="float32")
        self._num = 0  # read position in the buffer, in units of 1/dst input samples

    def push(self, x: Any) -> Any:
        """Float samples at ``src`` in, float samples at ``dst`` out."""
        np = _np()
        x = np.asarray(x, dtype="float32")
        if self._h is not None:
            xx = np.concatenate((self._hist, x))
            filtered = np.convolve(xx, self._h, mode="valid").astype("float32")
            self._hist = xx[len(xx) - (len(self._h) - 1) :]
        else:
            filtered = x
        buf = np.concatenate((self._buf, filtered)) if len(self._buf) else filtered
        n = len(buf)
        limit = (n - 1) * self.dst - 1  # the last position whose right neighbour exists
        k = 0 if limit < self._num else (limit - self._num) // self.src + 1
        if k:
            nums = self._num + self.src * np.arange(k, dtype="int64")
            idx = nums // self.dst
            frac = (nums % self.dst).astype("float32") / self.dst
            out = buf[idx] * (1.0 - frac) + buf[idx + 1] * frac
        else:
            out = np.zeros(0, dtype="float32")
        self._num += k * self.src
        drop = min(self._num // self.dst, n)  # the next position may lie beyond this block
        self._buf = buf[drop:]
        self._num -= drop * self.dst
        return out


def _to_int16(x: Any) -> Any:
    np = _np()
    return np.clip(np.rint(x), -32768, 32767).astype("<i2")


def _db_to_level_inverse(level: float) -> float:
    """Loudness on the meter's scale back to dBFS (echo levels can exceed 1)."""
    level = max(0.0, float(level))
    return LEVEL_FLOOR_DB + level * (LEVEL_CEIL_DB - LEVEL_FLOOR_DB)


# --------------------------------------------------------------------------- microphone


class MicStream:
    """Continuous microphone capture. Implements ``voxling.brain.live.base.Microphone``.

    ``start(on_chunk, on_level)`` opens the default input (or ``device``) and
    calls ``on_chunk`` with exactly ``chunk_ms`` of mono PCM16 at exactly
    ``rate``, and ``on_level`` with a smoothed 0..1 loudness 20 times a second.
    Both run on the audio thread: keep them quick (hand the bytes to a queue).

    A watchdog thread notices a device that went away (unplugged headset):
    it reopens the new default device once, and if that fails it stops and
    calls ``on_error`` (on the watchdog thread) with a sentence for the user.

    ``start`` and ``stop`` are thread-safe; ``stop`` is idempotent and may be
    called from any thread, including from inside ``on_chunk``.
    """

    def __init__(
        self,
        *,
        rate: int = INPUT_RATE,
        chunk_ms: int = 40,
        device: int | str | None = None,
        on_error: Callable[[str], None] | None = None,
        sd: Any = None,
        watch_s: float = 0.5,
        stall_s: float = 1.0,
        processor: Any = None,
    ) -> None:
        self._rate = int(rate)
        # Each chunk goes through ``processor.process(pcm) -> pcm`` (the echo canceller) before on_chunk.
        self.processor = processor
        self._chunk = max(1, self._rate * int(chunk_ms) // 1000)  # samples per chunk
        self._device = device
        self._on_error = on_error
        self._sd_injected = sd
        self._watch_s = watch_s  # 0 disables the watchdog thread (tests call _check)
        self._stall_s = stall_s
        self._api = threading.RLock()  # serialises start / stop / recovery
        self._stream: Any = None
        self._running = False
        self._gen = 0  # bumped on every start/stop, so a stale stream or watchdog does nothing
        self._stop_evt = threading.Event()
        self._on_chunk: Callable[[bytes], None] | None = None
        self._on_level: Callable[[float], None] | None = None
        self._good: tuple[int, int] | None = None
        # Conversion state: touched by the audio callback, and by _open while no stream runs.
        self._dev_rate = self._rate
        self._dev_ch = 1
        self._resampler: _Resampler | None = None
        self._carry: Any = None
        self._level_buf: Any = None
        self._level = 0.0
        self._last_block_at = 0.0
        self._blocks = 0
        self._reopened = False
        self._in_callback: int | None = None  # thread id while a callback is running
        self._may_refresh = sd is None  # restart PortAudio to find a new device (never with a fake one)

    # ---- Microphone protocol

    @property
    def running(self) -> bool:
        return self._running

    @property
    def device_format(self) -> tuple[int, int]:
        """(rate, channels) the device is actually running at."""
        return self._dev_rate, self._dev_ch

    def start(self, on_chunk: Callable[[bytes], None], on_level: Callable[[float], None] | None = None) -> None:
        """Begin capturing. Raises ``MicError`` (a sentence for the user) if the microphone cannot open."""
        with self._api:
            self._on_chunk, self._on_level = on_chunk, on_level
            if self._running:
                return
            self._reopened = False
            self._gen += 1
            self._running = True  # before opening, so the first block is not thrown away
            try:
                self._open()
            except BaseException:
                self._running = False
                raise
            self._stop_evt = threading.Event()
            if self._watch_s > 0:
                threading.Thread(
                    target=self._watch, args=(self._gen, self._stop_evt), name="voxling-mic-watch", daemon=True
                ).start()

    def stop(self) -> None:
        """Stop capturing and release the device. Idempotent; never raises."""
        if self._in_callback == threading.get_ident():
            # Called from on_chunk: no more chunks from now on, but PortAudio cannot close a
            # stream from inside its own callback, so the closing happens on another thread.
            self._running = False
            self._stop_evt.set()
            threading.Thread(target=self.stop, name="voxling-mic-close", daemon=True).start()
            return
        with self._api:
            self._running = False
            self._gen += 1
            self._stop_evt.set()
            stream, self._stream = self._stream, None
            # Closed before start() can run again: start() resets the conversion state the old
            # stream's last callback may still be using.
            if stream is not None:
                close_stream(stream)

    # ---- internals

    def _sd(self) -> Any:
        return self._sd_injected if self._sd_injected is not None else _sounddevice()

    def _alive(self) -> bool:
        try:
            return self._stream is not None and bool(self._stream.active)
        except Exception:
            return False

    def _open(self) -> None:
        sd = self._sd()
        with _pa_lock:
            try:
                self._open_any(sd)
            except Exception as first:
                if self._sd_injected is None and refresh_devices():  # device list may be stale
                    try:
                        self._open_any(sd)
                    except Exception as second:
                        raise _mic_error(second) from second
                else:
                    raise _mic_error(first) from first
        log.debug("live microphone open (%d Hz, %d ch)", self._dev_rate, self._dev_ch)

    def _open_any(self, sd: Any) -> None:
        """Try the wanted rate in mono, then the device's own rate, then its own channel count."""
        formats: list[tuple[int, int]] = [self._good] if self._good else []
        if (self._rate, 1) not in formats:
            formats.append((self._rate, 1))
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
                        raise query_error from exc
                    native = int(round(float(info.get("default_samplerate") or self._rate)))
                    max_ch = int(info.get("max_input_channels") or 0)
                    if max_ch < 1:
                        raise
                    for fmt in ((native, 1), (native, min(2, max_ch))):
                        if fmt not in formats:
                            formats.append(fmt)
        assert last is not None
        raise last

    def _open_as(self, sd: Any, rate: int, channels: int) -> None:
        np = _np()
        self._dev_rate, self._dev_ch = rate, channels
        self._resampler = _Resampler(rate, self._rate) if rate != self._rate else None
        self._carry = np.zeros(0, dtype="<i2")
        self._level_buf = np.zeros(0, dtype="float32")
        self._level = 0.0
        self._blocks = 0
        self._last_block_at = time.monotonic()
        block = max(1, rate * self._chunk // self._rate)  # one device block per chunk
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
        """Runs on the PortAudio thread for every block. Must stay quick and never block."""
        if not self._running:
            return
        self._in_callback = threading.get_ident()
        try:
            self._last_block_at = time.monotonic()
            self._blocks += 1
            np = _np()
            data = bytes(indata)
            if self._dev_ch > 1:
                data = to_mono(data, self._dev_ch)
            x = np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2")
            if self._resampler is not None:
                x = _to_int16(self._resampler.push(x.astype("float32")))
            carry = np.concatenate((self._carry, x)) if len(self._carry) else x
            n = len(carry) // self._chunk
            on_chunk = self._on_chunk
            for i in range(n):
                if not self._running:
                    break
                chunk = carry[i * self._chunk : (i + 1) * self._chunk].tobytes()
                processor = self.processor
                if processor is not None:
                    try:
                        chunk = processor.process(chunk)
                    except Exception:
                        log.debug("microphone processor failed", exc_info=True)
                if on_chunk is not None:
                    try:
                        on_chunk(chunk)
                    except Exception:
                        log.debug("on_chunk failed", exc_info=True)
            self._carry = carry[n * self._chunk :].copy()
            self._meter(x)
        except Exception:
            log.debug("microphone callback failed", exc_info=True)
        finally:
            self._in_callback = None

    def _meter(self, x: Any) -> None:
        on_level = self._on_level
        np = _np()
        buf = np.concatenate((self._level_buf, x.astype("float32")))
        win = max(1, self._rate // LEVELS_PER_SECOND)
        n = len(buf) // win
        for i in range(n):
            if on_level is None or not self._running:
                break
            w = buf[i * win : (i + 1) * win]
            ms = float(np.dot(w, w)) / len(w)
            db = -120.0 if ms <= 0 else max(-120.0, 10.0 * float(np.log10(ms / (32768.0 * 32768.0))))
            raw = level_from_db(db)
            self._level = raw if raw >= self._level else self._level * 0.65 + raw * 0.35
            try:
                on_level(self._level)
            except Exception:
                log.debug("on_level failed", exc_info=True)
        self._level_buf = buf[n * win :]

    # ---- device loss

    def _watch(self, gen: int, stop_evt: threading.Event) -> None:
        while not stop_evt.wait(self._watch_s):
            if gen != self._gen:
                return
            try:
                if not self._check():
                    return
            except Exception:
                log.debug("microphone watchdog failed", exc_info=True)
            gen = self._gen  # a successful reopen keeps the same watchdog

    def _check(self, now: float | None = None) -> bool:
        """Is the stream healthy? If not, reopen once; on failure stop and report. False when stopped."""
        failed = False
        with self._api:
            if not self._running:
                return False
            now = time.monotonic() if now is None else now
            if self._alive() and now - self._last_block_at <= self._stall_s:
                return True
            gave_up = self._reopened and self._blocks == 0  # the reopened device never delivered
            log.warning("live microphone stopped delivering audio; %s", "giving up" if gave_up else "reopening")
            self._close()
            if not gave_up:
                # Pick up the new default device. Skipped while a speaker is open...
                refreshed = self._may_refresh and refresh_devices()
                try:
                    self._open()
                    self._reopened = True
                    return True
                except Exception:
                    # ...so if the old device list does not work, the speaker is paused for a re-scan.
                    if self._may_refresh and not refreshed and _refresh_pausing_speakers():
                        try:
                            self._open()
                            self._reopened = True
                            return True
                        except Exception:
                            log.warning("could not reopen the microphone", exc_info=True)
                    else:
                        log.warning("could not reopen the microphone", exc_info=True)
            self._running = False
            self._gen += 1
            self._stop_evt.set()
            failed = True
        if failed and self._on_error is not None:
            try:
                self._on_error(MIC_LOST_LIVE)
            except Exception:
                log.debug("on_error failed", exc_info=True)
        return False


# --------------------------------------------------------------------------- speaker


class SpeakerStream:
    """Continuous playback. Implements ``voxling.brain.live.base.Speaker``.

    ``play`` resamples (when the device runs at another rate) and queues, then
    returns at once; the PortAudio callback drains the queue in 20 ms blocks.
    When the queue runs dry the output is silence: the last 3 ms before it
    are faded out and the next audio fades in over 5 ms, so there are no
    clicks. ``flush`` keeps only the next 8 ms, fades them out and drops the
    rest. The queue holds at most ``max_seconds``; more is dropped.

    ``hold`` pauses the voice: the next 20 ms fade out, and stay in the queue.
    ``resume`` (or ``HOLD_MAX_S`` without one, so that a microphone that went
    away never leaves Voxling mute) plays the same 20 ms again, fading in, and
    goes on: nothing is lost, and no part of a word is heard twice. What is held
    back still counts as ``pending_ms``, and not as ``playing``. ``keep`` drops
    the end of the queue only.

    ``play``, ``flush``, ``hold``, ``resume``, ``keep``, ``pending_ms``, ``level`` and
    ``playing`` may be called from any thread. ``start``/``stop`` are thread-safe; ``stop`` is idempotent.
    """

    BLOCK_MS = 20
    FADE_IN_MS = 5
    FADE_OUT_MS = 8
    TAIL_FADE_MS = 3
    HOLD_FADE_MS = 20
    HOLD_MAX_S = 4.0
    ECHO_REFERENCE_S = 0.12  # cover the microphone's capture block and input latency
    AUDIBLE = 33.0  # about -60 dBFS: quieter than this is silence for ``playing``

    def __init__(
        self,
        *,
        rate: int = OUTPUT_RATE,
        device: int | str | None = None,
        max_seconds: float = 60.0,
        sd: Any = None,
        echo_sink: Any = None,
    ) -> None:
        self._rate = int(rate)
        self._device = device
        # Every block played goes to ``echo_sink.render(samples, rate)`` too: the echo canceller's reference.
        self.echo_sink = echo_sink
        self._max_seconds = max_seconds
        self._sd_injected = sd
        self._api = threading.RLock()
        self._feed = threading.Lock()  # play / flush: the resampler and ordering of appends
        self._q_lock = threading.Lock()  # the queue and envelope, shared with the callback
        self._stream: Any = None
        self._out_rate = self._rate
        self._out_ch = 1
        self._resampler: _Resampler | None = None
        self._q: deque[Any] = deque()
        self._head = 0  # samples already used from self._q[0]
        self._queued = 0
        self._played_s = 0.0  # seconds of queued audio given to the device since this object was made ...
        self._played_at = 0.0  # ... and when the last of it was
        self._gain = 0.0  # envelope gain reached at the end of the last sample played
        self._fade_left = 0  # samples of the flush fade-out still to play
        self._fade_step = 0.0
        self._held_at: float | None = None  # paused since then (``hold``)
        self._hold_faded = False  # ... and the fade-out has been played: only silence comes out
        self._fade_in_ms = float(self.FADE_IN_MS)  # the next fade-in's length (longer after a pause)
        self._sound_until = 0.0
        self._level = 0.0
        self._echo_levels: tuple[tuple[float, float], ...] = ()  # (expiry, level) per audible block
        self._latency = 0.05
        self._dropped_warned = False
        self._clock: Callable[[], float] = time.monotonic
        self._paused = False  # closed for a device re-scan, to open again after it (unless stopped meanwhile)

    # ---- Speaker protocol

    def start(self) -> None:
        """Open the default output (or ``device``). Raises ``SpeakerError`` with a sentence for the user."""
        with self._api:
            self._paused = False
            if self._stream is not None:
                return
            sd = self._sd_injected if self._sd_injected is not None else _speaker_sd()
            with _pa_lock:
                try:
                    self._open_as(sd, self._rate, 1)
                except Exception as first:
                    try:
                        info = sd.query_devices(self._device, "output")
                        if int(info.get("max_output_channels") or 0) < 1:
                            raise SpeakerError(NO_SPEAKER)
                        native = int(round(float(info.get("default_samplerate") or 48000)))
                        out_ch = max(1, min(2, int(info.get("max_output_channels") or 2)))
                        self._open_as(sd, native, out_ch)
                    except SpeakerError:
                        raise
                    except Exception as second:
                        raise _speaker_error(second) from first
            _speakers.add(self)
            log.debug("live speaker open (%d Hz, %d ch)", self._out_rate, self._out_ch)

    def stop(self) -> None:
        """Stop playback, drop the queue and release the device. Idempotent; never raises."""
        with self._api:
            self._paused = False  # a re-scan in progress must not open it again
            stream, self._stream = self._stream, None
            self.flush(fade=False)
            self._sound_until = 0.0
            self._level = 0.0
            self._echo_levels = ()
            # Closed before start() can run again: start() changes the rate and channel count the
            # old stream's last callback may still be using.
            if stream is not None:
                close_stream(stream)

    def _pause(self) -> bool:
        """Close the device but keep the queue (for a device re-scan). False when it was not open."""
        with self._api:
            stream, self._stream = self._stream, None
            if stream is None:
                return False
            close_stream(stream)
            self._paused = True
            return True

    def _resume(self) -> None:
        """Open again after ``_pause``, unless ``stop`` (or ``start``) came in between."""
        with self._api:
            if not self._paused:
                return
            self._paused = False
            self.start()

    def play(self, pcm: bytes) -> None:
        """Queue mono PCM16 at ``rate``. Returns at once."""
        if not pcm:
            return
        np = _np()
        x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype("float32")
        with self._feed:
            if self._resampler is not None:
                x = self._resampler.push(x)
            if not len(x):
                return
            with self._q_lock:  # the audio thread waits on this lock: nothing slow in here, not even a log line
                room = int(self._max_seconds * self._out_rate) - self._queued
                dropped = room < len(x)
                if room > 0:
                    if dropped:
                        x = x[:room]
                    self._q.append(x)
                    self._queued += len(x)
        if dropped:
            self._warn_dropped()

    def flush(self, fade: bool = True) -> None:
        """Drop everything queued. With ``fade``, the next 8 ms fade out first (no click)."""
        np = _np()
        with self._feed:
            if self._resampler is not None:
                self._resampler = _Resampler(self._resampler.src, self._resampler.dst)
            with self._q_lock:
                keep = min(self._queued, max(1, self._out_rate * self.FADE_OUT_MS // 1000)) if fade else 0
                if self._gain <= 0.0:
                    keep = 0  # nothing audible: nothing to fade
                kept = self._take(keep) if keep else np.zeros(0, dtype="float32")
                self._q.clear()
                self._head = 0
                self._queued = 0
                self._let_go()
                if len(kept):
                    self._q.append(kept)
                    self._queued = len(kept)
                    self._fade_left = len(kept)
                    self._fade_step = self._gain / len(kept)
                else:
                    self._fade_left = 0
                    self._gain = 0.0

    def hold(self) -> bool:
        """Pause: the voice fades out now and keeps its place. False when nothing is waiting to be played.
        Called again during a pause, it lasts ``HOLD_MAX_S`` from then on."""
        with self._q_lock:
            if self._held_at is None:
                if not self._queued or self._fade_left > 0:
                    return False
                self._hold_faded = self._gain <= 0.0
            self._held_at = self._clock()
            return True

    def resume(self) -> None:
        """Go on after ``hold``, from the sample where the voice began to fade out."""
        with self._q_lock:
            self._let_go()

    def _let_go(self) -> None:
        """No longer paused. Call with ``_q_lock`` held."""
        if self._held_at is not None:
            self._held_at = None
            if self._hold_faded:
                self._fade_in_ms = float(self.HOLD_FADE_MS)
            self._hold_faded = False

    def keep(self, position: float) -> None:
        """Drop what is queued after this place in the voice (seconds, counted as ``voice_position`` does); the last
        20 ms before it fade out."""
        np = _np()
        with self._feed:
            if self._resampler is not None:
                self._resampler = _Resampler(self._resampler.src, self._resampler.dst)
            with self._q_lock:
                n = max(0, int(round((position - self._played_s) * self._out_rate)))
                if n >= self._queued:
                    return
                kept = self._take(n).copy()
                self._q.clear()
                self._head = self._queued = 0
                if len(kept):
                    m = min(len(kept), max(1, self._out_rate * self.HOLD_FADE_MS // 1000))
                    kept[-m:] *= np.linspace(1.0, 0.0, m, dtype="float32")
                    self._q.append(kept)
                    self._queued = len(kept)

    @property
    def held(self) -> bool:
        """Paused by ``hold``, with the rest of the voice still to come."""
        return self._held_at is not None and self._queued > 0

    @property
    def playing(self) -> bool:
        """Non-silent audio is coming out of the speaker now (allowing for the output latency)."""
        return self._stream is not None and self._clock() < self._sound_until

    def level(self) -> float:
        """Loudness of what is leaving the speaker now, 0..1 (smoothed; 0 when silent)."""
        return self._level if self.playing else 0.0

    def echo_reference(self) -> tuple[bool, float]:
        """Loudest playback block that can overlap the most recent microphone chunk."""
        if self._stream is None:
            return False, 0.0
        now = self._clock()
        levels = [level for until, level in self._echo_levels if until > now]
        return bool(levels), max(levels, default=0.0)

    def pending_ms(self) -> float:
        """How much audio is queued and not yet played, in milliseconds."""
        return self._queued * 1000.0 / self._out_rate

    def voice_position(self) -> tuple[float, float]:
        """(heard, end): seconds of queued audio that have left the speaker since this object was made, and the same
        count at the end of the queue. ``heard`` stands still while nothing plays; audio dropped by ``flush`` never
        counts, so ``end`` falls back then. The live caption shows each word when ``heard`` reaches it."""
        with self._q_lock:
            played, at = self._played_s, self._played_at
            end = played + self._queued / self._out_rate
        under_way = max(0.0, self._latency - max(0.0, self._clock() - at))  # given to the device, not heard yet
        return max(0.0, played - under_way), end

    @property
    def device_format(self) -> tuple[int, int]:
        """(rate, channels) the output device is actually running at."""
        return self._out_rate, self._out_ch

    # ---- internals

    def _warn_dropped(self) -> None:
        if not self._dropped_warned:
            self._dropped_warned = True
            log.warning("speaker queue is full (%.0f s); dropping audio", self._max_seconds)

    def _open_as(self, sd: Any, rate: int, channels: int) -> None:
        with self._feed:
            with self._q_lock:
                if rate != self._out_rate:
                    # Audio already queued was converted for the old rate; it is dropped.
                    self._q.clear()
                    self._head = self._queued = 0
                self._out_rate, self._out_ch = rate, channels
                self._resampler = _Resampler(self._rate, rate) if rate != self._rate else None
                self._gain = 0.0
                self._fade_left = 0
        block = max(1, rate * self.BLOCK_MS // 1000)
        self._stream = open_stream(
            lambda: sd.RawOutputStream(
                samplerate=rate,
                channels=channels,
                dtype="int16",
                blocksize=block,
                device=self._device,
                latency="low",
                callback=self._callback,
            )
        )
        try:
            latency = float(getattr(self._stream, "latency", 0.05))
            self._latency = latency if 0.0 <= latency < 2.0 else 0.05
        except Exception:
            self._latency = 0.05

    def _take(self, n: int) -> Any:
        """Remove up to ``n`` samples from the front of the queue. Call with ``_q_lock`` held."""
        np = _np()
        parts = []
        need = n
        while need > 0 and self._q:
            first = self._q[0]
            avail = len(first) - self._head
            m = min(avail, need)
            parts.append(first[self._head : self._head + m])
            self._head += m
            need -= m
            if self._head >= len(first):
                self._q.popleft()
                self._head = 0
        got = n - need
        self._queued -= got
        if not parts:
            return np.zeros(0, dtype="float32")
        return parts[0] if len(parts) == 1 else np.concatenate(parts)

    def _fading_to_hold(self, frames: int) -> Any:
        """The samples that fade out as a pause begins, left in the queue; none once they were played.
        Call with ``_q_lock`` held."""
        np = _np()
        if self._hold_faded:
            return np.zeros(0, dtype="float32")
        self._hold_faded = True
        want = min(frames, max(1, self._out_rate * self.HOLD_FADE_MS // 1000))
        x = self._take(want)
        if len(x):  # back to the front: ``resume`` starts with them
            rest = self._q.popleft()[self._head:] if self._q and self._head else None
            if rest is not None and len(rest):
                self._q.appendleft(rest)
            self._head = 0
            self._q.appendleft(x)
            self._queued += len(x)
        return x

    def _callback(self, outdata: Any, frames: int, time_info: Any, status: Any) -> None:
        """Runs on the PortAudio thread every 20 ms. Fills ``outdata``; never blocks for long."""
        np = _np()
        try:
            out = np.zeros(frames, dtype="float32")
            with self._q_lock:
                if self._held_at is not None and self._clock() - self._held_at > self.HOLD_MAX_S:
                    self._let_go()
                x = self._fading_to_hold(frames) if self._held_at is not None else self._take(frames)
                n = len(x)
                if n and self._held_at is not None:
                    # Paused: this much fades out, and is still in the queue for ``resume``.
                    out[:n] = x * np.linspace(self._gain, 0.0, n, dtype="float32")
                    self._gain, self._fade_left = 0.0, 0
                elif n:
                    self._played_s += n / self._out_rate
                    self._played_at = self._clock() + n / self._out_rate
                    env = np.empty(n, dtype="float32")
                    i = 0
                    if self._fade_left > 0:
                        m = min(n, self._fade_left)
                        env[:m] = np.maximum(0.0, self._gain - self._fade_step * np.arange(1, m + 1))
                        self._gain = float(env[m - 1])
                        self._fade_left -= m
                        if self._fade_left == 0:
                            self._gain = 0.0
                        i = m
                    if i < n:
                        step = 1.0 / max(1.0, self._out_rate * self._fade_in_ms / 1000)
                        env[i:] = np.minimum(1.0, self._gain + step * np.arange(1, n - i + 1))
                        self._gain = float(env[-1])
                        if self._gain >= 1.0:
                            self._fade_in_ms = float(self.FADE_IN_MS)
                    out[:n] = x * env
                    if self._queued == 0:
                        # Ran dry (an underrun or the end of a reply): fade the last few ms to zero.
                        k = min(n, max(1, self._out_rate * self.TAIL_FADE_MS // 1000))
                        out[n - k : n] *= np.linspace(1.0, 0.0, k, dtype="float32")
                        self._gain = 0.0
                        self._fade_left = 0
                else:
                    self._gain = 0.0
                    self._fade_left = 0
            pcm = _to_int16(out)
            if self._out_ch > 1:
                pcm = np.repeat(pcm, self._out_ch)
            outdata[:] = pcm.tobytes()
            sink = self.echo_sink
            if sink is not None:
                try:
                    sink.render(out, self._out_rate)
                except Exception:
                    log.debug("echo reference failed", exc_info=True)
            peak = float(np.max(np.abs(out))) if frames else 0.0
            ms = float(np.dot(out, out)) / max(1, frames)
            db = -120.0 if ms <= 0 else max(-120.0, 10.0 * float(np.log10(ms / (32768.0 * 32768.0))))
            if peak > self.AUDIBLE:
                now = self._clock()
                self._sound_until = now + frames / self._out_rate + self._latency
                level = max(0.0, (db - LEVEL_FLOOR_DB) / (LEVEL_CEIL_DB - LEVEL_FLOOR_DB))
                recent = tuple(item for item in self._echo_levels if item[0] > now)
                self._echo_levels = (*recent, (self._sound_until + self.ECHO_REFERENCE_S, level))
            raw = level_from_db(db)
            self._level = raw if raw >= self._level else self._level * 0.6 + raw * 0.4
        except Exception:
            log.debug("speaker callback failed", exc_info=True)
            try:
                outdata[:] = bytes(len(outdata))
            except Exception:
                pass


def _speaker_sd() -> Any:
    try:
        return _sounddevice()
    except MicError as exc:
        text = str(exc)
        raise SpeakerError(NO_AUDIO_SPEAKER if text == NO_AUDIO else text.replace("the microphone", "sound")) from exc


def _speaker_error(exc: BaseException) -> SpeakerError:
    text = str(exc).lower()
    if "querying device" in text or "no default" in text or "invalid device" in text or "device unavailable" in text:
        return SpeakerError(NO_SPEAKER)
    return SpeakerError(SPEAKER_BLOCKED)


# --------------------------------------------------------------------------- speech detector


class SpeechDetector:
    """Is the user talking? Energy based, for the interface only (the service has its own).

    Works on 20 ms frames. The background level is the 10th percentile of the
    last second, so it follows a fan switching on or a noisy room within about
    a second, while the gaps between syllables keep it at the room's level
    during speech. Speech starts after ``start_ms`` of frames 10 dB above the
    background and ends after ``end_ms`` below a lower (6 dB) line: two
    thresholds and two timers, so it does not flutter. A 10 ms click never
    lasts long enough to count.
    """

    FRAME_MS = 20
    WINDOW_MS = 1000
    ON_MARGIN_DB = 10.0
    OFF_MARGIN_DB = 6.0
    FLOOR_DB = -50.0  # nothing quieter than this is speech
    CEIL_DB = -20.0  # however noisy the room, this loud is speech

    def __init__(self, rate: int = INPUT_RATE, *, start_ms: int = 120, end_ms: int = 550) -> None:
        self._rate = int(rate)
        self._step = max(1, self._rate * self.FRAME_MS // 1000)
        self._start_frames = max(1, -(-start_ms // self.FRAME_MS))
        self._end_frames = max(1, -(-end_ms // self.FRAME_MS))
        self._hist: deque[float] = deque(maxlen=self.WINDOW_MS // self.FRAME_MS)
        self.reset()

    def reset(self) -> None:
        np = _np()
        self._hist.clear()
        self._rest = np.zeros(0, dtype="float32")
        self._speaking = False
        self._run = 0
        self._quiet = 0
        self.noise_db = -120.0  # the current background estimate

    @property
    def speaking(self) -> bool:
        return self._speaking

    def feed(self, pcm: bytes) -> str | None:
        """Add audio. Returns "start" or "end" when that happened in this audio, else None.

        Feed ~40 ms at a time; if one call holds both a start and an end, the
        last one is returned (``speaking`` is always current).
        """
        np = _np()
        x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype("float32")
        buf = np.concatenate((self._rest, x)) if len(self._rest) else x
        n = len(buf) // self._step
        self._rest = buf[n * self._step :]
        if n == 0:
            return None
        frames = buf[: n * self._step].reshape(n, self._step)
        mean_sq = (frames * frames).mean(axis=1) / (32768.0 * 32768.0)
        dbs = 10.0 * np.log10(np.maximum(mean_sq, 1e-12))
        event: str | None = None
        for db in dbs.tolist():
            self._hist.append(db)
            if len(self._hist) < 5:
                continue
            self.noise_db = float(np.percentile(np.fromiter(self._hist, dtype="float64"), 10))
            on = min(self.CEIL_DB, max(self.FLOOR_DB, self.noise_db + self.ON_MARGIN_DB))
            off = on - (self.ON_MARGIN_DB - self.OFF_MARGIN_DB)
            if not self._speaking:
                self._run = self._run + 1 if db > on else 0
                if self._run >= self._start_frames:
                    self._speaking, self._quiet, event = True, 0, "start"
            else:
                self._quiet = 0 if db > off else self._quiet + 1
                if self._quiet >= self._end_frames:
                    self._speaking, self._run, event = False, 0, "end"
        return event


# --------------------------------------------------------------------------- echo guard


class EchoGuard:
    """Keeps Voxling from hearing its own voice through the speakers and interrupting itself.

    This is a gate, not acoustic echo cancellation: each microphone chunk is
    passed unchanged or replaced with silence of the same length.

    * "headphones": always passes the microphone through.
    * "speakers": while the speaker plays, and for 250 ms after it stops, a
      chunk passes only when the user is clearly louder than the echo. The
      echo is predicted as the recent speaker loudness plus a learned
      speaker-to-microphone coupling (learned while the speaker plays and the
      gate is closed, so presumably only the echo is heard). The microphone
      must be ``margin_db`` above that, and above the room noise, for
      ``open_chunks`` chunks in a row; then the gate stays open until the
      user's voice has not stood out for 500 ms. So the user can still
      interrupt by speaking up, and the first ~80 ms of that are lost.
      ``heard_user`` is True for the chunk that opened it so: the user talks
      over Voxling, and the conversation stops Voxling's voice.
      The coupling is learned while the gate is closed, which is not always
      echo alone: a microphone far above the predicted echo (but not loud
      enough to open the gate) is as likely the user speaking softly, so the
      estimate rises more slowly then, and never more than ``RISE_PER_STRETCH_DB`` above its lowest
      value while one stretch of Voxling's speech plays. Without that bound, a
      user talking over Voxling just below the line taught the guard that their
      voice was echo, and the line rose with them until nothing they said
      could open it.
    * "auto": "headphones" when the default output's name looks like a
      headset, "speakers" otherwise.

    With an echo canceller (``canceller``, while its ``active`` is True) the
    microphone has already lost most of Voxling's voice, so the same gate works
    on the echo that is left: its coupling is learned separately (it starts at
    ``AEC_START_COUPLING_DB`` and may fall to ``AEC_LEARN_MIN_COUPLING_DB``), the
    margin is ``AEC_MARGIN_DB``, and the chunks held back while it decided to
    open go out with the one that opened it: nothing of the user's first words
    is lost. If the canceller fails, the old rules apply again at once.

    Call ``process`` from one thread (normally the microphone's audio thread).
    """

    TAIL_MS = 250.0
    HOLD_MS = 320.0  # the echo of a loud moment lingers (output latency, room)
    CLOSE_MS = 500.0
    CLOSE_HYSTERESIS_DB = 4.0
    MIN_OPEN_DB = -50.0
    LEARN_MIN_SPEAKER_DB = -45.0  # learn the coupling only from clearly audible output
    LEARN_MIN_COUPLING_DB = -32.0  # silence or a delayed echo must not make the gate too permissive
    RISE_NEAR_DB = 4.0  # echo up to this much above the estimate is learned quickly (the volume went up)
    RISE_PER_STRETCH_DB = 3.0  # the most the estimate rises while one stretch of Voxling's speech plays
    # With echo cancellation (tuned on the measurements in docs/fix-log.md, "Echo cancellation"). Until the
    # canceller is warm (it has heard a few seconds of Voxling) the coupling learns as without it.
    AEC_LEARN_MIN_COUPLING_DB = -40.0  # once warm, what is left of the echo can sink into the room's noise
    AEC_LEARN_IN_NOISE = True  # once warm, a chunk at the noise floor is learned from too
    # What is left of the echo comes in short bursts (a word WebRTC had not learned yet): the estimate may
    # rise further within one stretch than without cancellation. The user's voice is far above it.
    AEC_RISE_PER_STRETCH_DB = 10.0
    AEC_MARGIN_DB = 8.0
    AEC_OPEN_CHUNKS = 3
    AEC_LEAD_CHUNKS = 2  # chunks before the first loud one that go out too (the start of the first word)

    def __init__(
        self,
        mode: str = "auto",
        *,
        rate: int = INPUT_RATE,
        margin_db: float = 9.5,
        open_chunks: int = 3,
        output_name: str | None = None,
        sd: Any = None,
        canceller: Any = None,
    ) -> None:
        if mode not in ("auto", "headphones", "speakers"):
            raise ValueError(f"unknown echo guard mode: {mode!r}")
        self.mode = mode
        self._rate = int(rate)
        self.margin_db = margin_db
        self.open_chunks = max(1, int(open_chunks))
        self._sd = sd
        self._output_name = output_name
        self._effective = ""
        self.refresh(output_name)
        self.canceller = canceller
        self.judge: Any = None  # a ``judge.SpeechJudge`` for what this guard lets through (``echo.make_echo_parts``)
        self.coupling_db = 0.0  # echo at the mic minus speaker level; starts high (safe) and learns down
        self.aec_coupling_db = 0.0  # the same, for what echo cancellation leaves
        self._aec_stretch_low = self.aec_coupling_db
        self.noise_db = -60.0  # room noise at the mic while the speaker is quiet
        self._stretch_low = self.coupling_db  # the lowest estimate in this stretch of Voxling's speech
        self.heard_user = False  # the last chunk opened the gate for the user's voice over Voxling's
        self.reset()

    def reset(self) -> None:
        """Forget the current state (not the learned echo level)."""
        self._ref: deque[tuple[float, float]] = deque()
        self._ref_ms = 0.0
        self._tail = 0.0
        self._held = False
        self._loud = 0
        self._quiet_ms = 0.0
        self._open = True
        self._held_back: deque[bytes] = deque()  # with echo cancellation: chunks not sent while deciding

    def shut(self) -> None:
        """What opened the gate was not the user (``judge``): close it now, not after ``CLOSE_MS``. Voxling's voice
        goes on, and what is left of its echo must not come through as the rest of that sound."""
        self._held, self._loud, self._quiet_ms = False, 0, 0.0

    @property
    def cancelling(self) -> bool:
        """Echo cancellation is working under this guard (speakers, and the canceller is active)."""
        c = self.canceller
        if c is None or self._effective == "headphones":
            return False
        try:
            return bool(c.active)
        except Exception:
            return False

    def refresh(self, output_name: str | None = None) -> None:
        """Re-read the default output device (call when Windows' default changes)."""
        if self.mode != "auto":
            self._effective = self.mode
            return
        name = output_name if output_name is not None else output_device_name(self._sd)
        self._output_name = name
        self._effective = "headphones" if looks_like_headset(name) else "speakers"

    @property
    def effective_mode(self) -> str:
        """"headphones" or "speakers"."""
        return self._effective

    @property
    def output_name(self) -> str:
        return self._output_name or ""

    @property
    def open(self) -> bool:
        """Is the microphone being let through right now."""
        return self._open

    def describe(self) -> str:
        """One plain sentence for the settings screen."""
        name = f" ({self._output_name})" if self.mode == "auto" and self._output_name else ""
        if self._effective == "headphones":
            lead = "Headphones found" if self.mode == "auto" else "Using headphones"
            return f"{lead}{name}: Voxling hears only you, so you can talk over it at any time."
        if self.cancelling:
            return (
                f"Using speakers{name} with echo cancellation: Voxling removes its own voice from the "
                "microphone, so you can talk over it at a normal voice."
            )
        return (
            f"Using speakers{name}: Voxling ignores its own voice and stops talking "
            "when you speak up clearly over it."
        )

    def process(self, pcm: bytes, speaker_playing: bool, speaker_level: float) -> bytes:
        """The chunk unchanged, or silence of the same length. With echo cancellation, the chunk that
        opens the gate comes with the ones held back before it (so it can be longer)."""
        self.heard_user = False
        if self._effective == "headphones":
            self._open = True
            self._held_back.clear()
            return pcm
        aec = self.cancelling
        margin = self.AEC_MARGIN_DB if aec else self.margin_db
        open_chunks = self.AEC_OPEN_CHUNKS if aec else self.open_chunks
        coupling = self.aec_coupling_db if aec else self.coupling_db
        dur = len(pcm) / 2 * 1000.0 / self._rate
        spk_db = _db_to_level_inverse(speaker_level) if speaker_playing else LEVEL_FLOOR_DB
        self._ref.append((dur, spk_db))
        self._ref_ms += dur
        while len(self._ref) > 1 and self._ref_ms - self._ref[0][0] >= self.HOLD_MS:
            self._ref_ms -= self._ref.popleft()[0]
        ref_db = max(db for _, db in self._ref)

        if speaker_playing:
            if self._tail <= 0.0:  # a new stretch of Voxling's speech
                self._stretch_low = self.coupling_db
                self._aec_stretch_low = self.aec_coupling_db
            self._tail = self.TAIL_MS
        else:
            self._tail = max(0.0, self._tail - dur)
        mic_db = rms_dbfs(pcm)
        if not speaker_playing and self._tail <= 0.0:
            # Nothing to guard against. Learn the room's noise while we are here.
            rate = 0.3 if mic_db < self.noise_db else 0.02
            self.noise_db += (mic_db - self.noise_db) * rate
            self._held, self._loud, self._quiet_ms, self._open = False, 0, 0.0, True
            if self._held_back:  # held back, then Voxling stopped: they are the user's (or the room's)
                pcm = b"".join(self._held_back) + pcm
                self._held_back.clear()
            return pcm

        threshold = max(self.MIN_OPEN_DB, self.noise_db + margin, ref_db + coupling + margin)
        opened = False
        if self._held:
            if mic_db >= threshold - self.CLOSE_HYSTERESIS_DB:
                self._quiet_ms = 0.0
            else:
                self._quiet_ms += dur
                if self._quiet_ms >= self.CLOSE_MS:
                    self._held, self._loud = False, 0
        elif mic_db > threshold:
            self._loud += 1
            if self._loud >= open_chunks:
                self._held, self._quiet_ms = True, 0.0
                self.heard_user = True
                opened = True
        else:
            self._loud = 0
            # Only an echo clearly above the room's noise says how loud the echo is. Once the canceller is
            # warm, the echo it leaves often sinks into the noise, and that is worth learning too.
            warm = aec and self.AEC_LEARN_IN_NOISE and self._warm()
            if ref_db >= self.LEARN_MIN_SPEAKER_DB and (warm or mic_db > self.noise_db + self.CLOSE_HYSTERESIS_DB):
                self._learn(aec, mic_db - ref_db)
        self._open = self._held
        if not aec:
            self._held_back.clear()
            return pcm if self._held else bytes(len(pcm))
        if opened:
            out = b"".join(self._held_back) + pcm
            self._held_back.clear()
            return out
        if self._held:
            return pcm
        # Closed: keep the chunks that could be the start of the user's words, send silence for now.
        self._held_back.append(pcm)
        while len(self._held_back) > self.AEC_LEAD_CHUNKS + max(0, self._loud):
            self._held_back.popleft()
        return bytes(len(pcm))

    def _warm(self) -> bool:
        try:
            return bool(getattr(self.canceller, "warm", True))
        except Exception:
            return False

    def _learn(self, aec: bool, observed: float) -> None:
        """Move the coupling estimate toward an observed (microphone - speaker) level, closed gate."""
        rise = self.RISE_PER_STRETCH_DB
        if aec:
            current, low = self.aec_coupling_db, self._aec_stretch_low
            floor = self.AEC_LEARN_MIN_COUPLING_DB if self._warm() else self.LEARN_MIN_COUPLING_DB
            rise = self.AEC_RISE_PER_STRETCH_DB
        else:
            current, floor, low = self.coupling_db, self.LEARN_MIN_COUPLING_DB, self._stretch_low
        obs = max(floor, observed)
        if obs <= current:
            rate = 0.1  # slower to fall
        elif obs <= current + self.RISE_NEAR_DB:
            rate = 0.5  # a little louder echo (the volume went up): quick to rise
        else:
            rate = 0.15  # far above the echo: as likely the user speaking softly, so slower
        learned = current + (obs - current) * rate
        if learned > current:
            learned = min(learned, max(current, low + rise))
        if aec:
            self.aec_coupling_db = learned
            self._aec_stretch_low = min(low, learned)
        else:
            self.coupling_db = learned
            self._stretch_low = min(low, learned)


def looks_like_headset(name: str) -> bool:
    """Does this output device name sound like headphones (so the mic cannot hear it)?"""
    low = (name or "").lower()
    return any(word in low for word in HEADSET_WORDS)


# --------------------------------------------------------------------------- device queries (open nothing)


def _full_output_name(sd: Any, name: str) -> str:
    """The MME API cuts names at 31 characters; find the full one if another API has it."""
    if len(name) < 31:
        return name
    try:
        for dev in sd.query_devices():
            other = str(dev.get("name", ""))
            if len(other) > len(name) and other.startswith(name) and int(dev.get("max_output_channels", 0)) > 0:
                return other
    except Exception:
        pass
    return name


def output_device_name(sd: Any = None) -> str:
    """The default output device's name, "" when unknown. Opens nothing."""
    try:
        sd = sd if sd is not None else _sounddevice()
        with _pa_lock:
            info = sd.query_devices(kind="output")
        if not info or int(info.get("max_output_channels", 0)) < 1:
            return ""
        return _full_output_name(sd, str(info.get("name", "")))
    except Exception:
        return ""


def _check_side(sd: Any, kind: str, rate: int) -> tuple[str, str]:
    """("ok" | "missing" | "refused", device name). Uses PortAudio's format check; opens nothing."""
    try:
        info = sd.query_devices(kind=kind)
    except Exception:
        return "missing", ""
    key = "max_input_channels" if kind == "input" else "max_output_channels"
    if not info or int(info.get(key, 0)) < 1:
        return "missing", ""
    name = str(info.get("name", ""))
    check = sd.check_input_settings if kind == "input" else sd.check_output_settings
    native = int(round(float(info.get("default_samplerate") or rate)))
    channels = min(2, int(info.get(key, 1)))
    for r, c in ((rate, 1), (native, 1), (native, channels)):
        try:
            check(device=None, channels=c, dtype="int16", samplerate=r)
            return "ok", name
        except Exception:
            continue
    return "refused", name


def stream_status(sd: Any = None) -> tuple[bool, str]:
    """Can Live mode open a microphone and a speaker? (usable, one plain sentence).

    Looks at the device list and asks PortAudio whether the formats would
    work; never opens a stream and never makes a sound.
    """
    injected = sd is not None
    try:
        sd = sd if injected else _sounddevice()
    except MicError as exc:
        return False, str(exc)
    with _pa_lock:
        if not injected:
            refresh_devices()  # see devices plugged in after launch (skipped while a stream is open)
        mic_state, mic_name = _check_side(sd, "input", INPUT_RATE)
        out_state, out_name = _check_side(sd, "output", OUTPUT_RATE)
    if mic_state == "missing":
        return False, NO_MIC
    if mic_state == "refused":
        return False, MIC_BLOCKED
    if out_state == "missing":
        return False, NO_SPEAKER
    if out_state == "refused":
        return False, SPEAKER_BLOCKED
    return True, f"Ready: listening on {mic_name}, speaking through {_full_output_name(sd, out_name)}."
