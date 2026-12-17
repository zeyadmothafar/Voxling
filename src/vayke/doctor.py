"""`vayke --doctor`: check this PC and the setup, in plain words.

Read-only apart from one harmless thing: the hook test injects a single
zero-distance mouse move to prove the stop shortcut works. Nothing is clicked
or typed, no model is called, and no key is ever printed.
"""
from __future__ import annotations

import asyncio
import platform
import sys
import time
from typing import Callable


def _safe(text: str) -> str:
    """``text`` without keys or tokens: doctor output gets pasted into bug reports."""
    from .core.redact import scrub

    return scrub(text)


class _Report:
    def __init__(self) -> None:
        self.failed = 0
        self.warned = 0

    def ok(self, what: str, detail: str = "") -> None:
        print(_safe(f"  [ ok ] {what}" + (f": {detail}" if detail else "")))

    def warn(self, what: str, detail: str, fix: str = "") -> None:
        self.warned += 1
        print(_safe(f"  [warn] {what}: {detail}" + (f"\n         -> {fix}" if fix else "")))

    def fail(self, what: str, detail: str, fix: str = "") -> None:
        self.failed += 1
        print(_safe(f"  [FAIL] {what}: {detail}" + (f"\n         -> {fix}" if fix else "")))


GOOGLE_KEY_URL = "https://aistudio.google.com/apikey"
SETUP_FIX = ("Start Vayke (the Start menu shortcut, or `vayke` in a terminal) and follow the setup window. "
             "If it is closed, open it again from the tray icon's menu: Finish setting up.")


def key_fix(vendor: str) -> str:
    """What to do when the service or its key does not work, in plain words."""
    if vendor == "gemini":
        return (f"Get a free Google key at {GOOGLE_KEY_URL} (sign in, Create API key, copy it), then paste it in "
                "Settings > Your key and click Test.")
    if vendor in ("ollama", "lmstudio"):
        return "Start the program on this PC and check the address in Settings > Your key."
    return "Open Settings > Your key, check the service, paste its key and click Test."


def _check(r: _Report, what: str, fn: Callable[[], str], fix: str = "") -> bool:
    try:
        r.ok(what, fn())
        return True
    except Exception as exc:
        r.fail(what, f"{type(exc).__name__}: {_safe(str(exc))[:160]}", fix)  # scrub before cutting: a cut key escapes the patterns
        return False


