"""After a test run that crashed: what macOS wrote down about it, as text for the log.

Python can only say which of its own lines was running. The report of macOS names the native calls (Qt, AppKit).
It holds addresses, library names and symbols of the program that crashed, and nothing of what it worked on.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

WAIT_S = 30.0  # macOS writes the report a moment after the crash


def told(text: str) -> str:
    _head, _, body = text.partition("\n")
    report = json.loads(body)
    images = [image.get("name", "?") for image in report.get("usedImages", [])]
    lines = [f"{report.get('procName')}: {report.get('exception', {}).get('type')} "
             f"{report.get('exception', {}).get('subtype', '')}"]
    for number, thread in enumerate(report.get("threads", [])):
        if thread.get("triggered"):
            lines.append(f"thread {number} {thread.get('name') or thread.get('queue') or ''}")
            for frame in thread.get("frames", [])[:45]:
                image = frame.get("imageIndex", -1)
                name = images[image] if 0 <= image < len(images) else "?"
                lines.append(f"  {name:32s} {frame.get('symbol', hex(frame.get('imageOffset', 0)))}")
    return "\n".join(lines)


def main() -> int:
    folder = Path.home() / "Library" / "Logs" / "DiagnosticReports"
    until = time.monotonic() + WAIT_S
    while not (found := sorted(folder.glob("[Pp]ython*.ips"), key=lambda p: p.stat().st_mtime)):
        if time.monotonic() > until:
            print(f"macOS wrote no crash report in {folder}")
            return 0
        time.sleep(1.0)
    time.sleep(2.0)  # it may still be writing
    try:
        print(told(found[-1].read_text(encoding="utf-8", errors="replace")))
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        print(f"the crash report could not be read ({type(exc).__name__})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
