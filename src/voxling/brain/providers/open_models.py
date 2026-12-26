"""Open models: which one to use for each of Voxling's jobs, and whether it is there.

Three routes run open models: Ollama and LM Studio on this PC, and Groq in the
cloud (with the user's Groq key). For each route, each job Voxling has
("task") and each kind of PC ("tier") the table below names one model, as that
route names it. The guide window (``voxling.ui.open_models_guide``) shows it.

Tiers: ``small`` runs on 8 GB of memory with no graphics card, ``balanced``
needs 16 GB of memory or an 8 GB graphics card, ``strong`` a graphics card with
24 GB or more. On Groq the model runs on Groq's computers, so every tier gets
the same pick.

Every id was checked on the route's own page in December 2026:

* Ollama: https://ollama.com/library/qwen3-vl/tags, https://ollama.com/library/qwen3.8/tags,
  https://ollama.com/library/clef-flash/tags (sizes are the q4 downloads listed there)
* LM Studio: https://lmstudio.ai/models/qwen3-vl, https://lmstudio.ai/models/qwen3.8
* Groq: https://console.groq.com/docs/models, https://console.groq.com/docs/vision,
  https://console.groq.com/docs/speech-to-text
* Whisper on this PC (faster-whisper): https://github.com/SYSTRAN/faster-whisper

What open models cannot do, or do differently (image generation, YouTube summaries,
conversations that hear and speak in separate steps), is in ``LIMITS``, as short sentences.

Detection asks each route what it has: Ollama ``GET /api/tags``, LM Studio
``GET /v1/models``, Groq ``GET /models`` with the saved key. ``pull_ollama``
downloads a model through Ollama (``POST /api/pull``) with progress, and only
ever runs when the user clicks Download. LM Studio downloads are left to LM
Studio itself (``lms get`` or its Discover tab).

Imports nothing heavy: the settings window loads it at once.
"""
from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import re
import sys
import threading
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

import httpx

from ...core.text import N_

log = logging.getLogger("voxling.open_models")

ROUTES: tuple[str, ...] = ("ollama", "lmstudio", "groq")
LOCAL_ROUTES: frozenset[str] = frozenset({"ollama", "lmstudio"})
TIERS: tuple[str, ...] = ("small", "balanced", "strong")
# Every job Voxling has. The first five have a model to pick; the last two only explain.
TASKS: tuple[str, ...] = ("planner", "screen", "decision", "stt", "tts", "live", "images")
PICK_TASKS: tuple[str, ...] = ("planner", "screen", "decision", "stt", "tts")

ROUTE_LABELS: dict[str, str] = {"ollama": "Ollama", "lmstudio": "LM Studio", "groq": "Groq"}
ROUTE_URLS: dict[str, str] = {
    "ollama": "https://ollama.com/download",
    "lmstudio": "https://lmstudio.ai/download",
    "groq": "https://console.groq.com/keys",
}

TIER_LABELS: dict[str, str] = {
    "small": N_("Light"),  # tr: a kind of PC: modest, no graphics card
    "balanced": N_("Balanced"),  # tr: a kind of PC: an everyday PC with 16 GB of memory or a graphics card
    "strong": N_("Powerful"),  # tr: a kind of PC: a large graphics card
}
TIER_HELP: dict[str, str] = {
    "small": N_("For PCs with 8 GB of memory and no graphics card."),
    "balanced": N_("For PCs with 16 GB of memory, or a graphics card with 8 GB."),
    "strong": N_("For PCs with a graphics card that has 24 GB or more."),
}

TASK_TITLES: dict[str, str] = {
    "planner": N_("Seeing the screen and planning"),  # tr: heading in the open models guide
    "screen": N_("Checking the screen"),  # tr: heading in the open models guide: quick checks that a step worked
    "decision": N_("Quick decisions"),  # tr: heading in the open models guide: yes-or-no and pick-one questions
    "stt": N_("Speech to text"),  # tr: heading in the open models guide
    "tts": N_("Spoken replies"),  # tr: heading in the open models guide
    "live": N_("Live conversations"),  # tr: heading in the open models guide: talking freely, speech to speech
    "images": N_("Making pictures"),  # tr: heading in the open models guide: image generation
}
TASK_HELP: dict[str, str] = {
    "planner": N_("The main model. It looks at your screen and decides each step, so it must be able to see pictures."),
    "screen": N_("Looks again after a step to check that it worked."),
    "decision": N_("Answers quick yes-or-no and pick-one questions while Voxling works."),
    "stt": N_("Turns what you say into words when you hold the shortcut to talk."),
    "tts": N_("Reads Voxling's short answers out loud."),
    "live": N_("Talking freely, the way you would to a person, and interrupting."),
    "images": N_("Pictures for your documents and slides."),
}

