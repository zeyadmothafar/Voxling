"""Regression tests for the second audit: the safety gate and the open path.

C1 (unchecked verbs, split chords, line breaks in typed text, glued cmd switches, Dutch captions),
C2 (open judged by what it resolves to, link types, the launch itself), H24 (elevation fails
closed), H10 (instant commands and "never use the mouse"), H6.1 (focus read after activation),
and the Medium rows for is_noise, "lock it" and the click hit-test.
"""
from __future__ import annotations

import asyncio
import ctypes
import os
import sys
from types import SimpleNamespace

import pytest

from voxling.brain.executor import Executor, TurnContext
from voxling.core.commands import is_noise, parse_line
from voxling.core.config import Settings
from voxling.core.instant import match_instant
from voxling.core.safety import SafetyGate, label_risk, opens_remote
from voxling.core.types import ActionResult, Command, Element, ElementTable, Frame, WindowInfo

GATE = SafetyGate()
NOTEPAD = WindowInfo(hwnd=1, app="notepad", title="Untitled - Notepad")
RUN = WindowInfo(hwnd=5, app="explorer", title="Run")


def check(line: str, **kw):
    return GATE.check(parse_line(line), mode=kw.pop("mode", "drive"), **kw)


def opened(target: str, **kw):
    return GATE.check(Command("open", text=target), mode="drive", **kw)


def send(role: str = "button") -> Element:
    return Element(n=1, role=role, name="Send", rect=(0, 0, 100, 40), screen_rect=(0, 0, 100, 40),
                   actions=frozenset({"invoke", "focus"}))


# --------------------------------------------------------------------------- C1.1 unchecked verbs


@pytest.mark.parametrize("line", ["hold mouse", "release mouse", "drag 10 10 11 11", "hold mouse right"])
def test_a_click_in_pieces_on_a_risky_control_asks(line):
    verdict = check(line, element=send(), window=NOTEPAD)
    assert (verdict.decision, verdict.risk) == ("confirm", "send")


@pytest.mark.parametrize("line", ["press space", "press enter", "hold enter"])
def test_enter_or_space_on_a_focused_risky_button_asks(line):
    verdict = check(line, element=send(), window=NOTEPAD)
    assert (verdict.decision, verdict.risk) == ("confirm", "send")


def test_moving_focusing_and_plain_keys_stay_one_step():
    # focus #N is a click with the mouse, so it asks like one (tests/test_audit3_security.py)
    for line in ("move #1", "scroll #1 0 3", "press tab", "press ctrl+enter"):
        assert check(line, element=send(), window=NOTEPAD).decision == "allow", line
    # Enter in a text field is judged by what was typed, not by the field's name.
    assert check("press enter", element=send(role="field"), window=NOTEPAD).decision == "allow"
    assert check("hold mouse", element=Element(n=1, role="button", name="Save"), window=NOTEPAD).decision == "allow"


# --------------------------------------------------------------------------- C1.2 split chords and extra modifiers


def test_a_chord_split_across_hold_and_press_is_still_that_chord():
    assert check("press r", held=("win",)).decision == "confirm"
    assert check("press r", held=("lwin",)).decision == "confirm"
    assert check("hold r", held=("win",)).decision == "confirm"
    assert check("press r").decision == "allow"
    assert check("press delete", held=("shift",), window=NOTEPAD).risk == "delete"
    verdict = GATE.check(Command("type", text="r"), mode="drive", held=("win",))
    assert verdict.decision == "confirm"
    assert GATE.check(Command("type", text="hello"), mode="drive", held=("shift",)).decision == "allow"


@pytest.mark.parametrize("line", ["press ctrl+shift+enter", "press shift+enter", "press alt+enter"])
def test_extra_modifiers_do_not_hide_enter_in_the_run_dialog(line):
    verdict = check(line, window=RUN, recent_text="powershell")
    assert (verdict.decision, verdict.risk) == ("confirm", "system")


def test_extra_modifiers_do_not_hide_win_r_and_win_x():
    assert check("press win+shift+r").decision == "confirm"
    assert check("press win+x").decision == "confirm"
    assert check("press win+d").decision == "allow"


# --------------------------------------------------------------------------- C1.2 line breaks inside typed text


