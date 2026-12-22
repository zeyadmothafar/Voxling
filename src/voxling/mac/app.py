"""Mac entry point. Offline checks never access credentials, devices or providers."""
from __future__ import annotations

import argparse
import importlib
import os
import platform
import sys


# Resolve the lazy PyObjC symbols without opening devices or asking macOS for access.
_REQUIRED = {
    "ScreenCaptureKit": ("SCScreenshotManager", "SCStreamConfiguration", "SCContentFilter", "SCShareableContent"),
    "Quartz": ("CGEventPostToPid", "CGEventTapCreate", "CGPreflightScreenCaptureAccess",
               "CGGetDisplaysWithPoint", "CGEventSourceCounterForEventType"),
    "ApplicationServices": ("AXUIElementCopyMultipleAttributeValues", "AXValueGetValue",
                            "AXUIElementCopyElementAtPosition"),
    "HIServices": ("AXIsProcessTrustedWithOptions", "kAXTrustedCheckOptionPrompt"),
    "Vision": ("VNRecognizeTextRequest", "VNImageRequestHandler"),
    "Security": ("SecItemCopyMatching", "SecItemUpdate"),
    "PySide6.QtMultimedia": ("QCamera", "QVideoSink", "QMediaCaptureSession"),
}


def doctor() -> int:
    print(f"Voxling Mac preview   {platform.machine()}   macOS {platform.mac_ver()[0] or 'unavailable'}")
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
        except (ImportError, OSError):
            failed = True
            print(f"Unavailable    {module}")
        else:
            print(f"Available      {module}")
    print("No permissions requested. Hardware and sign-in have not been tested.")
    return int(failed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Voxling for macOS")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--doctor", action="store_true", help="check installed components offline")
    group.add_argument("--smoke-test", action="store_true", help="construct and close the UI offline")
    args = parser.parse_args(argv)
    if args.doctor:
        return doctor()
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
        from ..core.config import load_settings

        window = Window(load_settings())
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
        return 0 if ok else 1
    window.tell_saved_files()
    app.aboutToQuit.connect(window.shutdown)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
