"""Hearing and speaking for a conversation through the user's own chat model (``cascade.py``).

Settings (``core.config``):

  live_engine  auto     Gemini or OpenAI as provider: their speech-to-speech model. Any other provider:
                        the provider's own model, with the hearing and speaking below.
               own      always the provider's own model, with the hearing and speaking below
               gemini   Gemini Live with the saved Gemini key (the fastest), whatever the provider
               openai   OpenAI Realtime with the saved OpenAI key
  live_hear    auto | local[:<size>] | groq | openai | gemini | openrouter | server[:<model>]
  live_speak   auto | windows | groq | openai[:<voice>] | gemini[:<voice>] | server[:<voice>[@<model>]]
  base_urls["speech"]  the address of a speech server (any server with OpenAI's /audio/transcriptions
                       and /audio/speech, such as one running Whisper and Kokoro on this PC)

What each provider offers (their own documentation, checked 20 December 2026):

- Anthropic (Claude): no speech to text and no text to speech (platform.claude.com/docs/en/api/overview).
- Groq: Whisper (``whisper-large-v3-turbo``, $0.04 an hour, at least 10 s a request) and Orpheus voices
  for English (``canopylabs/orpheus-v1-english``, $22 per million characters) and Saudi Arabic
  (``canopylabs/orpheus-arabic-saudi``, $40), 200 characters a request (console.groq.com/docs/speech-to-text,
  console.groq.com/docs/text-to-speech).
- OpenRouter: OpenAI-shaped ``/audio/transcriptions`` (``openai/whisper-large-v3`` among others) and
  ``/audio/speech``; prices vary by model (openrouter.ai/docs/guides/overview/multimodal/stt.md).
- xAI (Grok): speech to text and voices of its own, not OpenAI-shaped (docs.grok.com); Voxling has no xAI
  provider, so Grok through OpenRouter or a compatible address uses the parts below.

Automatic choices: the provider's own hearing and voice where it has them; else Whisper on this PC; else
(only when the model is not on this PC) a saved Groq, OpenAI or Gemini key; and Windows voices for
speaking. With a model on this PC the automatic choices never leave the PC.

Imports nothing heavy: the Settings window reads it.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ...core.text import N_, fmt, marked

ENGINE_CHOICES = ("auto", "own", "gemini", "openai")
HEAR_CHOICES = ("auto", "local", "groq", "openai", "gemini", "openrouter", "server")
SPEAK_CHOICES = ("auto", "windows", "groq", "openai", "gemini", "server")
SPEECH_URL_KEY = "speech"  # base_urls["speech"]: the speech server's address

GROQ_BASE = "https://api.groq.com/openai/v1"
OPENROUTER_BASE = "https://openrouter.ai/api/v1"
HEAR_MODELS = {"groq": "whisper-large-v3-turbo", "openai": "gpt-4o-mini-transcribe",
               "gemini": "gemini-3.5-flash-lite", "openrouter": "openai/whisper-large-v3", "server": "whisper-1"}
LOCAL_GPU_SIZE = "large-v3-turbo"  # the most accurate Whisper; fast with a graphics card
LOCAL_CPU_SIZE = "small"  # fine without one
GROQ_ENGLISH = ("canopylabs/orpheus-v1-english", "autumn")
GROQ_ARABIC = ("canopylabs/orpheus-arabic-saudi", "noura")
GROQ_LIMIT = 200  # characters per request (console.groq.com/docs/text-to-speech)
SERVER_VOICE = ("alloy", "tts-1")  # what most OpenAI-shaped speech servers accept by default

# What the paid parts cost, USD (providers' pages, December 2026; the per-character figures for OpenAI and
# Gemini voices are estimates from their per-minute prices at about 15 characters a second).
HEAR_USD_PER_MIN = {"groq": 0.04 / 60, "openai": 0.003, "gemini": 0.0006, "openrouter": 0.006}
HEAR_MIN_S = {"groq": 10.0}
SPEAK_USD_PER_CHAR = {"openai": 0.015 / 900, "gemini": 0.010 / 900}
GROQ_USD_PER_CHAR = {"english": 22e-6, "arabic": 40e-6}

LABELS = {
    "local": N_("Whisper on this PC"),  # tr: speech recognition that runs on the user's computer
    "groq": "Groq",
    "openai": "OpenAI",
    "gemini": "Google Gemini",
    "openrouter": "OpenRouter",
    "server": N_("your speech server"),  # tr: a speech program the user runs; inside a sentence
    "windows": N_("Windows voices"),  # tr: the voices built into Windows
}
KEY_NAMES = {"groq": "groq", "openai": "openai", "gemini": "gemini", "openrouter": "openrouter"}


@dataclass(frozen=True)
class Part:
    """One part of a conversation: how Voxling hears (``hear``) or speaks (``speak``)."""

    engine: str  # local, groq, openai, gemini, openrouter, server, windows; "" when none can be used
    model: str = ""  # hearing: the model or Whisper size ("" = pick when starting); speaking: the voice
    on_pc: bool = False  # nothing leaves this PC
    problem: str = ""  # "" when usable, else one plain sentence (English, wrapped for translation)
    hint: str = ""  # what to do about the problem
    paid: bool = False

    @property
    def label(self) -> str:
        return LABELS.get(self.engine, self.engine)


# --------------------------------------------------------------------------- the provider


def chat_vendor(settings: Any) -> str:
    from ..providers.catalog import canonical_vendor

    return canonical_vendor(settings.vendor())


def chat_private(settings: Any) -> bool:
    """The user picked a model on their own machine or network (Ollama, LM Studio, a compatible server
    there): automatic choices then never send the voice or the answers online."""
    from ..providers.catalog import self_hosted

    vendor = chat_vendor(settings)
    if vendor == "demo":
        return False
    return vendor in ("ollama", "lmstudio") or self_hosted(getattr(settings, "provider", "") or "", settings)


def chat_on_pc(settings: Any) -> bool:
    """The chat model answers from this PC itself (not one of Ollama's cloud models, not another machine)."""
    from ..memory import _local_spec

    return _local_spec(settings, getattr(settings, "provider", "") or f"{chat_vendor(settings)}:")


def model_place(settings: Any) -> str:
    """Where a model picked in Ollama or LM Studio, or behind a server on the user's own network, really runs:
    "here" (this PC), "online" (one of Ollama's cloud models) or "elsewhere" (another computer)."""
    from ..providers.catalog import runs_online

    if chat_on_pc(settings):
        return "here"
    return "online" if runs_online(getattr(settings, "provider", "") or "") else "elsewhere"


def _key(secrets: Any, vendor: str) -> str:
    try:
        from ..providers.base import read_key

        return read_key(secrets, KEY_NAMES.get(vendor, vendor))
    except Exception:  # noqa: BLE001
        return ""


def _choice(settings: Any, name: str, allowed: tuple[str, ...]) -> tuple[str, str]:
    raw = str(getattr(settings, name, "auto") or "auto").strip()
    engine, _, arg = raw.partition(":")
    engine = engine.strip().lower()
    return (engine if engine in allowed else "auto"), arg.strip()


def speech_url(settings: Any) -> str:
    return str((getattr(settings, "base_urls", None) or {}).get(SPEECH_URL_KEY, "") or "").strip().rstrip("/")


def _url_on_pc(url: str) -> bool:
    from ...core.private import on_this_pc

    return bool(url) and on_this_pc(url)


def _local_whisper() -> bool:
    from ...voice.stt import local_available

    return local_available()


# --------------------------------------------------------------------------- hearing

NO_WHISPER = N_("Whisper on this PC is not installed.")
# How to get hearing without a cloud key. The installed app has no Whisper inside: a speech server it is.
SERVER_HOW = N_("Run a speech server on this PC (Speaches, at speaches.ai, runs Whisper and voices for free), then "
                "enter its address in Settings > Conversation.")
PIP_HOW = N_("Install Whisper on this PC with: pip install voxling[local-voice]")  # tr: keep "pip install voxling[local-voice]" as it is
GROQ_HOW = N_("Or save a free Groq key: Groq's Whisper hears you quickly and costs very little.")


def _how_to_hear(cloud: bool) -> str:
    from ...core.frozen import is_frozen
    from ...core.text import join

    first = SERVER_HOW if is_frozen() else PIP_HOW
    return join(first, GROQ_HOW) if cloud else join(first, SERVER_HOW) if first is PIP_HOW else first


NO_SERVER = N_("No address is set for your speech server.")
NO_SERVER_HINT = N_("Enter it in Settings > Conversation, for example http://localhost:8000/v1.")


def _missing_key(vendor: str) -> tuple[str, str]:
    return (fmt("No {service} key is saved.", service=marked(LABELS[vendor])),
            N_("Save it in Settings > Your key, or pick another way to hear you in Settings > Conversation."))


def _hear_as(engine: str, model: str, settings: Any, secrets: Any) -> Part:
    if engine == "local":
        if not _local_whisper():
            return Part("local", model, True, NO_WHISPER, _how_to_hear(not chat_private(settings)))
        return Part("local", model, True)
    if engine == "server":
        url = speech_url(settings)
        if not url:
            return Part("server", model or HEAR_MODELS["server"], False, NO_SERVER, NO_SERVER_HINT)
        return Part("server", model or HEAR_MODELS["server"], _url_on_pc(url))
    if not _key(secrets, engine):
        problem, hint = _missing_key(engine)
        return Part(engine, model or HEAR_MODELS[engine], False, problem, hint, paid=True)
    return Part(engine, model or HEAR_MODELS[engine], False, paid=True)


def hear_part(settings: Any, secrets: Any) -> Part:
    """How Voxling hears the user in a conversation through their own model."""
    engine, model = _choice(settings, "live_hear", HEAR_CHOICES)
    if engine != "auto":
        return _hear_as(engine, model, settings, secrets)
    vendor = chat_vendor(settings)
    if vendor in ("groq", "openai", "gemini", "openrouter") and _key(secrets, vendor):
        return _hear_as(vendor, "", settings, secrets)  # the provider hears too
    if _local_whisper():
        return Part("local", "", True)
    url = speech_url(settings)
    local = chat_private(settings)
    if url and (_url_on_pc(url) or not local):
        return Part("server", HEAR_MODELS["server"], _url_on_pc(url))
    if not local:  # a cloud model: a saved key that can hear, the cheapest first
        for other in ("groq", "openai", "gemini"):
            if _key(secrets, other):
                return _hear_as(other, "", settings, secrets)
    return Part("", "", local, N_("Voxling has nothing to hear you with in a conversation yet."),
                _how_to_hear(not local))


# --------------------------------------------------------------------------- speaking


def _speak_as(engine: str, voice: str, settings: Any, secrets: Any) -> Part:
    if engine == "windows":
        return Part("windows", "", True)
    if engine == "server":
        url = speech_url(settings)
        if not url:
            return Part("server", voice, False, NO_SERVER, NO_SERVER_HINT)
        return Part("server", voice, _url_on_pc(url))
    if engine not in KEY_NAMES or not _key(secrets, engine):
        problem, hint = _missing_key(engine if engine in LABELS else "openai")
        return Part(engine, voice, False, problem, hint, paid=True)
    return Part(engine, voice, False, paid=True)


def speak_part(settings: Any, secrets: Any) -> Part:
    """How Voxling speaks in a conversation through the user's own model."""
    engine, voice = _choice(settings, "live_speak", SPEAK_CHOICES)
    if engine != "auto":
        return _speak_as(engine, voice, settings, secrets)
    vendor = chat_vendor(settings)
    if vendor in ("groq", "openai", "gemini") and _key(secrets, vendor):
        return _speak_as(vendor, "", settings, secrets)
    return Part("windows", "", True)


# --------------------------------------------------------------------------- the whole plan


def stays_on_pc(settings: Any, secrets: Any) -> bool:
    """Model, hearing and speaking all run on this PC: nothing of the conversation leaves it."""
    hear, speak = hear_part(settings, secrets), speak_part(settings, secrets)
    return chat_on_pc(settings) and hear.on_pc and speak.on_pc and not hear.problem and not speak.problem


def costs(settings: Any, secrets: Any) -> bool:
    """Does any part of a conversation through the user's own model cost money (the model, hearing or speaking)?"""
    from ..providers.catalog import self_hosted

    return (not self_hosted((getattr(settings, "provider", "") or "").strip(), settings)
            or hear_part(settings, secrets).paid or speak_part(settings, secrets).paid)


def problem(settings: Any, secrets: Any) -> tuple[str, str]:
    """("", "") when a conversation can start, else (what is missing, what to do)."""
    for part in (hear_part(settings, secrets), speak_part(settings, secrets)):
        if part.problem:
            return part.problem, part.hint
    return "", ""


def describe(settings: Any, secrets: Any) -> list[str]:
    """Plain sentences for Settings: what a conversation uses, the speed warning and where things go."""
    from ..providers.catalog import info

    row = info(chat_vendor(settings))
    service = row.label if row is not None else chat_vendor(settings)
    place = model_place(settings) if chat_private(settings) else ""
    if place in ("online", "elsewhere"):
        service = service.split(" (")[0]  # not "Ollama (on this PC)"
    hear, speak = hear_part(settings, secrets), speak_part(settings, secrets)
    lines: list[str] = []
    if hear.problem or speak.problem:
        bad = hear if hear.problem else speak
        lines.append(fmt("Conversations can't start yet: {problem}", problem=marked(bad.problem)))  # tr: {problem} is one sentence
        lines.append(bad.hint)
        return lines
    lines.append(fmt("Conversations use {service}. Voxling hears you with {hearing} and answers with {speaking}.",
                     service=marked(service), hearing=marked(hear.label), speaking=marked(speak.label)))  # tr: {hearing} and {speaking} name services such as "Whisper on this PC" or "Windows voices"
    lines.append(N_("Answers come a little slower than with Gemini or OpenAI, which hear and speak in one step. "
                    "For the quickest conversation, use a Gemini or OpenAI key."))
    saved = [v for v in ("gemini", "openai") if _key(secrets, v)]
    if saved and not chat_private(settings):
        lines.append(fmt("You have a saved {service} key: choose it under \"Who holds conversations\" for quicker "
                         "answers.", service=marked(LABELS[saved[0]])))
    if stays_on_pc(settings, secrets):
        lines.append(N_("Everything stays on this PC: your voice, your screen and the answers."))
    elif place:
        if place == "online":
            lines.append(fmt("{service} runs this model online: your screen and the words you say go to its servers.",
                             service=marked(service)))  # tr: {service} is a program such as Ollama
        elif place == "elsewhere":
            lines.append(fmt("{service} runs on another computer: your screen and the words you say go there.",
                             service=marked(service)))  # tr: {service} is a program such as Ollama
        for part in dict.fromkeys(p.label for p in (hear, speak) if not p.on_pc):
            if place == "here":
                lines.append(fmt("Your model runs on this PC, but {service} gets your voice or the answers online.",
                                 service=marked(part)))
            else:
                lines.append(fmt("{service} gets your voice or the answers.", service=marked(part)))  # tr: {service} is the name of a service, such as Groq
    return lines


# --------------------------------------------------------------------------- costs


def hear_cost(engine: str):
    per_min = HEAR_USD_PER_MIN.get(engine)
    if per_min is None:
        return None
    least = HEAR_MIN_S.get(engine, 0.0)
    return lambda seconds: max(float(seconds), least) / 60.0 * per_min


def speak_cost(engine: str):
    if engine == "groq":
        from ...voice.tts import dominant_script

        return lambda text: len(text) * GROQ_USD_PER_CHAR["arabic" if dominant_script(text) == "arabic" else "english"]
    per_char = SPEAK_USD_PER_CHAR.get(engine)
    return None if per_char is None else (lambda text: len(text) * per_char)


def chat_cost(settings: Any):
    """What a chat call costs (zero for a model on this PC or the user's own network)."""
    from ..prices import is_free, text_cost

    vendor = chat_vendor(settings)
    if is_free(vendor, settings=settings) or chat_private(settings):
        return lambda model, usage: 0.0
    return text_cost


# --------------------------------------------------------------------------- building the parts


class GroqVoice:
    """Groq's Orpheus voices: English and Saudi Arabic, 200 characters a request. Other languages, and
    English when the conversation's language is set to another one, go to the Windows voice."""

    name = "groq"

    def __init__(self, key: str, *, rate: float = 1.0, language: str = "", windows: Any = None,
                 voice: str = "", base_url: str = GROQ_BASE, transport: Any = None) -> None:
        from ...voice.tts import OpenAISynth

        self.language = (language or "").lower()
        self.windows = windows
        english_voice = voice if voice in ("autumn", "diana", "hannah", "austin", "daniel", "troy") else GROQ_ENGLISH[1]
        arabic_voice = voice if voice in ("abdullah", "fahad", "sultan", "lulwa", "noura", "aisha") else GROQ_ARABIC[1]
        self.english = OpenAISynth(key, english_voice, GROQ_ENGLISH[0], base_url, rate, transport=transport)
        self.arabic = OpenAISynth(key, arabic_voice, GROQ_ARABIC[0], base_url, rate, transport=transport)

    def _voice_for(self, text: str) -> Any:
        from ...voice.tts import dominant_script

        script = dominant_script(text)
        if script == "arabic":
            return self.arabic
        if script in ("latin", "") and (self.language in ("", "en") or self.language.startswith("en-")):
            return self.english
        return None

    def synth(self, text: str) -> Any:
        from ...voice.tts import Audio, _cut_long

        voice = self._voice_for(text)
        if voice is None:
            if self.windows is None:
                raise RuntimeError("no voice for this language")
            return self.windows.synth(text)
        parts = [voice.synth(piece) for piece in _cut_long(text, GROQ_LIMIT) if piece.strip()]
        if not parts:
            return Audio(b"", 24000)
        first = parts[0]
        return Audio(b"".join(p.pcm for p in parts if p.rate == first.rate and p.channels == first.channels),
                     first.rate, first.channels)

    def prewarm(self) -> None:
        self.english.prewarm()

    def close(self) -> None:
        for voice in (self.english, self.arabic):
            voice.close()


def _windows_voice(settings: Any) -> Any:
    import sys

    if sys.platform != "win32":
        return None
    from ...voice.tts import WinRTSynth

    return WinRTSynth(getattr(settings, "tts_voice", ""), getattr(settings, "tts_rate", 1.0),
                      getattr(settings, "language", ""))


# Where faster-whisper downloads each size from (its own table, faster_whisper/utils.py), most accurate first.
WHISPER_REPOS = (
    ("large-v3-turbo", "mobiuslabsgmbh/faster-whisper-large-v3-turbo"),
    ("large-v3", "Systran/faster-whisper-large-v3"),
    ("medium", "Systran/faster-whisper-medium"),
    ("small", "Systran/faster-whisper-small"),
    ("base", "Systran/faster-whisper-base"),
)


def cached_whisper(hub: str = "") -> str:
    """The most accurate Whisper size already downloaded on this PC ("" when none): using it downloads nothing."""
    import os
    from pathlib import Path

    root = Path(hub or os.environ.get("HF_HUB_CACHE") or
                Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface") / "hub")
    for size, repo in WHISPER_REPOS:
        snapshots = root / ("models--" + repo.replace("/", "--")) / "snapshots"
        try:
            if any((snap / "model.bin").is_file() for snap in snapshots.iterdir()):
                return size
        except OSError:
            continue
    return ""


def local_size() -> str:
    """Whisper on this PC: a size already downloaded, else the turbo model with a graphics card, else small."""
    from ...voice import stt

    return cached_whisper() or (LOCAL_GPU_SIZE if stt._cuda_usable() else LOCAL_CPU_SIZE)


def make_hearing(part: Part, settings: Any, secrets: Any) -> Any:
    from ...voice import stt

    if part.engine == "local":
        return stt.LocalWhisper(part.model or local_size())
    if part.engine == "gemini":
        base = (settings.base_urls.get("gemini") or stt.DEFAULT_BASE_URLS["gemini"]).strip().rstrip("/")
        return stt.GeminiTranscription(part.model, _key(secrets, "gemini"), base)
    if part.engine == "server":
        return stt.OpenAITranscription("openai-compatible", part.model, _key(secrets, "openai-compatible"),
                                       speech_url(settings))
    base = {"groq": GROQ_BASE, "openrouter": OPENROUTER_BASE}.get(part.engine) or stt.DEFAULT_BASE_URLS["openai"]
    base = (settings.base_urls.get(part.engine) or base).strip().rstrip("/")
    return stt.OpenAITranscription(part.engine, part.model, _key(secrets, part.engine), base)


def make_voice(part: Part, settings: Any, secrets: Any, windows: Any = None) -> Any:
    from ...voice.tts import GeminiSynth, OpenAISynth

    rate = getattr(settings, "tts_rate", 1.0)
    if part.engine == "groq":
        return GroqVoice(_key(secrets, "groq"), rate=rate, language=getattr(settings, "language", ""),
                         windows=windows, voice=part.model)
    if part.engine == "openai":
        voice, _, model = part.model.partition("@")
        return OpenAISynth(_key(secrets, "openai"), voice, model,
                           (settings.base_urls.get("openai") or "").strip(), rate)
    if part.engine == "gemini":
        voice, _, model = part.model.partition("@")
        return GeminiSynth(_key(secrets, "gemini"), voice or getattr(settings, "live_voice", ""), model,
                           (settings.base_urls.get("gemini") or "").strip(), rate)
    if part.engine == "server":
        voice, _, model = part.model.partition("@")
        return OpenAISynth(_key(secrets, "openai-compatible"), voice or SERVER_VOICE[0], model or SERVER_VOICE[1],
                           speech_url(settings), rate)
    return windows


def make_cascade_backend(settings: Any, secrets: Any, *, chat: Any = None, hearing: Any = None, voice: Any = None,
                         windows: Any = "default", detector: Any = None):
    """The conversation through the user's own model. Raises ``ProviderError`` (with a hint) when a part
    is missing. ``chat``, ``hearing``, ``voice``, ``windows`` and ``detector`` replace the real ones (tests)."""
    from ...core.types import ProviderError
    from ..providers.catalog import self_hosted
    from ..providers.factory import make_provider
    from .cascade import CascadeBackend

    what, hint = problem(settings, secrets)
    if what:
        raise ProviderError(what, status=400, hint=hint)
    hear, speak = hear_part(settings, secrets), speak_part(settings, secrets)
    spec = getattr(settings, "provider", "") or f"{settings.vendor()}:{settings.model()}"
    if chat is None:
        chat = make_provider(spec, settings, secrets)
    if windows == "default":
        windows = _windows_voice(settings)
    if hearing is None:
        hearing = make_hearing(hear, settings, secrets)
    if voice is None:
        voice = make_voice(speak, settings, secrets, windows)
    if voice is None:
        raise ProviderError(N_("Voxling has no voice to answer with on this PC."), status=400,
                            hint=N_("Add a voice in Windows Settings > Time & Language > Speech, or pick another "
                                    "voice in Settings > Conversation."))
    from ...voice.stt import split_spec

    end_ms = 1000 if getattr(settings, "live_noise_filter", "standard") == "strong" else 750
    if detector is None and getattr(settings, "live_voice_detection", "standard") == "smart":
        from ...voice.echo import make_detector
        from .cascade import START_MS

        detector = make_detector(settings, start_ms=START_MS, end_ms=end_ms)  # the standard one if it cannot load
    return CascadeBackend(
        chat, hearing, voice,
        chat_spec=f"{chat_vendor(settings)}:{split_spec(spec)[1]}",
        language=getattr(settings, "language", "") or "",
        fallback_voice=windows if voice is not windows else None,
        hear_cost=hear_cost(hear.engine),
        speak_cost=speak_cost(speak.engine),
        chat_cost=chat_cost(settings),
        stays_on_pc=stays_on_pc(settings, secrets),
        costs=costs(settings, secrets),
        chat_costs=not self_hosted(spec, settings),
        detector=detector,
        end_ms=end_ms,
    )
