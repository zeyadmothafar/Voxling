"""Run history: one JSONL file per task in %LOCALAPPDATA%\\Voxling\\runs.

Logs hold the request, the commands, their results and timings. Every text is
passed through ``core.redact.scrub`` before it is written, so keys, tokens,
card numbers and typed passwords never reach the disk. Screenshots are kept only
when ``settings.keep_screenshots`` is on: small JPEGs in a folder named like the
run (``<run>.jsonl`` -> ``<run>/``). Nothing here is uploaded anywhere.
"""
from __future__ import annotations

import io
import json
import shutil
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core.config import runs_dir
from ..core.redact import scrub

# How a run ended, as its "end" row says:
#   done         the job really completed (a Practice run: the rehearsal did). When it changed something, the
#                end row also says ``checked``: a read-back or a check of the screen confirmed it
#                (``brain.evidence``); "done" rows without it changed nothing, or predate the check
#   unconfirmed  Voxling did the steps and said it finished, but nothing could confirm that it worked
#   interrupted  the user stopped it (Esc, Stop, taking over, talking over a running action) or the
#                connection dropped
#   failed       an error ended it
#   gave_up      Voxling stopped trying: its reminders, checks or steps ran out
#   waiting      it stopped to ask the user something
END_STATES = ("done", "unconfirmed", "interrupted", "failed", "gave_up", "waiting")
# Older records: "stopped" meant interrupted; a run with no end row was cut off (Voxling closed or crashed).
_OLD_STATES = {"stopped": "interrupted"}

SHOT_EDGE = 640  # longest side of a kept screenshot
SHOT_QUALITY = 60
history_lock = threading.RLock()
history_generation = 0  # invalidate buffered live conversations on Clear history


