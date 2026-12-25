"""Spoken replies.

``make_tts(settings, secrets)`` returns an object with ``speak(text)`` (never
blocks) and ``stop()`` (silence at once, drop the queue).

How it works
------------
Text is cleaned (links become "link", markdown and coordinates go), split at
sentence boundaries, and queued. Two daemon threads do the rest:

  synth thread   text -> PCM in memory. Windows voices through WinRT
                 ``SpeechSynthesizer`` (a few milliseconds per sentence), or
                 OpenAI ``/audio/speech`` when ``tts`` is ``openai:<voice>``
                 (``openai:<voice>@<model>`` picks another model), or Gemini
                 text-to-speech when ``tts`` is ``gemini:<voice>``. ``match``
                 (the default) speaks with the conversation's provider and
                 voice (``live_voice``): Gemini or OpenAI, or the Windows voice
                 when no conversation can start. The silence voices put
                 around each sentence is trimmed.
  play thread    PCM -> the speakers through one sounddevice output stream,
                 written in 20 ms blocks so ``stop()`` cuts within ~20 ms and
                 the buffered rest is dropped (``abort``).

The synth thread runs one sentence ahead of playback, so sentences follow each
other without gaps and the first words start as soon as the first sentence is
rendered.

Fallbacks: a cloud voice (Gemini, OpenAI) failing -> the Windows voice. WinRT failing, or the output
stream failing -> SAPI speaks directly (``SAPI.SpVoice``, async and purge
flags), which needs neither WinRT nor PortAudio.

Windows 10 and 11: both ship the same OneCore voices, which is what WinRT
lists (checked on Windows 10 22H2). ``Options.SpeakingRate`` exists from
Windows 10 1709. As far as we know, the "natural" Narrator voices that
Windows 11 can download are not offered to WinRT or SAPI apps, so they do not
appear in ``list_voices``.

Manual check (speaks aloud; not run by tests):
    python -m voxling.voice.tts --say "hello"
Silent checks:
    python -m voxling.voice.tts --list
    python -m voxling.voice.tts --bench "Done. I opened Notepad."
"""
from __future__ import annotations

import logging
import math
import re
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Protocol, Sequence

from ..core.config import Settings
from ..core.types import TTS, ProviderError, SecretStore

log = logging.getLogger("voxling.voice.tts")

MIN_RATE, MAX_RATE = 0.5, 2.0
MAX_CHUNK_CHARS = 240  # longer sentences are cut at a comma or a space
MIN_CHUNK_CHARS = 20  # shorter sentences ride along with the next one
SYNTH_TIMEOUT_S = 15.0
MAX_QUEUED = 200  # sentences waiting to be spoken; more is dropped (nobody listens that far ahead)
IDLE_CLOSE_S = 1.0  # release the output device this long after the last word
OPENAI_TTS_MODEL = "gpt-4o-mini-tts"
OPENAI_TTS_VOICE = "alloy"
OPENAI_BASE_URL = "https://api.openai.com/v1"
# Gemini text-to-speech (Google's speech generation guide, checked 19 December 2026). Flash-Lite is the
# fast, low-cost one; the reply is a WAV file (24 kHz, mono, 16-bit) by default.
GEMINI_TTS_MODEL = "gemini-3.8-flash-lite-tts"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_TTS_RATE = 24000  # raw PCM (older models, or a streamed reply) comes at this rate
# The prebuilt voices of Gemini text-to-speech: the same names a Gemini conversation offers.
GEMINI_TTS_VOICES = frozenset((
    "Zephyr", "Puck", "Charon", "Kore", "Fenrir", "Leda", "Orus", "Aoede", "Callirrhoe", "Autonoe", "Enceladus",
    "Iapetus", "Umbriel", "Algieba", "Despina", "Erinome", "Algenib", "Rasalgethi", "Laomedeia", "Achernar",
    "Alnilam", "Schedar", "Gacrux", "Pulcherrima", "Achird", "Zubenelgenubi", "Vindemiatrix", "Sadachbia",
    "Sadaltager", "Sulafat",
))
OPENAI_MATCH_VOICE = "marin"  # what an OpenAI conversation speaks with when no voice is chosen
# A cloud voice gets the rest of a reply in pieces this long (the first sentence goes alone, so it
# starts soon): fewer requests, which keeps within the free tier's small per-minute limits.
CLOUD_GROUP_CHARS = 700


# --------------------------------------------------------------------------- text


_FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)
_MD_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_URL = re.compile(r"(?:(?:https?|ftp|file)://|www\.)[^\s<>\"'\]]+", re.I)
_HTML_TAG = re.compile(r"</?[A-Za-z][^<>]{0,60}>")
_WIN_PATH = re.compile(r"\b[A-Za-z]:\\(?:[\w.\- ()]+\\)*([\w.\-()]*)")
_PREP = r"(?:\s+(?:at|to|near|around|from|on|point|position|coordinates?))?"
_COORD_PAREN = re.compile(_PREP + r"\s*\(\s*-?\d{1,5}\s*,\s*-?\d{1,5}\s*\)", re.I)
_COORD_RECT = re.compile(r"\s*\[\s*-?\d{1,5}\s*,\s*-?\d{1,5}(?:\s+\d{1,5}\s*x\s*\d{1,5})?\s*\]", re.I)
_COORD_XY = re.compile(_PREP + r"\s*\bx\s*[=:]\s*-?\d{1,5}\s*,?\s*y\s*[=:]\s*-?\d{1,5}\b", re.I)
_COORD_BARE = re.compile(r"\s+at\s+\d{2,5},\s+\d{2,5}\b(?!\s*%)", re.I)  # "at 512, 300", not "1,000"
_ELEMENT_REF = re.compile(r"(?<![\w&])#(\d{1,4})\b")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+", re.M)
_QUOTE = re.compile(r"^\s{0,3}>\s?", re.M)
_BULLET = re.compile(r"^\s*(?:[-*+•●▪]|\d{1,2}[.)])\s+", re.M)
_TABLE_RULE = re.compile(r"^[\s|:\-]{3,}$", re.M)
_EMOJI = re.compile(
    "[\U0001f000-\U0001faff\U00002600-\U000027bf\U00002b00-\U00002bff\U0001f1e6-\U0001f1ff"
    "‍︎️⃣]"
)
_ARROWS = re.compile(r"\s*(?:[←-⇿]|->|=>)\s*")
_SENTENCE_PUNCT = ".!?:;,…؟۔،。！？"


def _url_to_word(match: re.Match[str]) -> str:
    url = match.group(0)
    tail = ""
    while url and url[-1] in ".,;:!?)":
        tail = url[-1] + tail
        url = url[:-1]
    return "link" + tail.replace(")", "")


