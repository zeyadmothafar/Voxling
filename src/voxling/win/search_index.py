"""Ask the Windows Search index for files by name or extension (read-only).

``files.find`` asks here first: on a typical PC the index answers in 30–200 ms where walking the
user's folder can take the whole time limit (``docs/speed-audit.md``, Q1). The index is only a
shortcut, never a judge: every path it returns still goes through ``files.find``'s own rules, which
also check that the file is still there.

How: an OLE DB query to ``Search.CollatorDSO`` through ADO (``comtypes``, no new dependency), in a
worker thread with its own COM apartment. ``CommandTimeout`` makes the index give up after about a
second; the caller waits a little longer than that and then moves on. One query at a time: while an
earlier one is still running, the next caller gets "no answer" at once instead of queueing.

``query`` returns ``None`` whenever the index cannot answer (not Windows, the ``WSearch`` service
stopped or missing, an error, too slow, a name pattern the index cannot express); the caller then
searches the folders itself. Nothing is written, and nothing about the files is logged: only
counts and times.
"""
from __future__ import annotations

import logging
import math
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

log = logging.getLogger("voxling.win.search_index")

CONNECTION = "Provider=Search.CollatorDSO;Extended Properties='Application=Windows';"
TOP_MAX = 1000
_busy = threading.Lock()  # held by the worker while a query runs, even after its caller gave up


def _literal(text: str) -> str:
    """A string inside single quotes in Windows Search SQL."""
    return "'" + text.replace("'", "''") + "'"


def _like(pattern: str) -> str | None:
    """``files.find``'s name pattern as a LIKE pattern: ``*`` and ``?`` are wildcards, anything else
    is a part of the name. None when the index cannot say it (``[`` ranges, an empty pattern)."""
    pattern = (pattern or "").strip()
    if not pattern or "[" in pattern or "]" in pattern:
        return None
    wild = any(c in pattern for c in "*?")
    out = []
    for c in pattern:
        if c == "%":
            out.append("[%]")
        elif c == "_":
            out.append("[_]")
        elif wild and c == "*":
            out.append("%")
        elif wild and c == "?":
            out.append("_")
        else:
            out.append(c)
    body = "".join(out)
    return body if wild else "%" + body + "%"


def build_sql(root: str, *, name: str, extensions: list[str], since: float | None, top: int) -> str | None:
    """The query for files under ``root`` whose name matches ``name`` and/or whose extension is one of
    ``extensions``, newest first. None when there is nothing the index can be asked.

    No ``System.ItemType`` condition: on a real PC it made the index take 13–21 s. Folders and files
    are told apart afterwards, from the disk."""
    conditions = [f"SCOPE={_literal('file:' + root)}"]
    if name:
        like = _like(name)
        if like is None:
            return None
        conditions.append(f"System.FileName LIKE {_literal(like)}")
    exts = sorted({e.strip().lower().lstrip(".") for e in extensions} - {""})
    if exts:
        conditions.append("(" + " OR ".join(f"System.FileExtension = {_literal('.' + e)}" for e in exts) + ")")
    if len(conditions) == 1:
        return None
    if since is not None:
        # a day early (time zones, rounding): files.find checks the real date itself
        day = datetime.fromtimestamp(max(0.0, since), tz=timezone.utc).date() - timedelta(days=1)
        conditions.append(f"System.DateModified >= '{day.isoformat()} 00:00:00'")
    top = max(1, min(int(top), TOP_MAX))
    return (f"SELECT TOP {top} System.ItemPathDisplay FROM SYSTEMINDEX WHERE " + " AND ".join(conditions)
            + " ORDER BY System.DateModified DESC")


def _run(sql: str, timeout: float) -> list[str]:
    """Run ``sql`` against the index in this (worker) thread. Raises on any failure."""
    import comtypes
    import comtypes.client

    comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
    try:
        conn = comtypes.client.CreateObject("ADODB.Connection", dynamic=True)
        try:
            conn.CommandTimeout = max(1, math.ceil(timeout))
            conn.ConnectionTimeout = max(1, math.ceil(timeout))
            conn.Open(CONNECTION)
            rs = conn.Execute(sql)
            if isinstance(rs, tuple):
                rs = rs[0]
            try:
                if rs.EOF:
                    return []
                rows = rs.GetRows()
            finally:
                rs.Close()
                rs = None
        finally:
            try:
                conn.Close()
            except Exception:  # noqa: BLE001 - never opened
                pass
            conn = None
        column = rows[0] if rows else ()
        return [str(p) for p in column if p]
    finally:
        comtypes.CoUninitialize()


def query(root: str, *, name: str = "", extensions: list[str] | tuple[str, ...] = (), since: float | None = None,
          top: int = 200, timeout: float = 1.0) -> list[str] | None:
    """Paths under ``root`` the index knows that match, newest first; None when the index cannot answer."""
    if sys.platform != "win32":
        return None
    sql = build_sql(root, name=name, extensions=list(extensions), since=since, top=top)
    if sql is None:
        return None
    if not _busy.acquire(blocking=False):
        log.info("search index: an earlier query is still running; not asked")
        return None
    box: dict[str, object] = {}

    def work() -> None:
        try:
            box["rows"] = _run(sql, timeout)
        except Exception as exc:  # noqa: BLE001 - any failure means "no answer"
            box["error"] = type(exc).__name__
        finally:
            _busy.release()

    started = time.perf_counter()
    worker = threading.Thread(target=work, name="voxling-search-index", daemon=True)
    try:
        worker.start()
    except RuntimeError:
        _busy.release()
        return None
    worker.join(timeout + 0.5)  # CommandTimeout stops the index itself after about `timeout`
    took_ms = (time.perf_counter() - started) * 1000
    if worker.is_alive():
        log.info("search index: no answer within %.1f s", timeout)
        return None
    if "error" in box:
        log.info("search index: not available (%s) after %.0f ms", box["error"], took_ms)
        return None
    rows = box.get("rows")
    if not isinstance(rows, list):
        return None
    log.debug("search index: %d rows in %.0f ms", len(rows), took_ms)
    return rows