def _clean(value: Any) -> Any:
    """``value`` with every string in it scrubbed of secrets."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def _guests_out(kind: str, data: dict[str, Any], own: tuple[str, ...] = ()) -> dict[str, Any]:
    """A row without the part before the @ of an address that a calendar step had to do with: a guest is someone else,
    and the history is a file on the disk (``core.guest_card.for_history``). The user's own request and lines stay as
    they said them, and so do the fields ``own`` names. The row as it is when that fails."""
    try:
        from ..core import guest_card

        return guest_card.for_history(data, kind, own)
    except Exception:  # noqa: BLE001 - history must never break a task
        return data


def _small_jpeg(jpeg: bytes) -> bytes | None:
    """A copy of a JPEG at most ``SHOT_EDGE`` pixels on its longest side; None if it cannot be read."""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(jpeg)) as im:
            im = im.convert("RGB")
            im.thumbnail((SHOT_EDGE, SHOT_EDGE))
            out = io.BytesIO()
            im.save(out, "JPEG", quality=SHOT_QUALITY)
            return out.getvalue()
    except Exception:
        return None


def shots_dir(run_path: Path) -> Path:
    """Where the screenshots of a run are kept (the folder may not exist)."""
    return Path(run_path).with_suffix("")


@dataclass
class RunSummary:
    id: str
    title: str
    state: str  # running, or one of END_STATES
    mode: str
    provider: str
    started: float  # epoch seconds
    duration_s: float
    steps: int
    summary: str
    input_tokens: int
    output_tokens: int
    path: Path
    checked: bool = False  # state "done" after a change that a read-back or a check confirmed


class RunLog:
    """Append-only writer for one task."""

    def __init__(self, title: str, mode: str, provider: str, enabled: bool = True, *, started: float | None = None):
        from ..core import private

        self.id = uuid.uuid4().hex[:8]
        # A private conversation writes nothing: no file, no folder, no screenshots.
        self.enabled = enabled and not private.active()
        self.started = time.time() if started is None else started
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.started))
        name = f"{stamp}-{self.id}.jsonl"
        self.path = (runs_dir() / name) if self.enabled else Path(name)
        self._closed = False
        self._shots = 0
        # A workflow's own run: the text of each step is the request the user wrote for it, so it is kept as it is.
        self._own_step = ("raw",) if provider == "workflow" else ()
        self.event("start", title=title, mode=mode, provider=provider, t=round(self.started, 3))

    def event(self, kind: str, **data: Any) -> None:
        if not self.enabled or self._closed:
            return
        from ..core import private

        if private.active():  # turned private while it ran: what it wrote goes, nothing more is written
            self._drop()
            return
        row = {"kind": kind, "t": round(time.time(), 3),
               **_guests_out(kind, _clean(data), self._own_step if kind == "step" else ())}
        try:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass  # history must never break a task

    def screenshot(self, jpeg: bytes) -> None:
        """Keep a small copy of a frame with this run. The caller checks the setting and password fields."""
        if not self.enabled or self._closed or not jpeg:
            return
        from ..core import private

        if private.active():
            self._drop()
            return
        small = _small_jpeg(jpeg)
        if small is None:
            return
        self._shots += 1
        name = f"{self._shots:03d}.jpg"
        try:
            folder = shots_dir(self.path)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(small)
        except OSError:
            return
        self.event("screenshot", file=f"{folder.name}/{name}")

    def _drop(self) -> None:
        self.enabled = False
        with history_lock:
            delete_run(self.path)

    def close(self, state: str, summary: str = "", input_tokens: int = 0, output_tokens: int = 0, *,
              checked: bool = False) -> None:
        """``checked``: the run changed something, and a read-back or a check confirmed it (``brain.evidence``)."""
        if self._closed:
            return
        extra = {"checked": True} if checked and state == "done" else {}
        self.event(
            "end",
            state=state,
            summary=summary,
            duration_s=round(time.time() - self.started, 2),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            **extra,
        )
        self._closed = True


def read_run(path: Path) -> list[dict]:
    rows: list[dict] = []
    try:
        with Path(path).open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue  # a torn last line after a crash
                if isinstance(row, dict):
                    rows.append(row)
    except OSError:
        pass
    return rows


def _summarise(path: Path) -> RunSummary | None:
    rows = read_run(path)
    if not rows or rows[0].get("kind") != "start":
        return None
    start = rows[0]
    end = next((r for r in reversed(rows) if r.get("kind") == "end"), None)
    steps = sum(1 for r in rows if r.get("kind") == "step")
    return RunSummary(
        id=path.stem.rsplit("-", 1)[-1],
        title=str(start.get("title", "")),
        state=_state(end),
        mode=str(start.get("mode", "")),
        provider=str(start.get("provider", "")),
        started=float(start.get("t", 0.0)),
        duration_s=float(end.get("duration_s", 0.0)) if end else 0.0,
        steps=steps,
        summary=str(end.get("summary", "")) if end else "",
        input_tokens=int(end.get("input_tokens", 0)) if end else 0,
        output_tokens=int(end.get("output_tokens", 0)) if end else 0,
        path=path,
        checked=bool(end and end.get("checked") is True and _state(end) == "done"),
    )


def _state(end: dict | None) -> str:
    """The end state of a run, records written before END_STATES included."""
    if end is None:
        return "interrupted"
    state = str(end.get("state") or "done")  # the oldest conversation records said nothing: they were "done"
    return _OLD_STATES.get(state, state)


def list_runs(limit: int = 200) -> list[RunSummary]:
    """Newest first."""
    out: list[RunSummary] = []
    for p in sorted(runs_dir().glob("*.jsonl"), reverse=True):
        s = _summarise(p)
        if s is not None:
            out.append(s)
        if len(out) >= limit:
            break
    return out


def delete_run(path: Path) -> None:
    """Delete a run and the screenshots kept with it."""
    try:
        Path(path).unlink()
    except OSError:
        pass
    shutil.rmtree(shots_dir(path), ignore_errors=True)


def clear_runs() -> int:
    global history_generation
    with history_lock:
        history_generation += 1
        return _clear_runs()


def _clear_runs() -> int:
    n = 0
    for p in runs_dir().glob("*.jsonl"):
        try:
            p.unlink()
            n += 1
        except OSError:
            pass
    for d in runs_dir().iterdir():
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)  # screenshot folders, including any left by a crash
    return n
