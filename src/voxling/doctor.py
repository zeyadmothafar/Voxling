"""`voxling --doctor`: check this PC and the setup, in plain words.

Read-only apart from one harmless thing: the hook test injects a single
zero-distance mouse move to prove the stop shortcut works. Nothing is clicked
or typed, no model is called, and no key is ever printed.
"""
from __future__ import annotations

import asyncio
import logging
import platform
import sys
import time
from typing import Any, Callable

log = logging.getLogger("voxling.doctor")


def _safe(text: str) -> str:
    """``text`` without keys or tokens: doctor output gets pasted into bug reports."""
    from .core.redact import scrub

    return scrub(text)


SUBSCRIBER_FIX = "Check your Voxling key in Settings > Your key."


class _Report:
    def __init__(self) -> None:
        self.failed = 0
        self.warned = 0
        # A Voxling subscriber: no service or model behind Voxling is named (core.branding). Known once the
        # key store is open; the lines before it name none.
        self.subscriber = False

    def _print(self, text: str) -> None:
        if self.subscriber:
            from .core.branding import scrub_names

            text = scrub_names(text)
        print(_safe(text))

    def _fix(self, fix: str) -> str:
        if self.subscriber and fix:
            from .core.branding import names_vendor

            if names_vendor(fix) or "google.com" in fix or "Your key" in fix:
                return SUBSCRIBER_FIX
        return fix

    def ok(self, what: str, detail: str = "") -> None:
        self._print(f"  [ ok ] {what}" + (f": {detail}" if detail else ""))

    def warn(self, what: str, detail: str, fix: str = "") -> None:
        self.warned += 1
        fix = self._fix(fix)
        self._print(f"  [warn] {what}: {detail}" + (f"\n         -> {fix}" if fix else ""))

    def fail(self, what: str, detail: str, fix: str = "") -> None:
        self.failed += 1
        fix = self._fix(fix)
        self._print(f"  [FAIL] {what}: {detail}" + (f"\n         -> {fix}" if fix else ""))

    def off(self, what: str, detail: str) -> None:
        """Something the user turned off on purpose: neither a problem nor a warning."""
        self._print(f"  [ off] {what}: {detail}")


GOOGLE_KEY_URL = "https://aistudio.google.com/apikey"
SETUP_FIX = ("Start Voxling (the Start menu shortcut, or `voxling` in a terminal) and follow the setup window. "
             "If it is closed, open it again from the tray icon's menu: Finish setting up.")


def key_fix(vendor: str) -> str:
    """What to do when the service or its key does not work, in plain words."""
    if vendor == "gemini":
        return (f"Get a free Google key at {GOOGLE_KEY_URL} (sign in, Create API key, copy it), then paste it in "
                "Settings > Your key and click Test.")
    if vendor in ("ollama", "lmstudio"):
        return "Start the program on this PC and check the address in Settings > Your key."
    if vendor == "openai-compatible":
        return "Check that the server runs, and its address in Settings > Your key. Paste its key there if it needs one."
    return "Open Settings > Your key, check the service, paste its key and click Test."


def _check(r: _Report, what: str, fn: Callable[[], str], fix: str = "") -> bool:
    try:
        r.ok(what, fn())
        return True
    except Exception as exc:
        r.fail(what, f"{type(exc).__name__}: {_safe(str(exc))[:160]}", fix)  # scrub before cutting: a cut key escapes the patterns
        return False


BLACK_LEVEL = 6  # the brightest thumbnail pixel of a picture that counts as all black (0..255)


def picture_is_black(frame: Any) -> bool:
    """A grabbed frame that shows nothing at all: its thumbnail is black everywhere."""
    thumb = getattr(frame, "thumb", None)
    return bool(thumb) and max(thumb) <= BLACK_LEVEL


