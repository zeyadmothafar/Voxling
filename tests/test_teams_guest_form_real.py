"""The attendees box of the new Teams' event form in a real browser's accessibility tree, out of sight.

The real page (25 Dec 2026) lists no attendees field: a group called "Invite required attendees", its day and times on one
button, and no Send before a change. ``fixtures/teams_event_form.html`` is made like that. The skill's own steps run on it
with the real hands: type an address, make it a guest, find Send (never pressed), take the guest out, shut the form. Opt-in like
every test that starts a real browser (``VOXLING_REAL_BROWSER_TESTS=1``): a throwaway profile on a hidden desktop. The user's
Teams and browser are not touched.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import pytest

from tests.test_browser_tabs_real import ENABLED, HIDDEN_DESKTOP_FLAGS, _browsers

PAGE = Path(__file__).parent / "fixtures" / "teams_event_form.html"
SAM, OLD = "sam@example.com", "old@example.com"
CASES = {"self": "box=self", "inner": "box=inner", "enter": "box=self&lists=0", "with a guest": f"box=self&guest={OLD}"}


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_a_guest_goes_in_and_out_of_a_box_the_page_made_itself(tmp_path, key, exe):
    from voxling.bench.desktop import HiddenDesktop

    out = tmp_path / "result.json"
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root), str(root / "src")]), "VOXLING_HOME": str(tmp_path / "home")}
    with HiddenDesktop(f"VoxlingGuestForm{os.getpid()}") as desk:
        code = desk.run([sys.executable, __file__, str(out), exe], env=env, timeout_s=300)
    result = json.loads(out.read_text(encoding="utf-8"))
    print(f"\n[{key}] {json.dumps(result, indent=1)}")
    assert code == 0, result
    for name in CASES:
        got, others = result[name], [OLD] if name == "with a guest" else []
        assert got["form"] == ["right", "2027-01-08", "19:00"], (name, got)
        assert got["added"] is True and got["people"] == sorted([*others, SAM]) and got["left in the box"] == "", (name, got)
        assert got["sends"] == 2 and "Invoke" in got["its actions"] and "ExpandCollapse" not in got["its actions"], (name, got)
        assert got["button"] == "Send" and got["before"] == others and "SENT" not in got["title"], (name, got)
        # With somebody else in the box and no Remove it is never emptied: the form is left without saving instead.
        assert got["taken out"] is (not others) and got["people after"] == ([OLD, SAM] if others else []), (name, got)
    lost = result["thrown away"]
    assert "19:00" in lost.get("stuck", "") and lost["ways"] == [True, False] and "SENT" not in lost["title"], lost
    for name, (_query, _start, _length, others) in MOVES.items():
        got = result[name]
        if name == "thrown away":
            continue
        assert got.get("state") == "ready" and got["reads"] is True and got["button"] == ("Send" if others else "Save"), (name, got)
        assert got["ways"] == ([False] if name == "beside" else [True]), (name, got)
        assert got["others"] is others and "SENT" not in got["title"] and got["left"] == "", (name, got)


# The day and the times on their one button, opened, changed in its fields and read back; Save shows and is not pressed.
# ``keeps``: what makes the dialog keep them, which is the way the skill is told to use.
MOVES = {"move": ("box=self&keeps=enter", datetime(2027, 1, 8, 20, 0), 0, False),
         "another day": ("box=self&keeps=enter&day=tab", datetime(2027, 1, 11, 15, 0), 60, False),
         "over midnight": ("box=self&keeps=enter", datetime(2027, 1, 8, 23, 45), 0, False),
         "by tab": ("box=self&keeps=tab", datetime(2027, 1, 8, 20, 10), 60, False),
         "from the list": ("box=self&keeps=list", datetime(2027, 1, 8, 20, 0), 60, False),
         "thrown away": ("box=self", datetime(2027, 1, 8, 20, 0), 0, False),
         "keys": ("box=self&heard=keys&keeps=enter&day=enter", datetime(2027, 1, 9, 9, 0), 45, False),
         "beside": ("box=self&beside=1", datetime(2027, 1, 11, 15, 0), 60, False),
         "next day": ("box=self&keeps=enter&day=list", datetime(2027, 1, 9, 15, 30), 45, False),
         "with others": (f"box=self&keeps=enter&guest={OLD}", datetime(2027, 1, 8, 20, 0), 0, True)}


def _moved(hands, hwnd, query, start, length) -> dict:
    """The skill's own steps in the form, from the button to the Save that it would press."""
    from voxling.skills import teams_guests as tg
    from voxling.skills import teams_move as tm

    event = tm.Move(hands, hwnd, {"title": "dummy event", "day": "2027-01-08", "at": "19:00", "minutes": 30, "new_minutes": length,
                                  "new_title": "dummy event"}, False, None, seconds=60.0)  # (the focus takes 2 s for each field on a hidden desktop)
    event.form_before, got = set(), {}
    tg.ch.DAY_WAYS = (query.partition("day=")[2] or "tab",)
    tg.ch.WAYS = (query.partition("keeps=")[2].partition("&")[0] + "+escape",)
    try:
        fields = tg.ch._form_fields(event.unfold())
        t, put, got["ways"] = time.monotonic(), event._put, []
        event._put = lambda want, at, keys, way="+escape", day="": got["ways"].append(keys) or put(want, at, keys, way, day)
        event.put_in(fields, start, "dummy event")
        got["reads"], got["seen"] = event.reads_right(start, "dummy event")
        got["seconds"] = round(time.monotonic() - t, 2)
        event.filled = lambda *_a: (tg.ch.Facts(), [])
        got["state"] = event.refill(start, "dummy event")
        button = event.button(event.read())
        got["button"], got["others"] = getattr(button, "name", ""), event.form.others
        event.end = time.monotonic() + 5
        close = next(i for i in event.read() if i.name == "Close" and i.role == "button" and i.screen_rect[1] > 45)
        hands.press(close)
        got["left"] = "" if event.until(lambda now: any(i.name == "closed" for i in now), 3.0) else "still open"
    except tg.ch.Stuck as exc:
        got["stuck"] = str(exc)
    return got