# How a pick is set up and checked:
#   ollama    a model Ollama downloads (Download button, "ollama pull")
#   lmstudio  a model LM Studio downloads ("lms get", or its Discover tab)
#   groq      a model on Groq's servers (needs the Groq key)
#   whisper   Whisper on this PC (the local voice add-on; the model downloads on first use)
#   chat      nothing to set up: the chat model does it
#   windows   nothing to set up: the voices built into Windows
KINDS: tuple[str, ...] = ("ollama", "lmstudio", "groq", "whisper", "chat", "windows")
WHISPER_INSTALL = "pip install voxling[local-voice]"

# What each tier needs (one sentence each, reused by many picks).
HW_SMALL = N_("Runs on 8 GB of memory, no graphics card needed.")
HW_BALANCED = N_("Needs 16 GB of memory, or a graphics card with 8 GB.")
HW_STRONG = N_("Needs a graphics card with 24 GB.")
HW_CLOUD = N_("Runs on Groq's computers, so any PC will do.")
HW_NOTHING = N_("Nothing to download.")


@dataclass(frozen=True)
class Pick:
    """One recommendation: the model for ``task`` on ``route`` for a ``tier`` of PC."""

    route: str
    task: str
    tier: str
    model: str  # exact id as the route names it; for whisper the size; "" for chat and windows
    kind: str
    label: str  # the model's own name (not translated)
    size_gb: float  # download size; 0 = nothing to download
    hardware: str  # N_ sentence
    note: str  # N_ sentence
    source: str = ""

    @property
    def spec(self) -> str:
        """The setting value this pick writes (provider spec, stt spec, tts value...)."""
        if self.kind in ("ollama", "lmstudio", "groq"):
            if self.task == "stt":
                return f"groq:{self.model}"
            return f"{self.route}:{self.model}"
        if self.kind == "whisper":
            return f"local:{self.model}"
        if self.kind == "windows":
            return "windows"
        return ""

    @property
    def command(self) -> str:
        """What to type in a terminal to get it ("" when there is nothing to type)."""
        if self.kind == "ollama":
            return f"ollama pull {self.model}"
        if self.kind == "lmstudio":
            return f"lms get {self.model}"
        if self.kind == "whisper":
            return WHISPER_INSTALL
        return ""

    @property
    def downloadable(self) -> bool:
        """Voxling can download it itself (only through Ollama, and only on a click)."""
        return self.kind == "ollama"


_OLLAMA = "https://ollama.com/library/"
_LMS = "https://lmstudio.ai/models/"
_GROQ_MODELS = "https://console.groq.com/docs/models"
_GROQ_VISION = "https://console.groq.com/docs/vision"
_GROQ_STT = "https://console.groq.com/docs/speech-to-text"
_WHISPER = "https://github.com/SYSTRAN/faster-whisper"

NOTE_SMALL_PLANNER = N_("Light and quick to download. It misreads busy screens more often, and each step "
                        "can take half a minute without a graphics card.")
NOTE_BALANCED_PLANNER = N_("The best mix of speed and accuracy for most PCs.")
NOTE_STRONG_PLANNER = N_("The most accurate open model for reading screens.")
NOTE_GROQ_PLANNER = N_("Groq's only model that can see the screen. It is a preview, so Groq may change it.")
NOTE_SAME_MODEL = N_("Uses the main model, so there is nothing more to download or to load.")
NOTE_CHAT_DECIDES = N_("The main model answers these too. A little slower, and nothing more to set up.")
NOTE_CLEF = N_("A decision model that answers in one quick pass. Best with 32 GB of memory, because it "
               "runs beside the main model.")
NOTE_WHISPER_BASE = N_("Whisper on this PC. Fast even without a graphics card.")
NOTE_WHISPER_SMALL = N_("Whisper on this PC. More accurate, still fine without a graphics card.")
NOTE_WHISPER_TURBO = N_("The most accurate Whisper. Fastest with a graphics card.")
NOTE_GROQ_WHISPER = N_("Whisper on Groq with your Groq key. Fast and very cheap.")
NOTE_WINDOWS_VOICES = N_("The voices built into Windows. Add more in Windows Settings > Time & Language > Speech.")


