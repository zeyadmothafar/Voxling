"""Which of a button's own actions a real Chromium page takes, and where a posted key goes (25 Dec 2026).

The real Teams' Calendar button answered "ok" to the press of UI Automation and the window stayed as it was. What the
button is made of is not known. Here a page of the test's own draws its Calendar button seven ways, in the installed
Chromium browsers on a hidden desktop, and each way the look has is tried on each, in the look's own order; the page
says in its window's title what reached it.

* ``plain``, ``pressed`` (aria-pressed: Toggle, no Invoke), ``tab`` (SelectionItem), ``expand`` (ExpandCollapse):
  one of the button's own actions must reach the page, with no key and no click;
* ``wrapped``: a named box that takes nothing around the thing that does: what it wraps must be found and pressed;
* ``pointer``: a button that listens for the pointer going down, not for a click: the press of UI Automation makes
  that too (Chrome, 25 Dec 2026), so such a button is not what kept the real Teams' from opening;
* ``keys``: a button that takes the keyboard alone: with keys on, the focus is put on it and Space reaches it, and
  nothing else on the page gets anything;
* ``box``: the same with the focus in the page's text box first: it is put on the button, read back there, and only
  then the key goes; nothing comes into the text box;
* ``sticky``: a text box that takes the focus back at once: the reading says the focus is not on the button, no key
  is posted, and nothing comes into the text box.

Opt-in, as every test that starts a real browser: ``VOXLING_REAL_BROWSER_TESTS=1``. A page of its own, a throwaway
profile, nothing of the user's. No mouse message is posted in any of it.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from tests.test_browser_tabs_real import ENABLED, HIDDEN_DESKTOP_FLAGS, _browsers

FIXTURE = Path(__file__).parent / "fixtures" / "calendar_ways.html"
KINDS = ("plain", "pressed", "tab", "expand", "wrapped", "pointer", "keys", "box", "sticky")
OWN = ("press", "toggle", "select", "open")


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_each_way_to_press_a_button_in_a_real_page_and_where_a_key_goes(tmp_path, key, exe):
    from voxling.bench.desktop import HiddenDesktop

    out = tmp_path / "result.json"
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root), str(root / "src")]), "VOXLING_HOME": str(tmp_path / "home")}
    with HiddenDesktop(f"VoxlingWays{os.getpid()}") as desk:
        code = desk.run([sys.executable, __file__, str(out), key, exe], env=env, timeout_s=240)
    result = json.loads(out.read_text(encoding="utf-8"))
    print(f"\n[{key}] " + json.dumps(result))
    assert code == 0 and "error" not in result, result
    assert result["posted"] == {}, result["posted"]  # no mouse message, in any of it
    for kind in KINDS:
        got = result[kind]
        assert got["button"] is True, (kind, got)
        assert not any(word in got["got"] for word in ("TYPED", "CHAT", "FILES")), (kind, got)  # nothing else got anything
    for kind, way in (("plain", "press"), ("pressed", "toggle"), ("tab", "press"), ("expand", "open")):
        got = result[kind]
        assert got["got"] == ["click"] and got["by"] == way and got["keys"] == 0, (kind, got)  # one of its own actions
    # a button that stays pressed lists Toggle and no Invoke; the press answers "ok" for it and the page gets nothing:
    # what the real Teams' Calendar button did on 24 and 25 Dec 2026 ("calendar_press ok", the window as it was)
    assert "Invoke" not in result["pressed"]["patterns"] and "Toggle" in result["pressed"]["patterns"], result["pressed"]
    assert result["pressed"]["tried"][0] == ["press", "ok"], result["pressed"]
    assert result["wrapped"]["got"] == ["click"] and result["wrapped"]["by"].startswith("kin"), result["wrapped"]
    assert result["wrapped"]["kin"] >= 1
    # a button that stays pressed, and a tab, say whether they are on; a plain button says nothing
    assert result["pressed"]["state"] == "off" and result["tab"]["state"] == "off" and result["plain"]["state"] == "", result
    assert result["pointer"]["got"] == ["pointerdown"] and result["pointer"]["by"] == "press", result["pointer"]
    keys = result["keys"]
    assert keys["got"] == ["space"] and keys["by"] == "key" and keys["keys"] == 1, keys
    box = result["box"]  # the focus was in the text box: it is put on the button first, and only then the key goes
    assert box["got"] == ["space"] and box["by"] == "key" and box["keys"] == 1 and box["focused"] is True, box
    sticky = result["sticky"]  # the text box took the focus back: no key at all
    assert sticky["got"] == [] and sticky["keys"] == 0 and sticky["focused"] is False and sticky["key_held"] == "focus", sticky
    assert result["keys_posted"] == {"space": 2}, result


def _inner(out: Path, key: str, exe: str) -> int:
    from voxling.bench.desktop import on_hidden_desktop
    from voxling.skills import browsers
    from voxling.skills import calendar_check as cc

    report: dict = {}
    if not on_hidden_desktop():
        out.write_text(json.dumps({"error": "not on the hidden desktop"}), encoding="utf-8")
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="voxling-ways-"))
    page = tmp / "ways.html"
    shutil.copyfile(FIXTURE, page)
    profile = [f"--user-data-dir={tmp / 'profile'}", "--no-first-run", "--no-default-browser-check", "--disable-sync",
               "--window-size=1200,800", "--window-position=0,0", *HIDDEN_DESKTOP_FLAGS] + (["--inprivate"] if key == "msedge" else [])
    started: list = []
    reader = cc.READER()
    code = 0

    def window(title: str, seconds: float = 30.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            for w in browsers.WINDOWS():
                if (getattr(w, "title", "") or "").startswith(title):
                    return w
            time.sleep(0.2)
        return None

    def got(kind: str) -> list[str]:
        w = window(f"Voxling Ways {kind}", 2.0)
        text = (getattr(w, "title", "") or "") if w is not None else ""
        said = text.split(" GOT ", 1)[1].split(" - ")[0].split(" ")[0] if " GOT " in text else ""
        return [part for part in said.split(",") if part]

    try:
        for kind in KINDS:
            started.append(subprocess.Popen([exe, *profile, f"--app={page.as_uri()}?k={kind}"]))
            win = window(f"Voxling Ways {kind}")
            if win is None:
                report[kind] = {"error": "no window"}
                code = 1
                continue
            time.sleep(1.2)
            items = reader.page(win.hwnd).items
            button = next((i for i in items if i.name == "Calendar" and i.role in ("button", "tab")), None)
            one: dict = {"button": button is not None, "by": "", "keys": 0, "tried": []}
            report[kind] = one
            if button is None:
                one["got"] = got(kind)
                continue
            one["role"], one["patterns"], one["state"] = button.role, reader.patterns(button), reader.state(button)
            kin = [k for k in reader.kin(button) if not (k.role in ("button", "link") and k.name and k.name != button.name)]
            one["kin"], one["kin_patterns"] = len(kin), [reader.patterns(k) for k in kin]
            plans = [(way, button) for way in OWN] + [(f"kin{n} {way}", k) for n, k in enumerate(kin) for way in OWN]
            for way, target in plans:  # the look's own order: the button's own actions, then its wrappers'
                act = {"press": reader.press, "toggle": reader.toggle, "select": reader.select, "open": reader.expand}[way.split()[-1]]
                done = act(target)
                one["tried"].append([way, {True: "ok", None: "raised", False: "refused"}[done]])
                if done is False:
                    continue
                time.sleep(0.5)
                if got(kind):
                    one["by"] = way
                    break
            if not one["by"]:  # the keyboard, as the look does it: the focus by UI Automation, read back, then Space
                cc.SENT_KEYS = True
                try:
                    focus = reader.focus(button)
                    time.sleep(0.15)
                    one["focus"] = {True: "ok", None: "raised", False: "refused"}[focus]
                    one["focused"] = reader.focused(button)
                    if reader.key(button, "space"):
                        one["keys"] = 1
                        time.sleep(0.6)
                        if got(kind):
                            one["by"] = "key"
                    else:
                        one["key_held"] = reader.last_why
                finally:
                    cc.SENT_KEYS = False
            one["got"] = got(kind)
        report["posted"], report["keys_posted"] = dict(cc.POSTED), dict(cc.KEYS_POSTED)
    except Exception as exc:  # noqa: BLE001 - the report says what it was
        report["error"], code = f"{type(exc).__name__}: {exc}"[:300], 1
    finally:
        out.write_text(json.dumps(report), encoding="utf-8")
        for proc in started:
            try:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=20)
            except Exception:  # noqa: BLE001
                pass
        try:
            reader.close()
        except Exception:  # noqa: BLE001
            pass
        # the browser's own processes, known by this test's throwaway profile
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like '*"
                        + tmp.name + "*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
                        "-ErrorAction SilentlyContinue }"], capture_output=True, timeout=30)
        time.sleep(1.0)
        shutil.rmtree(tmp, ignore_errors=True)
    return code


if __name__ == "__main__":
    sys.exit(_inner(Path(sys.argv[1]), sys.argv[2], sys.argv[3]))
