"""Slow windows are seen, and code for an editor is written to a file and opened there.

(a) VS Code and other Electron apps take 0.4-0.9 s to read for password fields. With a fixed 0.6 s wait
every other picture of them was skipped, the screen summary and the settle after an action failed with
a traceback, and an act line failed. Password masking stays fail-closed: no picture of a window goes
out before a read of that window has finished.

(b) Code typed into an editor key by key was mangled and could not be saved; files.write_code writes
the file and opens it in the editor.

Stand-ins only: no real screen, no real UI Automation, no editor is started.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from voxling.core.types import WindowInfo
from voxling.win import scoped, secret_mask
from voxling.win.capture import SecretsUnknown
from voxling.win.secret_mask import SecretMask
from tests.test_mask_pictures import PASSWORD, SCREEN, PaintedCapture, SecretElements, Shell, masked, pixel, \
    scan_result

VSCODE = WindowInfo(hwnd=4242, pid=77, app="code", title="index.html - site - Visual Studio Code",
                    rect=(0, 0, 1600, 900))


class SlowScan:
    """A quick read that takes ``delay`` seconds of real time (and ``ticks`` of the fake clock)."""

    def __init__(self, delay=0.7, answer=None, clock=None, ticks=0.0):
        self.delay, self.clock, self.ticks = delay, clock, ticks
        self.answer = answer if answer is not None else scan_result([PASSWORD])
        self.calls = 0
        self.lock = threading.Lock()

    def __call__(self, hwnd):
        with self.lock:
            self.calls += 1
        time.sleep(self.delay)
        if self.clock is not None:
            self.clock.t += self.ticks
        answer = self.answer
        if isinstance(answer, BaseException):
            raise answer
        return answer


class HeldScan(SlowScan):
    """A read that ends when the test sets ``release``: how busy this PC is cannot end it early."""

    def __init__(self):
        super().__init__(0.0)
        self.release = threading.Event()

    def __call__(self, hwnd):
        answer = super().__call__(hwnd)
        self.release.wait(10)
        return answer


def wait_for(cond, timeout=3.0):
    until = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > until:
            raise AssertionError("timed out")
        time.sleep(0.01)


# =========================================================================== (a) the slow-window rule


def test_a_slow_window_is_skipped_once_then_seen_without_another_read():
    """0.7 s read, 0.6 s wait: the first picture is skipped, but the read goes on and serves the next."""
    scan = SlowScan(0.7)
    mask = SecretMask(Shell(VSCODE), scan)
    with pytest.raises(SecretsUnknown):
        mask.areas(SCREEN)
    wait_for(lambda: mask.stats["reads"] == 1)
    assert mask.areas(SCREEN) == [PASSWORD]  # the late read, not a new one
    assert scan.calls == 1


def test_a_window_known_to_be_slow_is_waited_for_instead_of_skipped():
    """The cause of the blind VS Code: every new read of it ran past 0.6 s, so every picture after the
    read went stale was skipped again. A window whose read finished before gets a longer wait."""
    clock = SimpleNamespace(t=100.0)
    scan = HeldScan()
    mask = SecretMask(Shell(VSCODE), scan, clock=lambda: clock.t)
    with pytest.raises(SecretsUnknown):
        mask.areas(SCREEN)  # never read before: 0.6 s, skipped
    time.sleep(1.1)  # with the 0.6 s above, a read that took long enough for the longest wait
    scan.release.set()
    wait_for(lambda: mask.stats["reads"] == 1)
    assert 1.2 <= mask.budget(VSCODE.hwnd) <= secret_mask.SLOW_WAIT_S
    clock.t += 5.0  # the read is stale: the window is read again...
    scan.delay = 0.8  # ... more slowly than a window never read is waited for
    started = time.monotonic()
    assert mask.areas(SCREEN) == [PASSWORD]  # ...and this time the picture waits for it
    assert scan.calls == 2 and 0.6 < time.monotonic() - started < 2.4  # back with the read, not at the end of the wait


def test_the_wait_has_a_ceiling():
    mask = SecretMask(Shell(VSCODE), SlowScan(0.0))
    mask._took[VSCODE.hwnd] = 30.0
    assert mask.budget(VSCODE.hwnd) == secret_mask.SLOW_WAIT_S
    assert mask.budget(999) == secret_mask.WAIT_S  # a window never read


def test_a_read_is_fresh_for_a_while_after_it_finished_not_after_it_was_asked():
    clock = SimpleNamespace(t=100.0)
    scan = SlowScan(0.0, clock=clock, ticks=1.0)  # the read takes a second of the clock
    mask = SecretMask(Shell(VSCODE), scan, clock=lambda: clock.t)
    mask.areas(SCREEN)  # asked at 100, finished at 101
    clock.t = 102.2
    assert mask.lookup(SCREEN) == ([PASSWORD], True)  # 1.2 s after it finished: still fresh
    clock.t = 102.7
    mask.lookup(SCREEN)
    assert scan.calls == 2  # 1.7 s after it finished: read again


def test_another_title_is_read_again_even_from_the_same_window():
    """A browser tab that went to a sign-in page keeps its handle and size; the title tells."""
    clock = SimpleNamespace(t=100.0)
    els = SecretElements()
    shell = Shell(VSCODE)
    mask = SecretMask(shell, els.secret_areas, clock=lambda: clock.t)
    mask.areas(SCREEN)
    shell.window = replace(VSCODE, title="Sign in - Visual Studio Code")
    mask.areas(SCREEN)
    assert len(els.scans) == 2


def test_a_second_picture_waits_for_the_read_already_running():
    scan = HeldScan()
    mask = SecretMask(Shell(VSCODE), scan, fresh_s=0.1, wait_s=0.05)
    with pytest.raises(SecretsUnknown):
        mask.areas(SCREEN)
    time.sleep(0.2)  # older than fresh_s, still running
    with pytest.raises(SecretsUnknown):
        mask.areas(SCREEN)
    scan.release.set()
    wait_for(lambda: mask.stats["reads"] >= 1)
    time.sleep(0.1)
    assert scan.calls == 1  # not a second read queued behind the first


def test_a_read_slower_than_the_late_limit_serves_no_later_picture(monkeypatch):
    monkeypatch.setattr(secret_mask, "LATE_MAX_S", 0.2)
    scan = SlowScan(0.35)
    mask = SecretMask(Shell(VSCODE), scan, wait_s=0.05)
    with pytest.raises(SecretsUnknown):
        mask.areas(SCREEN)
    wait_for(lambda: mask.stats["reads"] == 1)
    assert mask.areas(SCREEN) == [PASSWORD]  # nothing kept: read again, and the picture waits for that read
    assert scan.calls == 2


def test_a_window_that_cannot_be_read_still_sends_nothing():
    """The guarantee holds: an error, a page not built yet, or no reader at all sends no picture."""
    for answer in (RuntimeError("busy"), scan_result([], ready=False)):
        mask = SecretMask(Shell(VSCODE), SlowScan(0.0, answer=answer))
        for _ in range(3):
            with pytest.raises(SecretsUnknown):
                mask.areas(SCREEN)
    with pytest.raises(SecretsUnknown):
        SecretMask(Shell(VSCODE), None).areas(SCREEN)


def test_a_window_is_reported_once_however_often_it_fails_and_recovers(caplog):
    scan = SlowScan(0.0, answer=RuntimeError("busy"))
    mask = SecretMask(Shell(VSCODE), scan)
    flags = []
    with caplog.at_level(logging.INFO, logger="voxling.secret_mask"):
        for _ in range(3):
            for _ in range(2):
                try:
                    mask.areas(SCREEN)
                except SecretsUnknown as exc:
                    flags.append(exc.repeated)
                mask.forget()
            scan.answer = scan_result([PASSWORD])
            mask.areas(SCREEN)
            mask.forget()
            scan.answer = RuntimeError("busy")
    assert flags == [False] + [True] * 5  # the Live stream logs "frame skipped" once for this window
    again = [r for r in caplog.records if "can be read again" in r.getMessage()]
    assert len(again) == 1
    other = replace(VSCODE, hwnd=5151)
    mask.shell.window = other
    with pytest.raises(SecretsUnknown) as exc:
        mask.areas(SCREEN)
    assert exc.value.repeated is False  # another window is reported on its own


def test_a_slow_window_through_the_capture_wrapper_is_painted_over():
    els = SecretElements()
    els.delay = 0.7
    cap, _, _ = scoped.wrap(None, PaintedCapture(), Shell(VSCODE), els)
    with pytest.raises(SecretsUnknown):
        cap.grab(None)
    wait_for(lambda: cap.secrets.stats["reads"] == 1)
    frame = cap.grab(None)
    assert masked(pixel(frame, 250, 120))


# =========================================================================== (a) Chromium's tree is switched on


class _W32:
    def __init__(self):
        self.renderer = 9001

    def is_window(self, hwnd):
        return True

    def responsive(self, hwnd, ms=150):
        return True

    def owned_popups(self, hwnd):
        return []

    def children(self, hwnd, limit=2000):
        return []  # not classic: UI Automation is asked

    def child_with_class(self, hwnd, cls):
        return self.renderer if cls == "Chrome_RenderWidgetHostHWND" else 0


class _Found:
    def __init__(self, items):
        self.items = items
        self.Length = len(items)

    def GetElement(self, i):
        return self.items[i]


def _el(ct, password=False, name=""):
    rect = SimpleNamespace(left=10, top=20, right=110, bottom=50)
    return SimpleNamespace(CachedControlType=ct, CachedIsPassword=password, CachedName=name,
                           CachedAutomationId="", CachedHelpText="", CachedIsOffscreen=False,
                           CachedBoundingRectangle=rect)


def test_the_secret_read_switches_a_new_chromium_window_on_and_reads_it_again(monkeypatch):
    """The log: "reading the screen for a summary failed ... the page is not read yet" right after VS
    Code opened, because only the element snapshot ever asked Chromium to build its tree."""
    from voxling.win import uia

    built = {"on": False, "asked": []}

    class Auto:
        def ElementFromHandle(self, hwnd):
            built["asked"].append(hwnd)
            if hwnd == 9001:
                built["on"] = True
                return SimpleNamespace()
            items = [_el(uia.CT_DOCUMENT), _el(uia.CT_EDIT, password=True)] if built["on"] else []
            return SimpleNamespace(FindAllBuildCache=lambda scope, cond, req: _Found(items))

    ctx = SimpleNamespace(auto=Auto(), U=SimpleNamespace(TreeScope_Subtree=4), COMError=OSError,
                          _secret_tools=(None, None))
    monkeypatch.setattr(uia, "_w32", lambda: _W32())
    monkeypatch.setattr(uia, "_SECRET_WARM_PAUSES", (0.0, 0.0, 0.0))
    found = uia._scan_secrets(ctx, 4242)
    assert found.ready and found.rects == [(10, 20, 100, 30)]
    assert 9001 in built["asked"]
    # A Chromium window that still builds nothing stays "not read": its pictures are not sent.
    built["on"] = False
    ctx2 = SimpleNamespace(auto=SimpleNamespace(ElementFromHandle=lambda h: SimpleNamespace(
        FindAllBuildCache=lambda scope, cond, req: _Found([]))), U=ctx.U, COMError=OSError, _secret_tools=(None, None))
    assert uia._scan_secrets(ctx2, 4242).ready is False


# =========================================================================== (a) summary and settle degrade


def test_a_tool_picture_waits_for_a_slow_read_instead_of_failing():
    from voxling.brain.live import tools as live_tools
    from tests.test_live_session import make, run

    async def main():
        h = make()
        await h.session.start()
        tools = h.session.tools
        real = h.cap.grab
        tries = {"n": 0}

        def slow_then_ready(display=None, *, max_edge=1280, quality=70):
            tries["n"] += 1
            if tries["n"] < 3:
                raise SecretsUnknown(secret_mask.UNKNOWN, repeated=tries["n"] > 1)
            return real(display, max_edge=max_edge, quality=quality)

        h.cap.grab = slow_then_ready
        frame = await asyncio.to_thread(tools._grab_on, None, 1280)
        assert frame is not None and tries["n"] == 3
        assert live_tools.SECRET_WAIT_S >= 2.5
        await h.session.stop()

    run(main())


def test_the_settle_goes_on_by_time_without_a_traceback(caplog):
    from tests.test_live_session import make, run

    async def main():
        h = make()
        await h.session.start()
        tools = h.session.tools
        frame = h.cap.grab(None)
        calls = {"n": 0}

        def unchecked(display=None, *, max_edge=1280, quality=70):
            calls["n"] += 1
            raise SecretsUnknown(secret_mask.UNKNOWN, repeated=calls["n"] > 1)

        h.cap.grab = unchecked
        with caplog.at_level(logging.INFO, logger="voxling"):
            await tools.settle(frame, quick=True, opens=True)
        assert calls["n"] > 2  # it did not stop at the first unchecked picture: it waited to its deadline
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING or r.exc_info]
        assert len([r for r in caplog.records if "settle:" in r.getMessage()]) == 1
        await h.session.stop()

    run(main())


def test_the_screen_summary_waits_quietly_and_tries_again(caplog, monkeypatch):
    from voxling.brain.live import tools as live_tools
    from tests.test_live_screen import made
    from tests.test_live_session import run

    monkeypatch.setattr(live_tools, "SECRET_WAIT_S", 0.2)

    async def main():
        h = made()
        await h.session.start()
        tools = h.session.tools
        real = h.cap.grab
        state = {"ready": False, "n": 0}

        def maybe(display=None, *, max_edge=1280, quality=70):
            if not state["ready"]:
                state["n"] += 1
                raise SecretsUnknown(secret_mask.UNKNOWN, repeated=state["n"] > 1)
            return real(display, max_edge=max_edge, quality=quality)

        h.cap.grab = maybe
        h.shell.window = VSCODE
        with caplog.at_level(logging.INFO, logger="voxling"):
            await tools.watch_screen(False)
            await tools.watch_screen(False)
            assert tools._told_hwnd != VSCODE.hwnd
            assert not [r for r in caplog.records if r.levelno >= logging.WARNING or r.exc_info]
            assert len([r for r in caplog.records if "screen summary waits" in r.getMessage()]) == 1
            state["ready"] = True
            await tools.watch_screen(False)  # the next beat: the window is read and summarised
        assert tools._told_hwnd == VSCODE.hwnd or tools._queued is not None
        await h.session.stop()

    run(main())


# =========================================================================== (b) code goes to a file, then the editor


@pytest.fixture
def home(tmp_path):
    for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"):
        (tmp_path / name).mkdir()
    return tmp_path


@pytest.fixture
def ctx(home):
    from voxling.skills.base import SkillContext

    return SkillContext(settings=None, home=home)


@pytest.fixture
def editors(monkeypatch):
    """No editor is started and nothing reaches the Recycle Bin."""
    from voxling.skills import files

    opened = []

    def opener(path, editor, ctx):
        opened.append((Path(path), editor))
        return True, editor or "Visual Studio Code", ""

    monkeypatch.setattr(files, "EDITOR_OPENER", opener)
    monkeypatch.setattr(files, "EDITOR_SHOWS", lambda path: True)
    monkeypatch.setattr(files, "RECYCLER", lambda paths: (_ for _ in ()).throw(AssertionError("recycle")))
    return opened


def run_skill(name, args, ctx):
    from voxling.skills.base import REGISTRY

    return asyncio.run(REGISTRY[name].run(args, ctx))


PAGE = '<!DOCTYPE html>\n<html>\n  <body>\n    <h1>Hello</h1>\n    <script>if (a) { b(); }</script>\n  </body>\n</html>\n'


def test_code_is_written_exactly_to_the_default_folder_and_opened_in_the_editor(ctx, home, editors):
    out = run_skill("files.write_code", {"path": "landing.html", "text": PAGE, "editor": "VS Code"}, ctx)
    target = home / "Documents" / "landing.html"
    assert out.ok and out.verified, out
    assert target.read_text(encoding="utf-8") == PAGE  # byte for byte: no auto-indent, no doubled brackets
    assert editors == [(target, "VS Code")]
    assert out.data["opened"] is True and out.data["editor_shows_file"] is True
    assert "Opened it in" in out.summary and out.undo


def test_the_default_save_folder_is_one_place(ctx, home, editors, monkeypatch):
    from voxling.skills import files

    monkeypatch.setattr(files, "default_save_folder", lambda c: home / "Desktop")
    run_skill("files.write_code", {"path": "a.css", "text": "p{}"}, ctx)
    assert (home / "Desktop" / "a.css").is_file()
    out = run_skill("files.write_code", {"path": "Downloads\\b.css", "text": "p{}"}, ctx)
    assert out.ok and (home / "Downloads" / "b.css").is_file()  # a folder the user named wins


def test_an_existing_file_is_not_replaced_and_no_editor_opens(ctx, home, editors):
    (home / "Documents" / "landing.html").write_text("old", encoding="utf-8")
    out = run_skill("files.write_code", {"path": "landing.html", "text": PAGE}, ctx)
    assert not out.ok and "already exists" in out.summary
    assert editors == [] and (home / "Documents" / "landing.html").read_text(encoding="utf-8") == "old"


def test_an_editor_that_cannot_open_still_leaves_the_file_and_says_where(ctx, home, monkeypatch):
    from voxling.skills import files

    monkeypatch.setattr(files, "EDITOR_OPENER", lambda p, e, c: (False, "Notepad++", "not installed"))
    out = run_skill("files.write_code", {"path": "x.py", "text": "print(1)\n", "editor": "Notepad++"}, ctx)
    assert out.ok and out.data["opened"] is False and "Tell the user where the file is" in out.summary
    assert (home / "Documents" / "x.py").read_text(encoding="utf-8") == "print(1)\n"


def test_write_code_asks_first_for_a_script_and_refuses_a_shell_as_editor(ctx):
    from voxling.skills.base import REGISTRY

    skill = REGISTRY["files.write_code"]
    assert skill.risk({"path": "landing.html", "text": PAGE}, ctx).level == "safe"
    assert skill.risk({"path": "run.bat", "text": "echo"}, ctx).level == "confirm"
    assert skill.risk({"path": "a.html", "text": "x", "editor": "cmd"}, ctx).level == "deny"


def test_the_code_command_starts_code_exe_with_the_file(tmp_path):
    from voxling.skills import files

    install = tmp_path / "Microsoft VS Code"
    (install / "bin").mkdir(parents=True)
    (install / "bin" / "code.cmd").write_text("@echo off", encoding="utf-8")
    (install / "Code.exe").write_bytes(b"MZ")
    which = lambda name: str(install / "bin" / "code.cmd") if name == "code" else None
    page = tmp_path / "my site & co" / "index.html"
    command, name = files.editor_launch("vs code", page, which)
    assert command == [str(install / "Code.exe"), str(page)] and name == "Visual Studio Code"
    assert files.editor_launch("VSCode", page, lambda n: None) == ([], "Visual Studio Code")  # the app instead
    assert files.editor_launch("Notepad++", page, which) == ([], "Notepad++")


def test_opening_in_the_editor_uses_the_code_command_then_the_installed_apps(tmp_path, ctx, monkeypatch):
    from voxling.skills import apps, files
    from tests.test_skills_apps import FakeBackend

    install = tmp_path / "VSCode"
    (install / "bin").mkdir(parents=True)
    (install / "bin" / "code.cmd").write_text("", encoding="utf-8")
    (install / "Code.exe").write_bytes(b"MZ")
    page = ctx.known_folder("Documents") / "index.html"
    page.write_text(PAGE, encoding="utf-8")
    b = FakeBackend(apps_found={"notepad++": ("exe", r"C:\Program Files\Notepad++\notepad++.exe", "Notepad++"),
                                "notepad": ("exe", r"C:\Windows\System32\notepad.exe", "Notepad")})
    previous = apps.set_backend(b)
    try:
        monkeypatch.setattr(files.shutil, "which", lambda n: str(install / "bin" / "code.cmd") if n == "code" else None)
        assert files._open_in_editor(page, "vs code", ctx)[:2] == (True, "Visual Studio Code")
        assert b.calls[-1] == ("open_with", "exe", str(install / "Code.exe"), str(page))
        monkeypatch.setattr(files.shutil, "which", lambda n: None)  # no code command, no VS Code installed
        assert files._open_in_editor(page, "", ctx)[:2] == (True, "Notepad++")  # the next default editor
        assert b.calls[-1][:3] == ("open_with", "exe", r"C:\Program Files\Notepad++\notepad++.exe")
        ok, _, why = files._open_in_editor(page, "Sublime Text", ctx)
        assert not ok and why
    finally:
        apps.set_backend(previous)


def test_this_pcs_code_command_leads_to_code_exe():
    """The real PATH, read only: when the code command is installed it leads to an existing Code.exe."""
    import shutil

    from voxling.skills import files

    if not shutil.which("code"):
        pytest.skip("the code command is not on PATH here")
    program = files.vscode_program()
    assert program.lower().endswith("code.exe") and Path(program).is_file()


def test_both_prompts_send_code_for_an_editor_to_the_skill():
    from voxling.brain import prompt
    from voxling.brain.live import prompt as live_prompt

    from voxling.brain.live import topics

    for text in (live_prompt.system_instruction("background", skills="x") + "\n" + topics.RULES["code"],
                 prompt.system_prompt("background", "pixels", "g", skills="x")):
        assert "files.write_code" in text
        assert "never type code into an editor" in text
        assert "File name box" in text  # the typed fallback saves with the full path