def _tiers(route: str, task: str, kind: str, rows: dict[str, tuple[str, str, float, str, str, str]]) -> list[Pick]:
    """rows: tier -> (model, label, size_gb, hardware, note, source)."""
    return [Pick(route=route, task=task, tier=tier, model=rows[tier][0], kind=kind, label=rows[tier][1],
                 size_gb=rows[tier][2], hardware=rows[tier][3], note=rows[tier][4], source=rows[tier][5])
            for tier in TIERS]


def _same(route: str, task: str, kind: str, row: tuple[str, str, float, str, str, str]) -> list[Pick]:
    return _tiers(route, task, kind, {tier: row for tier in TIERS})


_OLLAMA_PLANNER = {
    "small": ("qwen3-vl:4b", "Qwen3-VL 4B", 3.3, HW_SMALL, NOTE_SMALL_PLANNER, _OLLAMA + "qwen3-vl/tags"),
    "balanced": ("qwen3-vl:8b", "Qwen3-VL 8B", 6.2, HW_BALANCED, NOTE_BALANCED_PLANNER, _OLLAMA + "qwen3-vl/tags"),
    "strong": ("qwen3.8:27b", "Qwen3.8 27B", 18.0, HW_STRONG, NOTE_STRONG_PLANNER, _OLLAMA + "qwen3.8/tags"),
}
_LMS_PLANNER = {
    "small": ("qwen/qwen3-vl-4b", "Qwen3-VL 4B", 3.0, HW_SMALL, NOTE_SMALL_PLANNER, _LMS + "qwen3-vl"),
    "balanced": ("qwen/qwen3-vl-8b", "Qwen3-VL 8B", 6.0, HW_BALANCED, NOTE_BALANCED_PLANNER, _LMS + "qwen3-vl"),
    "strong": ("qwen/qwen3.8-27b", "Qwen3.8 27B", 16.1, HW_STRONG, NOTE_STRONG_PLANNER, _LMS + "qwen3.8"),
}
_WHISPER_ROWS = {
    "small": ("base", "Whisper base", 0.15, HW_SMALL, NOTE_WHISPER_BASE, _WHISPER),
    "balanced": ("small", "Whisper small", 0.5, HW_SMALL, NOTE_WHISPER_SMALL, _WHISPER),
    "strong": ("large-v3-turbo", "Whisper large-v3 turbo", 1.6, HW_BALANCED, NOTE_WHISPER_TURBO, _WHISPER),
}
_CHAT_DECIDES = ("", "", 0.0, HW_NOTHING, NOTE_CHAT_DECIDES, "")
# Checks reuse the main model: a second model would need its own memory and loading time.
_MAIN_CHECKS = ("", "", 0.0, HW_NOTHING, NOTE_SAME_MODEL, "")
_WINDOWS_VOICES = ("", "", 0.0, HW_NOTHING, NOTE_WINDOWS_VOICES, "")
_GROQ_QWEN = ("qwen/qwen3.8-27b", "Qwen3.8 27B", 0.0, HW_CLOUD, NOTE_GROQ_PLANNER, _GROQ_VISION)


PICKS: tuple[Pick, ...] = tuple(
    # Ollama
    _tiers("ollama", "planner", "ollama", _OLLAMA_PLANNER)
    + _same("ollama", "screen", "chat", _MAIN_CHECKS)
    + [Pick("ollama", "decision", "small", "", "chat", "", 0.0, HW_NOTHING, NOTE_CHAT_DECIDES),
       Pick("ollama", "decision", "balanced", "", "chat", "", 0.0, HW_NOTHING, NOTE_CHAT_DECIDES),
       Pick("ollama", "decision", "strong", "clef-flash", "ollama", "Clef Flash", 11.0, HW_STRONG, NOTE_CLEF,
            _OLLAMA + "clef-flash/tags")]
    + _tiers("ollama", "stt", "whisper", _WHISPER_ROWS)
    + _same("ollama", "tts", "windows", _WINDOWS_VOICES)
    # LM Studio
    + _tiers("lmstudio", "planner", "lmstudio", _LMS_PLANNER)
    + _same("lmstudio", "screen", "chat", _MAIN_CHECKS)
    + _same("lmstudio", "decision", "chat", _CHAT_DECIDES)
    + _tiers("lmstudio", "stt", "whisper", _WHISPER_ROWS)
    + _same("lmstudio", "tts", "windows", _WINDOWS_VOICES)
    # Groq: the same everywhere, it runs on Groq's computers
    + _same("groq", "planner", "groq", _GROQ_QWEN)
    + _same("groq", "screen", "chat", _MAIN_CHECKS)
    + _same("groq", "decision", "chat", _CHAT_DECIDES)
    + _same("groq", "stt", "groq", ("whisper-large-v3-turbo", "Whisper large-v3 turbo", 0.0, HW_CLOUD,
                                    NOTE_GROQ_WHISPER, _GROQ_STT))
    + _same("groq", "tts", "windows", _WINDOWS_VOICES)
)