def run_doctor() -> int:
    from . import __version__
    from .core.config import config_dir, data_dir, load_settings

    r = _Report()
    print(f"Voxling {__version__} doctor\n")

    print("System")
    if sys.platform != "win32":
        r.fail("Windows", f"this is {platform.system()}", "Voxling runs on Windows 10 (2004 or later) and Windows 11.")
        return 1
    build = sys.getwindowsversion().build
    name = "Windows 11" if build >= 22000 else "Windows 10"
    if build >= 19041:
        r.ok("Windows", f"{name}, build {build}")
    else:
        r.fail("Windows", f"build {build}", "Update to Windows 10 version 2004 or later.")
    _python(r)
    if not _parts(r):
        print("\nFix the problem above first: the other checks need those parts.")
        return 1
    _install(r)
    settings = load_settings(repair=False)  # only looks: Voxling repairs a damaged file when it starts, and says so
    r.ok("Settings folder", str(config_dir()))
    r.ok("Data folder", str(data_dir()))

    print("\nScreen")

    def dpi() -> str:
        from .win.dpi import ensure_dpi_aware

        ensure_dpi_aware()
        return "per-monitor DPI aware"

    _check(r, "DPI", dpi)
    capture = None

    def displays() -> str:
        nonlocal capture
        from .win.capture import ScreenCapture

        capture = ScreenCapture()
        ds = capture.displays()
        return "; ".join(f"{d.width}x{d.height} at ({d.x},{d.y}) x{d.scale:g}" + (" primary" if d.primary else "") for d in ds)

    _check(r, "Displays", displays)

    black = False

    def grab() -> str:
        nonlocal black
        times = []
        frame = None
        from .win import capture as _capture

        _capture.set_capture_backend(getattr(settings, "capture_backend", "auto"))
        for _ in range(3):
            t0 = time.perf_counter()
            frame = capture.grab(None, max_edge=settings.max_edge, quality=settings.jpeg_quality)
            times.append((time.perf_counter() - t0) * 1000)
        how = {"wgc": "Windows Graphics Capture", "dxgi": "DXGI Desktop Duplication",
               "gdi": "GDI (full-screen games may be black)"}.get(frame.backend, frame.backend)
        black = picture_is_black(frame)
        return f"{frame.width}x{frame.height}, {len(frame.jpeg) // 1024} KB, {sorted(times)[1]:.0f} ms, {how}"

    if capture is not None and _check(r, "Screen capture", grab) and black:
        r.warn("Screen capture", "the picture came out all black",
               "If a protected video is full screen, that is Windows hiding it. Otherwise try another "
               "choice in Settings > General > Screen capture.")

    print("\nWindows and controls")
    shell = None

    def fg() -> str:
        nonlocal shell
        from .win.shell import WindowsShell

        shell = WindowsShell()
        w = shell.foreground()
        if w is None:
            return "no window in front"
        return f"{w.app or 'unknown'}" + (" (runs as administrator: Voxling cannot act in it)" if w.elevated else "")

    _check(r, "Window in front", fg)

    def uia() -> str:
        from .win.uia import UIAElements

        el = UIAElements()
        try:
            w = shell.foreground() if shell is not None else None
            frame = capture.grab(None, max_edge=settings.max_edge, quality=50)
            t0 = time.perf_counter()
            table = el.snapshot(frame, w.hwnd if w else None, limit=settings.element_limit)
            ms = (time.perf_counter() - t0) * 1000
            return f"{len(table.elements)} elements in {ms:.0f} ms"
        finally:
            el.close()

    if capture is not None:
        _check(r, "Accessibility (UI Automation)", uia)

    def elevated() -> str:
        return "Voxling is running as administrator" if shell.is_elevated() else "running as a normal user"

    if shell is not None:
        _check(r, "Privileges", elevated)

    print("\nSafety")

    def hooks() -> str:
        from .win.hooks import InputMonitor

        m = InputMonitor(
            on_escape_twice=lambda: None, on_user_input=lambda kind: None,
            on_talk_down=lambda: None, on_talk_up=lambda: None,
            talk_hotkey="", panel_hotkey="",  # no hotkeys: a running Voxling keeps its own
        )
        m.start()
        try:
            time.sleep(0.2)
            if not m.healthy():
                raise RuntimeError(m.error or "the hooks did not install")
            if not m.probe():
                raise RuntimeError("the hook did not see a test event")
            return "Esc twice will stop Voxling"
        finally:
            m.stop()

    _check(r, "Stop shortcut", hooks, "Another program may be blocking input hooks. Close it and try again.")

    def gate() -> str:
        from .core.commands import parse_line
        from .core.safety import SafetyGate

        v = SafetyGate().check(parse_line('type "format c:"'), mode="drive")
        if v.decision != "deny":
            raise RuntimeError("the safety gate let a destructive command through")
        return "the safety gate is active" + ("" if settings.confirmations else " (confirmations are turned OFF)")

    _check(r, "Safety gate", gate)

    print("\nSetup")
    if settings.onboarded:
        r.ok("Setup", "finished")
    else:
        r.warn("Setup", "not finished yet", SETUP_FIX)
    offline = settings.vendor() in ("demo", "fake", "ollama", "lmstudio")
    if not settings.disclosure_accepted and not offline:
        r.warn("What leaves your computer", "not accepted yet, so Voxling will not look at the screen", SETUP_FIX)

    print("\nYour key")
    secrets = None

    def creds() -> str:
        nonlocal secrets
        from .win.credentials import CredentialStore

        secrets = CredentialStore()
        return "Windows Credential Manager"

    _check(r, "Key storage", creds, "Voxling keeps keys in Windows Credential Manager. Sign in to Windows with your "
                                    "own account (not a guest or temporary profile) and run the doctor again.")
    if secrets is not None:
        from .core.branding import is_subscriber

        from .core import service

        r.subscriber = is_subscriber(secrets)
        service.configure(settings)
        settings, secrets = service.engine_settings(settings, secrets), service.engine_secrets(secrets)
        if r.subscriber:
            r.ok("Voxling subscription", "a Voxling key is saved")

    def provider() -> str:
        if r.subscriber:  # the plan and the key, as Voxling's service sees them: free, and no model is asked
            from .core.subscription import voxling_key

            return str(service.check_key(voxling_key(secrets)))
        return _service(settings, secrets)

    if secrets is not None:
        _check(r, "Service and key", provider, key_fix(settings.vendor()))

    print("\nVoice")

    _portaudio(r)
    if _mic_blocked_by_privacy():
        r.fail("Microphone", "Windows privacy settings stop desktop apps from using the microphone",
               "Open Windows Settings > Privacy & security > Microphone and turn on \"Microphone access\" "
               "and \"Let desktop apps access your microphone\". Or type your requests.")
    else:
        def mic() -> str:
            from .voice import MicRecorder

            ok, message = MicRecorder.available()
            if not ok:
                raise RuntimeError(message)
            return message

        _check(r, "Microphone", mic, "Plug in a microphone, or choose one in Windows Settings > System > Sound > "
                                     "Input. You can still type your requests.")

    _speech_to_text(r, settings, secrets)

    def tts() -> str:
        from .voice import list_voices

        voices = list_voices()
        if not voices:
            raise RuntimeError("no Windows voices are installed")
        return f"{len(voices)} voices installed" + ("" if settings.tts_enabled else " (spoken replies are off)")

    _check(r, "Spoken replies", tts, "Add a voice in Windows Settings > Time & Language > Speech.")

    print("\nLive conversation")

    def live_audio() -> str:
        from .voice.echo import EchoCanceller
        from .voice.stream import EchoGuard, stream_status

        ok, message = stream_status()
        if not ok:
            raise RuntimeError(message)
        guard = EchoGuard(settings.live_speaker)
        if getattr(settings, "live_echo_cancel", True) and guard.effective_mode == "speakers":
            canceller = EchoCanceller()
            if canceller.start():
                guard.canceller = canceller
            else:
                message += " Echo cancellation could not load, so the echo guard works alone."
        return f"{message} {guard.describe()}"

    _check(r, "Microphone and speaker", live_audio, "Check the sound devices in Windows Settings > System > Sound.")

    def live_model() -> str:
        from .brain.live.engines import LABELS, conversation_engine, model_for

        engine = conversation_engine(settings, secrets)
        if engine == "own":
            from .brain.live import voice_parts

            what, hint = voice_parts.problem(settings, secrets)
            if what:
                raise RuntimeError(f"{what} {hint}")
            hear, speak = voice_parts.hear_part(settings, secrets), voice_parts.speak_part(settings, secrets)
            where = "everything stays on this PC" if voice_parts.stays_on_pc(settings, secrets) else "online"
            return (f"through {settings.provider}, hearing with {hear.label}, speaking with {speak.label} "
                    f"({where}; slower than Gemini Live or OpenAI Realtime)")
        if not engine:
            return "the demo's practice conversation (scripted, nothing is sent)"
        import websockets  # noqa: F401  (the conversation runs over a WebSocket)

        from .brain.live.engines import make_conversation_backend

        make_conversation_backend(settings, secrets)  # raises, with a plain message, when no engine can be used
        return (f"{model_for(settings, engine)} with your {LABELS[engine]} key "
                "(not contacted: a conversation is billed while it is open)")

    if secrets is not None:
        _check(r, "Live conversation", live_model, "Save a Groq key for hearing, or run a speech server on this "
                                                   "PC; for the quickest conversations get a free Google key at "
                                                   f"{GOOGLE_KEY_URL} and paste it in Settings > Your key.")

    _camera(r)
    _echo(r, settings)

    print("\nApps and updates")
    _ocr(r)
    _office(r)
    _connections(r)
    if settings.check_updates:
        r.ok("Updates", "once a day Voxling asks GitHub for the newest version number (not checked now)")
    else:
        r.ok("Updates", "the update check is off (Settings > About)")

    print()
    if r.failed:
        print(f"{r.failed} problem(s) to fix.")
        return 1
    print("Everything looks good." if not r.warned else f"Ready, with {r.warned} warning(s).")
    return 0