def clean_for_speech(text: str) -> str:
    """Remove what should not be read aloud: links, markdown, coordinates, emoji, paths."""
    if not text:
        return ""
    t = _FENCE.sub(" code. ", text)
    t = _MD_IMAGE.sub(r"\1", t)
    t = _MD_LINK.sub(r"\1", t)
    t = _URL.sub(_url_to_word, t)
    t = _HTML_TAG.sub(" ", t)
    t = _WIN_PATH.sub(lambda m: m.group(1) or "the folder", t)
    t = _COORD_PAREN.sub("", t)
    t = _COORD_RECT.sub("", t)
    t = _COORD_XY.sub("", t)
    t = _COORD_BARE.sub("", t)
    t = _HEADING.sub("", t)
    t = _QUOTE.sub("", t)
    t = _TABLE_RULE.sub("", t)
    t = _BULLET.sub("", t)
    t = _ELEMENT_REF.sub(r"number \1", t)
    t = _EMOJI.sub("", t)
    t = _ARROWS.sub(", ", t)
    t = t.replace("|", ", ").replace("—", ", ").replace("–", ", ").replace("--", ", ")
    t = re.sub(r"[*`~^]", "", t)
    t = re.sub(r"[{}\[\]<>\\]", " ", t)
    t = t.replace("_", " ").replace("#", " ")
    # A line break is a pause: end each line but the last with a full stop unless it has one.
    lines = [ln.strip() for ln in t.splitlines() if ln.strip(" ,.")]
    t = " ".join(ln if ln[-1] in _SENTENCE_PUNCT or i == len(lines) - 1 else ln + "." for i, ln in enumerate(lines))
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"\s+([.,;:!?؟،])", r"\1", t)
    t = re.sub(r"(?:,\s*){2,}", ", ", t)
    t = re.sub(r",\s*([.!?])", r"\1", t)
    t = re.sub(r"\.(?:\s+\.)+", ".", t)
    return t.strip(" ,")


_ABBREVIATIONS = frozenset(
    "mr mrs ms dr prof sr jr st vs etc e.g i.e eg ie no inc ltd co approx fig dept est".split()
)
_BOUNDARY = re.compile(
    r"(?:[.!?…؟۔]+[\"'”’)\]]*(?=\s|\Z)|[。！？]+)"
)
_CLAUSE = re.compile(r"[,;:،、，；]\s")


def _sentences(text: str) -> list[str]:
    out: list[str] = []
    start = 0
    for m in _BOUNDARY.finditer(text):
        end = m.end()
        if m.group(0).startswith(".") and len(m.group(0).rstrip("\"'”’)]")) == 1:
            words = text[start : m.start()].split()
            word = words[-1].lower().lstrip("(\"'") if words else ""
            if word in _ABBREVIATIONS or (len(word) == 1 and word.isalpha() and words[-1].isupper()):
                continue  # "Dr. Smith", "J. Smith": not the end of a sentence
            if text[end:].lstrip()[:1].islower():
                continue  # "4 p.m. yesterday": a sentence does not start in lower case
        piece = text[start:end].strip()
        if piece:
            out.append(piece)
        start = end
    rest = text[start:].strip()
    if rest:
        out.append(rest)
    return out


def _cut_long(sentence: str, max_chars: int) -> list[str]:
    out: list[str] = []
    s = sentence
    while len(s) > max_chars:
        cut = -1
        for m in _CLAUSE.finditer(s, 0, max_chars):
            cut = m.end()
        if cut < max_chars // 3:
            cut = s.rfind(" ", 0, max_chars) + 1
        if cut <= 0:
            cut = max_chars
        out.append(s[:cut].strip())
        s = s[cut:].strip()
    if s:
        out.append(s)
    return out


