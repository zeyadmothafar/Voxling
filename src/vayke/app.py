"""Starts Vayke: logging, the Qt application, the controller, overlay and tray."""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import signal
import sys
import threading

from . import __version__
from .win.instance import MUTEX_NAME as _MUTEX_NAME  # noqa: F401  (Setup's AppMutex names it)

log = logging.getLogger("vayke.app")

_instance = None  # this Vayke's single-instance claim (vayke.win.instance), kept for the process's life


def _setup_logging(verbose: bool) -> None:
    from .core.config import log_path
    from .core.private import PrivateLogFormatter

    root = logging.getLogger("vayke")
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    # Every line, traceback included, is scrubbed of keys and tokens before it is written. In private mode
    # a line keeps only its fixed wording and numbers: no request or transcript text.
    fmt = PrivateLogFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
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
    """True when another Vayke holds the single-instance claim; otherwise this one takes it."""
    global _instance
    if sys.platform != "win32":
        return False
    from .win.instance import SingleInstance

    claim = SingleInstance()
    if not claim.acquire():
        return True
    _instance = claim
    return False


def _show_running() -> None:
    """A second start: bring the running Vayke's panel up instead of starting another copy."""
    try:
        from .win.instance import summon_running

        shown = summon_running()
    except Exception:
        log.warning("could not reach the running Vayke", exc_info=True)
        shown = False
    if shown:
        log.info("Vayke is already running: asked it to show its panel")
        print("Vayke is already running: its panel is open now.")
    else:
        print("Vayke is already running. Look for its icon in the system tray.")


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
    p.add_argument("--remove-user-data", action="store_true",
                   help="delete your settings, history, memory, logs and saved keys, then exit (used when uninstalling)")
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


class _CtrlC:
    """Ctrl+C in a console stops Vayke.

    The signal handler only sets a flag: it runs between any two Python bytecodes,
    possibly inside a Qt callback, so it must not touch windows itself. A light
    timer (which also lets Python see the signal while Qt waits) turns the flag
    into a normal quit request on the next turn of the event loop."""

    def __init__(self, request_quit) -> None:
        self._request_quit = request_quit
        self._pending = threading.Event()
        self.timer = None

    def on_signal(self, *_args) -> None:
        self._pending.set()

    def poll(self) -> None:
        if self._pending.is_set():
            self._pending.clear()
            self._request_quit()

    @classmethod
    def install(cls, request_quit) -> "_CtrlC | None":
        # vaykew.exe has no console, so nothing can send Ctrl+C: skip the 4 Hz wake-ups.
        if sys.stderr is None or sys.stdin is None:
            return None
        from PySide6.QtCore import QTimer

        handler = cls(request_quit)
        signal.signal(signal.SIGINT, handler.on_signal)
        handler.timer = QTimer()
        handler.timer.timeout.connect(handler.poll)
        handler.timer.start(250)
        return handler


def create_shortcut() -> str:
    """A desktop shortcut that starts Vayke without a console window, with the Vayke icon."""
    import os
    import subprocess

    from .core.frozen import app_executable, app_icon

    exe = app_executable()  # installed: Vayke.exe; from source: the venv's vaykew.exe
    icon = app_icon()  # installed: the icon inside Vayke.exe, never PyInstaller's temporary folder
    # The paths reach PowerShell as environment variables, never inside the script text: a
    # user folder such as C:\Users\O'Connor would otherwise end the quoted string early.
    script = (
        "$d=[Environment]::GetFolderPath('Desktop');$l=Join-Path $d 'Vayke.lnk';"
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($l);"
        "$s.TargetPath=$env:VAYKE_SHORTCUT_TARGET;$s.WorkingDirectory=$env:VAYKE_SHORTCUT_DIR;"
        "$s.IconLocation=$env:VAYKE_SHORTCUT_ICON+',0';$s.Description='Vayke';$s.Save();$l"
    )
    env = dict(os.environ, VAYKE_SHORTCUT_TARGET=str(exe), VAYKE_SHORTCUT_DIR=str(exe.parent),
               VAYKE_SHORTCUT_ICON=str(icon))
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                         capture_output=True, text=True, timeout=30, env=env)
    if out.returncode != 0:
        raise OSError(out.stderr.strip()[:300] or "PowerShell could not create the shortcut.")
    return out.stdout.strip()