def _service(settings: Any, secrets: Any) -> str:
    """Ask the chosen service whether it works. A missing key is the service's to report: a compatible server may need
    none, and Claude's may come from the environment (``ANTHROPIC_API_KEY``) or its own sign-in."""
    from .brain.providers import info, make_provider

    row = info(settings.vendor())
    if row is None:
        raise RuntimeError(f"unknown service '{settings.vendor()}'")
    if row.id in ("demo", "fake"):
        return "trying Voxling without a key: it shows what it would do and changes nothing"
    ok, message = asyncio.run(_check_provider(make_provider(settings.provider, settings, secrets)))
    if not ok:
        raise RuntimeError(message)
    return f"{settings.provider}: {message}"


async def _check_provider(p) -> tuple[bool, str]:
    try:
        return await asyncio.wait_for(p.check(), timeout=30)
    finally:
        await p.aclose()


# --------------------------------------------------------------------------- checks with plain fixes
def _how_to_reinstall() -> str:
    from .core.frozen import is_frozen

    if is_frozen():
        return "Reinstall Voxling: download the newest Voxling-Setup from github.com/zeyadmothafar/Voxling/releases."
    return "In the Voxling folder run:  .venv\\Scripts\\python -m pip install -e ."


def _python(r: _Report) -> None:
    import struct

    from .core.frozen import is_frozen

    version = platform.python_version()
    if is_frozen():
        r.ok("Python", f"{version}, built into Voxling")
        return
    if sys.version_info < (3, 11):
        r.fail("Python", f"{version} is too old",
               "Voxling needs Python 3.11 or newer. Install it from python.org, then make a new environment: "
               "py -3.11 -m venv .venv")
    elif struct.calcsize("P") != 8:
        r.fail("Python", f"{version} is the 32-bit edition",
               "Voxling needs 64-bit Python. Install \"Windows installer (64-bit)\" from python.org, then make a new "
               "environment: py -3.11 -m venv .venv")
    else:
        r.ok("Python", f"{version}, 64-bit")


