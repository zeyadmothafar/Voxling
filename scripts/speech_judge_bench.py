"""Does a cough stop Voxling, and does a word? The real audio path of a conversation in a simulated room.

    python scripts/speech_judge_bench.py make DIR             # sounds: noise and tones, and Windows' own voices (free)
    python scripts/speech_judge_bench.py make DIR --gemini    # ... and Gemini TTS voices that speak, cough and laugh
    python scripts/speech_judge_bench.py measure DIR          # every sound over Voxling's voice: what stops it, and when
    python scripts/speech_judge_bench.py measure DIR --src ../base/src    # another copy of Voxling, for "before"
    python scripts/speech_judge_bench.py measure DIR --ears   # ... with a service that hears words: what ends the answer
    python scripts/speech_judge_bench.py fit DIR OUT.json     # weights for voice/judge.py from these sounds

No microphone, speaker, screen or setting is used, and nothing is downloaded. A sound is mixed into what the
microphone hears of Voxling's voice in a room (``ROOMS``), on a simulated clock: ``SpeakerStream`` -> room ->
``MicStream`` with the echo canceller -> ``LiveSession._audio_pump`` (echo guard, judge, detector, stopping the voice)
-> a stand-in for the service that keeps what it is sent.

DIR holds WAV files, and their names say what they are: ``word_<what>_<who>.wav`` (the user speaks), ``soft_...`` (the
same, softly), ``again_...`` (softly, twice), ``answer_...`` ("mhm", "shh"), ``other_<kind>_<who>.wav`` (a cough, a
door), ``series_...`` (two or three of those in a row) and ``voice_<who>.wav`` (Voxling's own voice; several, since
a little of it comes through the echo canceller with every sound, and is words). Each sound gets another voice, from
another place in it. Recordings of real coughs can be put there under such a name and measured with the rest; mind
their licence.

With ``--ears`` the stand-in answers as gemini-4-live did on 23 Dec 2026 (``Ears``): it notices words a moment after they
begin, cuts the answer it is still making (every second scene; else it has sent all of it), writes the words down and
replies. It writes what DIR/heard.json says (``{"other_cough_Puck": ""}``), else the words that were said, "Achoo!" for
that, and nothing for every other sound. An answer has ended when the user hears no more of it five seconds later.

``fit`` records what the judge hears of every sound, and fits a logistic regression on the memory of Silero VAD (128
numbers for each 32 ms). It first checks itself on people and voices the fit has not heard (four folds). With
``--gemini``, ``make`` reads the Gemini key the way the app does (Windows Credential Manager) and never prints it; all
the phrases below are 328 short clips on the bill. Listen to the clips before a fit: some "coughs" are words.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import collections
import json
import logging
import os
import re
import statistics
import sys
import wave
import zlib
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterator

os.environ.setdefault("OMP_NUM_THREADS", "1")
ROOT = Path(__file__).resolve().parents[1]
SRC = Path(sys.argv[sys.argv.index("--src") + 1]).resolve() if "--src" in sys.argv[:-1] else ROOT / "src"
sys.path.insert(0, str(SRC))

import numpy as np  # noqa: E402

RATE, OUT_RATE, TICK = 16000, 48000, 0.02
AT = 6.0  # the sound begins here, well into Voxling's voice
# rt60: how long the room rings (s). drr: direct sound over the room's (dB). echo: Voxling's voice at the microphone.
# olat: the speaker's delay (s). noise: the room's own level (dBFS).
ROOMS = {"desk": dict(rt60=0.3, drr=3.0, echo=-10.0, olat=0.04, noise=-62.0),
         "live": dict(rt60=0.6, drr=-3.0, echo=-6.0, olat=0.12, noise=-56.0),
         "headset": dict(rt60=0.2, drr=6.0, echo=-90.0, olat=0.03, noise=-60.0)}
LEVELS = {"word": (-6.0, 0.0, 6.0), "soft": (-6.0, 0.0, 6.0), "again": (-6.0, 0.0, 6.0), "answer": (0.0, 6.0),
          "other": (0.0, 6.0, 12.0), "series": (0.0, 6.0, 12.0)}  # dB over that echo

WORDS = {"stop": "Stop.", "wait": "Wait.", "no": "No.", "stopit": "Stop it!", "holdon": "Hold on.", "ok": "Okay, okay.",
         "la": "لا.", "istanna": "استنى.", "khalas": "خلاص.", "para": "Para.", "espera": "Espera.",
         "attends": "Attends.", "arrete": "Arrête.", "wacht": "Wacht.", "nee": "Nee."}
ANSWERS = {"mhm": "Mhm.", "uhhuh": "Uh-huh.", "shh": "Shh!"}  # sounds that mean something
OTHERS = {"cough": "[coughs]", "coughfit": "[coughing fit]", "drycough": "[dry cough]", "sneeze": "[sneezes]",
          "throat": "[clears throat]", "laugh": "[laughs]", "laughhard": "[laughing hard]", "giggle": "[giggles]",
          "yawn": "[yawns]", "sniffle": "[sniffles]", "achoo": "Achoo!", "ahem": "Ahem.", "haha": "Ha ha ha ha!"}
# Coughs and sneezes come in twos and threes, and a soft "stop" that got no answer is said again: the same person's
# clips one after the other, so far apart that each one is a sound of its own.
SERIES = {"coughtwice": ("cough", "drycough"), "coughthrice": ("drycough", "cough", "drycough"),
          "coughvoicedtwice": ("coughvoiced", "coughvoiced"), "sneezetwice": ("sneeze", "sneeze"),
          "sneezethrice": ("sneeze", "achoo", "sneeze"), "achootwice": ("achoo", "achoo"),
          "laughcough": ("laugh", "cough"), "throattwice": ("throat", "throat")}
AGAIN = ("stop", "wait", "no", "la", "istanna", "khalas", "para", "arrete", "wacht")
SPEAKERS = ("Puck", "Leda", "Fenrir", "Aoede", "Orus", "Zephyr", "Sulafat", "Umbriel")
VOICE = ("Here is what I found. The first chart shows the sales of the last four months, and they went up in every one "
         "of them. The second one compares the three regions: the north is ahead, the south is close behind, and the "
         "west has lost a little since the summer. I can put both of them into the report, if you like, and add a "
         "short text under each.")


# ---------------------------------------------------------------------------------------------- sounds


def read(path: Path, rate: int = RATE) -> np.ndarray:
    from voxling.voice.stream import _Resampler

    with wave.open(str(path)) as w:
        if w.getsampwidth() != 2:
            raise SystemExit(f"{path.name}: 16-bit WAV files only")
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, w.getnchannels()).mean(axis=1)
        have = w.getframerate()
    x = x.astype("float32")
    if have != rate:
        q = _Resampler(have, rate)
        x = np.concatenate([q.push(x), q.push(np.zeros(have // 10, "float32"))])
    return x


def write(path: Path, pcm: bytes, rate: int) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm[: len(pcm) // 2 * 2])


def band(x: np.ndarray, lo: float, hi: float) -> np.ndarray:
    k = np.fft.rfftfreq(len(x), 1 / RATE)
    return np.fft.irfft(np.fft.rfft(x) / np.sqrt(1 + (lo / np.maximum(k, 1)) ** 4) / np.sqrt(1 + (k / hi) ** 4), len(x))


def mouth(x: np.ndarray, *resonances: tuple[float, float, float]) -> np.ndarray:
    t = np.arange(int(0.05 * RATE)) / RATE
    return sum(g * np.convolve(x, np.exp(-np.pi * width * t) * np.sin(2 * np.pi * f * t))[: len(x)]
               for f, width, g in resonances)


def fade(n: int, attack: float, decay: float) -> np.ndarray:
    t = np.arange(n) / RATE
    return np.minimum(1, t / attack) * np.exp(-np.maximum(0, t - attack) / decay)


def procedural(rng: np.random.Generator) -> Iterator[tuple[str, np.ndarray]]:
    """Sounds from noise and tones, the way they are made. Throats, rooms and things differ a lot, so every number is
    drawn anew: a judge fitted on one kind of cough took the next kind for a word."""
    u = rng.uniform

    def noise(s: float) -> np.ndarray:
        return rng.standard_normal(int(RATE * s))

    def cords(s: float, pitch: float, rough: float) -> np.ndarray:
        n = int(RATE * s)
        wander = np.convolve(rng.standard_normal(n), np.ones(80) / 80, "same") * 9
        return (np.cumsum(pitch * np.linspace(1, u(0.7, 1.1), n) * (1 + rough * wander)) / RATE % 1 < u(0.08, 0.3)) - 0.15

    def gap(lo: float, hi: float) -> np.ndarray:
        return np.zeros(int(RATE * u(lo, hi)))

    def throat() -> tuple[tuple[float, float, float], ...]:
        return ((u(400, 950), u(90, 350), 1.0), (u(1000, 1900), u(120, 450), u(0.2, 1.0)),
                (u(2200, 3300), u(200, 600), u(0.05, 0.8)))

    def cough(voiced: bool, shape: Any = None) -> np.ndarray:
        burst, air = noise(u(0.02, 0.06)), noise(u(0.08, 0.3))
        parts = [band(burst, u(150, 500), u(3000, 7000)) * fade(len(burst), 0.002, u(0.02, 0.05)) * u(1, 4),
                 band(air, u(250, 700), u(2500, 6000)) * fade(len(air), 0.004, u(0.04, 0.15))]
        if voiced:
            v = cords(u(0.05, 0.2), u(110, 450), u(0.02, 0.15))
            parts.append((v + u(0.1, 0.5) * rng.standard_normal(len(v))) * fade(len(v), 0.01, u(0.03, 0.12)) * u(0.6, 2.5))
        return mouth(np.concatenate(parts), *(shape or throat()))

    def ring(s: float, *tones: tuple[float, float, float]) -> np.ndarray:
        t = np.arange(int(RATE * s)) / RATE
        x = sum(g * np.sin(2 * np.pi * f * t + u(0, 6)) * np.exp(-t / d) for f, g, d in tones)
        return x + rng.standard_normal(len(t)) * u(0.1, 0.6) * np.exp(-t / 0.004)

    yield "cough", cough(False)
    yield "coughvoiced", cough(True)
    who = throat()
    yield "coughfit", np.concatenate([y for _ in range(int(rng.integers(2, 7)))
                                      for y in (cough(rng.random() < 0.6, who), gap(0.06, 0.4))])
    air = noise(u(0.15, 0.5))
    yield "sneeze", band(air, u(900, 2500), u(5000, 7800)) * fade(len(air), 0.004, u(0.06, 0.2))
    growl = cords(u(0.2, 0.7), u(50, 140), u(0.05, 0.3))
    growl = mouth((growl + u(0.1, 0.5) * rng.standard_normal(len(growl))) * fade(len(growl), 0.02, u(0.1, 0.35)), *throat())
    yield "throat", np.concatenate([growl, gap(0.03, 0.12), growl[: len(growl) // 2] * u(0.4, 1)])
    yield "knock", np.concatenate([y for _ in range(int(rng.integers(1, 5))) for y in (
        ring(0.14, (u(80, 220), 1, u(0.02, 0.05)), (u(250, 600), u(0.2, 0.8), 0.025), (u(700, 1500), u(0, 0.4), 0.015)),
        gap(0.06, 0.2))])
    slam = noise(0.5)
    yield "door", band(slam, 40, u(300, 1200)) * fade(len(slam), 0.003, u(0.05, 0.15)) * u(1, 3) + ring(
        0.5, (u(60, 130), 1, u(0.06, 0.15)), (u(160, 320), u(0.2, 0.8), 0.08))
    keys = np.zeros(RATE * 2)
    click = u(500, 1500)
    for at in np.cumsum(u(0.06, 0.26, 14)):
        i = int(at * RATE)
        if i < len(keys) - 800:
            keys[i : i + 800] += band(noise(0.05), click, 7000) * np.exp(-np.arange(800) / u(50, 140)) * u(0.5, 1.3)
    yield "typing", keys
    yield "cup", ring(0.5, (u(1300, 2800), 1, u(0.04, 0.15)), (u(3000, 4600), u(0.2, 0.9), 0.06),
                      (u(300, 900), u(0, 0.5), 0.03))
    scrape = np.sign(cords(u(0.2, 0.7), u(70, 260), u(0.2, 0.6)))
    yield "chair", band(scrape + noise(1)[: len(scrape)], u(200, 500), u(2000, 5000)) * fade(len(scrape), 0.05, u(0.1, 0.3))


def make(folder: Path, gemini: bool, limit: int) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for seed in range(12):
        for name, x in procedural(np.random.default_rng(100 + seed)):
            pcm = np.rint(x / np.abs(x).max() * 16000).astype("<i2").tobytes()
            write(folder / f"other_{name}_made{seed}.wav", pcm, RATE)
    from voxling.voice.tts import WinRTSynth

    try:
        first = WinRTSynth()
        first._ensure()
        voices = [v for v in first._infos if v.language.lower().startswith("en")][:4]
        for i, v in enumerate(voices):
            synth = WinRTSynth(v.id)
            for name in ("stop", "wait", "no", "stopit", "holdon", "ok"):
                audio = synth.synth(WORDS[name])
                write(folder / f"word_{name}_windows{i}.wav", audio.pcm, audio.rate)
            audio = synth.synth(VOICE)
            write(folder / f"voice_windows{i}.wav", audio.pcm, audio.rate)
            synth.close()
    except Exception as exc:  # noqa: BLE001
        print(f"no Windows voices ({type(exc).__name__}: {exc})")
    if gemini:
        sets = (("word", WORDS, ""), ("other", OTHERS, ""), ("soft", WORDS, "speaking softly and quietly"),
                ("answer", ANSWERS, ""))
        jobs = [(f"{kind}_{k}_{v}", text, v, style) for v in SPEAKERS for kind, texts, style in sets
                for k, text in texts.items()]
        jobs += [(f"voice_{v}", VOICE, v, "") for v in SPEAKERS]
        jobs = [j for j in jobs if not (folder / f"{j[0]}.wav").exists()][:limit]
        with ThreadPoolExecutor(8) as ex:
            print(f"Gemini TTS: {sum(ex.map(lambda j: _gemini(folder, *j), jobs))} of {len(jobs)} clips made")
    for kind, one, names in (("series", "other", SERIES), ("again", "soft", {k: (k, k) for k in AGAIN})):
        for name, parts in names.items():
            for who in sorted({p.stem.split("_")[2] for p in folder.glob(f"{one}_{parts[0]}_*.wav")}):
                files = [folder / f"{one}_{part}_{who}.wav" for part in parts]
                if all(f.exists() for f in files):
                    write(folder / f"{kind}_{name}_{who}.wav", in_a_row([read(f) for f in files], f"{name}{who}"), RATE)
    kinds = collections.Counter(p.name.split("_")[0] for p in folder.glob("*.wav"))
    print(f"{folder}: " + ", ".join(f"{n} {k}" for k, n in sorted(kinds.items())))


def in_a_row(clips: list[np.ndarray], seed: str) -> bytes:
    """One sound after the other, 0.4 to 1.4 s apart, each about as loud as the first."""
    rng, out = np.random.default_rng(zlib.crc32(seed.encode())), []
    for x in clips:
        e = np.abs(x) > np.abs(x).max() * 0.03
        x = x[max(0, int(np.argmax(e)) - 320): len(x) - int(np.argmax(e[::-1])) + 320]
        if out:
            x = x * loudness(out[0]) / loudness(x) * 10 ** (rng.uniform(-4, 4) / 20)
            out.append(np.zeros(int(RATE * rng.uniform(0.4, 1.4)), "float32"))
        out.append(x)
    x = np.concatenate(out)
    return np.rint(x / max(1.0, np.abs(x).max() / 30000)).astype("<i2").tobytes()


def _gemini(folder: Path, name: str, text: str, voice: str, style: str) -> bool:
    import httpx

    from voxling.voice.tts import GEMINI_TTS_MODEL, _gemini_audio, parse_wav
    from voxling.win.credentials import CredentialStore

    part: dict[str, Any] = {"text": text}
    if style:
        part["speech_metadata"] = {"style": style}
    body = {"contents": [{"role": "user", "parts": [part]}],
            "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {"voiceConfig": {"voice": voice}}}}
    for _ in range(3):
        try:
            r = httpx.post(f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_TTS_MODEL}:generateContent",
                           json=body, headers={"x-goog-api-key": CredentialStore().get("gemini") or ""}, timeout=50)
        except httpx.HTTPError:
            continue
        if r.status_code != 200:
            continue
        data, mime = _gemini_audio(r.json())
        if not data:
            return False
        raw, m = base64.b64decode(data), re.search(r"rate=(\d+)", mime)
        rate = int(m.group(1)) if m else 24000
        if raw[:4] == b"RIFF":
            audio = parse_wav(raw)
            raw, rate = audio.pcm, audio.rate
        write(folder / f"{name}.wav", raw, rate)
        return True
    return False


# ---------------------------------------------------------------------------------------------- the room


def loudness(x: np.ndarray) -> float:
    """RMS of the parts that are not silence."""
    e = (x[: len(x) // 320 * 320].reshape(-1, 320) ** 2).mean(axis=1)
    return float(np.sqrt(e[e > e.max() * 1e-3].mean()))


def onset(x: np.ndarray) -> float:
    """When the sound begins (s): the first 10 ms within 25 dB of its loudest."""
    e = (x[: len(x) // 160 * 160].reshape(-1, 160) ** 2).mean(axis=1)
    return int(np.argmax(e > e.max() * 10**-2.5)) * 0.01


def reflections(rt60: float, drr: float) -> np.ndarray:
    rng = np.random.default_rng(3)
    n = int(0.3 * RATE)
    d = np.exp(-6.9 * np.arange(n) / RATE / rt60)
    h = rng.standard_normal(n) * d
    for i in rng.integers(40, 400, 6):
        h[i] += rng.uniform(-1, 1) * 4 * d[i]
    h[0] = 0
    h *= np.sqrt(10 ** (-drr / 10) / np.sum(h * h))
    h[0] = 1
    a = 1 / (1 + 2 * np.pi * 200 / RATE)  # a small speaker has no bass
    high = a ** np.arange(256) * a
    high[1:] -= a ** np.arange(255) * a
    h = np.convolve(h, high)[:n]
    return (h / np.sqrt(np.sum(h * h))).astype("float32")


class Service:
    """The service's place: keeps what it is sent."""

    name, max_fps, stays_on_pc, quick_replies = "bench", 1.0, True, True

    def __init__(self) -> None:
        self.sent: list[bytes] = []

    async def send_audio(self, pcm: bytes) -> None:
        self.sent.append(pcm)

    def __getattr__(self, name: str) -> Any:
        async def nothing(*a: Any, **k: Any) -> None:
            return None

        return nothing


