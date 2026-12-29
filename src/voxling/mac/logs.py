"""The log file of the Mac app, and the short report a tester can copy.

Keys and tokens are scrubbed from every line, as on Windows. The Mac's file is stricter in one way: a text that is put into a
line or stands in an error (a provider's answer, the name of somebody's headphones) is left out, because this app shares its
logging code with the Windows app and cannot promise that none of them holds the user's words. Only numbers, error codes and
what Mac code marks as its own wording (``Plain``) are kept.
"""
from __future__ import annotations

import collections
import copy
import logging
import logging.handlers
from pathlib import Path
import platform
import re
import subprocess
import sys
import threading
import traceback

from .. import __version__
from ..core.private import PrivateLogFormatter
from ..core.redact import scrub
from . import PREVIEW

log = logging.getLogger("voxling.mac")

_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def path() -> Path:
    return Path.home() / "Library" / "Logs" / "Voxling" / "voxling.log"


class Plain(str):
    """Voxling's own wording, or codes: fit for the log. Never what somebody said, typed or named, or a provider's text."""


_CODES = re.compile(r"(?<![\w.])(?:[45]\d\d|10[01]\d|[a-z]{2,}(?:_[a-z]{2,})+)(?![\w.])")


def codes(text: object) -> str:
    """What helps to find a fault in a provider's answer, without its words: 429, 1008, rate_limit_exceeded."""
    return " ".join(dict.fromkeys(_CODES.findall(str(text))[:6])) or "no code"


def _arg(value: object) -> object:
    if isinstance(value, (bool, int, float, Plain)) or value is None:
        return value
    if isinstance(value, BaseException):
        return f"[{type(value).__name__}: {codes(value)}]"
    return "[text]"


def _bare(record: logging.LogRecord) -> tuple[str, tuple]:
    args = record.args if isinstance(record.args, tuple) else (record.args,) if record.args else ()
    return str(record.msg), tuple(map(_arg, args))


class LogFormatter(PrivateLogFormatter):
    """A line without the texts put into it, and an error by its kind and its place in the code."""

    def format(self, record: logging.LogRecord) -> str:
        record = copy.copy(record)
        record.msg, record.args = _bare(record)
        record.exc_text = None
        try:
            record.getMessage()
        except (TypeError, ValueError, KeyError):  # a line that wants a number where a text stood
            record.args = ()
        return super().format(record)

    def formatException(self, ei) -> str:
        lines, error, seen = [], ei[1], set()
        while error is not None and id(error) not in seen and len(seen) < 5:
            seen.add(id(error))
            where = traceback.extract_tb(error.__traceback__)
            lines.append("\n".join([f"{type(error).__name__} ({codes(error)})",
                                    *(f"  {Path(at.filename).name}:{at.lineno} in {at.name}" for at in where[-15:])]))
            error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
        return "\nafter ".join(lines) or "no error"


class _Recent(logging.Handler):
    """The last problems, as their fixed wording and numbers."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.lines: collections.deque[str] = collections.deque(maxlen=10)
        self._when = logging.Formatter()

    def emit(self, record: logging.LogRecord) -> None:
        text, args = _bare(record)
        try:
            text = text % args if args else text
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
        file.setFormatter(LogFormatter(_FORMAT))
        root.addHandler(file)
    _watch_errors()
    log.info("Voxling %s, Mac preview %d, macOS %s, %s", Plain(__version__), PREVIEW, Plain(platform.mac_ver()[0] or "?"),
             Plain(platform.machine()))


def _watch_errors() -> None:
    """An error nobody caught is logged with its traceback, and Voxling goes on (as ``voxling.app`` does on Windows)."""
    def on_error(kind, exc, tb) -> None:
        if issubclass(kind, KeyboardInterrupt):
            sys.__excepthook__(kind, exc, tb)
            return
        log.error("unhandled error (the app goes on)", exc_info=(kind, exc, tb))

    def on_thread_error(args) -> None:
        if args.exc_type is not SystemExit:
            log.error("unhandled error on a thread",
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
