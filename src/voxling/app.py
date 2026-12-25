"""Starts Voxling: logging, the Qt application, the controller, overlay and tray."""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import signal
import sys
import threading

from . import __version__
from .core.text import N_
from .win.instance import MUTEX_NAME as _MUTEX_NAME  # noqa: F401  (Setup's AppMutex names it)

log = logging.getLogger("voxling.app")

_instance = None  # this Voxling's single-instance claim (voxling.win.instance), kept for the process's life


def _setup_logging(verbose: bool) -> None:
    from .core.config import log_path
    from .core.private import PrivateLogFormatter

    root = logging.getLogger("voxling")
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
    _install_excepthooks()


def _install_excepthooks() -> None:
    """An error nobody caught (in a Qt slot or callback, or on a worker thread) is logged with its traceback, and
    Voxling keeps running: PySide reports a slot's error through ``sys.excepthook`` and carries on."""
    def on_error(kind, exc, tb) -> None:
        if issubclass(kind, KeyboardInterrupt):
            sys.__excepthook__(kind, exc, tb)
            return
        log.error("unhandled error (the app goes on)", exc_info=(kind, exc, tb))

    def on_thread_error(args) -> None:
        if args.exc_type is SystemExit:
            return
        name = getattr(args.thread, "name", "?")
        log.error("unhandled error on thread %s", name, exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = on_error
    threading.excepthook = on_thread_error


def _already_running() -> bool:
    """True when another Voxling holds the single-instance claim; otherwise this one takes it."""
    global _instance
    if sys.platform != "win32":
        return False
    from .win.instance import SingleInstance

    claim = SingleInstance()
    if not claim.acquire():
        return True
    _instance = claim
    return False


LEGACY_RUNNING = N_("Vayke, Voxling's old name, is still running. Quit it first (right-click its icon in the "
                    "system tray > Quit Vayke), then start Voxling again.")  # tr: keep both names as they are


def _legacy_running() -> bool:
    """True when a Vayke (the app's old name) is still running: Voxling does not start beside it, and does
    not move its folders while it may be writing to them."""
    if sys.platform != "win32":
        return False
    try:
        from .win.instance import legacy_running

        return legacy_running()
    except Exception:
        return False


def _tell_legacy_running() -> None:
    """Say so in the user's language: on the console, or in a message box when there is none (Voxling.exe)."""
    text = LEGACY_RUNNING
    try:
        from .core.config import APP_NAME, LEGACY_APP_NAMES, load_settings, roaming_root
        from .ui import i18n

        language = "system"
        for name in (APP_NAME, *LEGACY_APP_NAMES):  # read in place: nothing is moved while Vayke runs
            path = roaming_root() / name / "settings.json"
            if path.is_file():
                language = load_settings(path, repair=False).ui_language
                break
        i18n.set_language(i18n.resolve(language))
        text = i18n.tr(LEGACY_RUNNING)
    except Exception:
        pass
    if sys.stdout is not None:
        print(text)
        return
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, "Voxling", 0x40 | 0x10000)  # MB_ICONINFORMATION | MB_SETFOREGROUND
    except Exception:
        pass


def _after_rename() -> None:
    """The first start after Vayke became Voxling: log what was moved, and turn a "start with Windows" entry
    left under the old name into Voxling's (core.config moved the folders the first time one was asked for)."""
    from .core.config import home_env, take_move_report

    for line in take_move_report():
        log.info("rename: %s", line)
    if sys.platform != "win32" or home_env():
        return
    try:
        from .ui import autostart

        if autostart.replace_legacy():
            log.info("rename: replaced the Vayke start-with-Windows entry with Voxling's")
    except Exception:
        log.warning("could not replace the old start-with-Windows entry", exc_info=True)


# What the user reads when a file of theirs was damaged (core.safe_file): what happened, then what to do.
_PROTECTIONS_HINT = N_("Check your blocked apps, private mode and spending limits, and \"Ask before risky actions\" "
                       "in Settings > Safety. Voxling kept what it could still read of them.")
