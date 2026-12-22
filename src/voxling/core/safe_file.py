"""One safe way to load and save the small JSON files the user would miss: settings, workflows, personal
memory and connections.

Beside each file sits its copy, ``<name>.bak``: always the same content as the file when it was last read
or saved, never an older state (so a protection the user just set is in it, and a memory they just deleted
is not). ``load`` brings the copy in line with a good file, which also covers a file edited by hand or by
an older Voxling.

Loading tells four things apart (``Loaded.state``):

* ``ok``: read. A byte-order mark is accepted.
* ``missing``: there is no file. A first run, or the user removed it: the copy is not used.
* ``restored`` / ``reset``: the file was there but damaged. It is kept as ``<name>.damaged-<time>`` and
  the copy takes its place; with no good copy, what ``rescue`` makes of the damaged bytes does.
* ``locked``: another program holds it, also after a few short tries. The copy is used for now (``data``
  is None without one) and the file is left alone.

Saving writes a temporary file, flushes it to disk and swaps it in, so a crash at any moment leaves either
the old file or the new one. It never writes over a file that could not be read: a damaged one is set
aside first, and while Voxling works without having read the file at all, ``save`` raises ``NotRead``.

``listen`` hears about ``restored``, ``reset`` and ``locked`` without a copy, each once (the start-up notice
in ``app.py``). Every name made here starts with the file's own name: that is what keeps the file skills
away from the copies (``skills.base.is_voxling_data``, ``skills.files.is_secret_file``) and what lets the
rename from the old Vayke folder carry them along (``core.rename``).
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("voxling.safe_file")

COPY = ".bak"
DAMAGED = ".damaged-"
LOCK_WAIT_S = 0.6  # how long to keep trying a file another program holds
DAMAGE_WAIT_S = 0.2  # and one that does not parse: another program may be half-way through writing it
STALE_TMP_S = 60.0  # a temporary file older than this was left by a crash

Event = tuple[str, str]  # (the kind of file, "restored" | "reset" | "locked")


class NotRead(OSError):
    """The file on disk was never read in this run, so saving over it could lose what is in it."""


@dataclass(frozen=True)
class Loaded:
    data: dict | None
    state: str  # "ok" | "missing" | "restored" | "reset" | "locked"


_guard = threading.Lock()
_locks: dict[str, threading.RLock] = {}
_mirrored: dict[str, bytes] = {}  # path -> what its copy is known to hold
_unread: dict[str, bytes | None] = {}  # path -> what was used instead of a file that could not be opened
_told: dict[str, bytes] = {}  # path -> the damaged bytes the user was already told about
_events: list[Event] = []
_listener: Callable[[str, str], None] | None = None


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _lock(path: Path) -> threading.RLock:
    with _guard:
        return _locks.setdefault(_key(path), threading.RLock())


def copy_path(path: Path) -> Path:
    return path.with_name(path.name + COPY)


# --------------------------------------------------------------------------- telling the user


def take_events() -> list[Event]:
    """What was noticed before anyone listened, handed over once."""
    with _guard:
        waiting = list(_events)
        _events.clear()
    return waiting


def listen(fn: Callable[[str, str], None] | None) -> None:
    """``fn(kind, what)`` for everything noticed from now on (from any thread), and what still waits."""
    global _listener
    with _guard:
        _listener = fn
    if fn is not None:
        for kind, what in take_events():
            fn(kind, what)


def _tell(kind: str, what: str) -> None:
    with _guard:
        fn = _listener
        if fn is None:
            if (kind, what) not in _events:
                _events.append((kind, what))
            return
    try:
        fn(kind, what)
    except Exception:
        log.warning("telling the user about a damaged file failed", exc_info=True)


# --------------------------------------------------------------------------- bytes


def _again(fn: Callable[[], Any], wait: float) -> Any:
    """``fn()``, tried again for ``wait`` seconds while another program holds the file."""
    end, pause = time.monotonic() + wait, 0.02
    while True:
        try:
            return fn()
        except FileNotFoundError:
            raise
        except OSError:
            if time.monotonic() + pause > end:
                raise
            time.sleep(pause)
            pause = min(pause * 2, 0.2)


def _parse(raw: bytes, valid: Callable[[dict], bool] | None) -> dict | None:
    try:
        data = json.loads(raw)  # from bytes: UTF-8 with or without a byte-order mark, UTF-16
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) and (valid is None or valid(data)) else None


def dump(data: dict) -> bytes:
    return json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8", "replace")


def write_atomic(path: Path, raw: bytes, *, flush: bool = True) -> None:
    """All of ``raw`` in ``path``, or ``path`` as it was. Raises ``OSError``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            if flush:
                f.flush()
                os.fsync(f.fileno())
        _again(lambda: os.replace(tmp, path), LOCK_WAIT_S)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _mirror(path: Path, raw: bytes) -> None:
    """Make the copy hold ``raw``. A copy that cannot be updated is removed: it must never be older than the
    file (a protection missing, a deleted memory still there)."""
    key, copy = _key(path), copy_path(path)
    if _mirrored.get(key) == raw and copy.exists():
        return
    try:
        try:
            same = copy.read_bytes() == raw
        except OSError:
            same = False
        if not same:
            write_atomic(copy, raw, flush=False)
        _mirrored[key] = raw
    except OSError:
        _mirrored.pop(key, None)
        log.warning("the copy of %s could not be written", path.name)
        try:
            copy.unlink(missing_ok=True)
        except OSError:
            pass