@dataclass(frozen=True)
class Limit:
    """A plain sentence about what open models cannot do (or do less well) for a task."""

    task: str
    text: str
    routes: tuple[str, ...] = ROUTES


LIMITS: tuple[Limit, ...] = (
    Limit("planner", N_("Voxling needs a model that can see pictures, because it reads your screen.")),
    Limit("planner", N_("Small local models misread screens more often and are slower."), ("ollama", "lmstudio")),
    Limit("planner", N_("Without a graphics card, each step can take half a minute or more."), ("ollama", "lmstudio")),
    Limit("planner", N_("Groq has one model that can see the screen, and it is a preview."), ("groq",)),
    Limit("screen", N_("A second local model for checks needs its own memory, so Voxling uses the main one."),
          ("ollama", "lmstudio")),
    Limit("screen", N_("Checks use Groq's vision model too, and each one is paid like a step."), ("groq",)),
    Limit("decision", N_("A decision model runs beside the main model and needs about 12 GB more, so on smaller "
                         "PCs the main model answers."), ("ollama",)),
    Limit("decision", N_("LM Studio has no decision model Voxling can use, so the main model answers."), ("lmstudio",)),
    Limit("decision", N_("Groq has no decision model, so the main model answers."), ("groq",)),
    Limit("stt", N_("Speech to text runs on this PC with Whisper, an add-on for running Voxling from its source code. "
                    "The installed app does not include it."), ("ollama", "lmstudio")),
    Limit("stt", N_("Without Whisper, a saved OpenAI, Gemini, Groq or OpenRouter key hears you, and your recording "
                    "goes to that service."), ("ollama", "lmstudio")),
    Limit("stt", N_("Whisper on Groq sends your recording to Groq."), ("groq",)),
    Limit("tts", N_("Spoken replies use the voices built into Windows. More natural voices need an OpenAI key.")),
    Limit("live", N_("Conversations work with open models too: Whisper hears you and a voice answers, one sentence "
                     "at a time. Answers come slower than with Gemini or OpenAI.")),
    Limit("live", N_("With Whisper on this PC (or a speech server here) and Windows voices, a conversation never "
                     "leaves your PC."), ("ollama", "lmstudio")),
    Limit("live", N_("On Groq, Groq hears you and answers aloud in English or Arabic. Both cost a little."), ("groq",)),
    Limit("images", N_("Image generation needs a Gemini or OpenAI key.")),
    Limit("images", N_("Ollama makes pictures only on Macs for now, not on Windows."), ("ollama",)),
    Limit("images", N_("Summaries of YouTube videos need a Gemini key too.")),
)


def picks(route: str = "", task: str = "", tier: str = "") -> list[Pick]:
    """The table, filtered by whatever is given."""
    return [p for p in PICKS if (not route or p.route == route) and (not task or p.task == task)
            and (not tier or p.tier == tier)]


def pick(route: str, task: str, tier: str) -> Pick | None:
    found = picks(route, task, tier)
    return found[0] if found else None


def recommended_model(route: str, tier: str = "") -> str:
    """The main (planner) model for a route and tier of PC ("" for a route without one)."""
    p = pick(route, "planner", tier if tier in TIERS else "balanced")
    return p.model if p is not None else ""


def limits(task: str, route: str) -> list[str]:
    """The limitation sentences (N_ text, untranslated) for a task on a route."""
    return [lim.text for lim in LIMITS if lim.task == task and route in lim.routes]


# --------------------------------------------------------------------------- the user's choice


