"""Where the time and the misses of an on-screen step go, on stand-in windows and without a paid call.

    python scripts/screen_step_bench.py                          # every job, about a minute
    python scripts/screen_step_bench.py --jobs late,moved        # some of them
    python scripts/screen_step_bench.py --src C:/old/src         # the same jobs with another version's code
    python scripts/screen_step_bench.py --out result.json
    python scripts/screen_step_bench.py --jobs settings,list --live 6    # the REAL model: at most 6 paid calls a job

The real screen worker, executor, safety gate and UI Automation run against windows on a hidden desktop
(``voxling.bench.desktop``): a page in the installed Chromium browser with a throwaway profile, served from 127.0.0.1,
two of the benchmark's drawn windows, and two made with the UI framework of Windows' Settings and Calculator
(``xaml_standin.cs``, compiled into a temporary folder with the C# compiler that is part of Windows). Nothing of the user's screen, mouse, keyboard or browser profile is touched,
and only the processes started here are stopped.

**The model is played by fixed rules** (``Player``): it presses the control the job names when it is listed, scrolls
when it is not, and clicks the same place once more when it hears that nothing changed. So the numbers say how many
replies a job needs and what the local work costs. They do not say how clever the real model is. Its thinking time is
not slept through: each reply counts as ``REPLY_S``, the middle of the replies in the log of 24 and 25 Dec 2026.

In the two XAML jobs the quick decision model is played too: it knows the right press and takes ``DECISION_S``, really slept.

**With ``--live N`` the real screen model of the saved Google key is asked** instead, at most N times in each job (N times
the number of jobs in all; the check at the end is still played). It sees the made-up page only. ``model_s`` is its real time.

What a row holds: did the page end up as asked, how often the wrong thing was done (``extra``), replies, steps, how
the target was found (the control list, or a point in the picture), steps that failed, and the seconds of each part:
reading the controls, the picture, waiting for the window, acting.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

REPLY_S = 4.7  # seconds a reply of the screen model takes (log, 24 and 25 Dec 2026: 32.8 s for 7 replies)
DECISION_S = 1.15  # the quick decision model (log, 27 Dec 2026: 1.06 to 1.27 s)
FLAGS = ("--no-first-run", "--no-default-browser-check", "--disable-sync", "--window-position=0,0",
         "--force-device-scale-factor=1", "--window-size=1240,780", "--disable-features=CalculateNativeWinOcclusion",
         "--disable-backgrounding-occluded-windows")

PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Stand-in</title><style>
body{font:15px Segoe UI,sans-serif;margin:0;padding:12px} .row{padding:9px;border-bottom:1px solid #ddd}
button{padding:7px 12px;margin:3px} #list{height:420px;overflow:auto;border:1px solid #888}
#dlg{position:fixed;left:380px;top:220px;padding:30px;background:#fff;border:2px solid #333}</style></head><body>
<script>
const shape = new URLSearchParams(location.search).get('shape');
const did = what => fetch('/did?' + encodeURIComponent(what));
const add = (tag, text, to, more) => { const e = document.createElement(tag); e.textContent = text;
  Object.assign(e, more || {}); (to || document.body).appendChild(e); return e; };
if (shape === 'settings') {
  add('h1', 'Settings');
  for (let i = 0; i < 70; i++) {
    const name = i === 48 ? 'Show seconds on the clock' : 'Option number ' + (i + 1);
    const row = add('div', '', null, {className: 'row'}), label = add('label', '', row);
    const box = add('input', '', label, {type: 'checkbox'}); label.append(' ' + name);
    box.onchange = () => did(name + (box.checked ? ' on' : ' off'));
  }
}
if (shape === 'list') {
  add('h1', 'Reports'); const list = add('div', '', null, {id: 'list'}); list.setAttribute('role', 'listbox');
  list.setAttribute('aria-label', 'Reports');
  for (let i = 0; i < 160; i++) {
    const name = i === 97 ? 'Riverside school budget' : 'Report ' + (1000 + i);
    const row = add('div', name, list, {className: 'row', tabIndex: -1}); row.setAttribute('role', 'option');
    row.onclick = () => { did(name); document.querySelector('h1').textContent = 'Opened: ' + name; };
  }
}
if (shape === 'ribbon') {
  add('h1', 'Workbook');
  for (let i = 0; i < 90; i++) { const name = i === 61 ? 'Freeze panes' : 'Tool ' + (i + 1);
    add('button', name).onclick = () => { did(name); document.querySelector('h1').textContent = 'Did: ' + name; }; }
}
if (shape === 'late' || shape === 'dialog') {
  const wait = shape === 'late' ? 1100 : 0;
  add('h1', 'Entries'); for (let i = 0; i < 12; i++) add('div', 'Entry ' + (i + 1), null, {className: 'row'});
  add('button', 'New entry').onclick = () => { did('New entry'); setTimeout(() => {
    const old = document.getElementById('dlg'); if (old) old.remove();
    const d = add('div', '', null, {id: 'dlg'}); d.setAttribute('role', 'dialog'); d.setAttribute('aria-label', 'New entry form');
    add('p', 'A new entry', d); add('button', 'Create it', d).onclick = () => { did('Create it'); d.remove();
      document.querySelector('h1').textContent = 'Entry made'; }; }, wait); };
}
if (shape === 'moved') {
  const top = add('div', ''); add('h1', 'Project'); const where = add('div', '');
  const draw = () => { where.textContent = ''; for (const name of ['Rename', 'Archive project', 'Export', 'Members'])
    add('button', name, where).onclick = () => { did(name); document.querySelector('h1').textContent = 'Did: ' + name; }; };
  draw();
  const poll = async () => { const r = await (await fetch('/banner')).text();
    if (r === '1' && !top.textContent) { top.textContent = 'You have two new messages'; top.style = 'padding:34px;background:#fe9'; draw(); }
    else setTimeout(poll, 60); }; poll();
}
const go = setInterval(async () => { const next = await (await fetch('/shape')).text();
  if (next && next !== shape + '&' + new URLSearchParams(location.search).get('n')) { clearInterval(go);
    location.search = '?shape=' + next.replace('&', '&n='); } }, 150);
did('ready ' + new URLSearchParams(location.search).get('n'));
</script></body></html>"""