class Ears(Service):
    """A service that hears: words, as gemini-4-live wrote them down, and when. ``whole``: it has sent all of its answer
    when the sound comes; else it sends it a little ahead of the voice, and stops when it hears somebody speak."""

    NOTICES_S, WRITES_S, GOES_ON_S, LEAD_S = 0.45, 0.7, 0.7, 3.0
    cut_reply = drop_reply = None  # gemini-4-live cuts its reply by itself when a note comes in

    def __init__(self, text: str, whole: bool, voice: np.ndarray, end: float) -> None:
        super().__init__()
        self.text, self.end = text, end
        self.pcm, self.at = voice.astype("<i2").tobytes(), 0  # of its answer, and how much of it is sent
        self.words, self.told = VOICE.split() * 9, 0
        self.speaking, self.lead = True, 1e9 if whole else self.LEAD_S
        self.heard_at, self.due = None, [(0.3, self._asked)]
        self.now, self.handle = 0.0, None

    async def send_audio(self, pcm: bytes) -> None:
        self.sent.append(pcm)
        x = np.frombuffer(pcm, "<i2").astype("float32")
        if self.heard_at is None and self.text and self.now >= AT and np.sqrt((x * x).mean()) > 100:
            self.heard_at = self.now
            self.due += [(self.now + self.NOTICES_S, self._notices), (max(self.now, self.end) + self.WRITES_S, self._writes)]

    async def send_text(self, text: str) -> None:
        self.due += [(self.now + 0.1, lambda: self._say("interrupted", "turn_complete")),
                     (self.now + self.GOES_ON_S, self._goes_on)]

    def _say(self, *kinds: Any) -> None:
        from voxling.brain.live.base import LiveEvent

        for k in kinds:
            self.handle(LiveEvent(k) if isinstance(k, str) else LiveEvent(k[0], **k[1]))

    def _asked(self) -> None:
        self._say(("activity", dict(active=True)), ("activity", dict(active=False)),
                  ("transcript_in", dict(text="What did you find?")), ("transcript_in", dict(final=True)))

    def _notices(self) -> None:
        self._say(("activity", dict(active=True)))
        if self.speaking:
            self.speaking = False
            self._say(("transcript_out", dict(final=True)), "interrupted", "turn_complete")

    def _writes(self) -> None:
        self._say(("activity", dict(active=False)), ("transcript_in", dict(text=self.text)), ("transcript_in", dict(final=True)))
        self._say(("audio", dict(audio=self.pcm[:48_000])), ("transcript_out", dict(text="Yes?")),
                  ("transcript_out", dict(final=True)), "turn_complete")

    def _goes_on(self) -> None:
        self.speaking, self.lead = True, self.now - 0.3 + self.LEAD_S - self.at / 48_000 + self.LEAD_S

    def tick(self, now: float) -> None:
        self.now = now
        while self.speaking and now > 0.35 and self.at / 48_000 < now - 0.3 + self.lead and self.at < len(self.pcm):
            piece, self.at = self.pcm[self.at : self.at + 24_000], self.at + 24_000
            said, self.told = " ".join(self.words[self.told : self.told + 1]), self.told + 1
            self._say(("audio", dict(audio=piece)), ("transcript_out", dict(text=said + " ")))
            if self.at >= len(self.pcm):
                self.speaking = False
                self._say(("transcript_out", dict(final=True)), "turn_complete")
        due, self.due = [d for d in self.due if d[0] <= now], [d for d in self.due if d[0] > now]
        for _at, do in sorted(due, key=lambda d: d[0]):
            do()