def _inner(out: Path, exe: str) -> int:
    from voxling.bench.desktop import on_hidden_desktop
    from voxling.skills import browsers, event_form
    from voxling.skills import teams_guests as tg

    report: dict = {}
    tmp = Path(tempfile.mkdtemp(prefix="voxling-guestform-"))
    started: list[subprocess.Popen] = []
    code = 2
    try:
        if not on_hidden_desktop():
            report["error"] = "not on the hidden desktop"
            return code
        hands, start = tg.Hands(), datetime(2027, 1, 8, 19, 0)
        for name, query in [*CASES.items(), *((n, m[0]) for n, m in MOVES.items())]:
            known = {w.hwnd for w in browsers.WINDOWS()}
            started.append(subprocess.Popen([exe, f"--user-data-dir={tmp / 'profile'}", "--no-first-run", "--no-default-browser-check",
                                             "--disable-sync", "--window-size=1000,800", "--window-position=0,0", *HIDDEN_DESKTOP_FLAGS,
                                             "--incognito", f"--app={PAGE.as_uri()}?{query}"]))
            window, end = None, time.monotonic() + 20
            while time.monotonic() < end:
                window = next((w for w in browsers.WINDOWS() if w.hwnd not in known and "Teams" in w.title), None)
                if window is not None and any(i.name == "Add title" for i in hands.page(window.hwnd).items):
                    break
                time.sleep(0.2)
            event = tg.Event(hands, window.hwnd, {"title": "dummy event", "day": "2027-01-08", "at": "19:00"}, False, None, seconds=25.0)
            got = report[name] = {}
            if name in MOVES:
                got.update(_moved(hands, window.hwnd, *MOVES[name][:3]))
                got["title"] = next((w.title for w in browsers.WINDOWS() if w.hwnd == window.hwnd), "")
                continue
            read = event_form.read(event.hands.fields(window.hwnd), start.date())
            got["form"] = ["right" if read.title_right("dummy event") else "", str(read.day), read.start]
            event.form_before = set()
            event.wake()
            got["before"] = list(event.pills)
            t = time.monotonic()
            try:
                got["added"] = event.add_guest(SAM)
                event.form.added = [SAM]
                send = event.until(event.button, tg.GUEST_S)
                got["button"], got["its actions"] = getattr(send, "name", ""), hands.patterns(send) if send is not None else []
                got["sends"] = sum(1 for i in event.read() if i.name == "Send")
                got["left in the box"], got["people"] = event.holds(event.box()), sorted(event.pills)
                got["taken out"] = event.take_out(SAM)
                event.box()
                got["people after"] = sorted(event.pills)
            except tg.ch.Stuck as exc:
                got["stuck"] = str(exc)
            got["seconds"] = round(time.monotonic() - t, 2)
            got["title"] = next((w.title for w in browsers.WINDOWS() if w.hwnd == window.hwnd), "")
        hands.close()
        code = 0
    except Exception as exc:  # noqa: BLE001 - told to the outer test
        import traceback

        report["error"] = traceback.format_exc()[-1500:] or repr(exc)
    finally:
        out.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        for p in started:
            p.kill()
        # the browser's own processes, known by this test's throwaway profile
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like '*"
                        + tmp.name + "*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
                        "-ErrorAction SilentlyContinue }"], capture_output=True, timeout=30)
    return code


if __name__ == "__main__":
    sys.exit(_inner(Path(sys.argv[1]), sys.argv[2]))
