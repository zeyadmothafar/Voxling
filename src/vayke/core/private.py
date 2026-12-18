"""Private conversation mode: a conversation that leaves no trace on this PC and uses no personal memory.

One switch for the whole process, read by everything that writes or remembers:

- the run history and the conversation history (``brain.history``, ``brain.memory.LiveHistory``) write nothing,
  and kept screenshots go with them;
- personal memory is neither read nor written (``brain.memory.allowed`` and the storage below it);
- the app log keeps technical events only (``PrivateLogFormatter``): no request, transcript or file text;
- generated pictures are saved only where the user asked (``skills.images``).

"On this PC only" (``local_only``) also refuses every call to an online service: the HTTP clients
Vayke makes carry ``httpx_guard``, the live conversation, the online speech services, the screen
worker and image generation refuse first with a plain sentence.

Private mode ends with the conversation (``conversation_ended``) unless the user chose to have every
conversation private (``Settings.private_always``). When it ends, what was kept in memory for the
conversation is cleared (``on_end``).
"""
from __future__ import annotations

import ipaddress
import logging
import re
import threading
import unicodedata
from typing import Any, Callable
from urllib.parse import urlsplit

from .redact import ScrubbingFormatter
from .text import N_
from .types import ProviderError

log = logging.getLogger("vayke.private")

_lock = threading.RLock()
_on = False
_local = False
_always = False  # Settings.private_always, as the controller last applied it
_always_local = False  # and whether those conversations stay on this PC
_listeners: list[Callable[[bool, bool], None]] = []
_cleanups: list[Callable[[], None]] = []

# What the user reads when it starts, and in Settings: the conversation still goes online.
CLOUD_LINE = N_("Private: nothing is saved on this PC and your memory is not used. "
                "What you say still goes to the online AI service.")
LOCAL_LINE = N_("Private and on this PC only: nothing is saved and nothing goes online.")
BLOCKED = N_("Private mode is set to this PC only, so Vayke did not contact an online service.")
BLOCKED_HINT = N_("Use the AI on this PC, or turn off \"On this PC only\".")


class CloudBlocked(ProviderError):
    """An online service was asked for while private mode keeps everything on this PC."""

    def __init__(self, message: str = BLOCKED, hint: str = BLOCKED_HINT) -> None:
        super().__init__(message, hint=hint)


# ------------------------------------------------------------------ the switch


def active() -> bool:
    """A private conversation is on (or every conversation is private)."""
    return _on


def local_only() -> bool:
    """Private and on this PC only: no online service may be called."""
    return _on and _local


def always() -> bool:
    return _always


def start(*, local: bool = False) -> None:
    """Make this conversation private (``local``: and on this PC only). Safe from any thread."""
    global _on, _local
    with _lock:
        changed = (not _on) or _local != bool(local)
        _on, _local = True, bool(local)
    if changed:
        log.info("private mode on (on this PC only: %s)", bool(local))
        _notify()


def end() -> None:
    """Turn private mode off now and clear what the conversation kept in memory."""
    global _on, _local
    with _lock:
        was = _on
        _on, _local = False, False
    _clear()
    if was:
        log.info("private mode off")
        _notify()


def set_always(on: bool, *, local: bool = False) -> None:
    """Apply Settings' "make every conversation private": on starts it, off leaves a private conversation
    that is running to end with that conversation."""
    global _always, _always_local
    with _lock:
        _always, _always_local = bool(on), bool(on and local)
    if on:
        start(local=local)


def conversation_ended() -> None:
    """The conversation ended: what it kept in memory is cleared, and private mode ends with it unless
    every conversation is private (then the next one starts private again, even if the user turned it
    off for this one)."""
    if _always:
        _clear()
        start(local=_always_local)
    elif _on:
        end()


def subscribe(fn: Callable[[bool, bool], None]) -> Callable[[], None]:
    """Call ``fn(active, local_only)`` on every change; returns a function that unsubscribes."""
    with _lock:
        _listeners.append(fn)

    def unsubscribe() -> None:
        with _lock:
            if fn in _listeners:
                _listeners.remove(fn)
    return unsubscribe


def on_end(fn: Callable[[], None]) -> Callable[[], None]:
    """Call ``fn`` when a private conversation ends, to clear what it kept in memory; returns a function
    that takes it back."""
    with _lock:
        if fn not in _cleanups:
            _cleanups.append(fn)

    def remove() -> None:
        with _lock:
            if fn in _cleanups:
                _cleanups.remove(fn)
    return remove


def _notify() -> None:
    with _lock:
        listeners = list(_listeners)
        state = (_on, _on and _local)
    for fn in listeners:
        try:
            fn(*state)
        except Exception:
            log.warning("a private-mode listener failed", exc_info=True)


def _clear() -> None:
    with _lock:
        cleanups = list(_cleanups)
    for fn in cleanups:
        try:
            fn()
        except Exception:
            log.warning("clearing private conversation data failed", exc_info=True)
    try:
        from . import text

        with text._lock:  # recent messages with their values (requests, file names) for ``tr``
            text._recent.clear()
    except Exception:
        pass


def reset_for_tests() -> None:
    global _on, _local, _always, _always_local
    with _lock:
        _on = _local = _always = _always_local = False
        _listeners.clear()
        _cleanups.clear()


# ------------------------------------------------------------------ on this PC only


def _loopback(host: str | None) -> bool:
    if not host:
        return False
    host = host.strip("[]").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def on_this_pc(url: str) -> bool:
    """``url`` points at this PC (localhost, 127.0.0.1, ::1)."""
    try:
        return _loopback(urlsplit(str(url)).hostname)
    except ValueError:
        return False