class Site:
    """The page and what was done on it."""

    def __init__(self) -> None:
        import http.server

        site = self
        self.did: list[str] = []
        self.banner = False
        self.shape = ""  # the page to show now: its shape and a number, so that a job starts on a new one

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                from urllib.parse import unquote

                path, _, query = self.path.partition("?")
                body = "ok"
                if path == "/did":
                    site.did.append(unquote(query))
                elif path == "/shape":
                    body = site.shape
                elif path == "/banner":
                    body = "1" if site.banner else "0"
                elif path == "/page":
                    body = PAGE
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8" if path == "/page" else "text/plain")
                self.end_headers()
                self.wfile.write(body.encode("utf-8"))

            def log_message(self, *_a: Any) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


# job: (what opens, what the user asks, the names to press in order, what must have been done in the end)
JOBS: dict[str, dict[str, Any]] = {
    "ribbon": {"say": "Press Freeze panes in the toolbar.", "press": ["Freeze panes"], "want": ["Freeze panes"]},
    "dialog": {"say": "Make a new entry and create it.", "press": ["New entry", "Create it"],
               "want": ["New entry", "Create it"]},
    "late": {"say": "Make a new entry and create it.", "press": ["New entry", "Create it"],
             "want": ["New entry", "Create it"]},
    "settings": {"say": "Turn on show seconds on the clock.", "press": ["Show seconds on the clock"],
                 "want": ["Show seconds on the clock on"]},
    "list": {"say": "Open the Riverside school budget report.", "press": ["Riverside school budget"],
             "want": ["Riverside school budget"]},
    "moved": {"say": "Archive project, then press Export.", "press": ["Archive project", "Export"],
              "want": ["Archive project", "Export"], "banner": True},
    "hiccup": {"shape": "ribbon", "say": "Press Freeze panes in the toolbar.", "press": ["Freeze panes"],
               "want": ["Freeze panes"], "refuse": 1},
    "advanced": {"xaml": "settings", "say": "Open Advanced display settings.", "press": ["Advanced display settings"],
                 "want": ["Advanced display settings"], "quick": 0},
    # the job's words are not the control's: it takes scrolling
    "scrolled": {"xaml": "settings", "say": "Open the refresh rate page.", "press": ["Advanced display settings"],
                 "want": ["Advanced display settings"], "quick": 0},
    "sum": {"xaml": "calculator", "say": "Work out 58 times 12.",
            "press": ["Five", "Eight", "Multiply by", "One", "Two", "Equals"],
            "want": ["Five", "Eight", "Multiply by", "One", "Two", "Equals"], "quick": 4},  # it named four of six
    # places in the drawn window, as shares of its width and height
    "menu": {"app": "menu", "points": [("View menu", 0.229, 0.084), ("Zoom 200%", 0.29, 0.247)]},
    "seek": {"app": "seek", "points": [("the time line, at minute 10", 0.5, 0.878)]},
}
_LINE = re.compile(r'^(c\d+) (\w+) "([^"]*)"(.*?) (?:at (\d+),(\d+)|out of view[^\[]*) \[([^\]]*)\]', re.M)