def _keep_aside(path: Path, raw: bytes) -> None:
    """Keep ``raw`` beside ``path`` as ``<name>.damaged-<time>``, once. Never over an earlier one."""
    for p in _damaged(path):
        try:
            if p.read_bytes() == raw:
                return
        except OSError:
            continue
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for n in range(100):
        dest = path.with_name(f"{path.name}{DAMAGED}{stamp}{f'-{n + 1}' if n else ''}")
        if not dest.exists():
            write_atomic(dest, raw)
            log.warning("%s: what was in it is kept as %s", path.name, dest.name)
            return
    raise OSError(f"too many damaged copies of {path.name}")


def _drop_stale_tmp(path: Path) -> None:
    for tmp in path.parent.glob(f"{path.name}.*.tmp"):
        try:
            if time.time() - tmp.stat().st_mtime > STALE_TMP_S:
                tmp.unlink()
        except OSError:
            pass


# --------------------------------------------------------------------------- load and save


def _read(path: Path, valid: Callable[[dict], bool] | None, wait: float) -> tuple[bytes, dict | None]:
    """The file's bytes and what they hold (None: damaged). Raises ``OSError`` when it cannot be opened."""
    end = time.monotonic() + DAMAGE_WAIT_S
    while True:
        raw = _again(path.read_bytes, wait)
        data = _parse(raw, valid)
        if data is not None or time.monotonic() > end:
            return raw, data
        time.sleep(0.05)


def load(path: Path, kind: str, *, valid: Callable[[dict], bool] | None = None,
         rescue: Callable[[bytes], dict | None] | None = None, wait: float = LOCK_WAIT_S,
         repair: bool = True) -> Loaded:
    """Read ``path``. Never raises for a file problem.

    ``kind`` names the file for the user's notice. ``valid`` refuses a file whose JSON is not this file's.
    ``rescue`` makes the new content from a damaged file with no good copy (None: the file is removed, once
    kept aside). ``repair`` False only looks: nothing on disk changes and nobody is told."""
    key = _key(path)
    with _lock(path):
        try:
            raw, data = _read(path, valid, wait)
        except FileNotFoundError:
            if repair:
                _unread.pop(key, None)
                _mirrored.pop(key, None)
            return Loaded(None, "missing")
        except OSError as exc:
            good, spare = _load_copy(path, valid)
            log.warning("%s could not be opened (%s); %s", path.name, type(exc).__name__,
                        "using its copy" if spare is not None else "there is no copy")
            if repair:
                first = key not in _unread
                _unread[key] = good
                if spare is None and first:
                    _tell(kind, "locked")
            return Loaded(spare, "locked")
        if data is not None:
            if repair:
                _unread.pop(key, None)
                _told.pop(key, None)
                _mirror(path, raw)
            return Loaded(data, "ok")

        if repair:
            _unread.pop(key, None)  # it was read now: save() keeps it aside should that fail below
        good, spare = _load_copy(path, valid)
        state = "reset" if spare is None else "restored"
        if spare is None:
            spare = rescue(raw) if rescue is not None else None
            good = dump(spare) if spare is not None else None
        if not repair:
            return Loaded(spare, state)
        log.warning("%s is damaged (%d bytes): %s", path.name, len(raw), state)
        try:
            # Kept aside as a second file, then replaced in one step: at no moment is there no file.
            _keep_aside(path, raw)
            if good is not None:
                write_atomic(path, good)
                _mirror(path, good)
            else:
                _again(path.unlink, LOCK_WAIT_S)
                copy_path(path).unlink(missing_ok=True)
        except OSError:  # save() tries again, and refuses to write until it worked
            log.warning("%s could not be repaired now", path.name, exc_info=True)
        if _told.get(key) != raw:
            _told[key] = raw
            _tell(kind, state)
        return Loaded(spare, state)