def run_doctor() -> int:
    from . import __version__
    from .core.config import config_dir, data_dir, load_settings

    r = _Report()
    print(f"Vayke {__version__} doctor\n")

    print("System")
    if sys.platform != "win32":
        r.fail("Windows", f"this is {platform.system()}", "Vayke runs on Windows 10 (2004 or later) and Windows 11.")
        return 1
    build = sys.getwindowsversion().build
    name = "Windows 11" if build >= 22000 else "Windows 10"
    if build >= 19041:
        r.ok("Windows", f"{name}, build {build}")
    else:
        r.fail("Windows", f"build {build}", "Update to Windows 10 version 2004 or later.")
    r.ok("Python", platform.python_version())
    settings = load_settings()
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

    def grab() -> str:
        times = []
        frame = None
        for _ in range(3):
            t0 = time.perf_counter()
            frame = capture.grab(None, max_edge=settings.max_edge, quality=settings.jpeg_quality)
            times.append((time.perf_counter() - t0) * 1000)
        return f"{frame.width}x{frame.height}, {len(frame.jpeg) // 1024} KB, {sorted(times)[1]:.0f} ms"

    if capture is not None:
        _check(r, "Screen capture", grab)

    print("\nWindows and controls")
    shell = None

    def fg() -> str:
        nonlocal shell
        from .win.shell import WindowsShell

        shell = WindowsShell()
        w = shell.foreground()
        if w is None:
            return "no window in front"
        return f"{w.app or 'unknown'}" + (" (runs as administrator: Vayke cannot act in it)" if w.elevated else "")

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
        return "Vayke is running as administrator" if shell.is_elevated() else "running as a normal user"

    if shell is not None:
        _check(r, "Privileges", elevated)

    print("\nSafety")

    def hooks() -> str:
        from .win.hooks import InputMonitor

        m = InputMonitor(
            on_escape_twice=lambda: None, on_user_input=lambda kind: None,
            on_talk_down=lambda: None, on_talk_up=lambda: None,
            talk_hotkey="", panel_hotkey="",  # no hotkeys: a running Vayke keeps its own
        )
        m.start()
        try:
            time.sleep(0.2)
            if not m.healthy():
                raise RuntimeError(m.error or "the hooks did not install")
            if not m.probe():
                raise RuntimeError("the hook did not see a test event")
            return "Esc twice will stop Vayke"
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
        r.warn("What leaves your computer", "not accepted yet, so Vayke will not look at the screen", SETUP_FIX)

    print("\nYour key")
    secrets = None

    def creds() -> str:
        nonlocal secrets
        from .win.credentials import CredentialStore

        secrets = CredentialStore()
        return "Windows Credential Manager"

    _check(r, "Key storage", creds, "Vayke keeps keys in Windows Credential Manager. Sign in to Windows with your "
                                    "own account (not a guest or temporary profile) and run the doctor again.")

    def provider() -> str:
        from .brain.providers import info, make_provider

        row = info(settings.vendor())
        if row is None:
            raise RuntimeError(f"unknown service '{settings.vendor()}'")
        if row.id in ("demo", "fake"):
            return "trying Vayke without a key: it shows what it would do and changes nothing"
        if row.key_name and not secrets.get(row.key_name):
            raise RuntimeError(f"no key saved for {row.label}")
        p = make_provider(settings.provider, settings, secrets)
        ok, message = asyncio.run(_check_provider(p))
        if not ok:
            raise RuntimeError(message)
        return f"{settings.provider}: {message}"

    if secrets is not None:
        _check(r, "Service and key", provider, key_fix(settings.vendor()))

    print("\nVoice")

    def mic() -> str:
        from .voice import MicRecorder

        ok, message = MicRecorder.available()
        if not ok:
            raise RuntimeError(message)
        return message

    _check(r, "Microphone", mic, "Plug in a microphone, and check Windows Settings > Privacy & security > Microphone "
                                 "lets desktop apps use it. You can always type your requests instead.")

    def stt() -> str:
        from .voice import stt_status

        ok, message = stt_status(settings, secrets)
        if not ok:
            raise RuntimeError(message)
        return message

    if secrets is not None:
        _check(r, "Speech-to-text", stt)

    def tts() -> str:
        from .voice import list_voices

        voices = list_voices()
        if not voices:
            raise RuntimeError("no Windows voices are installed")
        return f"{len(voices)} voices installed" + ("" if settings.tts_enabled else " (spoken replies are off)")

    _check(r, "Spoken replies", tts, "Add a voice in Windows Settings > Time & Language > Speech.")

    print("\nLive conversation")

    def live_audio() -> str:
        from .voice.stream import EchoGuard, stream_status

        ok, message = stream_status()
        if not ok:
            raise RuntimeError(message)
        return f"{message} {EchoGuard(settings.live_speaker).describe()}"

    _check(r, "Microphone and speaker", live_audio, "Check the sound devices in Windows Settings > System > Sound.")

    def live_model() -> str:
        import websockets  # noqa: F401  (the conversation runs over a WebSocket)

        from .brain.live.engines import LABELS, conversation_vendor, make_conversation_backend, model_for

        make_conversation_backend(settings, secrets)  # raises, with a plain message, when no engine can be used
        vendor = conversation_vendor(settings, secrets)
        return (f"{model_for(settings, vendor)} with your {LABELS[vendor]} key "
                "(not contacted: a conversation is billed while it is open)")

    if secrets is not None:
        _check(r, "Live conversation", live_model, "Conversations need a Google (Gemini) or OpenAI key. "
                                                   f"Get a free Google key at {GOOGLE_KEY_URL} and paste it in "
                                                   "Settings > Your key.")

    print()
    if r.failed:
        print(f"{r.failed} problem(s) to fix.")
        return 1
    print("Everything looks good." if not r.warned else f"Ready, with {r.warned} warning(s).")
    return 0


async def _check_provider(p) -> tuple[bool, str]:
    try:
        return await asyncio.wait_for(p.check(), timeout=30)
    finally:
        await p.aclose()
