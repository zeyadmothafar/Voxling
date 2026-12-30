"""Settings and where Voxling keeps its files.

Settings live in %APPDATA%\\Voxling on Windows and ~/Library/Application Support/Voxling
on macOS. API keys live in Windows Credential Manager or macOS Keychain.
Set VOXLING_HOME to redirect everything to one folder (tests, portable use).

Voxling was called Vayke up to 0.4.0, and Amrak before that. The first time a
folder is asked for, the old one is moved to the new name (``core.rename``),
and VAYKE_HOME is still read when VOXLING_HOME is not set.

The file is loaded and saved through ``core.safe_file``: a copy is kept beside it
(``settings.json.bak``), and a damaged file is set aside, never written over.
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import safe_file

APP_NAME = "Voxling"
# What the app was called before, newest first: their folders are moved to the new name on first
# start, and their Credential Manager keys on first use (win.credentials.LEGACY_PREFIXES).
LEGACY_APP_NAMES: tuple[str, ...] = ("Vayke", "Amrak")
HOME_ENV = "VOXLING_HOME"
LEGACY_HOME_ENVS: tuple[str, ...] = ("VAYKE_HOME",)  # still read, so a portable copy or a script keeps working


def home_env() -> str | None:
    """The folder VOXLING_HOME (or the old VAYKE_HOME) points everything to, or None."""
    for name in (HOME_ENV, *LEGACY_HOME_ENVS):
        value = os.environ.get(name)
        if value:
            return value
    return None


def _home_override() -> Path | None:
    v = home_env()
    return Path(v) if v else None


def roaming_root() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")


def local_root() -> Path:
    if sys.platform == "darwin":
        return roaming_root()
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")


_moved_lock = threading.Lock()
_moved: set[tuple[str, str]] = set()  # (roaming, local) roots already checked in this process
_move_lines: list[str] = []


def _move_old_folders() -> None:
    """Once per process (and per pair of roots): move the folders of the app's old names to the new one."""
    if _home_override() is not None:
        return  # a test or portable folder: nothing of an old name to move
    roaming, local = roaming_root(), local_root()
    key = (os.path.normcase(str(roaming)), os.path.normcase(str(local)))
    with _moved_lock:
        if key in _moved:
            return
        _moved.add(key)
        from .rename import move_legacy_folder, move_legacy_folders

        try:
            if sys.platform == "darwin":
                _move_lines.extend(move_legacy_folder(roaming, APP_NAME, ("Vayke",), data_files_dir=Path("data")))
            else:
                _move_lines.extend(move_legacy_folders(roaming, local, APP_NAME, LEGACY_APP_NAMES))
        except Exception as exc:  # never stops the app from starting
            _move_lines.append(f"could not move the old folders: {exc}")


def take_move_report() -> list[str]:
    """What moving the old folders did, for the log (once: the lines are handed over and cleared)."""
    with _moved_lock:
        lines = list(_move_lines)
        _move_lines.clear()
    return lines


def config_dir() -> Path:
    """Settings and app state in the app's platform-specific folder."""
    _move_old_folders()
    base = _home_override() or roaming_root() / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


def data_dir() -> Path:
    """Local data such as run history and logs."""
    _move_old_folders()
    base = _home_override()
    if base is not None or sys.platform == "darwin":
        base = (base or roaming_root() / APP_NAME) / "data"
    else:
        base = local_root() / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


def runs_dir() -> Path:
    d = data_dir() / "runs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_path() -> Path:
    return data_dir() / "voxling.log"