_REQUIRED = (  # import name, what the user would call it
    ("PySide6.QtWidgets", "PySide6 (Voxling's windows)"),
    ("comtypes", "comtypes (talking to Windows apps)"),
    ("numpy", "numpy"),
    ("mss", "mss (screen capture)"),
    ("PIL", "Pillow (pictures)"),
    ("httpx", "httpx (internet requests)"),
    ("websockets", "websockets (live conversations)"),
    ("winrt.runtime", "winrt (Windows voices and text recognition)"),
)


def _parts(r: _Report) -> bool:
    """Everything Voxling imports at start. False when something is missing (most checks would then fail)."""
    import importlib

    missing = []
    for module, label in _REQUIRED:
        try:
            importlib.import_module(module)
        except Exception:
            missing.append(label)
    if missing:
        r.fail("Required parts", "missing: " + ", ".join(missing), _how_to_reinstall())
        return False
    r.ok("Required parts", "all present")
    return True


def _install(r: _Report) -> None:
    """The program's own files: translations, icons, licence files and (installed) where it keeps generated code."""
    from pathlib import Path

    from .core.frozen import LICENCE_FILES, comtypes_cache_dir, install_dir, licence_text

    ui = Path(__file__).resolve().parent / "ui"
    lost = [name for name in ("locales/strings.json", "locales/ar.json", "assets/voxling-app.ico", "assets/voxling-mark.png")
            if not (ui / name).is_file()]
    lost += [name for name in LICENCE_FILES if not licence_text(name)]
    if lost:
        r.fail("App files", "missing: " + ", ".join(lost), _how_to_reinstall())
    else:
        r.ok("App files", "translations, icons and licence files present")
    where = install_dir()
    if where is not None:
        r.ok("Installed in", str(where))
        r.ok("Windows app code", f"generated in {comtypes_cache_dir()}")


