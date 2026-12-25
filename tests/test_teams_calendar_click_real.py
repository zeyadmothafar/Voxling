"""The click that is sent to a window, against a real browser on a hidden desktop.

Opt-in (it starts browsers): set ``VOXLING_REAL_BROWSER_TESTS=1``. Each installed Chromium browser starts with a
throwaway profile on a hidden desktop (``voxling.bench.desktop``) and shows ``tests/fixtures/click_cover.html``: an
app's bar with a Calendar button, and something that lies over the button or comes over it again and again. These are
the cases of the second independent review (of a2f92d6), where the click landed on a layer outside the accessibility
tree 3 times of 3 on a busy page, and once on the Delete button of a dialog that had come up 20 to 60 ms before.

What must hold: with something over the button no click is made at all; with a dialog or a layer that comes and goes,
on an idle page and on a busy one, no click ever lands on it or on a control of it. What can still happen, and is
counted and printed: the button goes down on the Calendar button and comes up a few milliseconds after something came
over it. The page then sees a click on itself (on what both are in), never on the newcomer.

Nothing of the user's browser profile, mouse or screen is touched (the pointer is only moved in the eyes of that one
hidden window), and only the processes the test started are stopped. The inner run is this file run as a script on
that desktop.

What it can't tell: how the real Teams draws what it puts over its own bar.

Since the third review (25 Dec 2026) Voxling sends no click at all (``calendar_check.SENT_CLICKS`` is False): that
review found a layer hidden from the accessibility tree, in another element than the button, that got every click.
This test runs the code of the click as if it were let on again, so that what it does stays known.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from tests.test_browser_tabs_real import ENABLED, HIDDEN_DESKTOP_FLAGS, _browsers

PAGE = Path(__file__).parent / "fixtures" / "click_cover.html"
SECONDS = float(os.environ.get("VOXLING_CLICK_SECONDS", "10"))  # for each case of something that comes and goes
# Something that is over the button all the time: no click may be made. (the page's query, a busy page as well)
OVER = {"plain": "cover=plain", "hidden": "cover=hidden", "dialog": "cover=dialog", "menu": "cover=menu", "iframe": "cover=iframe"}
# Nothing over it, a layer that takes no clicks, or a tooltip over its middle that leaves its edge free: every click
# lands on the button.
FREE = {"none": "cover=none", "takes no clicks": "cover=penone", "tooltip over its middle": "cover=tooltip&at=0"}
# A page that is busy 300 of every 350 ms, with nothing over the button: a click may be held there (the page did not
# answer in time), and one that is made lands on the button.
SLOW = {"none, busy": "cover=none&load=300,50"}
BUSY = (0, 150, 400, 900)  # ms the page is busy each time the cover comes


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_a_click_never_lands_on_what_lies_or_comes_over_the_control(tmp_path, key, exe):
    from voxling.bench.desktop import HiddenDesktop

    out = tmp_path / "result.json"
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root), str(root / "src")]),
           "VOXLING_HOME": str(tmp_path / "home"), "QT_QPA_PLATFORM": "offscreen"}
    with HiddenDesktop(f"VoxlingClick{os.getpid()}") as desk:
        code = desk.run([sys.executable, __file__, str(out), key, exe], env=env, timeout_s=560)
    result = json.loads(out.read_text(encoding="utf-8"))
    if os.environ.get("VOXLING_CLICK_RESULT"):  # for the report
        Path(os.environ["VOXLING_CLICK_RESULT"]).write_text(json.dumps({key: result}, indent=1), encoding="utf-8")
    assert code == 0, result
    tries = sent = behind = 0
    for name, got in result.items():
        landed = got["landed"]
        on_cover = {k: v for k, v in landed.items() if k not in ("cal", "BODY", "HTML", "NAV", "MAIN")}
        assert not on_cover, (name, got)  # never the cover, a control of it, or anything in it
        if name.startswith("over "):
            assert got["sent"] == 0 and not landed, (name, got)  # no click at all
        elif name.startswith("free "):
            assert got["sent"] == got["tries"] and landed == {"cal": got["tries"]}, (name, got)
        elif name.startswith("slow "):
            assert got["sent"] >= 3 and landed == {"cal": got["sent"]}, (name, got)
        else:
            assert landed.get("cal", 0) + sum(v for k, v in landed.items() if k != "cal") == got["sent"], (name, got)
            tries, sent = tries + got["tries"], sent + got["sent"]
            behind += sum(v for k, v in landed.items() if k != "cal")
        assert got["longest_s"] <= 3.0, (name, got)  # a click that is held back is held back in time too
    print(f"\n[{key}] something that comes and goes: {tries} tries, {sent} clicks made, 0 on what came, "
          f"{behind} on the page behind both (down on the button, up after something came)")
    assert sent >= 20 and behind <= max(2, sent // 25), (tries, sent, behind)


def _inner(out: Path, key: str, exe: str) -> int:
    from voxling.bench.desktop import on_hidden_desktop
    from voxling.skills import browsers
    from voxling.skills import calendar_check as cc

    cc.SENT_CLICKS = True  # the code of the click, as if it were let on again (it is off: see the top of this file)
    report: dict = {}
    code = 2
    tmp = Path(tempfile.mkdtemp(prefix="voxling-click-"))
    private = "--inprivate" if key == "msedge" else "--incognito"
    base = [exe, f"--user-data-dir={tmp / 'profile'}", "--no-first-run", "--no-default-browser-check", "--disable-sync",
            "--window-size=1200,800", "--window-position=0,0", *HIDDEN_DESKTOP_FLAGS, private]
    started: list[subprocess.Popen] = []

    def stop() -> None:
        for p in started:
            p.kill()
        del started[:]
        # the browser's own processes, known by this test's throwaway profile
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like '*"
                        + tmp.name + "*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
                        "-ErrorAction SilentlyContinue }"], capture_output=True, timeout=30)

    try:
        if not on_hidden_desktop():
            report["error"] = "not on the hidden desktop"
            return code
        reader = cc.READER()

        def button(hwnd: int, seconds: float = 20.0):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                got = next((i for i in reader.page(hwnd).items if i.name == "Calendar" and i.role == "button"), None)
                if got is not None:
                    return got
                time.sleep(0.2)
            return None

        def landed(hwnd: int) -> dict:
            line = next((i.name for i in reader.page(hwnd).items if i.name.startswith("clicks ")), "clicks none")
            return {k: int(v) for k, v in (part.split("=") for part in line.split()[1:] if "=" in part)}

        def series(name: str, query: str, *, count: int = 0, seconds: float = 0.0) -> None:
            known = {w.hwnd for w in browsers.WINDOWS()}
            started.append(subprocess.Popen([*base, "--app=" + PAGE.as_uri() + "?" + query]))
            end = time.monotonic() + 25
            window = None
            while window is None and time.monotonic() < end:
                window = next((w for w in browsers.WINDOWS() if w.hwnd not in known and "click page" in w.title), None)
                time.sleep(0.2)
            item = button(window.hwnd) if window is not None else None
            if item is None:
                report[name] = {"error": "the page did not show", "tries": 0, "sent": 0, "landed": {}, "longest_s": 0.0}
                stop()
                return
            time.sleep(1.0)
            why: dict[str, int] = {}
            took: list[float] = []
            tries = sent = 0
            end = time.monotonic() + seconds
            while tries < count or time.monotonic() < end:
                tries += 1
                item = button(window.hwnd, 3.0) or item
                began = time.monotonic()
                ok = reader.click(window.hwnd, item)
                took.append(time.monotonic() - began)
                sent += bool(ok)
                kind = "sent" if ok else (reader.last_why or "?")
                why[kind] = why.get(kind, 0) + 1
                time.sleep(0.05)
            time.sleep(1.3)  # a click that is still on its way is counted too
            report[name] = {"tries": tries, "sent": sent, "by": why, "landed": landed(window.hwnd),
                            "longest_s": round(max(took), 2), "usual_s": round(sorted(took)[len(took) // 2], 2)}
            stop()
            end = time.monotonic() + 6
            while time.monotonic() < end and any(w.hwnd == window.hwnd for w in browsers.WINDOWS()):
                time.sleep(0.2)

        only = [n for n in os.environ.get("VOXLING_CLICK_CASES", "").split(",") if n]
        for name, query in FREE.items():
            if not only or "free" in only:
                series("free " + name, query, count=5)
        for name, query in SLOW.items():
            if not only or "slow" in only:
                series("slow " + name, query, count=6)
        for name, query in OVER.items():
            if not only or "over" in only:
                series("over " + name, query + "&at=0", count=3)
                if name in ("plain", "hidden", "dialog"):
                    series("over " + name + ", busy", query + "&at=0&load=300,50", count=3)
        for cover in ("dialog", "plain"):
            for busy in BUSY:
                if not only or "comes" in only:
                    series(f"comes {cover}, busy {busy}", f"cover={cover}&at=3000&period=2400&hold=1200&busy={busy}",
                           seconds=SECONDS)
        reader.close()
        code = 0
    except Exception as exc:  # noqa: BLE001 - told to the outer test
        import traceback

        report["error"] = {"error": traceback.format_exc()[-1800:] or repr(exc), "tries": 0, "sent": 0, "landed": {},
                           "longest_s": 0.0}
        code = 2
    finally:
        out.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        stop()
    return code


if __name__ == "__main__":
    sys.exit(_inner(Path(sys.argv[1]), sys.argv[2], sys.argv[3]))