@dataclass
class Settings:
    # first run
    onboarded: bool = False
    disclosure_accepted: bool = False  # the user accepted "what leaves your computer"

    # how Voxling acts
    mode: str = "background"  # dry-run | background | drive | guide
    drive_allowed: bool = False  # the user opted into Drive mode (real mouse and keyboard)
    # What to do when a Background step needs the real pointer or keyboard:
    # "session" (ask once; a yes lasts until Voxling closes or Esc twice), "ask" (every time),
    # "always" (go ahead), "never" (fail the step).
    drive_fallback: str = "session"
    confirmations: bool = True  # ask before send / delete / pay / credentials
    # Allow everything (expert, core.allow_all): "off", "session" (until Voxling closes; the file keeps "off")
    # or "always". Turned on only in the warning dialog; money, credentials, personal data and security
    # still ask.
    allow_all: str = "off"
    # Standing permissions ("Always allow", core.standing): kind -> "<format>|<kind version>|<scopes>|<day>|<how>".
    # Only kinds that are not sensitive can be here; anything else is dropped when the file is read.
    standing: dict[str, str] = field(default_factory=dict)
    confirm_timeout_s: int = 30  # an unanswered confirmation is denied after this
    pointer_tolerance_px: int = 6  # pointer drift below this is not "the user took over"
    # The real mouse is borrowed for a moment (win.handback): after each burst of steps the pointer goes back where
    # it was, and the window that was in front comes back when that is safe.
    mouse_handback: bool = True
    # The user's own mouse or keyboard use pauses a burst until they say "continue". Always on while Allow
    # everything is on (core.allow_all): then the user's touch is the only brake besides Esc twice.
    pause_on_touch: bool = True
    # Background skills (voxling.skills): jobs done directly (files, Office, settings, apps) instead
    # of through the screen. Off: every job goes through the screen.
    skills_enabled: bool = True
    # Commands the command skill runs: "ask" (every command asks, showing it) or "quiet" (commands
    # the command skill marks read-only run without asking; everything else still asks).
    command_policy: str = "ask"

    # models. Specs are "vendor:model".
    provider: str = "gemini:gemini-4-hydrogen"  # one key covers the screen and voice
    fast_provider: str = ""  # "" = the vendor's fast model, chosen automatically
    # The decision model for quick yes/no and choice questions:
    # auto | google | openai | cloudflare | openrouter | ollama | generative
    decider: str = "auto"
    decider_model: str = ""  # "" = the chosen backend's default model
    cloudflare_account_id: str = ""  # for decider "cloudflare" (the API token is in Credential Manager)
    effort: str = "low"  # planner reasoning effort where the model supports it
    # How the planner trades speed for care (voxling.brain.providers.planner_profile):
    # "fast" = the vendor's fast model (it hands over to the main model at the first sign of trouble),
    # "balanced" = the main model at ``effort``, "careful" = the main model thinking harder.
    # With "balanced", a short one-step request still starts on the fast model.
    planner_speed: str = "balanced"
    base_urls: dict[str, str] = field(default_factory=dict)  # vendor -> base URL override
    max_turns: int = 15
    max_seconds: int = 240
    max_tokens: int = 1500
    verify_done: bool = True  # check the screen once more before reporting success

    # screen
    max_edge: int = 1280  # longest side of frames sent to the model
    jpeg_quality: int = 70
    settle_timeout_ms: int = 1500  # how long to wait for the screen to react to an action
    element_limit: int = 160

    # voice
    stt: str = "auto"  # auto | vendor:model | local:<size> | off
    language: str = ""  # speech language hint ("" = detect), e.g. "en", "ar"
    # How a conversation speaks Arabic: "match" follows the user; or egyptian, gulf, levantine, iraqi,
    # maghrebi, sudanese, msa (brain/live/prompt.ARABIC_DIALECTS)
    arabic_dialect: str = "match"
    live_web_search: bool = True  # conversations may use Google Search for current facts
    # The browser web jobs use (voxling.skills.browsers): "" = the Windows default, else a key such as "chrome",
    # "msedge", "brave" or "firefox". Set in Settings > General or when the user answers "which browser?".
    web_browser: str = ""
    # Where new files Voxling makes go (voxling.core.save_place): "" = Documents\\Voxling. Settings > General.
    save_folder: str = ""
    # Ask "where should I save it?" once per request before saving a file Voxling made (unless the request
    # already said where). Off: new files go straight into save_folder.
    save_ask: bool = True
    # A conversation may look through the webcam when the user asks. Off until the user turns it on in
    # Settings > Privacy (or setup): the camera is never on by default.
    camera_allowed: bool = False
    # Conversation models per engine besides Gemini (whose is live_model), e.g. {"openai": "gpt-realtime-2.1"}
    live_models: dict = field(default_factory=dict)
    tts_enabled: bool = True
    # How typed and hold-to-talk answers are read aloud (voxling.voice.tts): "match" uses the conversation's
    # provider and voice (Gemini or OpenAI; Windows when no conversation can start) | windows |
    # openai:<voice> | gemini:<voice> | off
    tts: str = "match"
    tts_voice: str = ""  # voice id ("" = system default)
    tts_rate: float = 1.0

    # live conversation (always listening while it is on)
    interaction: str = "live"  # live (talk freely) | push (hold the shortcut to talk)
    live_model: str = "gemini-4-live"
    # Which engine holds a conversation (brain/live/voice_parts.py): "auto" = Gemini Live or OpenAI Realtime when
    # one of them is the provider, else the provider's own model with separate hearing and speaking; "own" =
    # always that; "gemini" / "openai" = that speech-to-speech model with its saved key (the fastest).
    live_engine: str = "auto"
    # How a conversation through the provider's own model hears and speaks (voice_parts.HEAR_CHOICES and
    # SPEAK_CHOICES, each optionally ":<model or voice>"): "auto" picks per provider.
    live_hear: str = "auto"
    live_speak: str = "auto"
    live_voice: str = ""  # a Gemini voice name ("" = the service's default)
    live_silence_end_s: int = 60  # end the conversation after this much silence (it costs money while open)
    live_max_minutes: int = 20  # and never let one conversation run longer than this
    # Lean conversations (brain/live/job_worker.py): the live model only talks and every job runs on a cheaper text
    # model (job_worker.MODEL). Off: it was not as accurate in scripts/live_cost_bench.py (docs/fix-log.md, 21 Dec).
    live_job_worker: bool = False
    # A request of two or more steps goes from the live model to a job worker on the typed-request model
    # (``provider``: gemini-4-hydrogen with a Gemini key), which plans and runs every step and returns one result
    # (brain/live/job_worker.py). The live model keeps every tool for single steps and answers. On: 20 of 20 right on
    # scripts/job_brain_bench.py against 16 of 20 without it (docs/fix-log.md, 21 Dec 2026). Its real steps show
    # above the orb. No Gemini key or "on this PC only": nothing changes.
    live_job_brain: bool = True
    # The worker's model (Settings > Conversation > "Planning model"): gemini-4-hydrogen, or gemini-4-neon, which was
    # more accurate in scripts/job_brain_bench.py and costs about twice as much a token (docs/fix-log.md, 22 Dec 2026).
    job_model: str = "gemini-4-hydrogen"
    # The job's real steps also go to the live model as parts of the task call's answer, which it may say (Gemini
    # Live, willContinue). Off: the same accuracy, ~25% more per job (more live replies).
    live_job_progress: bool = False
    # No "done" before the check (Settings > Conversation): while a worker job runs, or after a step or job nothing
    # verified, the live model's audio waits until its words are read (about 1 s: Gemini's words come after its
    # audio), and a "done" is dropped before the user hears it and corrected (brain/live/session.py, done_claim.py).
    # Off: a "done" is corrected after it was said, as before.
    live_done_gate: bool = True
    # After an act that scrolls, what is on screen comes back with the result, so no look reply is needed.
    live_scroll_list: bool = True
    # A request that stops halfway gets a reminder that names its next step (brain/live/next_step.py: the fast text
    # model plans it only when a reminder is due), and a reminder with no answer at all one stronger nudge.
    live_next_step: bool = True
    live_speaker: str = "auto"  # auto | headphones | speakers: how hard to guard against Voxling hearing itself
    live_captions: bool = True  # show what was said on screen
    live_mute_button: bool = True  # a mute button beside the orb while a conversation is on
    live_noise_filter: str = "standard"  # standard | strong: how much background noise to ignore
    # Remove Voxling's own voice from the microphone (voice/echo.py) when it plays through speakers; with
    # headphones (live_speaker) it is not used. If it cannot load, the echo guard works alone, as before.
    live_echo_cancel: bool = True
    # How a conversation notices that the user speaks: "standard" (loudness) or "smart" (Silero, voice/echo.py)
    live_voice_detection: str = "standard"
    # Talk while working (Settings > Conversation): "little" says the plan, real milestones and the result;
    # "lot" says every step aloud (brain/live/prompt.talk_rule). Applied when a conversation starts.
    live_talk: str = "little"

    # shortcuts
    hotkey_talk: str = "ctrl+win"  # live: press to start or end a conversation. push: hold to talk
    hotkey_panel: str = "ctrl+alt+space"  # open the ask panel

    # look
    theme: str = "system"  # system | light | dark
    settings_version: int = 0  # set on save; see SETTINGS_VERSION
    ui_language: str = "system"  # the language of Voxling's own screens: system | en | ar | es | fr | nl
    glass: bool = True  # see-through glass surfaces (off = frosted, for slow PCs)
    # Voxling's windows and the orb show in the user's screenshots and screen sharing (Voxling's own
    # pictures never show them). Off: hidden from all capture, as before 0.4.1.
    screenshots_show_voxling: bool = True
    # How Voxling copies the screen: "auto" (Windows Graphics Capture where its yellow border can be
    # hidden, Windows 11; else DXGI Desktop Duplication), "wgc", "dxgi" or "gdi" (the old BitBlt copy,
    # black for full-screen games). Each falls back to the next, GDI last.
    capture_backend: str = "auto"
    motion: str = "system"  # system | on | off: animation, following Windows by default
    tips: bool = True  # a short tip the first time something new happens (each once)
    companion_enabled: bool = True
    start_with_windows: bool = False
    # Once a day, ask GitHub for the newest release's version number (nothing else is sent) and offer it.
    check_updates: bool = True

    # spending: what Voxling may spend at the AI services (estimates; voxling.core.spending). 0 = no limit.
    # At 80% of a limit Voxling says so once; at the limit it ends the conversation or task and starts
    # no new paid one until the limit is raised or the period (the day, the month) is over.
    spend_limit_conversation: float = 1.0
    spend_limit_day: float = 0.0
    spend_limit_month: float = 0.0

    # history
    history_enabled: bool = True
    memory_enabled: bool = True
    memory_cloud: bool = True  # the model in use may read the preferences and history index
    keep_screenshots: bool = False  # run logs never store frames unless this is on
    # Private conversations (core.private): every conversation starts private, and private ones stay on
    # this PC (only with an AI on this PC; nothing goes online).
    private_always: bool = False
    private_local: bool = False

    # apps (Settings > Apps, voxling.core.access): program name -> "allow" | "ask" | "block" | "hide".
    # Only levels that differ from the default are kept (password managers and banking apps start at "ask").
    app_permissions: dict = field(default_factory=dict)
    apps_used: dict = field(default_factory=dict)  # program name -> its name for people: the apps Voxling acted in

    def vendor(self) -> str:
        return self.provider.split(":", 1)[0]

    def model(self) -> str:
        return self.provider.split(":", 1)[1] if ":" in self.provider else ""