def _remove_user_data() -> int:
    if _already_running():
        print("Quit Vayke first (right-click its icon in the system tray > Quit Vayke), then try again.")
        return 1
    from .core.userdata import remove_user_data

    problems = remove_user_data()
    for line in problems:
        print(line)
    if not problems:
        print("Removed your Vayke settings, history, memory, logs and saved keys.")
    return 1 if problems else 0


MISSING_PARTS = (
    "Vayke is missing a part it needs ({part}).\n"
    "  Installed with the installer: run the installer again and choose Repair.\n"
    "  From GitHub: in the Vayke folder run  python -m pip install -e .  then start Vayke again.\n"
    "  Then run  vayke --doctor  to check everything."
)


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
    if args.remove_user_data:  # before logging: the log file lives in the folder that goes
        return _remove_user_data()
    _setup_logging(args.verbose)
    try:
        from .core.frozen import prepare_comtypes

        prepare_comtypes()  # installed: COM wrappers are generated in %LOCALAPPDATA%, never the program folder
    except Exception:
        log.warning("could not move the comtypes cache", exc_info=True)
    if args.doctor:
        from .doctor import run_doctor

        return run_doctor()
    if sys.platform != "win32":
        print("Vayke runs on Windows 10 and Windows 11.")
        return 2
    if not args.allow_multiple and _already_running():
        _show_running()
        return 0

    try:
        from .win.dpi import ensure_dpi_aware

        ensure_dpi_aware()
    except Exception:
        log.warning("could not set DPI awareness before Qt", exc_info=True)

    try:
        from PySide6.QtCore import QTimer
    except ImportError:
        print(MISSING_PARTS.format(part="PySide6"))
        return 1
    from .ui import prepare_qt

    prepare_qt()  # before Qt loads: lets our windows be hidden from Vayke's own captures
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
    from .win import capture as _capture

    _capture.set_own_windows_shown(settings.screenshots_show_vayke)  # before any window shows

    try:
        from .win.credentials import CredentialStore

        secrets = CredentialStore()
    except Exception:
        log.exception("Credential Manager is unavailable; keys will not be remembered")
        from .win.credentials import MemorySecretStore

        secrets = MemorySecretStore()

    bridge = Bridge()
    controller = Controller(settings, secrets, bridge)
    # Apps connected through their own MCP servers (Settings > Connections): their tools become
    # skills. The manager runs on a thread of its own and starts only when something is switched on.
    connections = None
    try:
        from .connections.manager import ConnectionManager, install as install_connections

        connections = ConnectionManager(secrets, translate=i18n.tr)
        install_connections(connections)
        if any(connections.config.enabled.values()):
            connections.start()
    except Exception:
        log.exception("connections could not be started")
    try:
        from .ui import motion

        motion.set_preference(settings.motion)
    except Exception:
        log.debug("motion preference not applied", exc_info=True)
    ctx = AppContext(
        settings=settings, secrets=secrets, bridge=bridge, version=__version__,
        register_window=controller.register_window,
        unregister_window=controller.unregister_window,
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
        if _instance is not None:
            _instance.close()
        if overlay is not None:
            try:
                overlay.stop()
            except Exception:
                log.exception("overlay stop failed")
        controller.shutdown()
        if connections is not None:
            try:
                connections.shutdown()  # stops any server programs it started
            except Exception:
                log.exception("connections shutdown failed")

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
            if _instance is not None:
                # Starting Vayke again opens this one's panel. The wait runs on a thread of its own;
                # the bridge's signal carries the request over to the Qt thread.
                _instance.listen(bridge.showPanelRequested.emit)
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

    # Ctrl+C in a console quits like the tray's Quit (so the tray icon is taken away too).
    ctrl_c = _CtrlC.install(bridge.quitRequested.emit)  # noqa: F841  (keeps its timer alive)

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
                QTimer.singleShot(3500, bridge.quitRequested.emit)

        bridge.busyChanged.connect(on_busy)

    log.info("Vayke %s started (mode=%s, provider=%s)", __version__, settings.mode, settings.provider)
    return int(app.exec())