def _portaudio(r: _Report) -> None:
    try:
        import sounddevice

        r.ok("Sound library", str(sounddevice.get_portaudio_version()[1]))
    except OSError:
        r.fail("Sound library", "PortAudio, which Voxling uses for the microphone and speakers, is missing",
               _how_to_reinstall() if _frozen() else
               "In the Voxling folder run:  .venv\\Scripts\\python -m pip install --force-reinstall sounddevice")
    except Exception as exc:
        r.fail("Sound library", f"sounddevice could not start ({type(exc).__name__})", _how_to_reinstall())


def _echo(r: _Report, settings: Any) -> None:
    """Echo cancellation and the smart voice detector load (no device is opened)."""
    from .voice.echo import MODEL_PATH, SmartDetector, echo_cancel_available

    if not getattr(settings, "live_echo_cancel", True):
        r.off("Echo cancellation", "turned off in Settings > Conversation")
    elif echo_cancel_available():
        r.ok("Echo cancellation", "WebRTC audio processing loads (used with speakers, not with headphones)")
    else:
        r.fail("Echo cancellation", "WebRTC audio processing could not load, so Voxling guards against its own "
                                    "voice by loudness alone", _how_to_reinstall())
    try:
        SmartDetector()
        r.ok("Smart voice detection", f"speech model present ({MODEL_PATH.name})")
    except Exception as exc:
        r.fail("Smart voice detection", f"the speech model could not load ({type(exc).__name__})", _how_to_reinstall())


def _camera(r: _Report) -> None:
    """The webcam for conversations: OpenCV loads and has DirectShow. No camera is opened (no light)."""
    try:
        from .win.camera import CameraError, _load_cv2, list_cameras

        cv2 = _load_cv2()
    except CameraError as exc:
        r.fail("Camera", str(exc), _how_to_reinstall())
        return
    except Exception as exc:
        r.fail("Camera", f"OpenCV does not load ({type(exc).__name__})", _how_to_reinstall())
        return
    try:
        if not cv2.videoio_registry.hasBackend(cv2.CAP_DSHOW):
            r.fail("Camera", "OpenCV cannot use DirectShow, which Voxling opens cameras with", _how_to_reinstall())
            return
    except Exception:
        log.debug("could not ask OpenCV for its backends", exc_info=True)
    try:
        count = len(list_cameras())
    except Exception as exc:
        r.warn("Camera", f"could not list the cameras ({type(exc).__name__})")
        return
    found = f"{count} camera(s) found" if count else "no camera found (conversations see the screen)"
    r.ok("Camera", f"{found}, none opened; OpenCV {cv2.__version__}")