def settings_path() -> Path:
    return config_dir() / "settings.json"


# 2: drive_fallback gained "session", the new default. 3: the camera is off by default.
# 4: spoken replies use the conversation's voice ("match") unless a Windows voice was chosen.
SETTINGS_VERSION = 4
COMMAND_POLICIES: tuple[str, ...] = ("ask", "quiet")
APP_LEVELS: tuple[str, ...] = ("allow", "ask", "block", "hide")  # core.access.LEVELS
# Settings that were saved under another name: old key -> new key (read when the new key is missing).
RENAMED_KEYS: dict[str, str] = {"screenshots_show_vayke": "screenshots_show_voxling"}

# The values a choice setting may hold. Kept here (not imported from the UI or brain modules, which
# pull in Qt and the providers) and checked by the tests against those modules' own lists.
CHOICES: dict[str, tuple[str, ...]] = {
    "mode": ("dry-run", "background", "drive", "guide"),  # core.types.MODES
    "drive_fallback": ("session", "ask", "always", "never"),
    "allow_all": ("off", "session", "always"),  # core.allow_all.CHOICES
    "command_policy": COMMAND_POLICIES,
    "decider": ("auto", "google", "openai", "cloudflare", "openrouter", "ollama", "generative"),  # brain.decide
    "effort": ("none", "minimal", "low", "medium", "high", "xhigh", "max"),  # providers.base.EFFORT_SCALE
    "planner_speed": ("fast", "balanced", "careful"),
    "interaction": ("live", "push"),
    "live_engine": ("auto", "own", "gemini", "openai"),  # brain.live.voice_parts.ENGINE_CHOICES
    "live_speaker": ("auto", "headphones", "speakers"),
    "live_noise_filter": ("standard", "strong"),
    "live_voice_detection": ("standard", "smart"),
    "live_talk": ("little", "lot"),  # brain.live.prompt.TALK_CHOICES
    "job_model": ("gemini-4-hydrogen", "gemini-4-neon"),  # ui.settings.PLANNING_MODELS
    "theme": ("system", "light", "dark"),
    "motion": ("system", "on", "off"),
    "capture_backend": ("auto", "wgc", "dxgi", "gdi"),  # win.capture.CAPTURE_BACKENDS
    "arabic_dialect": ("match", "egyptian", "gulf", "levantine", "iraqi", "maghrebi", "sudanese", "msa"),
}
# A language code ("en", "ar", "pt-BR") or "system"; the UI falls back to English for one it lacks.
_UI_LANGUAGE = re.compile(r"system|[a-z]{2,3}(?:-[A-Za-z]{2,4})?")
# (lowest, highest) for each number setting: a hand-edited file cannot push one outside these.
BOUNDS: dict[str, tuple[float, float]] = {
    "confirm_timeout_s": (5, 600),
    "pointer_tolerance_px": (0, 200),
    "max_turns": (1, 200),
    "max_seconds": (10, 3600),
    "max_tokens": (128, 65536),
    "max_edge": (320, 4096),
    "jpeg_quality": (10, 100),
    "settle_timeout_ms": (0, 30000),
    "element_limit": (10, 2000),
    "tts_rate": (0.5, 2.0),
    "live_silence_end_s": (10, 600),
    "live_max_minutes": (1, 120),
    "spend_limit_conversation": (0, 10000),
    "spend_limit_day": (0, 10000),
    "spend_limit_month": (0, 10000),
}