@pytest.mark.parametrize("text", ["powershell\n", "cmd\r", "regedit\r\n", "Command Prompt\n", "terminal\n"])
def test_a_shell_name_typed_with_a_line_break_asks(text):
    verdict = GATE.check(Command("type", text=text), mode="drive", window=RUN)
    assert (verdict.decision, verdict.risk) == ("confirm", "system")


def test_a_line_break_completes_the_line_typed_before():
    verdict = GATE.check(Command("type", text="ll\n"), mode="drive", window=RUN, recent_text="powershe")
    assert verdict.decision == "confirm"
    assert GATE.check(Command("type", text="hello\n"), mode="drive", window=NOTEPAD).decision == "allow"
    assert GATE.check(Command("type", text="powershell"), mode="drive", window=NOTEPAD).decision == "allow"


# --------------------------------------------------------------------------- C1.3 a key press is typed text too


def test_a_pressed_character_counts_as_typed_text():
    ctx = TurnContext(mode="drive")
    Executor._note_text(parse_line('type "rd /"'), ctx)
    Executor._note_text(parse_line("press s"), ctx)
    assert ctx.recent_text == "rd /s"
    # Without the pressed "s" the line read "rd / /q c:\x", and Enter ran it.
    assert check("press enter", recent_text=ctx.recent_text + " /q c:\\x").decision == "deny"
    assert check("press enter", recent_text="rd / /q c:\\x").decision == "allow"
    Executor._note_text(parse_line("press space"), ctx)
    Executor._note_text(parse_line("press backspace"), ctx)
    Executor._note_text(parse_line("press ctrl+s"), ctx)
    assert ctx.recent_text == "rd /s"
    Executor._note_text(parse_line('type "x\\r"'), ctx)
    assert ctx.recent_text == ""


# --------------------------------------------------------------------------- C1.4 glued cmd switches, -enc:


@pytest.mark.parametrize("text", [
    "rd/s/q C:\\x", "RD/S/Q c:\\Users", "del/s/q c:\\temp", "erase/s c:\\x", "rmdir/s c:\\data",
    "cmd /c rd/s/q %userprofile%", "shutdown/s /t 0", "shutdown/r", "cipher/w:c:\\", "cipher.exe/w:d:",
    "powershell -enc:AAAA", "powershell -e:AAAA", "pwsh -EncodedCommand:AAAA", "powershell /enc AAAA",
    "powershell \u2013enc AAAA",
])
def test_glued_switches_and_colon_flags_are_refused(text):
    assert GATE.check(Command("type", text=text), mode="drive").decision == "deny", text


@pytest.mark.parametrize("text", ["dir/s", "cd/d c:\\x", "rd /q c:\\x\\empty", "see the docs/api page",
                                  "powershell -noprofile", "echo a/b/c"])
def test_ordinary_slashes_stay_allowed(text):
    assert GATE.check(Command("type", text=text), mode="drive").decision == "allow", text


def test_open_shutdown_with_a_glued_switch_is_refused():
    assert opened("shutdown/s").decision == "deny"


# --------------------------------------------------------------------------- C1.5 Dutch captions


@pytest.mark.parametrize("name, risk", [("Verzenden", "send"), ("Versturen", "send"), ("Verwijderen", "delete"),
                                        ("Prullenbak legen", "delete"), ("Betalen", "pay"), ("Nu kopen", "pay"),
                                        ("Afrekenen", "pay"), ("Bestelling plaatsen", "pay")])
def test_dutch_captions_name_their_risk(name, risk):
    assert label_risk(name) == risk
    assert check("click #1", element=Element(n=1, role="button", name=name)).risk == risk


def test_dutch_sign_in_and_near_misses():
    assert check("click #1", element=Element(n=1, role="button", name="Inloggen"),
                 recent_text="sam@example.com").risk == "credentials"
    for name in ("Verzonden", "Verwijderd", "Opmaak wissen", "Opslaan", "Annuleren"):
        assert label_risk(name) == "", name


# --------------------------------------------------------------------------- C2 the open target as written


@pytest.mark.parametrize("target", ["Command Prompt", "Windows PowerShell", "Terminal", "Windows Terminal",
                                    "launch powershell", "run cmd", "%COMSPEC%", "Registry Editor",
                                    "cmd/c calc", "Device Manager", "Task Scheduler app"])