_KEPT_HINT = N_("The damaged file is kept in Voxling's data folder.")
_RESTART_HINT = N_("Nothing is lost. Quit Voxling (right-click its icon in the system tray) and start it again.")
SAVED_FILE_NOTICES: dict[tuple[str, str], tuple[str, str]] = {
    ("settings", "reset"): (N_("Your settings file was damaged, so Voxling reset it."), _PROTECTIONS_HINT),
    ("settings", "locked"): (N_("Another program is using your settings file, so Voxling started with new settings "
                                "for now."), _RESTART_HINT),
    ("connections", "locked"): (N_("Another program is using the file with your connected apps, so they are off for "
                                   "now."), _RESTART_HINT),
    ("settings", "restored"): (N_("Your settings file was damaged. Voxling restored your settings from its copy."), ""),
    ("workflows", "reset"): (N_("The file with your workflows was damaged and there was no copy to restore, so your "
                                "list of workflows is empty."), _KEPT_HINT),
    ("workflows", "restored"): (N_("The file with your workflows was damaged. Voxling restored them from its copy."),
                                ""),
    ("people", "reset"): (N_("The file with your people list was damaged and there was no copy to restore, so the "
                             "list is empty."), _KEPT_HINT),
    ("people", "restored"): (N_("The file with your people list was damaged. Voxling restored it from its copy."), ""),
    ("memory", "reset"): (N_("The file with your saved preferences was damaged and there was no copy to restore, so "
                             "Voxling's memory is empty."), _KEPT_HINT),
    ("memory", "restored"): (N_("The file with your saved preferences was damaged. Voxling restored them from its "
                                "copy."), ""),
    ("connections", "reset"): (N_("The file with your connected apps was damaged and there was no copy to restore, so "
                                  "they are off. Turn them on again in Settings > Connections."), ""),
    ("connections", "restored"): (N_("The file with your connected apps was damaged. Voxling restored them from its "
                                     "copy."), ""),
}
SAVED_FILE_NOTICE_MS = 4000  # after the start's own notices: Windows shows one notification every few seconds


def _check_saved_files() -> None:
    """Read the workflows and the memory once at start (settings and connections are read anyway), so a damaged
    file is repaired and told about now, not in the middle of a request."""
    try:
        from .brain import memory, workflows
        from .core import people

        workflows.WorkflowStore().all()
        memory.check_file()
        people.PeopleStore().all()
    except Exception:
        log.warning("could not check the saved files", exc_info=True)


def saved_files_notice(events: list[tuple[str, str]]) -> tuple[str, str] | None:
    """One notice (message, hint) for everything found: Windows shows only one notification at a time.
    What needs the user first (the order of ``SAVED_FILE_NOTICES``), and its hint."""
    from .core.text import join

    found = [SAVED_FILE_NOTICES[e] for e in SAVED_FILE_NOTICES if e in events]
    if not found:
        return None
    messages = [message for message, _hint in found]
    return (messages[0] if len(messages) == 1 else join(*messages)), next((hint for _m, hint in found if hint), "")


def _tell_saved_files(bridge) -> None:
    """Show what ``core.safe_file`` found: together for the start, then each as it happens."""
    from .core import safe_file

    notice = saved_files_notice(safe_file.take_events())
    if notice is not None:
        bridge.notice.emit("warn", *notice)

    def later(kind: str, what: str) -> None:  # from any thread: a Qt signal carries it over
        one = saved_files_notice([(kind, what)])
        if one is not None:
            bridge.notice.emit("warn", *one)

    safe_file.listen(later)