def in_use(p: Pick, settings: Any) -> bool:
    """Whether the settings already use this pick for its task."""
    provider = (getattr(settings, "provider", "") or "").strip()
    on_route = provider.partition(":")[0] == p.route  # "the main model" means this route's model
    if p.task == "planner":
        return _same_model(p.route, provider, p.spec)
    if p.task == "screen":  # the main model checks: no other quick model is set
        from .catalog import fast_spec_for

        return on_route and _same_model(p.route, fast_spec_for(provider, settings), provider)
    if p.task == "decision":
        decider = getattr(settings, "decider", "auto") or "auto"
        if p.kind == "chat":
            return on_route and decider in ("generative", "auto")
        chosen = (getattr(settings, "decider_model", "") or "").strip()
        return decider == "ollama" and _same_model("ollama", f"ollama:{chosen or 'clef-flash'}", f"ollama:{p.model}")
    if p.task == "stt":
        return (getattr(settings, "stt", "") or "").strip() == p.spec
    if p.task == "tts":
        tts = (getattr(settings, "tts", "") or "").strip()
        # "match" speaks with the conversation's voice, and a model on this PC holds no conversation:
        # the Windows voice speaks there too.
        local = provider.partition(":")[0] in ("ollama", "lmstudio")
        return bool(getattr(settings, "tts_enabled", True)) and (tts == "windows" or (tts == "match" and local))
    return False


def use_pick(p: Pick, settings: Any) -> list[str]:
    """Make ``p`` the model for its task. Returns the names of the settings that changed."""
    before = {name: getattr(settings, name, None) for name in
              ("provider", "fast_provider", "decider", "decider_model", "stt", "tts", "tts_enabled")}
    provider = (getattr(settings, "provider", "") or "").strip()
    if p.task == "planner":
        if provider.partition(":")[0] != p.route:
            settings.fast_provider = ""  # a quick model of the old service would keep sending there
        settings.provider = p.spec
    elif p.task == "screen":
        settings.fast_provider = "" if p.kind == "chat" else p.spec
    elif p.task == "decision":
        if p.kind == "chat":
            settings.decider, settings.decider_model = "generative", ""
        else:
            settings.decider, settings.decider_model = "ollama", p.model
    elif p.task == "stt":
        settings.stt = p.spec
    elif p.task == "tts":
        settings.tts = "windows"
        settings.tts_enabled = True
    return [name for name, value in before.items() if getattr(settings, name, None) != value]


def _same_model(route: str, a: str, b: str) -> bool:
    if route == "ollama":
        return _ollama_name(a.partition(":")[2]) == _ollama_name(b.partition(":")[2]) and \
            a.partition(":")[0] == b.partition(":")[0]
    return a.strip().lower() == b.strip().lower()


# --------------------------------------------------------------------------- this PC


@dataclass(frozen=True)
class Hardware:
    ram_gb: float = 0.0
    vram_gb: float = 0.0  # the largest graphics card's own memory (0 = none found)
    gpu: str = ""


def _ram_bytes() -> int:
    if sys.platform == "win32":
        import ctypes

        class _Status(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        status = _Status()
        status.dwLength = ctypes.sizeof(_Status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.ullTotalPhys)
        return 0
    return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))


_DISPLAY_CLASS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"


