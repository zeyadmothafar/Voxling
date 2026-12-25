"""A new Teams event against a real browser's accessibility tree, out of sight, with the time each way takes.

Opt-in (it starts browsers): set ``VOXLING_REAL_BROWSER_TESTS=1``. Each installed Chromium browser starts with a
throwaway profile on a hidden desktop (``voxling.bench.desktop``), showing ``tests/fixtures/teams_event.html``: a
stand-in for Teams with its calendar and the form of a new event. The Teams app is the same engine in a window
(WebView2), so the page stands in for the app as well: its "msteams:" link is written into the page's Link box. Nothing of
the user's Teams, browser profile or calendar is touched, and only the processes the test started are stopped. The inner
run is this file run as a script on that desktop.

What it can't tell: how the real Teams names its controls today, and how long the real Teams takes (see the fix log).
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from tests.test_browser_tabs_real import ENABLED, HIDDEN_DESKTOP_FLAGS, _browsers

PAGE = Path(__file__).parent / "fixtures" / "teams_event.html"
TITLE = "dummy event"
APP_S, WEB_S, TOTAL_S = 12.0, 15.0, 25.0  # the limits: the app, a browser, and the most anything may take
SHOW_S = 6.0  # "show me that day"
CHECK_S = 8.0  # "is it there?"
# name: (where, the page's query, what is asked, the state it must end in, the limit in seconds)
CASES = {
    # the Teams app, on its calendar, the event in the week after: the usual case
    "app": ("app", "&formdelay=900&savedelay=2500", {}, "saved", APP_S),
    # 24 Dec 2026: Teams on another view, back on it when the form closes; the Calendar button works
    "app_from_chat": ("app", "&open=chat&after=chat&formdelay=900&savedelay=1500", {}, "saved", APP_S),
    # ... and the Calendar button that does nothing: one look, the reason, no second try
    "app_dead_calendar": ("app", "&open=chat&after=chat&deadcal=1&formdelay=900", {}, "unseen", APP_S),
    # the second check against the real Teams, the same day: its Calendar button takes the press of UI Automation and
    # does nothing, and only a click would open the view. Voxling sends none (the third review, 25 Dec 2026): the event
    # is saved and not seen, and the answer says that the view could not be opened without clicking
    "app_click_calendar": ("app", "&open=chat&after=chat&deadcal=press&formdelay=900&savedelay=1500", {}, "unseen", APP_S),
    # Teams in a browser tab that is open: no new tab, the calendar's own form
    "tab": ("tab", "&savedelay=1500", {}, "saved", WEB_S),
    "tab_from_chat": ("tab", "&open=chat&savedelay=1500", {}, "saved", WEB_S),
    # ... in a tab: its calendar can not be opened without a click, so the form comes by the link in a tab of its own,
    # and the event is saved and not seen
    "tab_click_calendar": ("tab", "&open=chat&deadcal=press&savedelay=1500", {}, "unseen", WEB_S),
    # no Teams tab: the web app's own address of the link
    "link": ("link", "&formdelay=1500&savedelay=1500", {}, "saved", WEB_S),
    # ... and Teams' launcher page, left through its own button
    "launcher": ("link", "&launcher=1&formdelay=1500&savedelay=1500", {}, "saved", WEB_S),
    # the calendar's button is one Voxling does not know: the link, in a tab of its own
    "tab_no_button": ("tab", "&new=0&savedelay=1500", {}, "saved", TOTAL_S),
    # "open the calendar for that day, I want to see it": the week after, from the calendar and from another view
    "show": ("show", "", {}, "shown", SHOW_S),
    "show_from_chat": ("show", "&open=chat", {}, "shown", SHOW_S),
    # ... and with a Calendar button and a next button that only a click would work on: pressed once, for nothing, and
    # nothing is clicked. "Not shown", and why
    "show_by_clicks": ("show", "&open=chat&deadcal=press&deadnav=press", {}, "not shown", SHOW_S + 2.0),
    # the third check against the real Teams: the saved event shows on its week only once the week was left and come
    # back to. One look, a turn away and back in it, and the event is confirmed
    "app_late": ("app", "&formdelay=900&savedelay=300&shows=2", {}, "saved", APP_S + 3.0),
    # "is it there?" of an event that is not, with a "+1 more" over the hours of its day: it is proven to be above the
    # hours that were read, where an event that has a time is not, so the answer is "not there" (DAY: the day asked
    # about). One in the bar at the side is only drawn elsewhere, which proves nothing: "not known"
    "check_more_above": ("check", "&more=above&moreday=DAY", {}, "absent", CHECK_S),
    "check_more_side": ("check", "&more=side", {}, "unknown", CHECK_S),
    # two events of that day at that time, of which the week shows one and "+1 more": found in the Day view, which the
    # list of views opens; and "not there" only once the Day view was read
    "check_folded": ("check", "&fold=1&views=list&event=Review%7CDAY%7C19:00%7C20:00&event=dummy%20event%7CDAY%7C19:00%7C20:00",
                     {}, "found", CHECK_S),
    "check_folded_absent": ("check", "&fold=1&views=buttons&event=Review%7CDAY%7C19:00%7C20:00&event=Standup%7CDAY%7C19:00%7C20:00",
                            {}, "absent", CHECK_S + 3.0),
    # a new event behind another one of that time (what an earlier check left): confirmed in the Day view
    "app_behind_another": ("app", "&formdelay=900&savedelay=300&fold=1&views=list&event=Review%7CDAY%7C19:00%7C20:00", {},
                           "saved", APP_S),
    # the review of 2d63725: a card lies over the Calendar button, which only a click opens. The card says that it is a
    # dialog: nothing is pressed behind it, the card gets nothing, and the answer says why
    "show_covered": ("show", "&open=chat&deadcal=press&cover=1", {}, "not shown", SHOW_S + 2.0),
    # the second review: a layer that UI Automation does not list lies over the bar. Asked what is at the button, the
    # browser says "the button" at first: the page's own answer is what holds the click
    "show_under_a_layer": ("show", "&open=chat&deadcal=press&cover=layer", {}, "not shown", SHOW_S + 2.0),
    # ... and a Calendar button with the id the real Teams gives its own: its own action, and no click for it either
    "show_calendar_by_id": ("show", "&open=chat&deadcal=press&calid=1", {}, "not shown", SHOW_S),
}


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_a_new_teams_event_is_made_and_seen_in_time(tmp_path, key, exe):
    from voxling.bench.desktop import HiddenDesktop

    out = tmp_path / "result.json"
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root), str(root / "src")]),
           "VOXLING_HOME": str(tmp_path / "home"), "QT_QPA_PLATFORM": "offscreen"}
    with HiddenDesktop(f"VoxlingTeamsEvent{os.getpid()}") as desk:
        code = desk.run([sys.executable, __file__, str(out), key, exe], env=env, timeout_s=280)
    result = json.loads(out.read_text(encoding="utf-8"))
    print(f"\n[{key}] " + json.dumps({k: (v.get("state"), v.get("s"), v.get("looks")) for k, v in result.items()
                                      if isinstance(v, dict)}))
    if os.environ.get("VOXLING_TEAMS_TIMES"):  # for the report: where the seconds went
        Path(os.environ["VOXLING_TEAMS_TIMES"]).write_text(json.dumps({key: result}, indent=1), encoding="utf-8")
    assert code == 0, result
    for name, (_where, _query, _ask, want, limit) in _cases().items():
        got = result[name]
        assert got["state"] == want, (name, got)
        assert got["s"] <= limit, (name, got)
        assert got["looks"] <= 2, (name, got)  # never the same look again and again
        if name == "app_late":  # the page itself says that the week was left and come back to, once
            assert got["looks"] == 1 and got["saved"].split("|")[-1].count("prev") == 1, (name, got)
        if "folded" in name or "behind" in name:
            assert "day view" in got["saved"], (name, got)
        if want == "saved":
            assert got["verified"] is True and got["saved"].count(TITLE) == 1 and got["when"] in got["saved"], (name, got)
        if want == "shown":  # the page itself says that its week was moved on, and nothing was made
            assert got["verified"] is True and "next" in got["saved"] and TITLE not in got["saved"], (name, got)
        if name.startswith("tab") and name not in ("tab_no_button", "tab_click_calendar"):
            assert got["new_windows"] == 0, (name, got)  # made in the tab that was open
        if name == "tab_click_calendar":  # the tab's calendar could not be opened without clicking: the link, in a tab of its own
            assert got["new_windows"] == 1 and got["saved"].count(TITLE) == 1, (name, got)


def _cases() -> dict:
    """The cases to run: all of them, or the ones named in ``VOXLING_TEAMS_CASES`` (comma-separated)."""
    only = [n for n in os.environ.get("VOXLING_TEAMS_CASES", "").split(",") if n]
    return {n: c for n, c in CASES.items() if not only or n in only}


def _inner(out: Path, key: str, exe: str) -> int:
    import logging

    from voxling.bench.desktop import on_hidden_desktop
    from voxling.core.config import Settings
    from voxling.skills import browsers, events, office
    from voxling.skills import calendar_change as ch
    from voxling.skills import calendar_check as cc
    from voxling.skills import event_form as ef
    from voxling.skills.base import load_all
    from voxling.skills.runner import DraftTracker, SkillRunner

    report: dict = {}
    code = 2
    tmp = Path(tempfile.mkdtemp(prefix="voxling-teamsevent-"))
    private = "--inprivate" if key == "msedge" else "--incognito"
    base = [exe, f"--user-data-dir={tmp / 'profile'}", "--no-first-run", "--no-default-browser-check", "--disable-sync",
            "--window-size=1200,800", "--window-position=0,0", *HIDDEN_DESKTOP_FLAGS, private]
    started: list[subprocess.Popen] = []
    lines: list[str] = []
    stamps: list[float] = []

    class Tap(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(record.getMessage())
            stamps.append(time.perf_counter())

    try:
        if not on_hidden_desktop():
            report["error"] = "not on the hidden desktop"
            return code
        load_all()
        logging.getLogger("voxling").addHandler(Tap(logging.INFO))
        logging.getLogger("voxling").setLevel(logging.INFO)
        today = date.today()
        day = today + timedelta(days=(4 - today.weekday()) % 7 + 7)  # the Friday of the week after this one
        when = f"{day:%Y-%m-%d} 19:00"
        office.OUTLOOK_DESKTOP = lambda: False
        events.TEAMS_APPS = lambda: events.TeamsApps(new_progid="AppX" + "a" * 32)
        ef.WEB_PAGES = (PAGE.as_uri(),)
        browsers.INSTALLED = lambda: [browsers.Browser(key, key, exe)]
        browsers.DEFAULT = lambda: key
        listed, teams_windows, reader = browsers.WINDOWS, events._teams_windows, cc.READER()
        spent: dict[str, list] = {}  # what the hands did: how often, and for how long

        def timed(name: str) -> None:
            real = getattr(ch.Hands, name)

            def wrapped(self, *a, **k):
                at = time.perf_counter()
                try:
                    return real(self, *a, **k)
                finally:
                    used = spent.setdefault(name, [0, 0.0])
                    used[0], used[1] = used[0] + 1, round(used[1] + time.perf_counter() - at, 2)

            setattr(ch.Hands, name, wrapped)

        for method in ("fields", "fill", "leave", "press", "page", "front"):
            timed(method)

        def window_of(known: set[int], named: str, seconds: float = 20.0):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                found = next((w for w in listed() if w.hwnd not in known and named in w.title), None)
                if found is not None:
                    return found
                time.sleep(0.2)
            return None

        for name, (where, query, ask, _want, _limit) in _cases().items():
            cc._WORKED.clear()  # each case is a Voxling that has not opened this calendar before: the press comes first
            known = {w.hwnd for w in listed()}
            head = PAGE.as_uri() + f"?today={today.isoformat()}" + query.replace("DAY", day.isoformat()) + "&event=" + quote(
                f"Budget|{today.isoformat()}|09:00|10:00")
            opened: list[str] = []
            window = None
            if where == "link":
                started.append(subprocess.Popen([*base, "--app=about:blank"]))  # a browser that shows another page
                other = window_of(known, "")
                known = {w.hwnd for w in listed()}
                events.FRONT = lambda w=other: w
                events.TEAMS_WEB = head + "#/l/meeting/new?"
            else:
                started.append(subprocess.Popen([*base, "--app=" + head]))
                window = window_of(known, "Teams")
                end = time.monotonic() + 20
                while time.monotonic() < end and not any(i.name == "Calendar" for i in reader.page(window.hwnd).items):
                    time.sleep(0.2)  # the page's tree is made when it is first asked for
                events.TEAMS_WEB = head.replace("&new=0", "") + "#/l/meeting/new?"
            if where == "app":
                teams = SimpleNamespace(hwnd=window.hwnd, app="ms-teams", title=window.title, own=False)
                events._teams_windows = lambda t=teams: [t]
                events.FRONT = lambda t=teams: t

                def send(uri, _progid, hwnd=window.hwnd):
                    hands = ch.Hands()
                    try:
                        box = next(e for e in hands.fields(hwnd) if e.role == "field" and e.name == "Link")
                        hands.fill(box, uri)
                    finally:
                        hands.close()
                    return True, ""

                events.OPEN_IN_TEAMS = send
            else:
                events._teams_windows = teams_windows
                if window is not None:
                    events.FRONT = lambda w=window: w

            def launch(_browser, url, opened=opened):
                opened.append(url)
                started.append(subprocess.Popen([*base, "--app=" + url]))
                return True, "Opened"

            browsers.LAUNCH = launch
            before = {w.hwnd for w in listed()}
            del lines[:], stamps[:]
            spent.clear()
            runner = SkillRunner(Settings())
            runner.drafts = DraftTracker("open the calendar for that day, I want to see it" if where == "show" else
                                         "create an event called dummy event on my Teams calendar"
                                         + ("" if where == "app" else " in the browser"))
            t = time.perf_counter()

            async def confirm(_request):
                return True

            if where == "show":
                got = asyncio.run(runner.call(cc.NAME, {"when": day.isoformat()}, mode="background", confirm=confirm))
            elif where == "check":
                runner.drafts = DraftTracker("is the dummy event on my Teams calendar in the browser?")
                got = asyncio.run(runner.call(cc.NAME, {"title": TITLE, "when": when, "app": "teams_web"}, mode="background",
                                              confirm=confirm))
            else:
                got = asyncio.run(runner.call(events.NAME, {"title": TITLE, "when": when, "action": "make",
                                                            "app": "teams" if where == "app" else "teams_web", **ask},
                                              mode="background", confirm=confirm))
            took = round(time.perf_counter() - t, 2)
            saved, pages = "", [w for w in listed() if "Teams" in w.title or "Join" in w.title]
            for _ in range(20):
                notes = [i.name for w in pages for i in reader.page(w.hwnd).items if i.name.startswith("saved ")]
                saved = next((n for n in notes if TITLE in n), notes[0] if notes else "")
                if TITLE in saved or (where in ("show", "check") and saved):
                    break
                time.sleep(0.2)
            state = next((line.rsplit(": ", 1)[1].split(",")[0] for line in reversed(lines)
                          if "Teams save:" in line or "Teams in a browser" in line), "")
            if where == "show":
                state = "shown" if (got.get("data") or {}).get("shown") else "not shown"
            if where == "check":
                state = {True: "found", False: "absent"}.get((got.get("data") or {}).get("found"), "unknown")
            if name == "show_covered":  # a dialog lies over the bar: nothing is pressed behind it, and no click goes anywhere
                assert saved.split("| pressed")[-1].strip() == "" and "by click" not in saved, (name, saved)
                assert "the card" not in saved and "a dialog is open" in got["summary"], (name, saved, got["summary"])
            elif name == "show_under_a_layer":  # its own action once, for nothing; no click, and the layer gets nothing
                assert saved.split("| pressed ")[-1].split(",").count("calendar") == 1 and "by click" not in saved, (name, saved)
                assert "the card" not in saved and "without clicking" in got["summary"], (name, saved, got["summary"])
            elif name.endswith("_by_id") or "click" in name or "dead" in name:
                # a Calendar button that its own action does nothing on: pressed once in a look, and never clicked
                assert "by click" not in saved and "calendar,calendar" not in saved, (name, saved)
                if where != "tab":
                    assert "without clicking" in got["summary"], (name, got["summary"])
            assert "by click" not in saved, (name, saved)  # the page itself says so: nothing was clicked, in any case
            assert not cc.POSTED, (name, dict(cc.POSTED))  # ... and no mouse message was posted
            report[name] = {"state": state, "verified": got.get("verified"), "s": took, "saved": saved,
                            "when": f"{day.isoformat()} 7:00 PM-8:00 PM",
                            "looks": sum(line.startswith("calendar look:") for line in lines),
                            "hands": {k: list(v) for k, v in spent.items()},
                            "new_windows": len({w.hwnd for w in listed()} - before), "opened": len(opened),
                            "steps": [f"{at - t:5.1f} s  {line[:460]}" for at, line in zip(stamps, lines)
                                      if line.startswith(("calendar look:", "after Save", "before the form", "the form reads",
                                                          "teams in the browser", "office.calendar_event"))],
                            "summary": got["summary"][:420]}
            for p in started:
                p.kill()
            end = time.monotonic() + 5
            while time.monotonic() < end and any(w.hwnd in {x.hwnd for x in pages} for w in listed()):
                time.sleep(0.2)  # the windows of this case are gone before the next one starts
        reader.close()
        code = 0
    except Exception as exc:  # noqa: BLE001 - told to the outer test
        import traceback

        report["error"] = traceback.format_exc()[-1800:] or repr(exc)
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
    sys.exit(_inner(Path(sys.argv[1]), sys.argv[2], sys.argv[3]))