def _show_running() -> None:
    """A second start: bring the running Voxling's panel up instead of starting another copy."""
    try:
        from .win.instance import summon_running

        shown = summon_running()
    except Exception:
        log.warning("could not reach the running Voxling", exc_info=True)
        shown = False
    if shown:
        log.info("Voxling is already running: asked it to show its panel")
        print("Voxling is already running: its panel is open now.")
    else:
        print("Voxling is already running. Look for its icon in the system tray.")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="voxling", description="Voxling: a voice and screen agent for Windows.")
    p.add_argument("--version", action="store_true", help="print the version and exit")
    p.add_argument("--doctor", action="store_true", help="check this PC and your setup, then exit")
    p.add_argument("--ask", metavar="TEXT", help="send this request as soon as Voxling has started")
    p.add_argument("--mode", choices=["dry-run", "background", "drive", "guide"], help="mode for this run only")
    p.add_argument("--provider", metavar="VENDOR:MODEL", help="model for this run only, e.g. demo: or gemini:gemini-4-hydrogen")
    p.add_argument("--shortcut", action="store_true", help="put a Voxling shortcut with its icon on the desktop, then exit")
    p.add_argument("--live", action="store_true", help="start a live conversation as soon as Voxling has started")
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
    """Ctrl+C in a console stops Voxling.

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
        # voxlingw.exe has no console, so nothing can send Ctrl+C: skip the 4 Hz wake-ups.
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
    """A desktop shortcut that starts Voxling without a console window, with the Voxling icon."""
    import os
    import subprocess

    from .core.frozen import app_executable, app_icon

    exe = app_executable()  # installed: Voxling.exe; from source: the venv's voxlingw.exe
    icon = app_icon()  # installed: the icon inside Voxling.exe, never PyInstaller's temporary folder
    # The paths reach PowerShell as environment variables, never inside the script text: a
    # user folder such as C:\Users\O'Connor would otherwise end the quoted string early.
    script = (
        "$d=[Environment]::GetFolderPath('Desktop');$l=Join-Path $d 'Voxling.lnk';"
        # the shortcut made under the app's old name (Vayke) is replaced by this one
        "$o=Join-Path $d 'Vayke.lnk';if(Test-Path -LiteralPath $o){Remove-Item -LiteralPath $o -ErrorAction SilentlyContinue};"
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($l);"
        "$s.TargetPath=$env:VOXLING_SHORTCUT_TARGET;$s.WorkingDirectory=$env:VOXLING_SHORTCUT_DIR;"
        "$s.IconLocation=$env:VOXLING_SHORTCUT_ICON+',0';$s.Description='Voxling';$s.Save();$l"
    )
    env = dict(os.environ, VOXLING_SHORTCUT_TARGET=str(exe), VOXLING_SHORTCUT_DIR=str(exe.parent),
               VOXLING_SHORTCUT_ICON=str(icon))
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                         capture_output=True, text=True, timeout=30, env=env)
    if out.returncode != 0:
        raise OSError(out.stderr.strip()[:300] or "PowerShell could not create the shortcut.")
    return out.stdout.strip()


def _remove_user_data() -> int:
    if _already_running() or _legacy_running():
        print("Quit Voxling first (right-click its icon in the system tray > Quit Voxling), then try again.")
        return 1
    from .core.userdata import remove_user_data

    problems = remove_user_data()
    for line in problems:
        print(line)
    if not problems:
        print("Removed your Voxling settings, history, memory, logs and saved keys.")
    return 1 if problems else 0


MISSING_PARTS = (
    "Voxling is missing a part it needs ({part}).\n"
    "  Installed with the installer: run the installer again and choose Repair.\n"
    "  From GitHub: in the Voxling folder run  python -m pip install -e .  then start Voxling again.\n"
    "  Then run  voxling --doctor  to check everything."
)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.version:
        print(f"Voxling {__version__}")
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
    if not args.allow_multiple and _legacy_running():  # before logging: that moves Vayke's folders
        _tell_legacy_running()
        return 1
    _setup_logging(args.verbose)
    _after_rename()
    try:
        from .core.frozen import prepare_comtypes

        prepare_comtypes()  # installed: COM wrappers are generated in %LOCALAPPDATA%, never the program folder
    except Exception:
        log.warning("could not move the comtypes cache", exc_info=True)
    if args.doctor:
        from .doctor import run_doctor

        return run_doctor()
    if sys.platform != "win32":
        print("Voxling runs on Windows 10 and Windows 11.")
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

    prepare_qt()  # before Qt loads: lets our windows be hidden from Voxling's own captures
    from PySide6.QtWidgets import QApplication

    from .controller import Controller
    from .core.config import load_settings
    from .ui import theme
    from .ui.bridge import AppContext, Bridge

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Voxling")
    app.setApplicationDisplayName("Voxling")
    app.setQuitOnLastWindowClosed(False)
    if theme.load_fonts():  # Tajawal, for Arabic: before any font is chosen
        log.debug("fonts: Tajawal loaded")

    settings = load_settings()
    if args.mode:
        settings.mode = args.mode
    if args.provider:
        settings.provider = args.provider
    from .ui import i18n

    i18n.apply_settings(settings)  # before any window is built
    from .win import capture as _capture

    _capture.set_own_windows_shown(settings.screenshots_show_voxling)  # before any window shows
    _capture.set_capture_backend(getattr(settings, "capture_backend", "auto"))

    try:
        from .win.credentials import CredentialStore

        secrets = CredentialStore()
    except Exception:
        log.exception("Credential Manager is unavailable; keys will not be remembered")
        from .win.credentials import MemorySecretStore

        secrets = MemorySecretStore()

    bridge = Bridge()
    from .core import service, subscription

    subscription.use_source(service.BackendSource())  # how a Voxling key's plan stands; asked only when one is saved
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

    interface: list = []  # what watches the interface thread, once it runs

    def shutdown() -> None:
        for watch in interface:
            watch.stop()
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

    # From here on Voxling has background threads, input hooks and audio open.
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
                # Starting Voxling again opens this one's panel. The wait runs on a thread of its own;
                # the bridge's signal carries the request over to the Qt thread.
                _instance.listen(bridge.showPanelRequested.emit)
        elif not args.ask:
            print("Voxling could not create its tray icon. See the log file for details.")
            shutdown()
            return 1
    except BaseException:
        log.exception("Voxling could not finish starting")
        try:
            shutdown()
        except Exception:
            log.exception("shutdown after a failed start failed")
        raise

    _check_saved_files()
    if tray is not None:
        QTimer.singleShot(SAVED_FILE_NOTICE_MS, lambda: _tell_saved_files(bridge))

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

    from .core import frozen

    build = "installed" if frozen.is_frozen() else f"from source {frozen.source_revision()}".strip()
    log.info("Voxling %s started (%s, mode=%s, provider=%s)", __version__, build, settings.mode, settings.provider)
    try:  # like the brain loop's: a call that blocks the interface is named in the log
        from .brain.stall import LoopWatchdog
        from .ui.heartbeat import QtLoop

        interface.append(LoopWatchdog(QtLoop(), name="interface"))
        QTimer.singleShot(0, interface[0].start)  # once it runs: building the windows is not a stall
    except Exception:
        log.warning("nothing watches the interface thread", exc_info=True)
    return int(app.exec())
