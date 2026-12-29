"""The log file of the Mac app, and the short report a tester can copy.

The file is written by the rules of the Windows app (``voxling.app``): keys and tokens are scrubbed from every line, and what
the user says or types is not logged. The report goes further and leaves out every text put into a line.
"""
from __future__ import annotations

import collections
import logging
import logging.handlers
from pathlib import Path
import platform
import subprocess
import sys
import threading

from .. import __version__
from ..core.private import PrivateLogFormatter
from ..core.redact import scrub
from . import PREVIEW

log = logging.getLogger("voxling.mac")

_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def path() -> Path:
    return Path.home() / "Library" / "Logs" / "Voxling" / "voxling.log"


class _Recent(logging.Handler):
    """The last problems, as their fixed wording and numbers."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.lines: collections.deque[str] = collections.deque(maxlen=10)
        self._when = logging.Formatter()

    def emit(self, record: logging.LogRecord) -> None:
        text = str(record.msg)
        args = record.args if isinstance(record.args, tuple) else (record.args,) if record.args else ()
        try:
            text = text % tuple(a if isinstance(a, (int, float)) else "[text]" for a in args) if args else text
        except (TypeError, ValueError, KeyError):
            pass
        if record.exc_info and record.exc_info[0] is not None:
            text += f" ({record.exc_info[0].__name__})"
        self.lines.append(scrub(f"{self._when.formatTime(record)} {record.levelname} {record.name}: {text}"))


recent = _Recent()


def start() -> None:
    """Begin the log. A disk that can't be written to is no reason not to start."""
    root = logging.getLogger("voxling")
    root.setLevel(logging.INFO)
    root.addHandler(recent)
    try:
        path().parent.mkdir(parents=True, exist_ok=True)
        file = logging.handlers.RotatingFileHandler(path(), maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    except OSError:
        pass
    else:
        file.setFormatter(PrivateLogFormatter(_FORMAT))
        root.addHandler(file)
    _watch_errors()
    log.info("Voxling %s, Mac preview %d, macOS %s, %s", __version__, PREVIEW, platform.mac_ver()[0] or "?", platform.machine())


def _watch_errors() -> None:
    """An error nobody caught is logged with its traceback, and Voxling goes on (as ``voxling.app`` does on Windows)."""
    def on_error(kind, exc, tb) -> None:
        if issubclass(kind, KeyboardInterrupt):
            sys.__excepthook__(kind, exc, tb)
            return
        log.error("unhandled error (the app goes on)", exc_info=(kind, exc, tb))

    def on_thread_error(args) -> None:
        if args.exc_type is not SystemExit:
            log.error("unhandled error on thread %s", getattr(args.thread, "name", "?"),
                      exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = on_error
    threading.excepthook = on_thread_error


def show_in_finder() -> bool:
    """The log file, selected in a Finder window; its folder while there is no file."""
    target = path()
    try:
        done = subprocess.run(["/usr/bin/open", "-R", str(target)] if target.exists() else
                              ["/usr/bin/open", str(target.parent)], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


def _chip() -> str:
    try:
        done = subprocess.run(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True, timeout=5)
        return f"{done.stdout.strip()} ({platform.machine()})" if done.stdout.strip() else platform.machine()
    except (OSError, subprocess.TimeoutExpired):
        return platform.machine()


def _echo_cancellation() -> bool:
    from importlib.util import find_spec

    return find_spec("aec_audio_processing") is not None


def diagnostics(service: str = "") -> str:
    """What helps to find a fault: no key, no name, nothing that was said or typed. In English, for whoever reads it."""
    from .capture import screen_allowed
    from .permissions import microphone_status
    from .screen_mask import accessibility_ready
    from .shortcuts import input_monitoring_allowed

    def state(allowed) -> str:
        try:
            return "allowed" if allowed() else "not allowed"
        except Exception:
            return "unknown"

    return "\n".join((
        f"Voxling {__version__}, Mac preview {PREVIEW}",
        f"macOS {platform.mac_ver()[0] or 'unknown'}, {_chip()}",
        f"Service: {service or 'none chosen'}",
        f"Microphone: {microphone_status()}",
        f"Screen Recording: {state(screen_allowed)}",
        f"Accessibility: {state(accessibility_ready)}",
        f"Input Monitoring: {state(input_monitoring_allowed)}",
        f"Echo cancellation: {'yes' if _echo_cancellation() else 'no'}",
        "Last problems:",
        *(recent.lines or ("none since Voxling started",)),
    ))
