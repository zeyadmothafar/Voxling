"""Undo: the skill calls that put a job's changes back.

A skill that changes something says how to reverse it exactly in ``SkillResult.undo``: a list of
``{"skill": name, "args": {...}}`` calls, run in that order. ``voxling.brain.undo`` keeps the last job's
list; "Undo that" runs it, newest change first, as ``do`` lines through the normal executor and
``SkillRunner``, so every step passes the same safety checks, confirmations and modes as any other step.

Only operations where putting back is safe and exact record an undo:

* files: a move or rename moves back (``files.move``, ``files.rename``); a copy or a new file goes to the
  Recycle Bin, only while it is unchanged since Voxling made it (``undo.recycle_created``); what went to the
  Recycle Bin comes back from it (``undo.restore_recycled``); text added to a file is cut off again while the
  file is as Voxling left it (``undo.truncate``); a new, still empty folder is removed (``undo.remove_folder``);
  the desktop icons go back to their places (``undo.desktop_icons``).
* settings: the earlier value of the volume, mute, dark mode, power plan, Wi-Fi, Bluetooth and brightness,
  through the same system skills.
* windows: the window's earlier place, size, state and "on top" (``undo.window``).
* Office: the copy kept before the change replaces the open document, after the user's yes
  (``undo.office_restore``).

The ``undo.*`` skills below are not in any catalogue: the runner accepts them only while an undo runs
(``UNDOING``). Nothing here logs paths or names.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import os
import struct
import time
from pathlib import Path
from typing import Any, Callable

from ..core.text import N_, fmt, fmt_n
from .base import FunctionSkill, Risk, SkillContext, SkillResult

log = logging.getLogger("voxling.skills.undo")

# True while "Undo that" runs: the only time the runner accepts the ``undo.*`` skills.
UNDOING: contextvars.ContextVar[bool] = contextvars.ContextVar("voxling_undoing", default=False)

UNDO_SKILLS: dict[str, FunctionSkill] = {}

CHANGED_SINCE = N_('"{name}" changed after Voxling made it, so Voxling left it as it is.')  # tr: why an undo step was not done


def step(skill: str, **args: Any) -> dict[str, Any]:
    """One undo call: ``{"skill": skill, "args": args}``."""
    return {"skill": skill, "args": args}


def stamp(path: Path | str) -> list[int]:
    """``[size, mtime in ns]`` of a file (size -1 for a folder): tells whether it changed since."""
    st = os.stat(path)
    size = -1 if os.path.isdir(path) else int(st.st_size)
    return [size, int(st.st_mtime_ns)]


def undo_dir() -> Path:
    """Where Office snapshots wait for an undo: Voxling's own data folder, which no skill may touch."""
    from ..core.config import data_dir

    d = data_dir() / "undo"
    d.mkdir(parents=True, exist_ok=True)
    return d


# --------------------------------------------------------------------------- the Recycle Bin, put back


def _parse_info(data: bytes) -> tuple[float, str] | None:
    """``(deleted at, original path)`` from a Recycle Bin ``$I`` file (version 1: Vista to 8.1; 2: Windows 10+)."""
    if len(data) < 24:
        return None
    version, _size, filetime = struct.unpack_from("<qqq", data, 0)
    if version == 2 and len(data) >= 28:
        n = struct.unpack_from("<i", data, 24)[0]
        raw = data[28:28 + 2 * max(0, n)]
    elif version == 1:
        raw = data[24:24 + 520]
    else:
        return None
    name = raw.decode("utf-16-le", "ignore").split("\0", 1)[0]
    if not name:
        return None
    return filetime / 10_000_000 - 11_644_473_600, name