class Player:
    """The screen model, played by rules. It knows only what a request tells it (and, for a drawn window, where the
    thing is in the picture)."""

    scale = 0
    model = "played"
    key = ""

    def __init__(self, job: dict[str, Any], site: Site | None) -> None:
        self.job, self.site = job, site
        self.replies = 0
        self.at = 0  # which of the job's presses is next
        self.asked = 0  # requests, refused ones too
        self.last = ""
        self.clicked = False  # the last reply was a click at a place: its line in the steps names no control
        self.counted = 0  # steps of the list read so far

    async def next(self, text: str, pictures: list[Any]) -> Any:
        from voxling.brain.computer_use import Action, ComputerUseError, Turn

        self.asked += 1
        if self.asked <= self.job.get("refuse", 0):
            error = ComputerUseError("Google refused the request (503): The model is overloaded.")
            error.passing = True  # type: ignore[attr-defined]  # what the real client says of a 503
            raise error
        self.replies += 1
        steps = text.partition("STEPS SO FAR")[2].partition("ACCESSIBLE CONTROLS")[0].strip().splitlines()
        last = steps[-1] if steps else ""
        nothing = "nothing on the screen changed" in last
        points = self.job.get("points")
        if points:
            if self.last and not nothing:
                self.at += 1
            if self.at >= len(points):
                return Turn(actions=[Action("finish", {"success": True, "summary": "Done."})])
            self.last = points[self.at][0]
            return Turn(actions=[Action("click", {"x": round(points[self.at][1] * pictures[0].width),
                                                   "y": round(points[self.at][2] * pictures[0].height)})])
        names = self.job["press"]
        for line in steps[-(int(last.partition(".")[0] or 0) - self.counted):] if last else []:
            went = "-> done" in line and "nothing on the screen changed" not in line
            if self.at < len(names) and went and (self.clicked or f'"{names[self.at]}"' in line.partition(" -> ")[0]):
                self.at += 1
        self.counted, self.clicked = int(last.partition(".")[0] or 0) if last else 0, False
        if self.at >= len(names):
            return Turn(actions=[Action("finish", {"success": True, "summary": "Done."})])
        listed = {m[3]: m for m in _LINE.finditer(text)}
        actions = []
        for name in names[self.at:]:  # every step it can see, in one reply
            m = listed.get(name)
            if m is None:
                break
            if nothing and f'"{name}"' in last and m[5]:  # that press did nothing: the same place, with the mouse
                actions.append(Action("click", {"x": int(m[5]), "y": int(m[6])}))
                self.clicked = True
                break
            else:
                act = "toggle" if "toggle" in m[7] else "invoke"
                actions.append(Action("control", {"id": m[1], "action": act}))
        if not actions:
            actions = [Action("scroll", {"x": 500, "y": 450, "direction": "down", "magnitude_in_pixels": 500})]
        if self.site is not None and self.job.get("banner") and not self.site.banner:
            self.site.banner = True  # the page changes while the model thinks
            await asyncio.sleep(0.6)
        return Turn(actions=actions)


class Quick:
    """The decision model, played: the job's next press, ``most`` times, and nothing it is sure of after that."""

    def __init__(self, job: dict[str, Any], did: list[str]) -> None:
        self.names, self.most, self.did, self.failed, self.asked, self.slept = job["press"], job["quick"], did, 0, 0, 0.0

    def backend(self) -> Any:
        return self

    async def pick(self, _job: str, _history: Any, ids: Any, options: Any, _image: Any, _note: str = "") -> Any:
        from voxling.brain.fast_press import Pick, press_for

        self.asked += 1
        await asyncio.sleep(DECISION_S)
        at = len(self.did)
        cid = next((c for c in options if at < min(self.most, len(self.names)) and ids[c].name == self.names[at]), "")
        return Pick(element=ids[cid], cid=cid, action=press_for(ids[cid]), sure=0.95) if cid else Pick(why="other", sure=0.9)