def _gpus() -> list[tuple[str, int]]:
    """(name, memory in bytes) of each graphics adapter, from the registry (fast; Windows only)."""
    if sys.platform != "win32":
        return []
    import winreg

    out: list[tuple[str, int]] = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _DISPLAY_CLASS) as cls:
        i = 0
        while True:
            try:
                name = winreg.EnumKey(cls, i)
            except OSError:
                break
            i += 1
            if not name.isdigit():
                continue
            try:
                sub = winreg.OpenKey(cls, name)
            except OSError:
                continue
            with sub:
                size = 0
                for value_name in ("HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
                    try:
                        value, _kind = winreg.QueryValueEx(sub, value_name)
                    except OSError:
                        continue
                    if isinstance(value, bytes):
                        value = int.from_bytes(value[:8], "little")
                    if isinstance(value, int) and value > 0:
                        size = value
                        break
                try:
                    desc = str(winreg.QueryValueEx(sub, "DriverDesc")[0])
                except OSError:
                    desc = ""
                if size or desc:
                    out.append((desc, size))
    return out


@functools.lru_cache(maxsize=1)
def detect_hardware() -> Hardware:
    """Memory and the largest graphics card's own memory. Cheap; never raises."""
    gib = float(1 << 30)
    try:
        ram = _ram_bytes() / gib
    except Exception:
        ram = 0.0
    try:
        gpus = _gpus()
    except Exception:
        gpus = []
    name, vram = max(gpus, key=lambda g: g[1]) if gpus else ("", 0)
    return Hardware(round(ram, 1), round(vram / gib, 1), name)


def tier_for(hw: Hardware) -> str:
    """The tier of a PC: strong with a 24 GB graphics card, balanced with an 8 GB one or 16 GB of memory."""
    if hw.vram_gb >= 22:
        return "strong"
    if hw.vram_gb >= 7.5 or hw.ram_gb >= 14.5:
        return "balanced"
    return "small"


def pc_tier() -> str:
    return tier_for(detect_hardware())


# --------------------------------------------------------------------------- what is there

OLLAMA_URL = "http://localhost:11434"
LMSTUDIO_URL = "http://localhost:1234/v1"
GROQ_URL = "https://api.groq.com/openai/v1"
_TIMEOUT = httpx.Timeout(connect=3.0, read=8.0, write=8.0, pool=3.0)
# What a server may send: a model list is small, one progress line is a few hundred bytes. More is
# a broken or hostile server, and is never read into memory.
MAX_LIST_BYTES = 4 * 1024 * 1024
MAX_LINE_BYTES = 64 * 1024
CHECK_DEADLINE_S = 20.0  # one check, start to end (the read timeout is per chunk: a trickle never trips it)
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,199}")

OLLAMA_DOWN = N_("Ollama is not running on this PC.")
OLLAMA_DOWN_HINT = N_("Install it from ollama.com, start it, then check again.")
LMSTUDIO_DOWN = N_("LM Studio's server is not running.")
LMSTUDIO_DOWN_HINT = N_("Open LM Studio, turn on its server in the Developer tab, then check again.")
GROQ_NO_KEY = N_("No Groq key is saved.")
GROQ_NO_KEY_HINT = N_("Pick Groq in Settings > Your key and paste your key.")
GROQ_FAILED = N_("Groq did not answer.")
GROQ_FAILED_HINT = N_("Check your key and your internet connection, then check again.")


def new_client(timeout: httpx.Timeout | None = None) -> httpx.AsyncClient:
    """The HTTP client for one check or download (tests replace this)."""
    from ...core.private import httpx_guard

    return httpx.AsyncClient(timeout=timeout or _TIMEOUT, follow_redirects=False,
                             event_hooks={"request": [httpx_guard]})


@dataclass(frozen=True)
class Installed:
    """What a route has: ``reachable`` False when it could not be asked (``problem`` says why)."""

    route: str
    reachable: bool
    models: frozenset[str] = frozenset()
    problem: str = ""
    hint: str = ""

    def has(self, model: str) -> bool:
        if not model:
            return False
        if self.route == "ollama":
            want = _ollama_name(model)
            return any(_ollama_name(m) == want for m in self.models)
        if self.route == "lmstudio":
            want = _lms_name(model)
            return any(_lms_name(m) == want or _lms_name(m).split("/")[-1] == want.split("/")[-1]
                       for m in self.models)
        return model in self.models


def _ollama_name(model: str) -> str:
    m = model.strip().lower()
    return m if ":" in m else f"{m}:latest"


def _lms_name(model: str) -> str:
    return model.strip().lower().split("@", 1)[0]


def _base_urls(settings: Any) -> dict[str, str]:
    return dict(getattr(settings, "base_urls", None) or {})


def ollama_root(settings: Any) -> str:
    """Ollama's own address (its native API, without the /v1 of the OpenAI-compatible one)."""
    from .base import check_base_url

    override = (_base_urls(settings).get("ollama") or "").strip()
    url = check_base_url("Ollama", override or OLLAMA_URL, explicit=bool(override))
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[:-3]
    return urlunsplit((parts.scheme, parts.netloc, path, "", "")).rstrip("/")


def lmstudio_base(settings: Any) -> str:
    from .base import check_base_url

    override = (_base_urls(settings).get("lmstudio") or "").strip()
    url = check_base_url("LM Studio", override or LMSTUDIO_URL, explicit=bool(override))
    if not urlsplit(url).path.strip("/"):
        url += "/v1"
    return url