def _bin_folders(anchor: str) -> list[Path]:
    root = Path(anchor) / "$Recycle.Bin"
    try:
        return [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        return []


def restore_windows(paths: list[Path], since: float, until: float | None = None) -> list[Path]:
    """Put items Voxling sent to the Recycle Bin back where they were.

    Each item's ``$I`` file (in the user's own ``$Recycle.Bin`` folder on that drive) names where it came from
    and when it was deleted; the one for that path deleted between ``since`` and ``until`` (when Voxling sent it
    there; the first such, as a later one may be from the undo itself) is moved back with its ``$R`` data and the ``$I`` file is removed, as Explorer's
    Restore does. Nothing is overwritten."""
    from .files import Refused

    restored: list[Path] = []
    for path in paths:
        want = os.path.normcase(os.path.normpath(str(path)))
        best: tuple[float, Path] | None = None
        for folder in _bin_folders(path.anchor):
            try:
                infos = list(folder.glob("$I*"))
            except OSError:
                continue  # another user's folder
            for info in infos:
                try:
                    with open(info, "rb") as f:
                        parsed = _parse_info(f.read(2048))
                except OSError:
                    continue
                if parsed is None or os.path.normcase(os.path.normpath(parsed[1])) != want:
                    continue
                if not _in_window(parsed[0], since, until):
                    continue
                if best is None or parsed[0] < best[0]:  # the first: a later one may be the undo's own
                    best = (parsed[0], info)
        if best is None:
            raise Refused(fmt('"{name}" is no longer in the Recycle Bin.', name=path.name))
        info = best[1]
        data = info.with_name("$R" + info.name[2:])
        if os.path.lexists(path):
            raise Refused(fmt('Something called "{name}" is already where it was, so Voxling did not put it back.',
                              name=path.name))
        path.parent.mkdir(parents=True, exist_ok=True)
        os.rename(data, path)
        try:
            info.unlink()
        except OSError:
            pass
        restored.append(path)
    return restored


def _in_window(deleted: float, since: float, until: float | None) -> bool:
    """Deleted while Voxling's step ran (a second's slack each side: clocks round)."""
    return deleted >= since - 1 and (until is None or deleted <= until + 1)


RESTORER: Callable[..., list[Path]] = restore_windows  # tests replace it (never the real bin)


# --------------------------------------------------------------------------- registering the undo skills


def _add(name: str, describe: Callable[[dict[str, Any]], str], params: dict[str, Any],
         fn: Callable[[dict[str, Any], SkillContext], SkillResult],
         risk: Callable[[dict[str, Any], SkillContext], Risk] | None = None, *, timeout_s: float | None = None) -> None:
    async def do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        from .files import Refused

        try:
            return await asyncio.to_thread(fn, args, ctx)
        except Refused as exc:
            return SkillResult(False, str(exc.message), error=exc.message)
        except OSError as exc:
            log.info("%s failed: %s", name, type(exc).__name__)
            msg = N_("Windows did not let Voxling put that back.")
            return SkillResult(False, msg, error=msg)
        except Exception:  # noqa: BLE001 - never a crash; the log has the kind
            log.exception("%s failed", name)
            msg = N_("Something went wrong while putting that back.")
            return SkillResult(False, msg, error=msg)

    skill = FunctionSkill(name, name, params, do, describe, risk, read_only=False)
    if timeout_s is not None:
        skill.timeout_s = timeout_s  # type: ignore[attr-defined]
    UNDO_SKILLS[name] = skill


def _obj(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": True}


_PATHS = {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 200}


def _names(args: dict[str, Any]) -> str:
    paths = [Path(str(p)).name for p in (args.get("paths") or [])]
    shown = ", ".join(f'"{p}"' for p in paths[:3])
    return shown + (f" and {len(paths) - 3} more" if len(paths) > 3 else "")


def _paths(args: dict[str, Any], ctx: SkillContext) -> list[Path]:
    return [ctx.resolve_path(str(p)) for p in (args.get("paths") or [])]


def _writable(args: dict[str, Any], ctx: SkillContext) -> Risk:
    """The same refusals as any file skill: system folders, Voxling's own data, unsafe paths."""
    from .files import _deny_write

    for p in _paths(args, ctx):
        denied = _deny_write(p, ctx)
        if denied:
            return denied
    return Risk.safe()


# ---- undo.restore_recycled


def _restore(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from .files import Refused

    paths = _paths(args, ctx)
    since = float(args.get("since") or 0)
    until = args.get("until")
    done = RESTORER(paths, since, float(until) if isinstance(until, (int, float)) else None)
    missing = [p for p in paths if not os.path.lexists(p)]
    if missing:
        raise Refused(fmt('"{name}" is not back where it was.', name=missing[0].name))
    n = len(done)
    return SkillResult(True, f"Put {n} item{'s' if n != 1 else ''} back from the Recycle Bin.",
                       {"items": n}, verified=True, seen=f"{n} item{'s' if n != 1 else ''} back in place")


_add("undo.restore_recycled", lambda a: f"Put {_names(a)} back from the Recycle Bin.",
     _obj({"paths": _PATHS, "since": {"type": "number"}, "until": {"type": "number"}}, ["paths", "since"]),
     _restore, _writable)


# ---- undo.recycle_created


def _recycle_risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    denied = _writable(args, ctx)
    if denied.level != "safe":
        return denied
    paths = _paths(args, ctx)
    reason = (fmt('This moves "{name}", which Voxling made, to the Recycle Bin.', name=paths[0].name) if len(paths) == 1
              else fmt_n("This moves {n} item Voxling made to the Recycle Bin.",
                         "This moves {n} items Voxling made to the Recycle Bin.", len(paths)))
    return Risk("confirm", reason, "delete")


def _recycle_created(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from .files import Refused, recycle

    paths = _paths(args, ctx)
    stamps = list(args.get("stamps") or [])
    present = []
    for i, p in enumerate(paths):
        if not os.path.lexists(p):
            continue  # already gone: nothing to undo there
        want = stamps[i] if i < len(stamps) else None
        if want is not None and list(stamp(p)) != list(want):
            raise Refused(fmt(CHANGED_SINCE, name=p.name))
        present.append(p)
    recycle(present)
    still = [p for p in present if os.path.lexists(p)]
    if still:
        raise Refused(fmt('"{name}" could not be moved to the Recycle Bin.', name=still[0].name))
    n = len(present)
    return SkillResult(True, f"Moved {n} item{'s' if n != 1 else ''} Voxling made to the Recycle Bin.",
                       {"items": n}, verified=True, seen=f"{n} item{'s' if n != 1 else ''} gone from where it was")


_add("undo.recycle_created", lambda a: f"Move {_names(a)}, which Voxling made, to the Recycle Bin.",
     _obj({"paths": _PATHS, "stamps": {"type": "array"}}, ["paths"]), _recycle_created, _recycle_risk)


# ---- undo.truncate


def _truncate(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from .files import Refused

    path = ctx.resolve_path(str(args.get("path") or ""))
    size = int(args.get("size") or 0)
    if not path.is_file():
        raise Refused(fmt('Could not find "{path}".', path=str(path)))
    if list(stamp(path)) != list(args.get("expect") or []):
        raise Refused(fmt(CHANGED_SINCE, name=path.name))
    os.truncate(path, size)
    now = path.stat().st_size
    return SkillResult(True, f'Removed the text Voxling added to "{path.name}".', {"path": str(path)},
                       verified=now == size, seen=f"{path.name} is {now} bytes again")


_add("undo.truncate", lambda a: f'Remove the text Voxling added to "{Path(str(a.get("path") or "")).name}".',
     _obj({"path": {"type": "string"}, "size": {"type": "integer"}, "expect": {"type": "array"}},
          ["path", "size", "expect"]),
     _truncate, lambda a, c: _writable({"paths": [a.get("path")]}, c))


# ---- undo.remove_folder


def _remove_folder(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from .files import Refused

    paths = _paths(args, ctx)
    removed = 0
    for i, p in enumerate(paths):
        if not p.is_dir():
            continue
        try:
            os.rmdir(p)  # only an empty folder: never anything put in it since
        except OSError:
            if i == 0:
                raise Refused(fmt('"{name}" has things in it now, so Voxling left it.', name=p.name)) from None
            break
        removed += 1
    gone = not paths[0].exists()
    return SkillResult(True, f"Removed {removed} empty folder{'s' if removed != 1 else ''} Voxling made.",
                       {"folders": removed}, verified=gone, seen="the folder is gone" if gone else "")


_add("undo.remove_folder", lambda a: f"Remove the empty folder {_names(a)} that Voxling made.",
     _obj({"paths": _PATHS}, ["paths"]), _remove_folder, _writable)


# ---- undo.desktop_icons


def _desktop_icons(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from .files import Refused

    state = DESKTOP_RESTORER(list(args.get("positions") or []), list(args.get("sort") or []))
    placed, total = int(state.get("placed") or 0), int(state.get("total") or 0)
    if total and not placed:
        raise Refused(N_("Windows did not move the desktop icons back."))
    ok = bool(state.get("in_place"))
    return SkillResult(True, f"Put {placed} of {total} desktop icons back where they were.",
                       {"placed": placed, "total": total}, verified=ok if total else True,
                       seen=f"{placed} desktop icons read back in their old places" if ok else "")


def _restore_desktop_windows(positions: list[Any], sort: list[Any]) -> dict[str, Any]:
    from ..win.desktop_view import DesktopViewError, restore_desktop
    from .files import Refused

    try:
        return restore_desktop(positions, sort)
    except DesktopViewError as exc:
        raise Refused(exc.message) from None


DESKTOP_RESTORER: Callable[[list[Any], list[Any]], dict[str, Any]] = _restore_desktop_windows  # tests replace it

_add("undo.desktop_icons", lambda a: N_("Put the desktop icons back where they were."),
     _obj({"positions": {"type": "array"}, "sort": {"type": "array"}}, ["positions"]), _desktop_icons)


# ---- undo.window


def _window(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from .apps import backend
    from .files import Refused

    b = backend()
    hwnd = int(args.get("hwnd") or 0)
    w = b.window_info(hwnd) if hwnd else None
    if w is None or (args.get("pid") and int(w.pid or 0) != int(args["pid"])) or (
            args.get("app") and (w.app or "").casefold() != str(args["app"]).casefold()):
        raise Refused(N_("That window is closed now, so there is nothing to put back."))
    placement = str(args.get("placement") or "normal")
    rect = tuple(int(v) for v in (args.get("rect") or ())[:4])
    if placement == "minimized":
        b.show(hwnd, "minimize")
    else:
        if len(rect) == 4 and placement == "normal":
            b.move(hwnd, rect)  # type: ignore[arg-type]
        elif placement == "maximized":
            if b.placement(hwnd) != "maximized":
                if len(rect) == 4:
                    b.move(hwnd, rect)  # type: ignore[arg-type]  # back on its display first
                b.show(hwnd, "maximize")
    if "topmost" in args and b.is_topmost(hwnd) != bool(args["topmost"]):
        b.set_topmost(hwnd, bool(args["topmost"]))
    now = b.placement(hwnd)
    ok = now == placement
    if ok and placement == "normal" and len(rect) == 4:
        got = b.frame_rect(hwnd)
        ok = all(abs(a - c) <= 2 for a, c in zip(got, rect))
    return SkillResult(True, f"Put {w.app or 'the window'} back as it was.", {"app": w.app}, verified=ok,
                       seen=f"the window reads {now}" if ok else "")


_add("undo.window", lambda a: fmt("Put {app} back where it was.", app=str(a.get("app") or "the window")),
     _obj({"hwnd": {"type": "integer"}, "rect": {"type": "array"}, "placement": {"type": "string"}},
          ["hwnd"]), _window)


# ---- undo.office_restore

OFFICE_RESTORE_REASON = N_(  # tr: asked before an undo puts back an Office document's earlier copy
    "This puts back the copy Voxling kept from before its change. Changes made to the document since then that "
    "are not saved would be lost. The version saved on disk goes to the Recycle Bin.")


def _office_risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    denied = _writable({"paths": [args.get("path")]}, ctx)
    if denied.level != "safe":
        return denied
    return Risk("confirm", OFFICE_RESTORE_REASON, "files", permission="overwrite")


async def _office_restore(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from .office import OfficeError, restore_snapshot

    try:
        path = ctx.resolve_path(str(args.get("path") or ""))
        snapshot = Path(str(args.get("snapshot") or ""))
        if not snapshot.is_file():
            msg = N_("The copy from before is gone, so Voxling cannot put the document back.")
            return SkillResult(False, msg, error=msg)
        data = await restore_snapshot(str(args.get("app") or ""), path, snapshot)
    except OfficeError as exc:
        return SkillResult(False, str(exc.message), error=exc.message)
    return SkillResult(True, f"Put {data.get('name') or path.name} back as it was before.", data,
                       verified=bool(data.get("open")), seen="the earlier copy is open again" if data.get("open") else "")


UNDO_SKILLS["undo.office_restore"] = FunctionSkill(
    "undo.office_restore", "Put an Office document back as it was.",
    _obj({"app": {"type": "string"}, "path": {"type": "string"}, "snapshot": {"type": "string"}},
         ["app", "path", "snapshot"]),
    _office_restore, lambda a: fmt('Put "{name}" back as it was before.', name=Path(str(a.get("path") or "")).name),
    _office_risk)
UNDO_SKILLS["undo.office_restore"].timeout_s = 120.0  # type: ignore[attr-defined]


def clean_snapshots(keep: set[str] | None = None, older_than_s: float = 0.0) -> None:
    """Delete Office snapshots no undo needs any more (``keep``: paths still needed)."""
    keep = {os.path.normcase(k) for k in (keep or set())}
    try:
        entries = list(undo_dir().iterdir())
    except OSError:
        return
    now = time.time()
    for p in entries:
        if os.path.normcase(str(p)) in keep:
            continue
        try:
            if older_than_s and now - p.stat().st_mtime < older_than_s:
                continue
            p.unlink()
        except OSError:
            pass