SETTINGS_WAIT_S = 2.0  # how long a start waits for a settings file another program holds (antivirus, backup)
# What a damaged file with no good copy may still say, and the only value then taken from it: the one that
# protects. Everything else goes back to its default ("ask before risky actions" is on by default).
_PROTECTIVE: dict[str, str] = {
    "private_always": "true", "private_local": "true",
    "history_enabled": "false", "memory_enabled": "false", "memory_cloud": "false",
    "drive_fallback": r'"(?:ask|never)"',
}
_PROTECTED_LEVELS = ("ask", "block", "hide")
_JSON_STRING = r'"(?:[^"\\]|\\.)*"'


def _rescue_protections(raw: bytes) -> dict:
    """The protections that can still be read in a damaged settings file: blocked apps, private mode, spending
    limits and the questions before risky steps (and the language, for the notice about it)."""
    text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", "replace")
    out: dict = {"settings_version": SETTINGS_VERSION}
    for name, wanted in _PROTECTIVE.items():
        m = re.search(rf'"{name}"\s*:\s*({wanted})', text)
        if m:
            out[name] = json.loads(m.group(1))
    for name in ("spend_limit_conversation", "spend_limit_day", "spend_limit_month"):
        m = re.search(rf'"{name}"\s*:\s*(\d+(?:\.\d+)?)', text)
        if m and float(m.group(1)) > 0:  # 0 is no limit: the default is never looser
            out[name] = float(m.group(1))
    m = re.search(r'"ui_language"\s*:\s*"([A-Za-z-]{2,10})"', text)
    if m:
        out["ui_language"] = m.group(1)
    m = re.search(r'"app_permissions"\s*:\s*\{', text)
    apps: dict[str, str] = {}
    if m:
        pair = re.compile(rf'\s*({_JSON_STRING})\s*:\s*({_JSON_STRING}|[^,{{}}"]*)\s*,?')
        at = m.end()
        while (found := pair.match(text, at)) is not None:
            at = found.end()
            try:
                app, level = json.loads(found.group(1)), json.loads(found.group(2))
            except ValueError:
                continue
            if level in _PROTECTED_LEVELS:
                apps[app] = level
    if apps:
        out["app_permissions"] = apps
    return out