class Silent:
    def __getattr__(self, name: str) -> Any:
        return lambda *a, **k: None


async def scene(sound: np.ndarray, room: str, voice: np.ndarray, *, weights: Path | None = None, only_wait: bool = False,
                detection: str = "standard", after: float = 1.6, ears: tuple[str, bool] | None = None) -> dict[str, Any]:
    """``sound`` (as loud as it is at the microphone) over ``voice``. ``only_wait``: nothing is judged, and whatever
    would stop the voice only pauses it (for ``fit``: what is heard of the whole sound). ``ears``: what the service
    writes for the sound, and whether it had sent all of its answer."""
    from voxling.brain.live.session import LiveDeps, LiveSession
    from voxling.core.config import Settings
    from voxling.voice.echo import EchoCanceller, make_detector
    from voxling.voice.stream import EchoGuard, MicStream, SpeakerStream, _Resampler

    r, now = ROOMS[room], [100.0]
    settings = Settings()
    settings.live_voice_detection = detection
    settings.live_speaker = "headphones" if room == "headset" else "speakers"
    speaker = SpeakerStream(rate=24000)
    speaker._out_rate, speaker._resampler, speaker._stream = OUT_RATE, _Resampler(24000, OUT_RATE), object()
    speaker._latency, speaker._clock = r["olat"], lambda: now[0]
    canceller = EchoCanceller(clock=lambda: now[0]) if room != "headset" else None
    speaker.echo_sink = canceller
    mic = MicStream(processor=canceller, watch_s=0)
    chunks: list[bytes] = []
    mic._running, mic._on_chunk, mic._on_level = True, chunks.append, None
    mic._carry, mic._level_buf = np.zeros(0, "<i2"), np.zeros(0, "float32")
    guard = EchoGuard(settings.live_speaker, canceller=canceller)
    try:
        from voxling.voice import judge
    except ImportError:
        judge = None  # an older copy of Voxling
    if judge is not None and not only_wait:
        if weights is not None:
            judge.WEIGHTS_PATH = weights
        guard.judge = judge.make_judge()
    begin = AT - onset(sound)
    after = 6.0 if ears else after
    service = Ears(*ears, voice, begin + len(sound) / RATE) if ears else Service()
    session = LiveSession(LiveDeps(
        settings=settings, backend=service, mic=mic, speaker=speaker, capture=None, shell=None, elements=None,
        input_backend=None, monitor=None, gate=None, events=Silent(), brain=None, make_provider=lambda spec: None,
        fast_spec=lambda k: "", skills={}, echo=guard, detector=make_detector(settings), clock=lambda: now[0],
        run_ticker=False))
    session._loop, session._running, session._audio_q = asyncio.get_running_loop(), True, asyncio.Queue(maxsize=200)
    session._update_state = lambda *a, **k: None
    stops: list[float] = []
    if only_wait:
        session._barge_in = lambda why: speaker.hold()
    else:
        flush = speaker.flush
        speaker.flush = lambda *a, **k: (stops.append(now[0] - 100), flush(*a, **k))[1]
    pump = asyncio.ensure_future(session._audio_pump())
    if ears:
        service.handle, session._last_activity, session._started_at = session._handle, now[0], now[0]
        session._send_frame = service.nothing  # there is no screen

    dur = begin + len(sound) / RATE + after
    n = int(dur * RATE) + RATE
    heard = np.random.default_rng(0).standard_normal(n).astype("float32") * 32768 * 10 ** (r["noise"] / 20)
    i = int(begin * RATE)
    heard[i : i + len(sound)] += sound
    played, down = np.zeros(n + RATE, "float32"), _Resampler(OUT_RATE, RATE)
    h, gain = reflections(r["rt60"], r["drr"]), 10 ** (r["echo"] / 20)
    spectrum = np.fft.rfft(h, 16384)
    w, frames, waited, out = int(r["olat"] * RATE), OUT_RATE // 50, 0.0, []
    for k in range(int(dur / TICK)):
        t = k * TICK
        now[0] = 100 + t
        if ears:
            service.tick(t)
            if k % 3 == 0:
                await session.tick()
        elif k == 15:
            speaker.play(voice.astype("<i2").tobytes())
        buf = bytearray(frames * 2)
        speaker._callback(buf, frames, None, None)
        block = np.frombuffer(bytes(buf), "<i2").astype("float32")
        out.append(np.abs(block).max())
        low = down.push(block)
        played[w : w + len(low)] = low
        w += len(low)
        waited += TICK * bool(getattr(session, "_voice_waits", False))
        end = int((t - TICK) * RATE)
        if k % 2 == 0 or end < 640:
            continue
        lo = end - 640 - 32 - len(h) + 1
        x = np.concatenate([np.zeros(max(0, -lo), "float32"), played[max(0, lo) : end - 32]])
        echo = np.fft.irfft(np.fft.rfft(x, 16384) * spectrum, 16384)[len(h) - 1 : len(h) - 1 + 640] * gain
        block = np.clip(np.rint(echo + heard[end - 640 : end]), -32768, 32767).astype("<i2")
        mic._callback(block.tobytes(), 640, None, None)
        for c in chunks:
            session._audio_q.put_nowait(c)
        chunks.clear()
        while not session._audio_q.empty():
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    pump.cancel()
    await asyncio.gather(pump, return_exceptions=True)
    session._running = False
    stop = next((s for s in stops if s >= AT - 0.02), None)
    # When the speaker went quiet: from there on 160 ms without a sound.
    first = int(AT / TICK)
    silent = next((i for i in range(first, len(out) - 8) if max(out[i : i + 8]) < 40), None)
    return {"stop": None if stop is None else round(stop - AT, 3), "waited": round(waited, 2),
            "ended": stop is not None or max(out[-50:]) < 40,
            "silent": None if silent is None else round(silent * TICK - AT, 3),
            "early": any(0.4 < s < AT - 0.02 for s in stops),  # (the question itself empties the speaker)
            "failed": guard.judge is not None and guard.judge.failed if judge is not None else False,
            "sent": np.frombuffer(b"".join(service.sent), "<i2")}