class TooLarge(Exception):
    """A server sent more than it should have."""


async def _read_capped(resp: httpx.Response, limit: int) -> bytes:
    """The body, or ``TooLarge`` as soon as it passes ``limit`` bytes."""
    body = bytearray()
    async for chunk in resp.aiter_bytes():
        body += chunk
        if len(body) > limit:
            raise TooLarge(f"more than {limit} bytes")
    return bytes(body)


async def _get_json(client: httpx.AsyncClient | None, url: str, headers: dict[str, str] | None = None) -> Any:
    own = client is None
    client = client or new_client()

    async def go() -> Any:
        async with client.stream("GET", url, headers=headers or {}) as resp:
            resp.raise_for_status()
            return json.loads(await _read_capped(resp, MAX_LIST_BYTES))

    try:
        return await asyncio.wait_for(go(), CHECK_DEADLINE_S)
    finally:
        if own:
            await client.aclose()


async def _capped_lines(resp: httpx.Response) -> Any:
    """The body's lines, like ``aiter_lines``, but a line longer than ``MAX_LINE_BYTES`` raises ``TooLarge``."""
    pending = b""
    async for chunk in resp.aiter_bytes():
        pending += chunk
        *lines, pending = pending.split(b"\n")
        for line in lines:
            if len(line) > MAX_LINE_BYTES:
                raise TooLarge("a line too long")
            yield line.decode("utf-8", "replace")
        if len(pending) > MAX_LINE_BYTES:
            raise TooLarge("a line too long")
    if pending:
        yield pending.decode("utf-8", "replace")


async def detect_ollama(settings: Any, *, client: httpx.AsyncClient | None = None) -> Installed:
    try:
        root = ollama_root(settings)
        data = await _get_json(client, f"{root}/api/tags")
        names = {str(m.get("name") or m.get("model") or "") for m in data.get("models", []) if isinstance(m, dict)}
    except Exception as exc:  # down, refused, not JSON: all mean "not running" to the user
        log.info("ollama check failed (%s)", type(exc).__name__)
        return Installed("ollama", False, problem=OLLAMA_DOWN, hint=OLLAMA_DOWN_HINT)
    return Installed("ollama", True, frozenset(n for n in names if n))


async def detect_lmstudio(settings: Any, *, client: httpx.AsyncClient | None = None) -> Installed:
    try:
        base = lmstudio_base(settings)
        data = await _get_json(client, f"{base}/models")
        names = {str(m.get("id") or "") for m in data.get("data", []) if isinstance(m, dict)}
    except Exception as exc:
        log.info("lm studio check failed (%s)", type(exc).__name__)
        return Installed("lmstudio", False, problem=LMSTUDIO_DOWN, hint=LMSTUDIO_DOWN_HINT)
    return Installed("lmstudio", True, frozenset(n for n in names if n))


async def detect_groq(settings: Any, secrets: Any, *, client: httpx.AsyncClient | None = None) -> Installed:
    from .base import base_url_for, read_key

    key = read_key(secrets, "groq")
    if not key:
        return Installed("groq", False, problem=GROQ_NO_KEY, hint=GROQ_NO_KEY_HINT)
    try:
        base = base_url_for("groq", "Groq", settings, GROQ_URL)
        data = await _get_json(client, f"{base}/models", {"Authorization": f"Bearer {key}"})
        names = {str(m.get("id") or "") for m in data.get("data", []) if isinstance(m, dict)}
    except Exception as exc:  # never the exception text: it could carry the key
        log.info("groq model list failed (%s)", type(exc).__name__)
        return Installed("groq", False, problem=GROQ_FAILED, hint=GROQ_FAILED_HINT)
    return Installed("groq", True, frozenset(n for n in names if n))


async def detect(route: str, settings: Any, secrets: Any = None, *,
                 client: httpx.AsyncClient | None = None) -> Installed:
    if route == "ollama":
        return await detect_ollama(settings, client=client)
    if route == "lmstudio":
        return await detect_lmstudio(settings, client=client)
    if route == "groq":
        return await detect_groq(settings, secrets, client=client)
    return Installed(route, False)


def whisper_installed() -> bool:
    """Is the local voice add-on (faster-whisper) installed? Does not import it."""
    try:
        from ...voice.stt import local_available

        return bool(local_available())
    except Exception:
        return False


