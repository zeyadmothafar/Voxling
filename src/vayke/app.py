"""Starts Vayke: logging, the Qt application, the controller, overlay and tray."""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import signal
import sys

from . import __version__

log = logging.getLogger("vayke.app")

_MUTEX_NAME = "Local\\VaykeSingleInstance"
_mutex_handle = None  # keep the handle alive for the life of the process


def _setup_logging(verbose: bool) -> None:
    from .core.config import log_path

    root = logging.getLogger("vayke")
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        fh = logging.handlers.RotatingFileHandler(log_path(), maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass
    if verbose and sys.stderr is not None:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)


def _already_running() -> bool:
    """True when another Vayke holds the single-instance mutex."""
    global _mutex_handle
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    _mutex_handle = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
    return ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="vayke", description="Vayke: a voice and screen agent for Windows.")
    p.add_argument("--version", action="store_true", help="print the version and exit")
    p.add_argument("--doctor", action="store_true", help="check this PC and your setup, then exit")
    p.add_argument("--ask", metavar="TEXT", help="send this request as soon as Vayke has started")
    p.add_argument("--mode", choices=["dry-run", "background", "drive", "guide"], help="mode for this run only")
    p.add_argument("--provider", metavar="VENDOR:MODEL", help="model for this run only, e.g. demo: or gemini:gemini-4-hydrogen")
    p.add_argument("--shortcut", action="store_true", help="put a Vayke shortcut with its icon on the desktop, then exit")
    p.add_argument("--live", action="store_true", help="start a live conversation as soon as Vayke has started")
    p.add_argument("--exit-when-idle", action="store_true", help="quit after the first task ends (for scripts)")
    p.add_argument("--allow-multiple", action="store_true", help="do not enforce a single running copy")
    p.add_argument("--verbose", action="store_true", help="log to the console as well as the log file")
    return p


def _follow_orb(overlay, tray) -> None:
    """The Ask panel grows out of the orb: tell it where the orb rests (Qt logical px)."""
    def update() -> None:
        panel = getattr(tray, "panel", None)
        if panel is None:
            return
        try:
            mon, home = overlay.home_monitor(), overlay.orb.home
            if mon is None or home is None:
                panel.set_orb_point(None)
                return
            lx, ly = mon.to_local(*home)
            from PySide6.QtCore import QPoint

            panel.set_orb_point(QPoint(int(mon.qt_x + lx), int(mon.qt_y + ly)))
        except Exception:
            log.debug("could not pass the orb's position to the panel", exc_info=True)

    from PySide6.QtCore import QTimer

    timer = QTimer(overlay)
    timer.timeout.connect(update)
    timer.start(1000)  # the orb only moves when the active display changes
    update()