Scene = tuple[Path, str, float, Path, int]  # the sound, the room, how loud, Voxling's voice, a seed for the place in it


def written(folder: Path) -> Any:
    """What the service writes down for a sound of DIR (``--ears``)."""
    file = folder / "heard.json"
    known = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}

    def text(name: str) -> str:
        kind, what, who = name.split("_")
        if name in known:
            return known[name].strip()
        if kind == "series":
            return " ".join(filter(None, (text(f"other_{part}_{who}") for part in dict.fromkeys(SERIES[what]))))
        if kind == "again":
            return " ".join([text(f"soft_{what}_{who}")] * 2)
        return "Achoo!" if what == "achoo" else "" if kind == "other" else (ANSWERS if kind == "answer" else WORDS)[what]

    return text


def _job(a: tuple[Scene, dict[str, Any]]) -> dict[str, Any]:
    (path, room, db, voice_path, seed), how = a
    logging.disable(logging.CRITICAL)
    voice, x = read(voice_path, 24000), read(path)
    voice = np.roll(voice, -int(np.random.default_rng(seed).integers(len(voice))))
    voice = np.concatenate([voice] * (1 + 24000 * 20 // len(voice)))
    echo = loudness(voice) * 10 ** (ROOMS[room]["echo"] / 20) if room != "headset" else 32768 * 10 ** (-36 / 20)
    return asyncio.run(scene(x * echo * 10 ** (db / 20) / loudness(x), room, voice, **how))


def sounds(folder: Path, every: int) -> tuple[list[Path], list[Path]]:
    voices = sorted(folder.glob("voice_*.wav"))
    clips = sorted(p for k in LEVELS for p in folder.glob(f"{k}_*.wav"))[::every]
    if not voices or not clips:
        raise SystemExit(f"{folder} needs voice_*.wav and word_/soft_/other_*.wav: run `make` first")
    return voices, clips


def measure(folder: Path, rooms: list[str], jobs: int, every: int, detection: str, weights: Path | None,
            ears: bool = False) -> None:
    voices, clips = sounds(folder, every)
    todo: list[Scene] = [(p, r, db, voices[(i + n) % len(voices)], 100 * i + n) for i, p in enumerate(clips)
                         for n, (r, db) in enumerate((r, db) for r in rooms for db in LEVELS[p.name.split("_")[0]])]
    with ProcessPoolExecutor(jobs) as ex:
        text = written(folder)
        done = list(ex.map(_job, [(t, dict(detection=detection, weights=weights) | (
            dict(ears=(text(t[0].stem), i % 2 == 0)) if ears else {})) for i, t in enumerate(todo)], chunksize=4))
    rows = [(p.stem, r, db, out) for (p, r, db, _v, _s), out in zip(todo, done)]
    print(f"{len(rows)} scenes over {len(voices)} voices with {SRC}")
    if any(r["failed"] for *_, r in rows):
        print("the judge FAILED in some of them")
    early = sum(r["early"] for *_, r in rows)
    if early:
        print(f"in {early} of them Voxling had already stopped itself, before the sound: left out below")
        rows = [x for x in rows if not x[3]["early"]]

    def table(key: Any) -> None:
        groups = collections.defaultdict(list)
        for name, room, db, r in rows:
            groups[key(name, room, db)].append(r)
        for k, v in sorted(groups.items()):
            ends = [r for r in v if (r["ended"] if ears else r["stop"] is not None)]
            took = [r["silent"] for r in ends if r["silent"] is not None]
            waits = [r["waited"] for r in v if r["waited"]]
            print(f"  {k:28s} {'ended' if ears else 'stopped'} {len(ends):4d} of {len(v):4d}"
                  + (f", quiet after {statistics.median(took) * 1000:4.0f} ms" if took else "")
                  + (f", waited in {len(waits)} ({statistics.mean(waits):.2f} s)" if waits else ""))

    table(lambda name, room, db: f"{name.split('_')[0]:6s}{room:8s}{db:+.0f} dB")
    table(lambda name, room, db: " ".join(name.split("_")[:2]))


# ---------------------------------------------------------------------------------------------- the weights


def _windows(a: tuple[str, np.ndarray]) -> np.ndarray:
    """Silero's memory in every window the judge counts of what it hears (not those of the sound's echo)."""
    from voxling.voice.judge import CHUNK, SpeechJudge

    judge = SpeechJudge(weights=np.zeros(128), bias=-1.0)  # never sure: it listens to the end
    memory, counts, window = [], [], judge._window

    def keep(score: float, db: float, words: float) -> None:
        window(score, db, words)
        memory.append(judge._vad.memory.copy())
        counts.append(db >= judge.LOUD_FLOOR_DB - 10.0 and db >= judge._peak - judge.FADED_DB)

    judge._window = keep
    raw = a[1][int((AT - 0.4) * RATE):].tobytes()
    for i in range(0, len(raw) - CHUNK + 1, CHUNK):
        judge.feed(raw[i : i + CHUNK], voice=True)
    return np.array(memory, "float32").reshape(-1, 128)[np.array(counts, bool)]


def regression(rows: list[tuple[str, np.ndarray]], ridge: float = 3e-3) -> tuple[np.ndarray, float]:
    """Log odds that a window is words. Every recording weighs the same, soft words twice, words as much as the rest."""
    x = np.concatenate([m for _, m in rows])
    y = np.concatenate([np.full(len(m), not n.startswith("other"), float) for n, m in rows])
    w = np.concatenate([np.full(len(m), (2.0 if n.startswith("soft") else 1.0) / max(1, len(m))) for n, m in rows])
    for side in (y > 0, y == 0):
        w[side] /= w[side].sum() * 2
    mean, sd = x.mean(0), x.std(0) + 1e-3
    z = np.c_[(x - mean) / sd, np.ones(len(x))]
    keep = np.eye(129) * ridge
    keep[-1, -1] = 0
    b = np.zeros(129)
    for _ in range(12):
        p = 1 / (1 + np.exp(-z @ b))
        step = np.linalg.solve((z * (w * p * (1 - p))[:, None]).T @ z + keep, z.T @ (w * (p - y)) + keep @ b)
        b -= step
        if np.abs(step).max() < 1e-4:
            break
    return b[:-1] / sd, float(b[-1] - (b[:-1] * mean / sd).sum())


def _judged(a: tuple[str, np.ndarray, np.ndarray, float]) -> tuple[str, bool]:
    from voxling.voice.judge import CHUNK, SpeechJudge

    name, pcm, w, b = a
    judge, raw = SpeechJudge(weights=w, bias=b), pcm[int((AT - 0.4) * RATE):].tobytes()
    return name, any(judge.feed(raw[i : i + CHUNK], voice=True).speech for i in range(0, len(raw) - CHUNK + 1, CHUNK))


def fit(folder: Path, to: Path, rooms: list[str], jobs: int, every: int, draws: int) -> None:
    voices, clips = sounds(folder, every)
    folds = min(4, len(voices))
    rng, todo = np.random.default_rng(1), []
    for p in clips:  # every sound over a voice of every fold, each time in another room, as loud, at another place
        levels = LEVELS[p.name.split("_")[0]]
        for i in range(folds * draws):
            todo.append((p, str(rng.choice(rooms)), float(rng.uniform(levels[0], levels[-1])),
                         voices[int(rng.choice(np.arange(i % folds, len(voices), folds)))], int(rng.integers(1 << 30))))
    who = [zlib.crc32(p.stem.split("_")[-1].encode()) % folds for p, *_ in todo]
    over = [voices.index(v) % folds for _p, _r, _db, v, _s in todo]
    with ProcessPoolExecutor(jobs) as ex:
        heard = [(t[0].stem, r["sent"]) for t, r in zip(todo, ex.map(
            _job, [(t, dict(only_wait=True, after=0.8)) for t in todo], chunksize=4))]
        rows = [(n, m) for (n, _), m in zip(heard, ex.map(_windows, heard, chunksize=8))]
        checks = []
        for f in range(folds):
            known = [r for r, a, b in zip(rows, who, over) if a != f and b != f]
            if len({r[0].startswith("other") for r in known}) == 2:
                w, b = regression(known)
                checks += [(n, pcm, w, b) for (n, pcm), a, o in zip(heard, who, over) if a == o == f]
        said = collections.defaultdict(list)
        for name, speech in ex.map(_judged, checks, chunksize=8):
            said[name.split("_")[0]].append(speech)
    print(f"{len(rows)} recordings, {sum(len(m) for _, m in rows)} windows. On people and voices the fit has not heard:")
    for kind, v in sorted(said.items()):
        print(f"  {kind:6s} taken for speech {sum(v)} of {len(v)} ({100 * sum(v) / len(v):.0f}%)")
    w, b = regression(rows)
    about = ("Speech or another sound, from Silero VAD's memory (128 numbers): log odds = weights . memory + bias. "
             "Logistic regression fitted by scripts/speech_judge_bench.py on synthetic speech and sounds only "
             "(docs/fix-log.md, 2026-12-23).")
    to.write_text(json.dumps({"about": about, "bias": round(b, 5), "weights": [round(float(x), 5) for x in w]}),
                  encoding="utf-8")
    print(f"weights: {to}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="what", required=True)
    for name in ("make", "measure", "fit"):
        p = sub.add_parser(name)
        p.add_argument("folder", type=Path)
        if name == "make":
            p.add_argument("--gemini", action="store_true", help="also Gemini TTS (costs a little)")
            p.add_argument("--limit", type=int, default=1000, help="at most this many Gemini clips")
            continue
        p.add_argument("--rooms", default="desk,live" if name == "measure" else "desk,live,headset")
        p.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 3))
        p.add_argument("--every", type=int, default=1, help="only every Nth sound")
        if name == "measure":
            p.add_argument("--src", help="measure this copy of Voxling")
            p.add_argument("--ears", action="store_true", help="the service hears words: does the answer end?")
            p.add_argument("--detection", default="standard", choices=("standard", "smart"))
            p.add_argument("--weights", type=Path, help="instead of the shipped ones")
        else:
            p.add_argument("to", type=Path)
            p.add_argument("--draws", type=int, default=2, help="times each sound is heard per fold")
    a = ap.parse_args()
    if a.what == "make":
        make(a.folder, a.gemini, a.limit)
    elif a.what == "measure":
        measure(a.folder, a.rooms.split(","), a.jobs, a.every, a.detection, a.weights and a.weights.resolve(),
                a.ears)
    else:
        fit(a.folder, a.to, a.rooms.split(","), a.jobs, a.every, a.draws)


if __name__ == "__main__":
    main()