# --------------------------------------------------------------------------- downloading with Ollama

PULL_FAILED = N_("The download did not finish.")
PULL_BAD_MODEL = N_("That is not a model name Ollama knows.")


@dataclass
class PullProgress:
    """Where a download is. ``fraction`` is None until Ollama says how big it is."""

    status: str = ""
    completed: int = 0
    total: int = 0
    done: bool = False
    cancelled: bool = False
    error: str = ""

    @property
    def fraction(self) -> float | None:
        if self.done:
            return 1.0
        if self.total <= 0:
            return None
        return max(0.0, min(1.0, self.completed / self.total))


@dataclass
class PullTracker:
    """Reads Ollama's streamed pull lines (one JSON object each) into one ``PullProgress``.

    A model is several layers ("pulling <digest>", each with ``total`` and
    ``completed`` bytes); the overall progress adds them up.
    """

    progress: PullProgress = field(default_factory=PullProgress)
    _layers: dict[str, tuple[int, int]] = field(default_factory=dict)

    def feed(self, line: str | bytes) -> PullProgress | None:
        """One line; returns the progress when the line said something, else None."""
        if isinstance(line, bytes):
            line = line.decode("utf-8", "replace")
        line = line.strip()
        if not line:
            return None
        try:
            event = json.loads(line)
        except ValueError:
            return None
        if not isinstance(event, dict):
            return None
        p = self.progress
        if event.get("error"):
            from .base import scrub

            p.error = scrub(str(event["error"])[:200])  # shown to the user: never a key it may echo
            return p
        status = str(event.get("status") or "")
        p.status = status or p.status
        digest = str(event.get("digest") or "")
        total = _int(event.get("total"))
        if digest and total > 0:
            done = min(_int(event.get("completed")), total)
            self._layers[digest] = (done, total)
            p.completed = sum(c for c, _ in self._layers.values())
            p.total = sum(t for _, t in self._layers.values())
        if status == "success":
            p.done = True
            p.completed = p.total
        return p


def _int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


async def pull_ollama(model: str, settings: Any, *, on_progress: Callable[[PullProgress], None] | None = None,
                      cancel: threading.Event | None = None,
                      client: httpx.AsyncClient | None = None) -> PullProgress:
    """Download ``model`` through Ollama, reporting progress. Never raises (except cancellation of the task).

    ``cancel``: set it to stop; the download stops at Ollama's next progress line (Ollama keeps
    what it has and continues from there next time).
    """
    tracker = PullTracker()
    p = tracker.progress
    if not _MODEL_ID.fullmatch(model or "") or ".." in model:
        p.error = PULL_BAD_MODEL
        return p
    own = client is None
    client = client or new_client(httpx.Timeout(connect=5.0, read=120.0, write=10.0, pool=5.0))
    try:
        root = ollama_root(settings)
        async with client.stream("POST", f"{root}/api/pull", json={"model": model, "stream": True}) as resp:
            if resp.status_code != 200:
                try:
                    tracker.feed(await _read_capped(resp, MAX_LINE_BYTES))
                except TooLarge:
                    pass
                if not p.error:
                    p.error = PULL_FAILED
                return p
            async for line in _capped_lines(resp):
                if cancel is not None and cancel.is_set():
                    p.cancelled = True
                    break
                if tracker.feed(line) is None:
                    continue
                if on_progress is not None:
                    on_progress(p)
                if p.error or p.done:
                    break
        if not (p.done or p.cancelled or p.error):
            p.error = PULL_FAILED
    except httpx.TransportError as exc:
        log.info("ollama pull failed (%s)", type(exc).__name__)
        p.error = OLLAMA_DOWN
    except Exception as exc:  # noqa: BLE001 - a download is never worth a crash
        log.warning("ollama pull failed (%s)", type(exc).__name__)
        p.error = PULL_FAILED
    finally:
        if own:
            await client.aclose()
    return p


__all__ = [
    "Hardware", "Installed", "LIMITS", "Limit", "PICKS", "PICK_TASKS", "Pick", "PullProgress", "PullTracker",
    "ROUTES", "TASKS", "TIERS", "detect", "detect_groq", "detect_hardware", "detect_lmstudio", "detect_ollama",
    "in_use", "limits", "ollama_root", "pc_tier", "pick", "picks", "pull_ollama", "recommended_model", "tier_for",
    "use_pick", "whisper_installed",
]