def _load_copy(path: Path, valid: Callable[[dict], bool] | None) -> tuple[bytes | None, dict | None]:
    try:
        raw = _again(copy_path(path).read_bytes, LOCK_WAIT_S)
    except OSError:
        return None, None
    data = _parse(raw, valid)
    return (raw, data) if data is not None else (None, None)


def save(path: Path, data: dict, *, valid: Callable[[dict], bool] | None = None) -> None:
    """Write ``data`` to ``path`` and its copy. Raises ``OSError`` when it could not (the file is then as it
    was), and ``NotRead`` when the file on disk holds something this run never got to read."""
    key, new = _key(path), dump(data)
    with _lock(path):
        try:
            old = _again(path.read_bytes, LOCK_WAIT_S)
        except FileNotFoundError:
            old = None
        if old is not None:
            if _parse(old, valid) is None:
                _keep_aside(path, old)
            elif key in _unread and _unread[key] != old:
                raise NotRead(f"{path.name} was in use when Voxling started and has not been read")
        if old != new:
            write_atomic(path, new)
        _unread.pop(key, None)
        _mirror(path, new)
        _drop_stale_tmp(path)


def unread(path: Path) -> bool:
    """The last ``load`` could not open the file, and what it gave instead is not what is in it (or that still
    cannot be told)."""
    key = _key(path)
    if key not in _unread:
        return False
    try:
        return path.read_bytes() != _unread[key]
    except FileNotFoundError:
        return False
    except OSError:
        return True


def set_aside(path: Path) -> None:
    """Keep a second file of ``path`` as it is now, before a save that leaves out an entry nobody could read."""
    with _lock(path):
        _keep_aside(path, _again(path.read_bytes, LOCK_WAIT_S))


# --------------------------------------------------------------------------- deleting


def forget_copy(path: Path) -> None:
    """The file was removed on purpose: its copy goes too, so nothing in it can come back."""
    with _lock(path):
        _mirrored.pop(_key(path), None)
        copy_path(path).unlink(missing_ok=True)


def family(path: Path) -> list[Path]:
    """``path`` and everything kept beside it: the copy, damaged files, temporary files a crash left."""
    try:
        return sorted(p for p in path.parent.iterdir()
                      if p.name == path.name or p.name.startswith(path.name + "."))
    except OSError:
        return []


def _damaged(path: Path) -> list[Path]:
    return [p for p in family(path) if p.name.startswith(path.name + DAMAGED)]


def delete(path: Path) -> None:
    """Remove ``path`` and everything kept beside it. Raises ``OSError`` when some of it is still there."""
    with _lock(path):
        _mirrored.pop(_key(path), None)
        for p in sorted(family(path), key=lambda p: p == path):  # the file itself last
            _again(lambda p=p: p.unlink(missing_ok=True), LOCK_WAIT_S)
        _unread.pop(_key(path), None)


def forget_in_damaged(path: Path, pieces: list[str]) -> None:
    """Remove every damaged file kept beside ``path`` that still holds one of ``pieces``: text the user deleted."""
    found = [json.dumps(piece, ensure_ascii=escaped)[1:-1].encode("utf-8", "replace")
             for piece in pieces if piece.strip() for escaped in (True, False)]
    for p in _damaged(path) if found else []:
        try:
            raw = p.read_bytes()
            if any(f in raw for f in found):
                p.unlink()
        except OSError:
            log.warning("a damaged copy of %s could not be checked", path.name)