def create_shortcut() -> str:
    """A desktop shortcut that starts Vayke without a console window, with the Vayke icon."""
    import subprocess
    from pathlib import Path

    exe = Path(sys.executable).with_name("vaykew.exe")
    if not exe.is_file():
        exe = Path(sys.executable).parent / "Scripts" / "vaykew.exe"
    if not exe.is_file():
        raise FileNotFoundError("vaykew.exe was not found next to this Python. Reinstall Vayke with pip.")
    icon = Path(__file__).with_name("ui") / "assets" / "vayke-app.ico"
    script = (
        "$d=[Environment]::GetFolderPath('Desktop');$l=Join-Path $d 'Vayke.lnk';"
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($l);"
        f"$s.TargetPath='{exe}';$s.WorkingDirectory='{exe.parent}';"
        f"$s.IconLocation='{icon},0';$s.Description='Vayke';$s.Save();$l"
    )
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                         capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise OSError(out.stderr.strip()[:300] or "PowerShell could not create the shortcut.")
    return out.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.version:
        print(f"Vayke {__version__}")
        return 0
    if args.shortcut:
        try:
            print(f"Created {create_shortcut()}")
            return 0
        except Exception as exc:
            print(f"Could not create the shortcut: {exc}")
            return 1
    _setup_logging(args.verbose)
    if args.doctor:
        from .doctor import run_doctor

        return run_doctor()
    if sys.platform != "win32":
        print("Vayke runs on Windows 10 and Windows 11.")
        return 2
    if not args.allow_multiple and _already_running():
        print("Vayke is already running. Look for its icon in the system tray.")
        return 0

    try:
        from .win.dpi import ensure_dpi_aware

        ensure_dpi_aware()
    except Exception:
        log.warning("could not set DPI awareness before Qt", exc_info=True)

    from PySide6.QtCore import QTimer
    from .ui import prepare_qt

    prepare_qt()  # before Qt loads: lets our windows be hidden from capture
    from PySide6.QtWidgets import QApplication

    from .controller import Controller
    from .core.config import load_settings
    from .ui import theme
    from .ui.bridge import AppContext, Bridge

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Vayke")
    app.setApplicationDisplayName("Vayke")
    app.setQuitOnLastWindowClosed(False)

    settings = load_settings()
    if args.mode:
        settings.mode = args.mode
    if args.provider:
        settings.provider = args.provider
    from .ui import i18n

    i18n.apply_settings(settings)  # before any window is built

    try:
        from .win.credentials import CredentialStore

        secrets = CredentialStore()
    except Exception:
        log.exception("Credential Manager is unavailable; keys will not be remembered")
        from .win.credentials import MemorySecretStore

        secrets = MemorySecretStore()

    bridge = Bridge()
    controller = Controller(settings, secrets, bridge)
    try:
        from .ui import motion

        motion.set_preference(settings.motion)
    except Exception:
        log.debug("motion preference not applied", exc_info=True)
    ctx = AppContext(
        settings=settings, secrets=secrets, bridge=bridge, version=__version__,
        register_window=controller.register_window,
    )

    def apply_theme() -> None:
        app.setStyleSheet(theme.stylesheet(theme.palette(settings.theme)))

    apply_theme()
    bridge.settingsChanged.connect(apply_theme)

    overlay = None
    tray = None
    try:
        from .ui.overlay import Overlay

        overlay = Overlay(ctx)
    except Exception:
        log.exception("the overlay could not be created")
    try:
        from .ui.tray import Tray

        tray = Tray(ctx)
    except Exception:
        log.exception("the tray could not be created")

    def shutdown() -> None:
        if overlay is not None:
            try:
                overlay.stop()
            except Exception:
                log.exception("overlay stop failed")
        controller.shutdown()

    # From here on Vayke has background threads, input hooks and audio open.
    # If starting fails part-way, close them before the error ends the process:
    # leaving them running makes Windows end Python with an access violation.
    try:
        controller.start()
        if overlay is not None:
            overlay.start()
        if overlay is not None and tray is not None:
            try:
                _follow_orb(overlay, tray)
            except Exception:  # a nicety: the panel then grows from the estimated orb position
                log.exception("could not link the panel to the orb")
        if tray is not None:
            tray.start()
        elif not args.ask:
            print("Vayke could not create its tray icon. See the log file for details.")
            shutdown()
            return 1
    except BaseException:
        log.exception("Vayke could not finish starting")
        try:
            shutdown()
        except Exception:
            log.exception("shutdown after a failed start failed")
        raise

    def quit_now() -> None:
        # Qt cancels a quit if any window refuses to close. Make sure none can:
        # glass windows stop playing their closing motion, and every window of
        # ours is hidden first (a hidden window always accepts).
        try:
            from .ui import shell_glass

            shell_glass.set_quitting()
        except Exception:
            log.debug("could not mark the app as quitting", exc_info=True)
        for w in app.topLevelWidgets():
            try:
                w.hide()
            except Exception:
                pass
        # exit(), not quit(): every window is already hidden, and Qt 6's quit() first asks each
        # window to close, which since the mute button and orb hit-spots were added can hang
        # forever. exit() ends the event loop directly; aboutToQuit still runs shutdown().
        app.exit(0)

    bridge.quitRequested.connect(quit_now)
    app.aboutToQuit.connect(shutdown)

    # Let Ctrl+C in a console stop the app: Python only sees signals while it runs bytecode.
    signal.signal(signal.SIGINT, lambda *_: quit_now())
    heartbeat = QTimer()
    heartbeat.timeout.connect(lambda: None)
    heartbeat.start(250)

    if args.ask:
        QTimer.singleShot(1500, lambda: bridge.submitRequested.emit(args.ask))
    if args.live:
        QTimer.singleShot(1500, bridge.liveToggleRequested.emit)
    if args.exit_when_idle:
        seen_busy = {"v": False}

        def on_busy(busy: bool) -> None:
            if busy:
                seen_busy["v"] = True
            elif seen_busy["v"]:
                QTimer.singleShot(3500, quit_now)

        bridge.busyChanged.connect(on_busy)

    log.info("Vayke %s started (mode=%s, provider=%s)", __version__, settings.mode, settings.provider)
    return int(app.exec())