XAML_MANIFEST = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
<assemblyIdentity version="1.0.0.0" name="VoxlingStandIn"/><compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1">
<application><supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/><maxversiontested Id="10.0.18362.0"/></application>
</compatibility></assembly>"""


def xaml_exe(tmp: Path) -> str:
    """The XAML stand-in, compiled into ``tmp``."""
    root = Path(os.environ.get("WINDIR", "C:/Windows"))
    net, meta = root / "Microsoft.NET/Framework64/v4.0.30319", root / "System32/WinMetadata"
    (tmp / "standin.manifest").write_text(XAML_MANIFEST, encoding="utf-8")
    refs = [meta / f"Windows.{n}.winmd" for n in ("UI.Xaml", "UI", "Foundation", "System")] + [
        net / f"System.{n}.dll" for n in ("Runtime", "Runtime.WindowsRuntime", "Runtime.WindowsRuntime.UI.Xaml",
                                          "Runtime.InteropServices.WindowsRuntime")]
    exe = tmp / "standin.exe"
    done = subprocess.run([str(net / "csc.exe"), "-nologo", "-platform:x64", f"-win32manifest:{tmp / 'standin.manifest'}",
                           f"-out:{exe}", *(f"-r:{r}" for r in refs), str(Path(__file__).with_name("xaml_standin.cs"))],
                          capture_output=True, text=True, creationflags=0x08000000)
    if done.returncode:
        raise RuntimeError(f"the XAML stand-in did not compile: {done.stdout[:300]}")
    return str(exe)


class Live:
    """The real screen model, counted: after ``most`` requests it is not asked again."""

    def __init__(self, most: int) -> None:
        from voxling.brain.computer_use import GeminiComputerUse
        from voxling.win.credentials import CredentialStore

        self.real = GeminiComputerUse((CredentialStore().get("gemini") or "").strip())
        self.most, self.replies, self.asked, self.usd, self.model_s = most, 0, 0, 0.0, 0.0
        self.model, self.key, self.scale = self.real.model, self.real.key, getattr(self.real, "scale", 0)
        http = self.real._http()
        send = http.send

        async def counted(*a: Any, **k: Any) -> Any:  # every request, whoever makes it again
            from voxling.brain.computer_use import ComputerUseError

            if self.asked >= self.most:
                raise ComputerUseError("the run's own limit of paid calls")
            self.asked += 1
            return await send(*a, **k)

        http.send = counted  # type: ignore[method-assign]

    async def next(self, text: str, pictures: list[Any]) -> Any:
        from voxling.brain.computer_use import cost_usd

        began = time.perf_counter()
        turn = await self.real.next(text, pictures)
        self.model_s += time.perf_counter() - began
        self.replies += 1
        self.usd += cost_usd(self.model, turn.usage)
        return turn


async def one(name: str, number: int, browser: Any, site: Site, tmp: Path, elements: Any, live: int = 0) -> dict[str, Any]:
    from voxling.bench.run import App, BenchEvents, _settings, _world
    from voxling.bench.sandbox import BenchElements, Pointer, Windows, window_rect
    from voxling.bench.tasks import BY_ID
    from voxling.brain.executor import Executor
    from voxling.brain.screen_worker import ScreenWorker
    from voxling.core.safety import SafetyGate

    job = JOBS[name]
    windows, pointer = Windows(), Pointer()
    every = windows.list  # Windows puts its input language indicator (63 px) on the desktop once keys were typed there
    windows.list = lambda: [h for h in every() if min(window_rect(h)[2:]) > 100]  # type: ignore[method-assign]
    app = xaml = None
    site.did = []  # a list of this job's own: the browser's first page may still report to the last one
    site.banner = False
    try:
        if job.get("app"):
            app = App(job["app"], tmp)
            app.start(windows)
            passed = lambda: bool(BY_ID[job["app"]].check(app.state()))  # noqa: E731
            say, state = BY_ID[job["app"]].request, app.state
        elif job.get("xaml"):
            xaml = subprocess.Popen([xaml_exe(tmp), job["xaml"]], stdout=subprocess.PIPE, text=True)
            windows.pids.add(xaml.pid)
            windows.list = lambda: [h for h in every() if windows.info(h).title in ("Settings", "Calculator")]  # type: ignore
            if xaml.stdout.readline().strip() != "ready":
                raise RuntimeError("the XAML window did not open")
            did: list[str] = []
            threading.Thread(target=lambda: [did.append(line.strip()) for line in xaml.stdout], daemon=True).start()
            await asyncio.sleep(1.5)
            site.did = did
            passed = lambda: did == job["want"]  # noqa: E731
            say, state = job["say"], dict
        else:
            windows.pids.add(browser.pid)
            site.shape = f"{job.get('shape', name)}&{number}"
            end = time.monotonic() + 25
            while f"ready {number}" not in site.did:
                if time.monotonic() > end:
                    raise RuntimeError("the page did not open")
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.6)
            site.did.clear()
            passed = lambda: site.did == job["want"]  # noqa: E731
            say, state = job["say"], dict
        capture, shell, inp, monitor = _world(windows, pointer)
        settings = _settings("drive")
        events = BenchEvents()
        seen = BenchElements(elements, state)
        reads: list[float] = []
        snapshot = elements.snapshot

        def read(*a: Any, **k: Any) -> Any:
            began = time.perf_counter()
            try:
                return snapshot(*a, **k)
            finally:
                reads.append(time.perf_counter() - began)

        seen.snapshot = read
        finds: list[float] = []
        find = getattr(elements, "named", None)

        def named(*a: Any, **k: Any) -> Any:
            began = time.perf_counter()
            try:
                return find(*a, **k)
            finally:
                finds.append(time.perf_counter() - began)

        if callable(find):
            seen.named = named
        if not job.get("app") and xaml is None:  # wait until the browser has built its tree, as it has in an app that is in use
            for _ in range(20):
                table = snapshot(None, windows.list()[0]) if windows.list() else None
                if table is not None and any(e.name in ("Tool 1", "New entry", "Option number 1", "Report 1000", "Export")
                                             for e in table.elements):
                    break
                await asyncio.sleep(0.3)
        executor = Executor(settings=settings, capture=capture, elements=seen, shell=shell, input_backend=inp,
                            monitor=monitor, gate=SafetyGate(confirmations=True), events=events)
        player: Any = Live(live) if live else Player(job, site)

        async def check(_job: str, _before: Any, _now: Any, _state: str) -> tuple[str, str]:
            await asyncio.sleep(0.2)
            return ("yes", "") if passed() else ("no", "it is not as asked")

        worker = ScreenWorker(executor=executor, capture=capture, elements=seen, shell=shell, settings=settings,
                              events=events, client=player, checker=check, max_turns=14)
        quick = None
        if xaml is not None and not live:
            quick = worker.presser = Quick(job, site.did)
        steps: list[dict] = []
        do = worker.do

        async def spied(a: Any, shot: Any, ids: dict) -> Any:
            got = await do(a, shot, ids)
            steps.append({"do": a.name, "by": "list" if a.name == "control" else "picture" if "x" in a.args else "keys",
                          "ok": bool(got[0].ok), "error": got[0].error or ""})
            return got

        worker.do = spied
        out = await worker.run(say)
        await asyncio.sleep(0.4)
        local = round(out.seconds - getattr(player, "model_s", 0.0), 2)
        want = job.get("want", [])
        return {"job": name, "passed": passed(), "said": out.state, "replies": player.replies, "decisions": quick.asked if quick else 0, "steps": len(steps),
                "did": list(site.did), "extra": max(0, len(site.did) - len(want)) if want else 0,
                "by_list": sum(s["by"] == "list" for s in steps), "by_picture": sum(s["by"] == "picture" for s in steps),
                "failed": [s["error"] for s in steps if not s["ok"]], "asked": len(events.confirms), "local_s": local,
                "read_s": round(sum(reads), 2), "reads": len(reads), "each_read_s": [round(r, 2) for r in reads],
                "find_s": [round(f, 2) for f in finds],
                "parts": {k: round(v, 2) for k, v in worker.spent.items()},
                "total_s": round(out.seconds if live else local + player.replies * REPLY_S, 1),
                **({"calls": player.asked, "usd": round(player.usd, 4), "model_s": round(player.model_s, 1)} if live else {}), "why": out.summary[:140], "history": out.steps}
    finally:
        if app is not None:
            app.close()
        if xaml is not None:
            xaml.kill()


async def inner(args: argparse.Namespace) -> int:
    from voxling.bench.desktop import on_hidden_desktop
    from voxling.win.dpi import ensure_dpi_aware
    from voxling.win.uia import UIAElements

    import voxling

    if Path(args.src) not in Path(voxling.__file__).resolve().parents:  # another copy is installed for the project
        print("refusing: this is not the code of --src")
        return 2
    if not on_hidden_desktop():
        print("refusing: the inner run must be on the hidden desktop")
        return 2
    ensure_dpi_aware()
    rows = []
    elements = UIAElements()
    site = Site()
    tmp = Path(tempfile.mkdtemp(prefix="voxling-steps-"))
    browser = None
    if args.exe and any("xaml" not in JOBS[n] and "app" not in JOBS[n] for n in args.jobs.split(",")):
        private = ["--inprivate"] if "edge" in args.exe.lower() else []
        browser = subprocess.Popen([args.exe, f"--user-data-dir={tmp / 'profile'}", *FLAGS, *private, "--new-window",
                                    f"http://127.0.0.1:{site.port}/page?shape=blank&n=0"])
    try:
        for number, name in enumerate(args.jobs.split(","), start=1):
            try:
                rows.append(await one(name, number, browser, site, tmp, elements, args.live))
            except Exception as exc:  # noqa: BLE001 - the other jobs still run
                rows.append({"job": name, "passed": False, "error": f"{type(exc).__name__}: {exc}"[:300]})
            Path(args.out).write_text(json.dumps(rows, indent=1), encoding="utf-8")
    finally:
        if browser is not None:  # with its child processes: this run started them all
            subprocess.Popen(["taskkill", "/PID", str(browser.pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        elements.close()
    return 0


def browser_exe() -> str:
    from voxling.skills import browsers

    return next((b.exe for b in browsers.installed() if b.key in ("msedge", "chrome", "brave") and b.exe
                 and Path(b.exe).is_file()), "")


def table(rows: list[dict]) -> str:
    lines = ["| job | as asked | replies | steps (list/picture) | failed steps | wrong extra | local s | reading s | with replies s |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if "error" in r:
            lines.append(f"| {r['job']} | error: {r['error']} |")
            continue
        lines.append(f"| {r['job']} | {'yes' if r['passed'] and r['said'] == 'done' else 'NO'} | {r['replies']} | {r['steps']} "
                     f"({r['by_list']}/{r['by_picture']}) | {', '.join(r['failed']) or '-'} | {r['extra']} | {r['local_s']} | "
                     f"{r['read_s']} in {r['reads']} | {r['total_s']} |")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--jobs", default=",".join(JOBS))
    ap.add_argument("--src", default=str(Path(__file__).resolve().parents[1] / "src"))
    ap.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "voxling-steps.json"))
    ap.add_argument("--exe", default="")
    ap.add_argument("--lanes", type=int, default=3, help="hidden desktops at once (more than three slow each other down)")
    ap.add_argument("--live", type=int, default=0, metavar="N", help="ask the real model, at most N paid calls in each job")
    ap.add_argument("--inner", action="store_true")
    args = ap.parse_args()
    args.src = str(Path(args.src).resolve())  # the inner run has another working folder
    sys.path.insert(0, args.src)
    if args.inner:
        return asyncio.run(inner(args))
    from voxling.bench.desktop import HiddenDesktop

    exe = args.exe or browser_exe()
    if not exe:
        print("No Chromium browser is installed: only the drawn windows can be run (--jobs menu,seek).")
    names = args.jobs.split(",")
    lanes = [names[i::args.lanes] for i in range(args.lanes) if names[i::args.lanes]]  # hidden desktops side by side
    parts: list[Path] = []

    def lane(i: int, jobs: list[str]) -> None:
        part = Path(args.out).with_suffix(f".{i}.json")
        part.unlink(missing_ok=True)
        parts.append(part)
        env = {**os.environ, "PYTHONPATH": args.src, "VOXLING_HOME": tempfile.mkdtemp(prefix="voxling-steps-home-"),
               "PYTHONIOENCODING": "utf-8"}
        with HiddenDesktop(f"VoxlingSteps{os.getpid()}x{i}") as desk:
            desk.run([sys.executable, str(Path(__file__).resolve()), "--inner", "--jobs", ",".join(jobs), "--src", args.src,
                      "--out", str(part), "--exe", exe, "--live", str(args.live)], cwd=args.src, env=env, timeout_s=100)

    threads = [threading.Thread(target=lane, args=(i, jobs)) for i, jobs in enumerate(lanes)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    rows = [r for p in parts if p.is_file() for r in json.loads(p.read_text(encoding="utf-8"))]
    rows.sort(key=lambda r: names.index(r["job"]))
    Path(args.out).write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(table(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