def test_shells_and_tools_by_their_friendly_names_ask(target):
    verdict = opened(target)
    assert (verdict.decision, verdict.risk) == ("confirm", "system"), target


@pytest.mark.parametrize("target", ["ms-msdt:/id%20PCWDiagnostic", "search-ms:query=x&crumb=location:\\\\evil",
                                    "ms-officecmd:{}", "ms-appinstaller:?source=https://x/y.msix",
                                    "javascript:alert(1)", "vbscript:x"])
def test_link_types_used_to_run_code_are_refused(target):
    verdict = opened(target)
    assert verdict.decision == "deny" and "will not open" in verdict.reason, target


@pytest.mark.parametrize("target", ["zoommtg:join?confno=1", "shell:startup", "ftp://example.com/x",
                                    "file://evil/share/doc.docm", "\\\\server\\share\\report.docx",
                                    "//server/share/x.pdf", "file:////server/x.txt"])
def test_other_link_types_and_network_shares_ask(target):
    verdict = opened(target)
    assert (verdict.decision, verdict.risk) == ("confirm", "system"), target


@pytest.mark.parametrize("target", ["https://example.com", "http://example.com/a b", "mailto:a@b.com",
                                    "ms-settings:display", "ms-windows-store:", "localhost:3000", "Notepad",
                                    "Excel", "file:///C:/Users/me/notes.txt", "C:\\Users\\me\\report.docx",
                                    "Word: report", "Downloads"])
def test_everyday_targets_stay_one_step(target):
    assert opened(target).decision == "allow", target


def test_remote_targets_are_recognised():
    assert opens_remote("\\\\server\\share") and opens_remote("file://host/x") and opens_remote("//h/s")
    for local in ("C:\\x", "file:///C:/x", "file://localhost/C:/x", "notepad", "https://x.com"):
        assert not opens_remote(local), local


# --------------------------------------------------------------------------- C2 what the target resolves to