def split_sentences(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    """Cut text into pieces to speak one after another, at sentence boundaries.

    Very short sentences are joined to the next one; a sentence longer than
    ``max_chars`` is cut at a comma, else at a space.
    """
    chunks: list[str] = []
    for sentence in _sentences(" ".join((text or "").split())):
        for piece in _cut_long(sentence, max_chars):
            if chunks and len(chunks[-1]) < MIN_CHUNK_CHARS and len(chunks[-1]) + 1 + len(piece) <= max_chars:
                chunks[-1] = chunks[-1] + " " + piece
            else:
                chunks.append(piece)
    return chunks


# --------------------------------------------------------------------------- language of the text


_SCRIPTS: tuple[tuple[str, tuple[tuple[int, int], ...], tuple[str, ...]], ...] = (
    ("arabic", ((0x0600, 0x06FF), (0x0750, 0x077F), (0x08A0, 0x08FF), (0xFB50, 0xFDFF), (0xFE70, 0xFEFF)),
     ("ar", "fa", "ur")),
    ("hebrew", ((0x0590, 0x05FF),), ("he",)),
    ("cyrillic", ((0x0400, 0x052F),), ("ru", "uk", "bg", "sr", "kk", "mk", "be")),
    ("greek", ((0x0370, 0x03FF),), ("el",)),
    ("devanagari", ((0x0900, 0x097F),), ("hi", "mr", "ne")),
    ("thai", ((0x0E00, 0x0E7F),), ("th",)),
    ("hangul", ((0xAC00, 0xD7AF), (0x1100, 0x11FF), (0x3130, 0x318F)), ("ko",)),
    ("kana", ((0x3040, 0x30FF),), ("ja",)),
    ("han", ((0x4E00, 0x9FFF), (0x3400, 0x4DBF)), ("zh", "ja")),
)
_SCRIPT_LANGS: dict[str, tuple[str, ...]] = {name: langs for name, _, langs in _SCRIPTS}
_NON_LATIN_LANGS = frozenset(lang for langs in _SCRIPT_LANGS.values() for lang in langs)


def dominant_script(text: str) -> str:
    """'latin', 'arabic', 'cyrillic', ... when most letters are in one script, else ''."""
    counts: dict[str, int] = {}
    total = 0
    for ch in text:
        if not ch.isalpha():
            continue
        total += 1
        cp = ord(ch)
        name = "latin" if cp < 0x0250 else ""
        if not name:
            for script, ranges, _ in _SCRIPTS:
                if any(lo <= cp <= hi for lo, hi in ranges):
                    name = script
                    break
        if name:
            counts[name] = counts.get(name, 0) + 1
    if total < 2 or not counts:
        return ""
    if counts.get("kana") and counts.get("han"):  # Japanese mixes kana and kanji
        counts["kana"] += counts.pop("han")
    best = max(counts, key=lambda k: counts[k])
    return best if counts[best] * 2 > total else ""


@dataclass(frozen=True)
class Voice:
    id: str
    name: str  # "Microsoft David - English (United States)"
    language: str  # BCP-47 tag, "en-US"


def _primary(language: str) -> str:
    return (language or "").lower().replace("_", "-").split("-", 1)[0]


def pick_voice(text: str, voices: Sequence[Voice], default_language: str, preferred: str = "") -> Voice | None:
    """A voice that can read ``text`` when the default one cannot; None means keep the default."""
    script = dominant_script(text)
    if not script:
        return None
    default = _primary(default_language)
    if script == "latin":
        if default not in _NON_LATIN_LANGS:
            return None
        able = [v for v in voices if _primary(v.language) not in _NON_LATIN_LANGS]
        order: tuple[str, ...] = ("en",)
    else:
        langs = _SCRIPT_LANGS[script]
        if default in langs:
            return None
        able = [v for v in voices if _primary(v.language) in langs]
        order = langs
    if not able:
        return None
    wanted = _primary(preferred)
    for lang in ((wanted,) if wanted else ()) + order:
        for v in able:
            if _primary(v.language) == lang:
                return v
    return able[0]


# --------------------------------------------------------------------------- audio


@dataclass
class Audio:
    """PCM16 little-endian, interleaved."""

    pcm: bytes
    rate: int
    channels: int = 1

    @property
    def seconds(self) -> float:
        return len(self.pcm) / (2 * self.channels * self.rate) if self.rate else 0.0


def parse_wav(data: bytes) -> Audio:
    """Read a 16-bit PCM WAV, tolerating streamed files whose sizes are not filled in."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("not a WAV file")
    pos = 12
    fmt: tuple[int, int, int, int] | None = None
    while pos + 8 <= len(data):
        tag = data[pos : pos + 4]
        size = int.from_bytes(data[pos + 4 : pos + 8], "little")
        body = pos + 8
        if tag == b"fmt " and body + 16 <= len(data):
            fmt = (
                int.from_bytes(data[body : body + 2], "little"),  # format tag
                int.from_bytes(data[body + 2 : body + 4], "little"),  # channels
                int.from_bytes(data[body + 4 : body + 8], "little"),  # sample rate
                int.from_bytes(data[body + 14 : body + 16], "little"),  # bits per sample
            )
        elif tag == b"data":
            if fmt is None:
                raise ValueError("WAV data came before its format")
            kind, channels, rate, bits = fmt
            if kind not in (1, 0xFFFE) or bits != 16 or channels < 1 or rate <= 0:
                raise ValueError("only 16-bit PCM WAV is supported")
            end = len(data) if size in (0, 0xFFFFFFFF) or body + size > len(data) else body + size
            frame = 2 * channels
            pcm = data[body:end]
            return Audio(pcm[: len(pcm) // frame * frame], rate, channels)
        pos = body + size + (size & 1)
    raise ValueError("WAV file has no audio data")


def trim_edges(audio: Audio, *, lead_ms: int = 10, tail_ms: int = 220, threshold: int = 80) -> Audio:
    """Cut the silence voices put around a sentence.

    Windows voices start with about 110 ms of silence and end with about
    760 ms. Dropping the first makes the first word come sooner; keeping
    ``tail_ms`` of the second leaves a natural pause before the next sentence.
    """
    if not audio.pcm:
        return audio
    import numpy as np

    frame = 2 * audio.channels
    loud = np.abs(np.frombuffer(audio.pcm, dtype="<i2").astype("int32")) > threshold
    hits = np.nonzero(loud)[0]
    if not len(hits):
        return Audio(b"", audio.rate, audio.channels)
    first = max(0, int(hits[0]) // audio.channels - audio.rate * lead_ms // 1000)
    last = min(len(audio.pcm) // frame, int(hits[-1]) // audio.channels + 1 + audio.rate * tail_ms // 1000)
    return Audio(audio.pcm[first * frame : last * frame], audio.rate, audio.channels)


class Player(Protocol):
    """Where PCM goes. All three methods are called on the play thread only."""

    def play(self, pcm: bytes, rate: int, channels: int, cancelled: Callable[[], bool]) -> bool:
        """Play to the end (True) or until ``cancelled()`` turns true (False). Blocks."""
        ...

    def halt(self) -> None:
        """Drop whatever is still buffered: silence now."""
        ...

    def close(self) -> None:
        """Release the output device."""
        ...


class SoundDevicePlayer:
    """Plays PCM through one PortAudio output stream that stays open between sentences."""

    BLOCK_MS = 20

    def __init__(self, sd: Any = None, device: int | str | None = None) -> None:
        self._sd_injected = sd
        self._device = device
        self._stream: Any = None
        self._format: tuple[int, int] | None = None  # what callers send
        self._out: tuple[int, int] | None = None  # what the device takes

    def _sd(self) -> Any:
        if self._sd_injected is not None:
            return self._sd_injected
        import sounddevice

        return sounddevice

    def _open(self, rate: int, channels: int) -> None:
        from . import mic as _mic

        sd = self._sd()
        self.close()

        def make(r: int, c: int) -> Any:
            return _mic.open_stream(
                lambda: sd.RawOutputStream(samplerate=r, channels=c, dtype="int16", device=self._device, latency="low")
            )

        with _mic._pa_lock:  # not while another thread is re-scanning devices
            try:
                self._stream, self._out = make(rate, channels), (rate, channels)
            except Exception:
                # The device will not take this format (WASAPI is strict): use its own and convert.
                info = sd.query_devices(self._device, "output")
                native = int(round(float(info.get("default_samplerate") or 48000)))
                out_ch = max(1, min(2, int(info.get("max_output_channels") or 2)))
                self._stream, self._out = make(native, out_ch), (native, out_ch)
        self._format = (rate, channels)

    def _convert(self, pcm: bytes, rate: int, channels: int) -> bytes:
        assert self._out is not None
        out_rate, out_ch = self._out
        if (out_rate, out_ch) == (rate, channels):
            return pcm
        from . import mic as _mic
        import numpy as np

        mono = _mic.to_mono(pcm, channels)
        mono = _mic.resample(mono, rate, out_rate)
        if out_ch == 1:
            return mono
        return np.repeat(np.frombuffer(mono, dtype="<i2"), out_ch).tobytes()

    def play(self, pcm: bytes, rate: int, channels: int, cancelled: Callable[[], bool]) -> bool:
        if self._stream is None or self._format != (rate, channels):
            self._open(rate, channels)
        stream = self._stream
        if not stream.active:
            stream.start()  # it was aborted by a stop()
        data = self._convert(pcm, rate, channels)
        out_rate, out_ch = self._out or (rate, channels)
        frame = 2 * out_ch
        step = max(1, out_rate * self.BLOCK_MS // 1000) * frame
        end = len(data) // frame * frame
        for i in range(0, end, step):
            if cancelled():
                self.halt()
                return False
            stream.write(data[i : min(i + step, end)])
        return True

    def halt(self) -> None:
        stream = self._stream
        if stream is None:
            return
        try:
            if stream.active:
                stream.abort()
        except Exception:
            log.debug("could not abort playback", exc_info=True)
            self._drop()

    def close(self) -> None:
        stream, self._stream = self._stream, None
        self._format = self._out = None
        if stream is not None:
            from . import mic as _mic

            _mic.close_stream(stream, drain=True)
            if self._sd_injected is None:
                _mic.refresh_devices()  # notice changed default speakers before the next reply

    def _drop(self) -> None:
        stream, self._stream = self._stream, None
        self._format = self._out = None
        if stream is not None:
            from . import mic as _mic

            _mic.close_stream(stream)


# --------------------------------------------------------------------------- Windows voices (WinRT)

_voices_lock = threading.Lock()
_voices_cache: list[Voice] | None = None


def _winrt_voices() -> tuple[list[Voice], str]:
    """(installed OneCore voices, id of the default one)."""
    from winrt.windows.media.speechsynthesis import SpeechSynthesizer

    voices = [Voice(v.id, v.description or v.display_name, v.language) for v in SpeechSynthesizer.all_voices]
    return voices, SpeechSynthesizer.default_voice.id


def _sapi_voices() -> list[Voice]:
    import comtypes
    import comtypes.client

    try:
        comtypes.CoInitialize()
    except OSError:
        pass  # this thread already has COM in another mode, which is fine
    tokens = comtypes.client.CreateObject("SAPI.SpVoice").GetVoices()
    out = []
    for i in range(tokens.Count):
        token = tokens.Item(i)
        try:
            lcid = int(str(token.GetAttribute("Language")).split(";")[0], 16)
        except Exception:
            lcid = 0
        out.append(Voice(token.Id, token.GetDescription(), _LCID.get(lcid & 0x3FF, "")))
    return out


# Primary language ids (the low 10 bits of an LCID) for the languages we tell apart.
_LCID = {0x01: "ar", 0x04: "zh", 0x09: "en", 0x0C: "fr", 0x07: "de", 0x0A: "es", 0x10: "it", 0x11: "ja",
         0x12: "ko", 0x19: "ru", 0x0D: "he", 0x08: "el", 0x39: "hi", 0x1E: "th", 0x16: "pt", 0x1F: "tr",
         0x13: "nl", 0x15: "pl", 0x29: "fa", 0x20: "ur", 0x22: "uk"}


def installed_voices(refresh: bool = False) -> list[Voice]:
    """Voices Voxling can speak with (cached). Empty when there are none or off Windows."""
    global _voices_cache
    with _voices_lock:
        if _voices_cache is not None and not refresh:
            return list(_voices_cache)
        voices: list[Voice] = []
        if sys.platform == "win32":
            try:
                voices, default_id = _winrt_voices()
                voices.sort(key=lambda v: v.id != default_id)  # the system default first
            except Exception:
                log.debug("WinRT voice list failed; trying SAPI", exc_info=True)
                try:
                    voices = _sapi_voices()
                except Exception:
                    log.debug("SAPI voice list failed", exc_info=True)
        _voices_cache = voices
        return list(voices)


def list_voices() -> list[tuple[str, str]]:
    """(id, display name) of every installed voice, the system default first."""
    return [(v.id, v.name) for v in installed_voices()]


def _clamp_rate(rate: float) -> float:
    try:
        rate = float(rate)
    except (TypeError, ValueError):
        return 1.0
    return min(MAX_RATE, max(MIN_RATE, rate)) if math.isfinite(rate) else 1.0


class WinRTSynth:
    """Windows voices: text -> WAV in memory. Use from one thread (the synth thread)."""

    name = "windows"

    def __init__(self, voice_id: str = "", rate: float = 1.0, language: str = "") -> None:
        self._voice_id = voice_id
        self._rate = _clamp_rate(rate)
        self._language = language
        self._syn: Any = None
        self._reader: Any = None
        self._completed: Any = None
        self._raw: dict[str, Any] = {}
        self._infos: list[Voice] = []
        self._default_id = ""
        self._default_language = ""
        self._current_id = ""
        self._fixed = False  # the user chose a voice and it exists
        self._by_script: dict[str, str] = {}

    def _ensure(self) -> None:
        if self._syn is not None:
            return
        if sys.platform != "win32":
            raise RuntimeError("Windows voices are only available on Windows.")
        from winrt.windows.foundation import AsyncStatus
        from winrt.windows.media.speechsynthesis import SpeechSynthesizer
        from winrt.windows.storage.streams import DataReader

        syn = SpeechSynthesizer()
        self._raw = {v.id: v for v in SpeechSynthesizer.all_voices}
        if not self._raw:
            raise RuntimeError("No Windows voice is installed.")
        self._infos = [Voice(v.id, v.description or v.display_name, v.language) for v in self._raw.values()]
        self._default_id = self._current_id = syn.voice.id
        self._default_language = syn.voice.language
        global _voices_cache
        with _voices_lock:
            if _voices_cache is None:  # save list_voices() the 300 ms enumeration later
                _voices_cache = sorted(self._infos, key=lambda v: v.id != self._default_id)
        if self._voice_id:
            if self._voice_id in self._raw:
                syn.voice = self._raw[self._voice_id]
                self._current_id = self._voice_id
                self._fixed = True
            else:
                log.warning("the chosen voice is not installed; using the Windows default")
        try:
            syn.options.speaking_rate = self._rate  # Windows 10 1709 and later
        except Exception:
            log.debug("this Windows build has no speaking-rate option", exc_info=True)
        self._reader, self._completed, self._started = DataReader, AsyncStatus.COMPLETED, AsyncStatus.STARTED
        self._syn = syn

    def prewarm(self) -> None:
        """Load the voice engine so the first real sentence is not the slow one."""
        self._ensure()
        trim_edges(parse_wav(self._render("Ready.")))  # rendered in memory, never played

    def voice_for(self, text: str) -> str:
        """The id of the voice that will read ``text``."""
        self._ensure()
        if self._fixed:
            return self._current_id
        script = dominant_script(text)
        if script not in self._by_script:
            choice = pick_voice(text, self._infos, self._default_language, self._language)
            self._by_script[script] = choice.id if choice else self._default_id
        return self._by_script[script]

    def synth(self, text: str) -> Audio:
        wanted = self.voice_for(text)
        if wanted != self._current_id:
            self._syn.voice = self._raw[wanted]
            self._current_id = wanted
        return trim_edges(parse_wav(self._render(text)))

    def _finish(self, op: Any, what: str) -> None:
        """Wait for a WinRT operation; raise (after cancelling it) unless it completed."""
        _wait_op(op, SYNTH_TIMEOUT_S, self._started)
        if op.status != self._completed:
            try:
                op.cancel()
            except Exception:
                pass
            raise RuntimeError(f"Windows speech synthesis did not finish ({what}).")

    def _render(self, text: str) -> bytes:
        op = self._syn.synthesize_text_to_stream_async(text)
        self._finish(op, "speech")
        stream = op.get_results()
        try:
            size = int(stream.size)
            reader = self._reader(stream.get_input_stream_at(0))
            try:
                load = reader.load_async(size)
                self._finish(load, "reading")
                # Read only what was loaded: asking for more raises, and a short read is a broken clip.
                loaded = int(load.get_results())
                if loaded != size:
                    raise RuntimeError(f"Windows speech synthesis gave {loaded} of {size} bytes.")
                buf = bytearray(size)
                if size:
                    reader.read_bytes(buf)
                return bytes(buf)
            finally:
                reader.close()
        finally:
            stream.close()

    def close(self) -> None:
        """Release the Windows speech engine. Call from the thread that uses it (or after it ended)."""
        syn, self._syn = self._syn, None
        if syn is not None:
            try:
                syn.close()
            except Exception:
                log.debug("closing the Windows speech engine failed", exc_info=True)


def _wait_op(op: Any, timeout: float, started: Any) -> None:
    """Block until a WinRT async operation leaves STARTED, or ``timeout`` passes.

    ``wait`` is not in every winrt-runtime release, and refuses to block on a single-threaded
    apartment; polling the status works everywhere.
    """
    wait = getattr(op, "wait", None)
    if wait is not None:
        try:
            wait(timeout)
            return
        except Exception:  # noqa: BLE001 - e.g. called on an STA thread: poll instead
            pass
    deadline = time.monotonic() + timeout
    while op.status == started and time.monotonic() < deadline:
        time.sleep(0.005)


# --------------------------------------------------------------------------- SAPI (last resort)

SVS_ASYNC = 1  # SVSFlagsAsync
SVS_PURGE = 2  # SVSFPurgeBeforeSpeak


def _new_sapi_voice() -> Any:
    import comtypes
    import comtypes.client

    try:
        comtypes.CoInitialize()
    except OSError:
        pass
    return comtypes.client.CreateObject("SAPI.SpVoice")


class SapiSpeaker:
    """Speaks straight through SAPI when WinRT or the output stream fails.

    The COM object is created on, and only used from, the play thread.
    """

    POLL_MS = 20

    def __init__(self, voice_id: str = "", rate: float = 1.0, factory: Callable[[], Any] = _new_sapi_voice) -> None:
        self._voice_id = voice_id
        self._rate = _clamp_rate(rate)
        self._factory = factory
        self._voice: Any = None

    def _get(self) -> Any:
        if self._voice is None:
            if sys.platform != "win32" and self._factory is _new_sapi_voice:
                raise RuntimeError("SAPI is only available on Windows.")
            voice = self._factory()
            try:
                # 3 ** (r / 10) is SAPI's speed curve: -10 is a third of the speed, 10 is triple.
                voice.Rate = max(-10, min(10, round(10 * math.log(self._rate) / math.log(3))))
            except Exception:
                pass
            if self._voice_id:
                self._choose(voice)
            self._voice = voice
        return self._voice

    def _choose(self, voice: Any) -> None:
        """Use the chosen voice: SAPI can load a OneCore (WinRT) voice by its token id."""
        try:
            import comtypes.client

            token = comtypes.client.CreateObject("SAPI.SpObjectToken")
            token.SetId(self._voice_id, "", False)
            voice.Voice = token
        except Exception:
            log.debug("SAPI could not use the chosen voice", exc_info=True)

    def say(self, text: str, cancelled: Callable[[], bool]) -> bool:
        """Speak to the end (True) or until ``cancelled()`` (False). Blocks; polls every 20 ms."""
        voice = self._get()
        voice.Speak(text, SVS_ASYNC)
        deadline = time.monotonic() + 120.0
        while not voice.WaitUntilDone(self.POLL_MS):
            if cancelled() or time.monotonic() > deadline:
                self.halt()
                return False
        return True

    def halt(self) -> None:
        if self._voice is not None:
            try:
                self._voice.Speak("", SVS_ASYNC | SVS_PURGE)
            except Exception:
                log.debug("SAPI purge failed", exc_info=True)


# --------------------------------------------------------------------------- OpenAI voices


def _scrub(text: str, *secrets: str) -> str:
    from .stt import _scrub as scrub

    return scrub(text, *secrets)


class OpenAISynth:
    """OpenAI ``POST /audio/speech`` -> WAV. Any failure falls back to the Windows voice."""

    name = "openai"

    def __init__(
        self,
        key: str,
        voice: str = "",
        model: str = "",
        base_url: str = "",
        rate: float = 1.0,
        transport: Any = None,
    ) -> None:
        self.voice = voice or OPENAI_TTS_VOICE
        self.model = model or OPENAI_TTS_MODEL
        self.base_url = (base_url or OPENAI_BASE_URL).rstrip("/")
        self._key = key
        self._rate = _clamp_rate(rate)
        self._transport = transport
        self._client: Any = None

    def _http(self) -> Any:
        if self._client is None:
            import httpx

            from ..core.private import httpx_guard_sync

            self._client = httpx.Client(
                transport=self._transport,
                timeout=httpx.Timeout(connect=5.0, read=20.0, write=10.0, pool=5.0),
                event_hooks={"request": [httpx_guard_sync]},  # on this PC only: the Windows voice speaks
                headers={"user-agent": "voxling"},
            )
        return self._client

    def prewarm(self) -> None:
        """Open the connection ahead of the first sentence. Never raises."""
        try:
            self._http().head(self.base_url + "/models", headers={"authorization": f"Bearer {self._key}"}, timeout=5.0)
        except Exception:
            pass

    def synth(self, text: str) -> Audio:
        import httpx

        body: dict[str, Any] = {
            "model": self.model,
            "voice": self.voice,
            "input": text[:4096],
            "response_format": "wav",
        }
        if abs(self._rate - 1.0) > 0.01:
            body["speed"] = self._rate
        try:
            resp = self._http().post(
                self.base_url + "/audio/speech", json=body, headers={"authorization": f"Bearer {self._key}"}
            )
        except httpx.HTTPError:
            raise ProviderError(
                "Could not reach OpenAI for the voice.", retryable=True, hint="Check your internet connection."
            ) from None
        if resp.status_code >= 400:
            status = resp.status_code
            if status == 401:
                raise ProviderError("OpenAI rejected the key.", status=status, hint="Check the OpenAI key in Settings.")
            if status == 429:
                raise ProviderError(
                    "OpenAI is rate limiting this key, or it is out of credit.",
                    status=status,
                    retryable=True,
                    hint="Wait a moment, or check your OpenAI plan and billing.",
                )
            detail = _scrub(" ".join(resp.text[:160].split()), self._key)
            raise ProviderError(
                f"OpenAI could not make the voice (HTTP {status}): {detail}",
                status=status,
                retryable=status >= 500,
                hint='Choose the Windows voice in Settings, or another OpenAI voice.',
            )
        return trim_edges(parse_wav(resp.content))

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None


# --------------------------------------------------------------------------- Gemini voices


def gemini_pace(rate: float) -> str:
    """The speed setting as the speaking style Gemini text-to-speech takes ("" = its own pace).

    Gemini has no number for speed: a style such as "speaking slowly" goes with the text.
    """
    rate = _clamp_rate(rate)
    if rate < 0.7:
        return "speaking very slowly"
    if rate < 0.9:
        return "speaking slowly"
    if rate <= 1.1:
        return ""
    if rate < 1.4:
        return "speaking a little faster than usual"
    if rate < 1.7:
        return "speaking quickly"
    return "speaking very quickly"


class GeminiSynth:
    """Gemini text-to-speech (``generateContent`` with audio out) -> PCM. Any failure falls back to the
    Windows voice. The language is detected from the text, so Arabic replies are read in Arabic."""

    name = "gemini"

    def __init__(
        self,
        key: str,
        voice: str = "",
        model: str = "",
        base_url: str = "",
        rate: float = 1.0,
        transport: Any = None,
    ) -> None:
        voice = (voice or "").strip()
        self.voice = voice if voice in GEMINI_TTS_VOICES else ""  # "" = Google chooses, as in a conversation
        from ..core import service as voxling

        self.model = (model or GEMINI_TTS_MODEL).strip().removeprefix("models/")
        base = voxling.base(key, base_url or GEMINI_BASE_URL).rstrip("/")
        self.base_url = base if re.search(r"/v\d+\w*$", base) else base + "/v1beta"
        self.pace = gemini_pace(rate)
        self._key = key
        self._transport = transport
        self._client: Any = None

    def _http(self) -> Any:
        if self._client is None:
            import httpx

            from ..core.private import httpx_guard_sync

            self._client = httpx.Client(
                transport=self._transport,
                # A slow answer is silence: give up sooner than OpenAI's and let the Windows voice speak.
                timeout=httpx.Timeout(connect=5.0, read=15.0, write=10.0, pool=5.0),
                event_hooks={"request": [httpx_guard_sync]},  # on this PC only: the Windows voice speaks
                headers={"user-agent": "voxling"},
            )
        return self._client

    def prewarm(self) -> None:
        """Open the connection ahead of the first sentence. Never raises."""
        try:
            self._http().head(self.base_url + "/models", headers={"x-goog-api-key": self._key}, timeout=5.0)
        except Exception:
            pass

    def request_body(self, text: str) -> dict[str, Any]:
        part: dict[str, Any] = {"text": text[:4000]}
        if self.pace:
            part["speech_metadata"] = {"style": self.pace}
        speech: dict[str, Any] = {}
        if self.voice:
            speech["voiceConfig"] = {"voice": self.voice}
        generation: dict[str, Any] = {"responseModalities": ["AUDIO"]}
        if speech:
            generation["speechConfig"] = speech
        return {"contents": [{"role": "user", "parts": [part]}], "generationConfig": generation}

    def synth(self, text: str) -> Audio:
        from ..core import service

        with service.own_words(self._key):
            return self._synth(text)

    def _synth(self, text: str) -> Audio:
        import base64

        import httpx

        try:
            resp = self._http().post(
                f"{self.base_url}/models/{self.model}:generateContent",
                json=self.request_body(text),
                headers={"x-goog-api-key": self._key},
            )
        except httpx.HTTPError:
            raise ProviderError(
                "Could not reach Google for the voice.", retryable=True, hint="Check your internet connection."
            ) from None
        if resp.status_code >= 400:
            status = resp.status_code
            from ..core import service as voxling

            ours = voxling.problem(resp.content, status)
            if ours is not None:
                raise ours
            detail = _scrub(" ".join(resp.text[:160].split()), self._key)
            if status in (401, 403) or (status == 400 and "api key" in detail.lower()):
                raise ProviderError("Google rejected the key.", status=status, hint="Check the Gemini key in Settings.")
            if status == 429:
                raise ProviderError(
                    "Google is rate limiting this key, or its free allowance is used up.",
                    status=status,
                    retryable=True,
                    hint="Wait a moment, or choose Windows voices in Settings.",
                )
            raise ProviderError(
                f"Google could not make the voice (HTTP {status}): {detail}",
                status=status,
                retryable=status >= 500,
                hint="Choose Windows voices in Settings.",
            )
        try:
            payload = resp.json()
        except ValueError:
            raise ProviderError("Google sent back something that is not a voice.", retryable=True) from None
        data, mime = _gemini_audio(payload)
        if not data:
            reason = ""
            try:
                reason = str(payload["candidates"][0].get("finishReason") or "")
            except (KeyError, IndexError, TypeError, AttributeError):
                reason = str((payload.get("promptFeedback") or {}).get("blockReason") or "") if isinstance(payload, dict) else ""
            raise ProviderError(f"Google sent no audio for this text{f' ({reason})' if reason else ''}.")
        try:
            raw = base64.b64decode(data)
        except ValueError:
            raise ProviderError("Google sent audio Voxling could not read.") from None
        if raw[:4] == b"RIFF":
            audio = parse_wav(raw)
        else:  # raw 16-bit PCM ("audio/L16;codec=pcm;rate=24000")
            m = re.search(r"rate=(\d+)", mime)
            rate = int(m.group(1)) if m else GEMINI_TTS_RATE
            audio = Audio(raw[: len(raw) // 2 * 2], rate, 1)
        return trim_edges(audio)

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None


def _gemini_audio(payload: Any) -> tuple[str, str]:
    """(base64 audio, its MIME type) from a ``generateContent`` reply, or ("", "")."""
    try:
        parts = payload["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, TypeError):
        return "", ""
    for part in parts or ():
        if not isinstance(part, dict):
            continue
        inline = part.get("inlineData") or part.get("inline_data")
        if isinstance(inline, dict) and inline.get("data"):
            return str(inline["data"]), str(inline.get("mimeType") or inline.get("mime_type") or "")
    return "", ""


# --------------------------------------------------------------------------- the queue


def group_after_first(chunks: list[str], limit: int) -> list[str]:
    """The first chunk alone (so speech starts soon), then the rest joined up to ``limit`` characters."""
    if limit <= 0 or len(chunks) <= 2:
        return chunks
    out = [chunks[0]]
    for chunk in chunks[1:]:
        if len(out) > 1 and len(out[-1]) + 1 + len(chunk) <= limit:
            out[-1] = f"{out[-1]} {chunk}"
        else:
            out.append(chunk)
    return out


class SilentTTS:
    """Speech is off: ``speak`` and ``stop`` do nothing."""

    name = "off"
    speaking = False

    def speak(self, text: str) -> None:
        return None

    def stop(self) -> None:
        return None

    def close(self) -> None:
        return None

    def wait_idle(self, timeout: float | None = None) -> bool:
        return True


class QueuedTTS:
    """Speaks queued text in order on background threads. Implements ``TTS``.

    ``speak`` and ``stop`` are safe from any thread and return at once: they
    only take a lock for a moment. ``synths`` are tried in order for each
    sentence; when all fail, or the player fails, ``sapi`` speaks it directly.
    """

    AHEAD = 2  # rendered sentences waiting for the player
    COOL_OFF_S = 60.0  # how long a synthesizer that keeps failing is left alone

    def __init__(
        self,
        synths: Sequence[Any],
        player: Player,
        *,
        sapi: Any = None,
        name: str = "windows",
        max_chars: int = MAX_CHUNK_CHARS,
        group_chars: int = 0,
        secrets_to_scrub: Sequence[str] = (),
    ) -> None:
        self.name = name
        self._group_chars = group_chars
        self._synths = list(synths)
        self._player = player
        self._sapi = sapi
        self._max_chars = max_chars
        self._scrub_values = tuple(secrets_to_scrub)
        self._cv = threading.Condition()
        self._texts: deque[tuple[int, str, float]] = deque()
        self._audio: deque[tuple[int, str, Audio | None, float]] = deque()
        self._gen = 0
        self._halt = False
        self._closed = False
        self._synthing = False
        self._playing = False
        self._device_open = False
        self._fails: dict[int, tuple[int, float]] = {}
        self.last_latency_ms = 0.0  # speak() -> first audio handed to the player, for the last speak()
        self.last_error = ""  # the most recent problem, scrubbed ("" if there has been none)
        self._threads = [
            threading.Thread(target=self._synth_loop, name="voxling-tts-synth", daemon=True),
            threading.Thread(target=self._play_loop, name="voxling-tts-play", daemon=True),
        ]
        for t in self._threads:
            t.start()

    # ---- public (any thread)

    def speak(self, text: str) -> None:
        """Queue text to be spoken after whatever is already queued. Never blocks."""
        chunks = group_after_first(split_sentences(clean_for_speech(text), self._max_chars), self._group_chars)
        if not chunks:
            return
        now = time.perf_counter()
        dropped = 0
        with self._cv:
            if self._closed:
                return
            for i, chunk in enumerate(chunks):
                if len(self._texts) >= MAX_QUEUED:
                    dropped = len(chunks) - i
                    break
                self._texts.append((self._gen, chunk, now if i == 0 else 0.0))  # time the first one
            self._cv.notify_all()
        if dropped:
            log.warning("too much is waiting to be spoken; %d sentences were left out", dropped)

    def stop(self) -> None:
        """Silence at once and forget everything queued."""
        with self._cv:
            self._gen += 1
            self._texts.clear()
            self._audio.clear()
            self._halt = True
            self._cv.notify_all()

    def close(self) -> None:
        """Stop for good and release the audio device."""
        with self._cv:
            self._gen += 1
            self._texts.clear()
            self._audio.clear()
            self._closed = True
            self._cv.notify_all()
        me = threading.current_thread()
        for t in self._threads:
            if t is not me:
                t.join(timeout=1.0)
        # The voices are closed by the synth thread itself when it ends: one may still be in a slow
        # request, and closing it from here would pull it out from under that thread.

    @property
    def speaking(self) -> bool:
        with self._cv:
            return self._busy()

    def wait_idle(self, timeout: float | None = None) -> bool:
        """Block until everything queued has been spoken (True) or ``timeout`` passes (False)."""
        with self._cv:
            return self._cv.wait_for(lambda: not self._busy(), timeout)

    # ---- internals

    def _busy(self) -> bool:
        return bool(self._texts or self._audio or self._synthing or self._playing)

    def _note(self, what: str, exc: BaseException) -> None:
        self.last_error = _scrub(f"{what}: {exc}", *self._scrub_values)[:300]
        log.warning("%s", self.last_error)

    def _synthesize(self, text: str) -> Audio | None:
        for synth in self._synths:
            fails, until = self._fails.get(id(synth), (0, 0.0))
            if fails >= 2 and time.monotonic() < until:
                continue
            try:
                audio = synth.synth(text)
            except Exception as exc:
                self._fails[id(synth)] = (fails + 1, time.monotonic() + self.COOL_OFF_S)
                later = synth is not self._synths[-1] or self._sapi is not None
                self._note(f"{getattr(synth, 'name', 'voice')} speech failed"
                           f"{'; the Windows voice speaks instead' if later else ''}", exc)
                continue
            self._fails.pop(id(synth), None)
            return audio
        return None

    def _synth_loop(self) -> None:
        try:
            self._synth_run()
        finally:
            for synth in self._synths:
                closer = getattr(synth, "close", None)
                if closer is not None:
                    try:
                        closer()
                    except Exception:
                        pass

    def _synth_run(self) -> None:
        for synth in self._synths:
            if self._closed:
                return
            try:
                warm = getattr(synth, "prewarm", None)
                if warm is not None:
                    warm()
            except Exception:
                log.debug("voice warm-up failed", exc_info=True)
        while True:
            with self._cv:
                while not self._texts and not self._closed:
                    self._cv.wait()
                if self._closed:
                    return
                gen, text, asked = self._texts.popleft()
                self._synthing = True
            audio: Audio | None = None
            try:
                audio = self._synthesize(text)
            except BaseException:
                log.debug("synth thread error", exc_info=True)
            with self._cv:
                while len(self._audio) >= self.AHEAD and gen == self._gen and not self._closed:
                    self._cv.wait(0.25)
                if gen == self._gen and not self._closed:
                    self._audio.append((gen, text, audio, asked))
                self._synthing = False
                self._cv.notify_all()

    def _play_loop(self) -> None:
        while True:
            item: tuple[int, str, Audio | None, float] | None = None
            with self._cv:
                while True:
                    if self._closed:
                        action = "close"
                        break
                    if self._halt:
                        self._halt = False
                        action = "halt"
                        break
                    if self._audio:
                        item = self._audio.popleft()
                        self._playing = True
                        self._cv.notify_all()
                        action = "play"
                        break
                    woke = self._cv.wait(IDLE_CLOSE_S if self._device_open else None)
                    if not woke and self._device_open and not self._busy():
                        action = "idle"
                        break
            if action == "close":
                self._silence()
                self._release()
                return
            if action == "halt":
                self._silence()
                continue
            if action == "idle":
                self._release()
                continue
            assert item is not None
            try:
                self._play_one(*item)
            except BaseException:
                log.debug("play thread error", exc_info=True)
            finally:
                with self._cv:
                    self._playing = False
                    self._cv.notify_all()

    def _play_one(self, gen: int, text: str, audio: Audio | None, asked: float) -> None:
        def cancelled() -> bool:
            return gen != self._gen or self._closed

        if cancelled():
            return
        if audio is not None:
            if not audio.pcm:
                return  # the voice had nothing to say for this text
            try:
                self._device_open = True
                if asked:
                    self.last_latency_ms = (time.perf_counter() - asked) * 1000.0
                self._player.play(audio.pcm, audio.rate, audio.channels, cancelled)
                return
            except Exception as exc:
                self._note("audio playback failed", exc)
                self._release()
        if self._sapi is None or cancelled():
            return
        try:
            if asked:
                self.last_latency_ms = (time.perf_counter() - asked) * 1000.0
            self._sapi.say(text, cancelled)
        except Exception as exc:
            self._note("the Windows fallback voice failed", exc)

    def _silence(self) -> None:
        try:
            self._player.halt()
        except Exception:
            log.debug("halt failed", exc_info=True)
        if self._sapi is not None:
            try:
                self._sapi.halt()
            except Exception:
                log.debug("SAPI halt failed", exc_info=True)

    def _release(self) -> None:
        self._device_open = False
        try:
            self._player.close()
        except Exception:
            log.debug("closing the audio output failed", exc_info=True)


# --------------------------------------------------------------------------- factory


def make_tts(
    settings: Settings,
    secrets: SecretStore,
    *,
    player: Player | None = None,
    synth: Any = None,
    sapi: Any = None,
) -> TTS:
    """The speaker for these settings; a silent one when speech is off.

    ``player``, ``synth`` and ``sapi`` replace the real output, Windows voice
    and fallback voice (tests use them to stay silent).
    """
    engine, arg = speech_engine(settings, secrets)
    if not settings.tts_enabled or engine == "off":
        return SilentTTS()
    cloud: Any = None
    key = ""
    if engine in CLOUD_ENGINES:
        cloud, key = _cloud_synth(engine, arg, settings, secrets)
    elif engine != "windows":
        log.warning("unknown speech engine %r; speaking with the Windows voice", engine)
    windows_ok = sys.platform == "win32"
    if synth is None and not windows_ok and cloud is None:
        return SilentTTS()
    synths: list[Any] = [cloud] if cloud is not None else []
    if synth is not None:
        synths.append(synth)
    elif windows_ok:
        synths.append(WinRTSynth(settings.tts_voice, settings.tts_rate, settings.language))
    if sapi is None and windows_ok:
        sapi = SapiSpeaker(settings.tts_voice, settings.tts_rate)
    return QueuedTTS(
        synths,
        player if player is not None else SoundDevicePlayer(),
        sapi=sapi,
        name=cloud.name if cloud is not None else "windows",
        group_chars=CLOUD_GROUP_CHARS if isinstance(cloud, GeminiSynth) else 0,
        secrets_to_scrub=(key,) if key else (),
    )


CLOUD_ENGINES = ("openai", "gemini")
CLOUD_LABELS = {"openai": "OpenAI", "gemini": "Google Gemini"}


def conversation_service(settings: Settings, secrets: SecretStore) -> str:
    """"gemini" or "openai": who holds this user's conversations, or "" when none can start."""
    try:
        from ..brain.live.engines import conversation_vendor

        return conversation_vendor(settings, secrets)
    except Exception:  # noqa: BLE001 - no conversation engine: the Windows voice
        log.debug("could not tell the conversation service", exc_info=True)
        return ""


def speech_engine(settings: Settings, secrets: SecretStore) -> tuple[str, str]:
    """(engine, its argument) the ``tts`` setting means now: ("windows", ""), ("off", ""),
    ("openai", "<voice>[@<model>]") or ("gemini", "<voice>[@<model>]"). ``match`` becomes the
    conversation's provider with the conversation's voice, or the Windows voice when there is none."""
    spec = (settings.tts or "match").strip()
    engine, _, arg = spec.partition(":")
    engine = engine.strip().lower()
    if engine in ("off", "none", "disabled"):
        return "off", ""
    if engine == "match":
        service = conversation_service(settings, secrets)
        voice = (getattr(settings, "live_voice", "") or "").strip()
        if service == "openai":
            return "openai", voice or OPENAI_MATCH_VOICE
        if service == "gemini":
            return "gemini", voice
        return "windows", ""
    return engine, arg.strip()


def _cloud_synth(engine: str, arg: str, settings: Settings, secrets: SecretStore) -> tuple[Any, str]:
    """The cloud voice for ``engine`` and its key, or (None, "") when it cannot be used (then the
    Windows voice speaks). Never raises."""
    label = CLOUD_LABELS[engine]
    try:
        key = (secrets.get(engine) or "").strip()
    except Exception:
        key = ""
    if not key:
        log.info("no %s key is saved; speaking with the Windows voice", label)
        return None, ""
    base = (settings.base_urls.get(engine) or "").strip()
    if base:
        from ..brain.providers.base import check_base_url

        try:
            # Plain http only to this PC: the text and the key would cross the network unencrypted.
            check_base_url(label, base, explicit=True)
        except Exception as exc:  # noqa: BLE001
            log.warning("not using the %s voice; speaking with the Windows voice: %s", label, exc)
            return None, ""
    voice, _, model = arg.partition("@")  # "nova" or "nova@tts-1"
    kind = OpenAISynth if engine == "openai" else GeminiSynth
    return kind(key, voice.strip(), model.strip(), base, settings.tts_rate), key


# --------------------------------------------------------------------------- manual check


class _NullPlayer:
    """Discards audio at once (for the silent benchmark)."""

    def play(self, pcm: bytes, rate: int, channels: int, cancelled: Callable[[], bool]) -> bool:
        return True

    def halt(self) -> None:
        return None

    def close(self) -> None:
        return None


class _NoSecrets:
    def get(self, name: str) -> str | None:
        return None

    def set(self, name: str, value: str) -> None:
        return None

    def delete(self, name: str) -> None:
        return None


def _main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m voxling.voice.tts",
        description="Check spoken replies. Only --say makes a sound.",
    )
    parser.add_argument("--say", default="", help="speak this text aloud through the speakers")
    parser.add_argument("--list", action="store_true", help="list the installed voices (silent)")
    parser.add_argument("--bench", default="", help="time synthesis of this text (silent)")
    parser.add_argument("--voice", default="", help="voice id, as printed by --list")
    parser.add_argument("--rate", type=float, default=1.0, help="0.5 to 2.0")
    parser.add_argument("--engine", default="windows",
                        help="windows, openai:<voice>, gemini:<voice> or match (cloud voices need a saved key)")
    args = parser.parse_args(argv)

    if args.list:
        for voice_id, name in list_voices():
            print(f"{name}\n    {voice_id}")
        return 0
    settings = Settings(tts=args.engine, tts_voice=args.voice, tts_rate=args.rate)
    secrets: Any = _NoSecrets()
    if not args.engine.startswith("windows"):
        try:
            from ..win.credentials import CredentialStore

            secrets = CredentialStore()
        except Exception:
            print("No key store is available; using the Windows voice.")
    if args.bench:
        synth = WinRTSynth(args.voice, args.rate)
        t0 = time.perf_counter()
        synth.prewarm()
        print(f"engine ready in {(time.perf_counter() - t0) * 1000:.0f} ms")
        for _ in range(3):
            t0 = time.perf_counter()
            audio = synth.synth(clean_for_speech(args.bench))
            print(f"synthesised {audio.seconds:.2f} s of speech in {(time.perf_counter() - t0) * 1000:.1f} ms")
        return 0
    if not args.say:
        parser.print_help()
        return 0
    tts = make_tts(settings, secrets)
    tts.speak(args.say)
    try:
        time.sleep(0.2)
        tts.wait_idle(120.0)  # type: ignore[attr-defined]
        time.sleep(0.4)  # let the last buffer play out
    except KeyboardInterrupt:
        tts.stop()
    tts.close()  # type: ignore[attr-defined]
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