def load_settings(path: Path | None = None, *, repair: bool = True) -> Settings:
    """Load settings; unknown keys are ignored and bad types fall back to defaults.

    A damaged file is replaced by its copy, or by what ``_rescue_protections`` can still read in it, and a
    file that stays locked is left alone (``core.safe_file``, which also tells the user). ``repair`` False
    only reads: nothing on disk changes."""
    p = path or settings_path()  # the first call moves an old Vayke or Amrak folder here (_move_old_folders)
    s = Settings()
    raw = safe_file.load(p, "settings", rescue=_rescue_protections, wait=SETTINGS_WAIT_S, repair=repair).data
    if raw is None:
        return s
    for old_key, new_key in RENAMED_KEYS.items():
        if old_key in raw and new_key not in raw:
            raw[new_key] = raw.pop(old_key)
    for f in fields(Settings):
        if f.name not in raw:
            continue
        value = raw[f.name]
        default = getattr(s, f.name)
        if isinstance(default, bool):
            ok = isinstance(value, bool)
        elif isinstance(default, int):
            ok = isinstance(value, int) and not isinstance(value, bool)
            if ok and f.name in BOUNDS:
                low, high = BOUNDS[f.name]
                value = int(min(max(value, low), high))
        elif isinstance(default, float):
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
            try:
                ok = ok and math.isfinite(value)  # NaN and Infinity parse from JSON; an int too big for a float
            except OverflowError:
                ok = False
            value = float(value) if ok else value
            if ok and f.name in BOUNDS:
                low, high = BOUNDS[f.name]
                value = float(min(max(value, low), high))
        elif isinstance(default, dict):
            ok = isinstance(value, dict)
            if ok:  # one damaged entry does not lose the others
                value = {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, str)}
        else:
            ok = isinstance(value, str)
        if ok:
            setattr(s, f.name, value)
    for name, allowed in CHOICES.items():
        if getattr(s, name) not in allowed:
            setattr(s, name, getattr(Settings, name))  # an unknown value never loosens anything
    s.app_permissions = {k: v for k, v in s.app_permissions.items()
                         if v in APP_LEVELS and k.strip() and len(k) <= 60}  # an unknown level is dropped
    s.apps_used = {k: v[:60] for k, v in list(s.apps_used.items())[:200] if k.strip() and len(k) <= 60}
    if not _UI_LANGUAGE.fullmatch(s.ui_language or ""):
        s.ui_language = Settings.ui_language
    if not re.fullmatch(r"[a-z0-9]{0,24}", s.web_browser or ""):
        s.web_browser = ""  # a browser key, never a path or a command
    if s.settings_version < 2 and s.drive_fallback == "ask":
        s.drive_fallback = "session"  # "ask" was only the old default; asking once per session replaced it
    if s.settings_version < 3:
        s.camera_allowed = False  # saved as the old default (on), never chosen: the user turns it on themselves
    if s.settings_version < 4 and s.tts == "windows" and not s.tts_voice:
        # "windows" was the only default and the Settings page offered nothing better to a Gemini user, so a
        # saved "windows" with the system voice was almost always left as it came. A Windows voice that was
        # picked by name, OpenAI voices and "off" are choices and stay.
        s.tts = "match"
    if s.allow_all == "session":
        s.allow_all = "off"  # "until Voxling closes" never outlives the run that chose it
    from . import standing

    s.standing = standing.clean(s.standing)  # a sensitive or unknown kind, or an older format, asks again
    s.settings_version = SETTINGS_VERSION
    return s


_save_lock = threading.Lock()


def save_settings(s: Settings, path: Path | None = None) -> None:
    """Write the settings and their copy. Raises ``OSError`` when they could not be saved."""
    p = path or settings_path()
    s = getattr(s, "own_settings", s)  # behind the engine's view (core.service): the user's own settings are saved
    s.settings_version = SETTINGS_VERSION
    with _save_lock:  # held while the settings are read too: the newest state is the one written last
        data = asdict(s)
        if data.get("allow_all") != "always":
            data["allow_all"] = "off"  # Allow everything "until Voxling closes" is never written down
        safe_file.save(p, data)
