"""Mac entry point. Offline checks never access credentials, devices or providers."""
from __future__ import annotations

import argparse
import importlib
import os
import platform
import sys

from . import PREVIEW

# Resolve the lazy PyObjC symbols without opening devices or asking macOS for access.
_REQUIRED = {
    "ScreenCaptureKit": ("SCScreenshotManager", "SCStreamConfiguration", "SCContentFilter", "SCShareableContent"),
    "Quartz": ("CGEventPostToPid", "CGEventTapCreate", "CGPreflightScreenCaptureAccess", "CGWindowListCopyWindowInfo",
               "CGGetDisplaysWithPoint", "CGEventSourceCounterForEventType"),
    "ApplicationServices": ("AXUIElementCopyMultipleAttributeValues", "AXValueGetValue",
                            "AXUIElementCopyElementAtPosition", "AXUIElementCopyAttributeValues",
                            "AXUIElementSetAttributeValue", "AXIsProcessTrusted"),
    "HIServices": ("AXIsProcessTrustedWithOptions", "kAXTrustedCheckOptionPrompt"),
    "Vision": ("VNRecognizeTextRequest", "VNImageRequestHandler"),
    "Security": ("SecItemCopyMatching", "SecItemUpdate"),
    "PySide6.QtMultimedia": ("QCamera", "QVideoSink", "QMediaCaptureSession"),
}


def doctor() -> int:
    print(f"Voxling Mac preview {PREVIEW}   {platform.machine()}   macOS {platform.mac_ver()[0] or 'unavailable'}")
    if sys.platform != "darwin" or int(platform.mac_ver()[0].split(".")[0] or 0) < 14:
        print("Requires macOS 14 or later.")
        return 1
    failed = False
    for module in ("AppKit", "Quartz", "AVFoundation", "Security", "ScreenCaptureKit",
                   "ApplicationServices", "HIServices", "Vision", "voxling.brain.providers.openai_provider",
                   "PySide6.QtMultimedia", "PySide6.QtWidgets", "numpy", "websockets", "httpx", "PIL.Image"):
        try:
            lib = importlib.import_module(module)
            unavailable = [name for name in _REQUIRED.get(module, ()) if not hasattr(lib, name)]
            if unavailable:
                failed = True
                print(f"Missing in {module}    {', '.join(unavailable)}")
                continue
        except (ImportError, OSError) as exc:
            failed = True
            print(f"Unavailable    {module}    {type(exc).__name__}: {' '.join(str(exc).split())[:400]}")
        else:
            print(f"Available      {module}")
    from ..core.frozen import lost_licences

    lost = lost_licences()
    failed = failed or bool(lost)
    print(f"Missing        licence files    {', '.join(lost)}" if lost else "Available      licence files")
    print("No permissions requested. Hardware and sign-in have not been tested.")
    return int(failed)


def camera_way_loads() -> bool:
    """Qt found macOS's own way to the camera and to video. No camera is looked for, so macOS asks nothing."""
    if sys.platform != "darwin":
        return True
    from PySide6.QtMultimedia import QMediaFormat

    if QMediaFormat().supportedVideoCodecs(QMediaFormat.ConversionMode.Decode):
        return True
    print("Qt's part for the camera did not load.")
    return False


def parts_work() -> bool:
    """What a window loads only when it is used is in the app too: the judge of coughs, guests, email drafts, the page
    reader, the summary writer and the Word files. Offline, with made-up people and nothing opened."""
    import tempfile
    from datetime import date
    from pathlib import Path

    from ..core.config import Settings
    from ..skills import summarize
    from ..voice.judge import make_judge
    from ..core import subscription
    from . import apps, logs, plan, summaries, tools
    from .jobs import match_local
    from .trust import context

    if not context().get_ca_certs():
        print("The list of certificates for voice did not load.")
        return False
    if sys.platform == "darwin":
        import sounddevice  # the microphone and the speakers; loading it opens neither

        sounddevice.get_portaudio_version()
    if not camera_way_loads():
        return False
    if make_judge() is None:
        print("The judge of coughs did not load.")
        return False
    event = match_local("schedule a meeting with sam@example.com tomorrow at 4pm in Google Calendar called Review")
    draft = match_local("email sam@example.com about lunch in Gmail")
    if not event.compose_url.endswith("add=sam@example.com") or "su=lunch" not in draft.url:
        return False
    # The assistant's tools, and the report a tester can copy.
    if tools.needs_yes(tools.read("open_app", {"app": "Notes"}, "")) or f"Mac preview {PREVIEW}" not in logs.diagnostics():
        return False
    if Path("/System/Applications").is_dir() and getattr(apps.find("Text Edit"), "bundle_id", "") != "com.apple.TextEdit":
        print("The installed apps could not be read.")
        return False
    # A made-up plan: nothing is asked, and no key is read.
    store = type("NoKeys", (), {"get": lambda self, name: "vox_none" if name == plan.VOXLING else None})()
    subscription.subscription().remember("vox_none", subscription.SubscriptionStatus("Plan", 0.25, date(2027, 1, 25)))
    if "25%" not in plan.plan_words(store):
        return False
    subscription.use_source(None)
    summaries.fetch_pages(())
    summarize.provider_for(summaries.context(Settings(), "gemini", "no-key"))
    with tempfile.TemporaryDirectory() as folder:
        summary = summarize.Summary("Title", [{"style": "Normal", "text": "One line"}])
        return summaries._save(Path(folder), "Summary", [(summary, "https://example.com/")]).is_file()