def check_url(url: str) -> None:
    """Raise ``CloudBlocked`` when ``url`` is not on this PC and private mode keeps everything here."""
    if not local_only():
        return
    try:
        host = urlsplit(str(url)).hostname
    except ValueError:
        host = None
    if not _loopback(host):
        log.info("private mode refused a call to an online service")
        raise CloudBlocked()


def check_online(what: str = "") -> None:
    """Raise ``CloudBlocked`` before an online service is used. ``what``: a technical name for the log."""
    if local_only():
        log.info("private mode refused an online service: %s", what or "unnamed")
        raise CloudBlocked()


async def httpx_guard(request: Any) -> None:
    """An httpx ``request`` event hook (async clients): refuses online hosts in "on this PC only"."""
    check_url(str(request.url))


def httpx_guard_sync(request: Any) -> None:
    """The same for synchronous httpx clients."""
    check_url(str(request.url))


# ------------------------------------------------------------------ the voice switch

def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    text = re.sub(r"[ً-ْـ]", "", text)  # Arabic marks and tatweel
    text = "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")  # é -> e
    text = re.sub(r"[^\w\s]", " ", text)
    return " ".join(text.split())


# The whole utterance must be one of these (after "please", "turn on", "vayke" and the like are
# taken off), so a sentence that merely mentions private mode never switches it.
_ON = (
    "private mode", "private mode on", "go private", "private conversation", "private chat", "start private mode",
    "turn on private mode", "switch to private mode", "enable private mode",
    "وضع خاص", "الوضع الخاص", "شغل الوضع الخاص", "فعل الوضع الخاص", "محادثة خاصة", "وضع خاص من فضلك",
    "modo privado", "activa el modo privado", "activar modo privado", "activar el modo privado", "conversacion privada",
    "mode prive", "active le mode prive", "activer le mode prive", "passe en mode prive", "conversation privee",
    "privemodus", "prive modus", "privemodus aan", "prive modus aan", "zet privemodus aan", "prive gesprek",
)
_LOCAL = (
    "private mode on this pc only", "private and on this pc only", "private mode local only",
    "وضع خاص على هذا الجهاز فقط", "الوضع الخاص على هذا الجهاز فقط",
    "modo privado solo en este equipo", "modo privado solo en este pc",
    "mode prive sur ce pc uniquement", "mode prive uniquement sur ce pc",
    "privemodus alleen op deze pc", "prive modus alleen op deze pc",
)
_OFF = (
    "private mode off", "end private mode", "stop private mode", "turn off private mode", "exit private mode",
    "leave private mode", "disable private mode",
    "اوقف الوضع الخاص", "أوقف الوضع الخاص", "إيقاف الوضع الخاص", "ايقاف الوضع الخاص", "الغ الوضع الخاص",
    "اخرج من الوضع الخاص",
    "desactiva el modo privado", "desactivar modo privado", "desactivar el modo privado", "salir del modo privado",
    "modo privado desactivado",
    "desactive le mode prive", "desactiver le mode prive", "quitte le mode prive", "quitter le mode prive",
    "arrete le mode prive", "mode prive desactive",
    "privemodus uit", "prive modus uit", "zet privemodus uit", "stop privemodus", "stop prive modus",
)
_FILLER = re.compile(r"^(?:(?:hey |ok |okay )?vayke |please |por favor |s il te plait |s il vous plait |alsjeblieft |"
                     r"graag |من فضلك |لو سمحت )+|(?: please| por favor| s il te plait| s il vous plait| alsjeblieft|"
                     r" من فضلك| لو سمحت)+$")


def _table(phrases: tuple[str, ...]) -> frozenset[str]:
    return frozenset(_norm(p) for p in phrases)


_ON_N, _LOCAL_N, _OFF_N = _table(_ON), _table(_LOCAL), _table(_OFF)


def match_phrase(text: str) -> str | None:
    """"on", "local" (on this PC only), "off", or None: what a spoken or typed sentence asks of private mode."""
    said = _norm(text)
    if len(said) > 80:
        return None
    said = _FILLER.sub("", said).strip()
    if said in _OFF_N:
        return "off"
    if said in _LOCAL_N:
        return "local"
    if said in _ON_N:
        return "on"
    return None


# ------------------------------------------------------------------ the app log


class PrivateLogFormatter(ScrubbingFormatter):
    """The log file's formatter: every line is scrubbed of keys and tokens (``ScrubbingFormatter``), and
    while private mode is on a line keeps its fixed wording, its numbers and the names of exceptions,
    but never the text values put into it: a request, a transcript, a file name or an error message
    may hold what the user said."""

    def format(self, record: logging.LogRecord) -> str:
        if not active():
            return super().format(record)
        safe = logging.makeLogRecord(record.__dict__)
        safe.msg = str(record.msg)
        if record.args:
            args = record.args if isinstance(record.args, tuple) else (record.args,)
            safe.args = tuple(a if isinstance(a, (bool, int, float)) or a is None else "[private]" for a in args)
            try:
                safe.msg % safe.args
            except (TypeError, ValueError, KeyError):
                safe.msg, safe.args = str(record.msg), None
        if record.exc_info and record.exc_info[0] is not None:
            safe.exc_info = None
            safe.exc_text = f"{record.exc_info[0].__name__} (details left out in private mode)"
        else:
            safe.exc_text = None
        safe.stack_info = None
        return super().format(safe)