def _connections(r: _Report) -> None:
    """App connections (Settings > Connections) need the ``mcp`` SDK: a dependency, and the installer ships it."""
    from .connections import sdk_available

    if not sdk_available():
        if _frozen():
            r.fail("App connections", "the part that talks to apps (MCP) is missing", _how_to_reinstall())
        else:
            r.off("App connections", "the MCP package is not installed; press Add connections in Settings > "
                  "Connections, or run  pip install -e .")
        return
    try:
        # What opening a connection imports, so a build that left a piece out shows up here.
        import mcp  # noqa: F401
        import mcp.client.auth  # noqa: F401
        import mcp.client.stdio  # noqa: F401
        import mcp.client.streamable_http  # noqa: F401
        import mcp.shared.auth  # noqa: F401
    except Exception as exc:
        r.fail("App connections", f"the MCP part does not load ({type(exc).__name__}: {_safe(str(exc))[:120]})",
               _how_to_reinstall())
        return
    try:
        from importlib.metadata import version

        detail = f"available (MCP {version('mcp')})"
    except Exception:
        detail = "available"
    r.ok("App connections", detail)


def _speech_to_text(r: _Report, settings, secrets) -> None:
    """Voice input switched off in Settings > Voice is a choice, not a problem: shown as "off"."""
    if (getattr(settings, "stt", "") or "").strip().lower() in ("off", "none", "disabled"):  # as voice.stt reads it
        r.off("Speech-to-text", "voice input is turned off in Settings > Voice; you type your requests")
        return
    if secrets is None:
        return

    def stt() -> str:
        from .voice import stt_status

        ok, message = stt_status(settings, secrets)
        if not ok:
            raise RuntimeError(message)
        return message

    _check(r, "Speech-to-text", stt, "Choose how Voxling hears you in Settings > Voice, or type your requests.")


def _frozen() -> bool:
    from .core.frozen import is_frozen

    return is_frozen()


_MIC_CONSENT = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"


def _mic_blocked_by_privacy(read=None) -> bool:
    """True when Windows' privacy settings deny desktop apps the microphone. ``read(subkey)`` returns
    the "Value" under HKCU\\<_MIC_CONSENT>\\<subkey> (tests pass a fake)."""
    def registry(subkey: str) -> str | None:
        import winreg

        path = _MIC_CONSENT + ("\\" + subkey if subkey else "")
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
                return str(winreg.QueryValueEx(key, "Value")[0])
        except OSError:
            return None

    read = read or registry
    try:
        return read("") == "Deny" or read("NonPackaged") == "Deny"
    except Exception:
        return False


def _ocr(r: _Report) -> None:
    try:
        from .win import ocr

        if not ocr.available():
            r.warn("Reading text on screen", "Windows has no text recognition (OCR) language installed",
                   "Open Windows Settings > Time & Language > Language & region, choose your language > "
                   "Language options, and add \"Optical character recognition\".")
            return
        langs = ocr.installed_languages()
        r.ok("Reading text on screen", "Windows OCR" + (f" ({', '.join(langs[:6])})" if langs else ""))
    except Exception as exc:
        r.warn("Reading text on screen", f"Windows OCR could not start ({type(exc).__name__})",
               "Voxling still reads what apps expose; update Windows if this keeps happening.")


_OFFICE_APPS = (("Excel.Application", "Excel"), ("Word.Application", "Word"),
                ("PowerPoint.Application", "PowerPoint"), ("Outlook.Application", "Outlook"))


def _office(r: _Report, has_progid=None) -> None:
    """Which Office desktop apps the Office skills can use (registry only; nothing is started)."""
    def registered(progid: str) -> bool:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, progid + "\\CLSID"):
                return True
        except OSError:
            return False

    has_progid = has_progid or registered
    found = [name for progid, name in _OFFICE_APPS if has_progid(progid)]
    if found:
        r.ok("Microsoft Office", ", ".join(found))
    else:
        r.warn("Microsoft Office", "the Office desktop apps are not installed",
               "Voxling can still work in Office on the web through your browser. To have it make workbooks, "
               "documents and slides directly, install Microsoft 365 or Office 2016 or later.")