@pytest.mark.parametrize("resolved, link", [
    (("exe", r"C:\Windows\System32\cmd.exe", "Foo"), ""),
    (("exe", r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe", "Bar"), ""),
    (("shortcut", r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs\Registry Editor.lnk", "Registry Editor"), ""),
    (("shortcut", r"C:\Start Menu\Programs\Helper.lnk", "Helper"),
     r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"),
    (("shortcut", r"C:\Start Menu\Programs\Tool.lnk", "Tool"), r"C:\tools\run.bat"),
    (("aumid", "Microsoft.WindowsTerminal_8wekyb3d8bbwe!App", "Terminal"), ""),
    (("aumid", "CanonicalGroupLimited.Ubuntu_79rhkp1fndgsc!ubuntu", "Ubuntu"), ""),
    (("uri", "zoommtg:", "Zoom"), ""),
])
def test_what_an_innocent_name_resolves_to_is_judged(resolved, link):
    verdict = opened("my helper", resolved=resolved, link=link)
    assert (verdict.decision, verdict.risk) == ("confirm", "system"), resolved


def test_a_name_that_resolves_to_a_dangerous_link_is_refused():
    assert opened("help", resolved=("uri", "ms-msdt:/id", "help")).decision == "deny"


@pytest.mark.parametrize("resolved, link", [
    (("exe", r"C:\Windows\System32\notepad.exe", "Notepad"), ""),
    (("shortcut", r"C:\Start Menu\Programs\Excel.lnk", "Excel"), r"C:\Program Files\Microsoft Office\EXCEL.EXE"),
    (("aumid", "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App", "Calculator"), ""),
    (("uri", "ms-settings:", "Settings"), ""),
    (("folder", r"C:\Users\me\Downloads", "Downloads"), ""),
    (("url", "https://example.com", "example.com"), ""),
])
def test_everyday_resolutions_stay_one_step(resolved, link):
    assert opened(resolved[2], resolved=resolved, link=link).decision == "allow"


# --------------------------------------------------------------------------- the executor, driven by fakes


class Shell:
    def __init__(self, resolved=None):
        self.window = WindowInfo(hwnd=100, pid=1, app="fixture", title="Fixture", rect=(0, 0, 800, 600))
        self.front = 100
        self.resolved = resolved
        self.resolve_calls: list[str] = []
        self.launched: list[tuple] = []
        self.opened: list[str] = []
        self.under: WindowInfo | None = None  # what window_at reports
        self.activations = 0

    def foreground(self):
        return self.window

    def is_foreground(self, hwnd):
        return hwnd == self.front

    def window_at(self, sx, sy, *, include_own=False):
        return self.under or self.window

    def activate(self, hwnd):
        self.activations += 1
        self.front = hwnd
        return True

    def resolve(self, target):
        self.resolve_calls.append(target)
        return self.resolved

    def shortcut_target(self, lnk):
        return ""

    def open(self, target, *, activate=True):
        self.opened.append(target)
        return ActionResult(ok=True, via="shell")

    def open_resolved(self, target, hit, *, activate=True):
        if hit is None:
            return ActionResult(ok=False, via="shell", error="no_target")
        self.launched.append(hit)
        return ActionResult(ok=True, via="shell")


class Elements:
    def __init__(self):
        self.focused = None
        self.acts = []

    def focused_element(self, frame, hwnd):
        return self.focused

    def is_current(self, element):
        return True

    def act(self, element, action, text=""):
        self.acts.append((element.n, action, text))
        return ActionResult(ok=True, via="uia-" + action)


class Input:
    def __init__(self, held=()):
        self.events = []
        self._held = tuple(held)

    def post(self, events):
        self.events.extend(events)

    def release_all(self):
        pass

    def held(self):
        return self._held, ()


class Monitor:
    def healthy(self):
        return True

    def probe(self, keyboard=True):
        return True

    def held_modifiers(self):
        return frozenset()


class Capture:
    def __init__(self, pos=(10, 10)):
        self.pos = pos

    def cursor_pos(self):
        return self.pos


class Events:
    def __init__(self, approve=True):
        self.approve = approve
        self.confirms = []

    def state(self, *a, **k):
        pass

    def target(self, *a, **k):
        pass

    def say(self, *a):
        pass

    async def confirm(self, request):
        self.confirms.append(request)
        return self.approve


FRAME = Frame(jpeg=b"", width=800, height=600, region=(0, 0, 800, 600), display_id=1, seq=1)


def executor(*, shell=None, elements=None, inp=None, capture=None, approve=True, **settings):
    s = Settings()
    for k, v in settings.items():
        setattr(s, k, v)
    ev = Events(approve)
    ex = Executor(settings=s, capture=capture or Capture(), elements=elements or Elements(), shell=shell or Shell(),
                  input_backend=inp or Input(), monitor=Monitor(), gate=SafetyGate(), events=ev)
    return ex, ev


def run(ex, line, ctx):
    return asyncio.run(ex.run(parse_line(line), ctx))


def test_move_then_a_bare_click_on_send_asks():
    table = ElementTable(elements=[send()])
    ex, ev = executor(capture=Capture(pos=(50, 20)), approve=False)
    ctx = TurnContext(mode="drive", frame=FRAME, table=table, window=Shell().window)
    for line in ("click", "hold mouse", "release mouse"):
        ev.confirms.clear()
        result = run(ex, line, ctx)
        assert result.error == "cancelled" and ev.confirms and ev.confirms[0]["kind"] == "risk", line
    assert ex.input.events == []


def test_hold_win_then_press_r_asks():
    ex, ev = executor(inp=Input(held=("win",)), approve=False)
    result = run(ex, "press r", TurnContext(mode="drive", frame=FRAME, window=Shell().window))
    assert result.error == "cancelled" and "Run dialog" in str(ev.confirms[0]["detail"])


def test_open_launches_exactly_what_the_gate_judged():
    shell = Shell(resolved=("exe", r"C:\Windows\System32\cmd.exe", "Command Prompt"))
    ex, ev = executor(shell=shell, approve=False)
    result = run(ex, 'open "Command Prompt"', TurnContext(mode="drive"))
    assert result.error == "cancelled" and shell.launched == [] and shell.opened == []
    ev.approve = True
    assert run(ex, 'open "Command Prompt"', TurnContext(mode="drive")).ok
    assert shell.launched == [("exe", r"C:\Windows\System32\cmd.exe", "Command Prompt")]
    assert shell.opened == []  # never resolved a second time


def test_open_of_an_everyday_app_is_one_step():
    shell = Shell(resolved=("exe", r"C:\Windows\System32\notepad.exe", "Notepad"))
    ex, ev = executor(shell=shell)
    assert run(ex, 'open "notepad"', TurnContext(mode="background")).ok
    assert ev.confirms == [] and shell.launched == [("exe", r"C:\Windows\System32\notepad.exe", "Notepad")]


def test_a_network_share_is_not_touched_before_the_users_yes():
    shell = Shell(resolved=("path", r"\\server\share\x.docx", "x.docx"))
    ex, ev = executor(shell=shell, approve=False)
    assert run(ex, 'open "\\\\\\\\server\\\\share\\\\x.docx"', TurnContext(mode="drive")).error == "cancelled"
    assert shell.resolve_calls == [] and shell.launched == []
    ev.approve = True
    assert run(ex, 'open "\\\\\\\\server\\\\share\\\\x.docx"', TurnContext(mode="drive")).ok
    assert shell.resolve_calls and shell.launched


def test_a_name_not_found_launches_nothing():
    shell = Shell(resolved=None)
    ex, _ = executor(shell=shell)
    assert run(ex, 'open "nothing here"', TurnContext(mode="drive")).error == "no_target"
    assert shell.opened == [] and shell.launched == []


# --------------------------------------------------------------------------- H10 instant commands


def test_an_instant_command_respects_never_use_the_mouse():
    ex, ev = executor(drive_fallback="never")
    ctx = TurnContext(mode="background", frame=FRAME, window=Shell().window, user_directed=True)
    result = run(ex, "press ctrl+t", ctx)
    assert result.error == "needs_drive" and ex.input.events == [] and ev.confirms == []


def test_an_instant_command_still_needs_no_extra_yes():
    ex, ev = executor(drive_fallback="session")
    ctx = TurnContext(mode="background", frame=FRAME, window=Shell().window, user_directed=True)
    assert run(ex, "press ctrl+t", ctx).ok
    assert ev.confirms == [] and any(e.kind == "key_down" for e in ex.input.events)


# --------------------------------------------------------------------------- H6.1 focus read after activation


class LateFocus(Elements):
    """Focus is in Voxling's panel until the target window comes forward."""

    def __init__(self, shell, element):
        super().__init__()
        self.shell, self.element = shell, element

    def focused_element(self, frame, hwnd):
        return self.element if self.shell.front == hwnd else None


def test_a_password_field_is_found_after_the_window_comes_forward():
    from voxling.core.redact import forget_secrets, scrub

    shell = Shell()
    shell.front = 999  # Voxling's panel is in front
    field = Element(n=0, role="field", name="Password", secure=True, actions=frozenset({"set_value"}))
    ex, ev = executor(shell=shell, elements=LateFocus(shell, field), approve=False)
    ctx = TurnContext(mode="drive", frame=FRAME, window=shell.window)
    try:
        result = run(ex, 'type "hunter2-secret"', ctx)
        assert result.error == "cancelled" and ex.input.events == []
        assert ev.confirms and "password" in ev.confirms[0]["title"] and "hunter2" not in ev.confirms[0]["title"]
        assert ctx.secure_target and "hunter2-secret" not in scrub("it was hunter2-secret")
    finally:
        forget_secrets()


def test_a_focused_send_button_is_found_after_the_window_comes_forward():
    shell = Shell()
    shell.front = 999
    ex, ev = executor(shell=shell, elements=LateFocus(shell, send()), approve=False)
    result = run(ex, "press enter", TurnContext(mode="drive", frame=FRAME, window=shell.window))
    assert result.error == "cancelled" and ex.input.events == []


def test_plain_typing_after_activation_is_not_held_up():
    shell = Shell()
    shell.front = 999
    field = Element(n=0, role="field", name="Search", actions=frozenset({"set_value"}))
    ex, ev = executor(shell=shell, elements=LateFocus(shell, field))
    assert run(ex, 'type "weather"', TurnContext(mode="drive", frame=FRAME, window=shell.window)).ok
    assert ev.confirms == []


# --------------------------------------------------------------------------- Medium: the click hit-test


def test_a_click_never_lands_on_voxlings_own_or_an_admin_window():
    shell = Shell()
    ex, _ = executor(shell=shell)
    ctx = TurnContext(mode="drive", frame=FRAME, window=shell.window)
    shell.under = WindowInfo(hwnd=7, app="voxling", own=True)
    assert run(ex, "click 10 10", ctx).error == "denied"
    shell.under = WindowInfo(hwnd=8, app="taskmgr", elevated=True)
    assert run(ex, "click 10 10", ctx).error == "elevated_window"
    assert ex.input.events == []
    shell.under = None
    assert run(ex, "click 10 10", ctx).ok and ex.input.events


# --------------------------------------------------------------------------- Medium: is_noise and "lock it"


@pytest.mark.parametrize("line", ["Click:", "Done:", "Press:", "  done:  ", "Open:"])
def test_a_bare_verb_label_is_noise(line):
    assert is_noise(line)


def test_real_commands_are_not_noise():
    for line in ("done", "click", 'done "ok"', "done Here is what I did:"):
        assert not is_noise(line), line


@pytest.mark.parametrize("text", ["lock it", "lock this", "Lock that.", "please lock it"])
def test_lock_with_a_pointing_word_is_left_to_the_model(text):
    assert match_instant(text) is None


@pytest.mark.parametrize("text", ["lock", "lock the screen", "lock my pc", "lock computer", "please lock the pc"])
def test_lock_the_pc_stays_instant(text):
    assert match_instant(text) == ["press win+l"]


# --------------------------------------------------------------------------- shell.py: the launch and H24


windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows shell")


def test_links_are_handed_over_as_one_address():
    from voxling.win.shell import launch_link

    assert launch_link('https://x.com/a b"c') == "https://x.com/a%20b%22c"
    assert launch_link("mailto:a@b.com?subject=Hi there") == "mailto:a@b.com?subject=Hi%20there"


class _Captured:
    def __init__(self):
        self.info = None


def _fake_launch_api(captured):
    def shell_execute(ref):
        info = ref._obj
        captured.info = {"verb": info.lpVerb, "file": info.lpFile, "params": info.lpParameters,
                         "dir": info.lpDirectory}
        return 1

    return SimpleNamespace(
        user32=SimpleNamespace(AllowSetForegroundWindow=lambda *_: 1),
        shell32=SimpleNamespace(ShellExecuteExW=shell_execute),
        ole32=SimpleNamespace(CoInitializeEx=lambda *_: 1, CoUninitialize=lambda: None),
    )


@windows_only
@pytest.mark.parametrize("kind, value", [("exe", r"C:\Windows\System32\notepad.exe"),
                                         ("path", r"C:\Users\me\Downloads\report.docx"),
                                         ("aumid", "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"),
                                         ("url", "https://example.com/a b")])
def test_the_launch_uses_open_a_safe_folder_and_the_real_explorer(monkeypatch, kind, value):
    from voxling.win import shell as sh

    captured = _Captured()
    monkeypatch.setattr(sh, "_api", lambda: _fake_launch_api(captured))
    sh.WindowsShell(warm_index=False)._launch(kind, value, activate=False)
    info = captured.info
    assert info["dir"] == os.path.expanduser("~")  # never the Downloads folder of the file
    assert info["verb"] == (None if kind == "path" else "open")
    if kind == "aumid":
        windir = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
        assert info["file"].lower() == os.path.join(windir, "explorer.exe").lower()
        assert info["params"] == '"shell:AppsFolder\\' + value + '"'
    if kind == "url":
        assert info["file"] == "https://example.com/a%20b"


def test_open_resolved_launches_the_given_hit_only(monkeypatch):
    from voxling.win.shell import WindowsShell

    launched = []
    monkeypatch.setattr(WindowsShell, "_launch", lambda self, kind, value, activate: launched.append((kind, value)))
    s = WindowsShell(warm_index=False)
    assert s.open_resolved("x", None).error == "no_target" and launched == []
    assert s.open_resolved("Calc", ("exe", r"C:\Windows\System32\calc.exe", "Calculator")).ok
    assert launched == [("exe", r"C:\Windows\System32\calc.exe")]


def _fake_window_api(pids, *, core=2):
    def thread_pid(hwnd, ref):
        if ref is not None:
            ref._obj.value = pids.get(int(hwnd), 0)
        return 1

    return SimpleNamespace(
        user32=SimpleNamespace(
            GetWindowThreadProcessId=thread_pid, FindWindowExW=lambda *a: core, GetWindowTextLengthW=lambda h: 0,
            GetWindowTextW=lambda *a: 0, GetWindowRect=lambda *a: 0, GetAncestor=lambda *a: 0),
        kernel32=SimpleNamespace(GetCurrentProcessId=lambda: 4242),
        dwmapi=None,
    )


@windows_only
def test_an_elevated_store_app_is_reported_elevated(monkeypatch):
    from voxling.win.shell import WindowsShell

    s = WindowsShell(warm_index=False)
    facts = {10: ("applicationframehost", False), 20: ("", True)}  # the app itself cannot be opened
    monkeypatch.setattr(s, "_process_facts", lambda L, pid: facts[pid])
    info = s._info(_fake_window_api({1: 10, 2: 20}), 1)
    assert info.elevated is True


@windows_only
def test_a_process_that_cannot_be_opened_fails_closed():
    from voxling.win.shell import WindowsShell

    def open_process(*_):
        ctypes.set_last_error(87)  # ERROR_INVALID_PARAMETER, not "access denied"
        return None

    L = SimpleNamespace(kernel32=SimpleNamespace(OpenProcess=open_process))
    s = WindowsShell(warm_index=False)
    assert s._process_facts(L, 31337) == ("", True)


@windows_only
def test_a_null_sid_answer_reads_as_unknown_integrity():
    from voxling.win import shell as sh

    def token_info(token, cls, buf, size, ref):
        if buf is None:
            ref._obj.value = 16
            return 0
        ctypes.c_void_p.from_buffer(buf).value = 0x1234  # a SID pointer
        return 1

    def open_token(handle, access, ref):
        ref._obj.value = 1
        return 1

    L = SimpleNamespace(
        advapi32=SimpleNamespace(OpenProcessToken=open_token, GetTokenInformation=token_info,
                                 GetSidSubAuthorityCount=lambda sid: ctypes.POINTER(ctypes.c_ubyte)(),
                                 GetSidSubAuthority=lambda sid, i: ctypes.POINTER(ctypes.c_ulong)()),
        kernel32=SimpleNamespace(CloseHandle=lambda h: 1),
    )
    assert sh._token_integrity(L, 1) is None


# --------------------------------------------------------------------------- coordinator follow-ups


def test_a_paste_into_a_password_field_is_typed_not_put_on_the_clipboard():
    shell = Shell()
    field = Element(n=1, role="field", name="Password", secure=True, rect=(0, 0, 100, 40),
                    screen_rect=(0, 0, 100, 40), actions=frozenset({"focus"}))
    ex, ev = executor(shell=shell)
    ctx = TurnContext(mode="drive", frame=FRAME, table=ElementTable(elements=[field]), window=shell.window)
    assert run(ex, 'paste #1 "hunter2-secret"', ctx).ok
    kinds = [e.kind for e in ex.input.events]
    assert "paste" not in kinds and "text" in kinds
    # An ordinary field still takes a paste.
    ex2, _ = executor(shell=shell)
    plain = Element(n=1, role="field", name="Notes", rect=(0, 0, 100, 40), screen_rect=(0, 0, 100, 40))
    ctx2 = TurnContext(mode="drive", frame=FRAME, table=ElementTable(elements=[plain]), window=shell.window)
    assert run(ex2, 'paste #1 "a\\tb"', ctx2).ok
    assert "paste" in [e.kind for e in ex2.input.events]


def test_blocked_input_releases_whatever_is_held():
    from voxling.core.types import InputBlocked

    class Blocking(Input):
        released = 0

        def post(self, events):
            raise InputBlocked("blocked")

        def release_all(self):
            self.released += 1

    inp = Blocking()
    ex, _ = executor(inp=inp)
    result = run(ex, "hold shift", TurnContext(mode="drive", frame=FRAME, window=Shell().window))
    assert result.error == "elevated_window" and inp.released == 1