def voice_check() -> int:
    """Knock at Voxling's voice service the way "Start voice" does, with a made-up key: it must answer that it does not know
    the key. No microphone is opened and no key is read."""
    import asyncio
    import logging
    import ssl

    from ..brain.live import gemini
    from ..core import service
    from . import live
    from .trust import context

    logging.basicConfig(level=logging.WARNING, format="  %(message)s")
    key = "vox_" + "0" * 40
    paths = ssl.get_default_verify_paths()
    print(f"Voxling Mac preview {PREVIEW}   {platform.machine()}   macOS {platform.mac_ver()[0] or 'unavailable'}")
    print(f"OpenSSL's own certificates: {paths.cafile or paths.capath or f'none at {paths.openssl_cafile}'}")
    print(f"Certificates in the app: {len(context().get_ca_certs())}")

    async def without() -> str:
        """The connection as it was before the app brought its certificates to it."""
        try:
            socket = await gemini.ws_connect(gemini.live_url(service.base(key)), additional_headers={"x-goog-api-key": key},
                                             open_timeout=15)
            await socket.close()
            return "opened"
        except Exception as exc:  # noqa: BLE001 - its kind is the answer
            return type(exc).__name__

    print(f"Without them: {asyncio.run(without())}")
    events: list[tuple[str, str]] = []
    asyncio.run(live.LiveGuide(key, lambda *event: events.append(event), provider="voxling").run())
    said = " ".join(text for kind, text in events if kind == "error")
    print(f"With them: {said or 'no answer'}")
    refused = said.startswith(service.PROBLEMS["voxling_key_unknown"][0])
    print("The voice service answered." if refused else "The voice service did not answer as it should.")
    return 0 if refused else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Voxling for macOS")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--doctor", action="store_true", help="check installed components offline")
    group.add_argument("--smoke-test", action="store_true", help="construct and close the UI offline")
    group.add_argument("--voice-check", action="store_true", help="ask Voxling's voice service for an answer, with a made-up key")
    args = parser.parse_args(argv)
    if sys.platform == "darwin":
        os.environ.setdefault("QT_MEDIA_BACKEND", "darwin")  # the camera through macOS itself: the app carries no FFmpeg
    if args.doctor:
        return doctor()
    if args.voice_check:
        return voice_check()
    if args.smoke_test:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    elif sys.platform != "darwin" or int(platform.mac_ver()[0].split(".")[0] or 0) < 14:
        parser.error("The Mac preview requires macOS 14 or later.")
    from PySide6.QtWidgets import QApplication
    from .window import Window
    app = QApplication.instance() or QApplication(["Voxling"])
    from .theme import prepare_fonts
    app.setApplicationName("Voxling")
    prepare_fonts(app)
    if args.smoke_test:
        window = Window()
    else:
        from . import logs

        logs.start()  # not in the checks: they leave nothing behind
        from ..core.config import load_settings

        from ..core import service, subscription

        subscription.use_source(service.BackendSource())  # how a Voxling key's plan stands; asked only when one is saved
        window = Window(load_settings())
        window.use_saved_plan()
    window.show()
    if args.smoke_test:
        app.processEvents()
        ok = window.isVisible() and not window.share.isChecked() and window.job is None
        # Exercise lazy dependencies in the packaged app without touching a real screen.
        window.mode.setCurrentIndex(window.mode.findData("Practice"))
        window.input.setText("new Excel workbook")
        window.submit.click()
        ok = ok and window.job is None and "Excel" in window.response.toPlainText()
        window.mode.setCurrentIndex(window.mode.findData("Assistant"))
        from .connections import Connections
        dialog = Connections(window, window.store)
        ok = ok and dialog.task is None and not dialog.run_button.isEnabled()
        dialog.shutdown()
        window.close()
        app.processEvents()
        return 0 if ok and parts_work() else 1
    window.tell_saved_files()
    app.aboutToQuit.connect(window.shutdown)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
