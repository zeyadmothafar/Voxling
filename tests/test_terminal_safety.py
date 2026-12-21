"""Terminals built into other apps, "copy" meaning only copy, winget through apps.install (20 Dec 2026).

The user asked "copy the Grok Build install command for PowerShell"; Voxling clicked into the Claude app's
terminal panel (xterm.js), typed ``winget install xai.grok`` (a guessed id) and pressed Enter, with no question.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tests.test_audit2_safety import FRAME, Capture, Elements, Events, Input, Monitor, Shell
from voxling.brain.executor import Executor, TurnContext
from voxling.core.commands import parse_line
from voxling.core.config import Settings
from voxling.core.safety import SafetyGate, asks_only_to_copy, in_terminal, terminal_reason, types_into_shell
from voxling.core.types import Command, Element, WindowInfo

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "uia_terminals.json").read_text(encoding="utf-8"))
CLAUDE = WindowInfo(hwnd=7, pid=70, app="claude", title="Claude")
VSCODE = WindowInfo(hwnd=8, pid=80, app="code", title="proj - Visual Studio Code")
POWERSHELL = WindowInfo(hwnd=9, pid=90, app="powershell", title="Windows PowerShell")
GUESS = "winget install xai.grok"


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- telling a terminal by its controls


def test_the_real_vscode_terminal_is_a_terminal():
    assert terminal_reason(FIXTURES["vscode_terminal_focus"]) == "xterm"
    # its parents alone say so too ("terminal xterm focus", "integrated-terminal")
    assert terminal_reason(FIXTURES["vscode_terminal_focus"][1:]) == "xterm"


def test_xterm_js_in_any_electron_app_is_a_terminal():
    assert terminal_reason(FIXTURES["xterm_default"]) == "xterm"  # the Claude app, Cursor, Hyper, Tabby
    # without the classes: the name of xterm.js's input box, or a role description
    assert terminal_reason([{"class": "", "name": "Terminal input", "type": "edit", "role": "textbox"}]) == "name"
    assert terminal_reason([{"class": "x", "name": "", "type": "edit"}, {"class": "y", "type": "terminal"}]) == "role"
    assert terminal_reason([{"class": "", "name": "", "type": "edit"}, {"name": "Terminal", "type": "pane"}]) == "panel"


@pytest.mark.parametrize("chain", [c for c in FIXTURES["vscode_other_controls"] + FIXTURES["claude_app_controls"]
                                   if c[0]["type"] != "text"])  # (a line of the terminal's own text is in it)
def test_controls_that_only_mention_a_terminal_are_not_one(chain):
    # VS Code's "Terminal" menu and tab, "Kill Terminal"; the Claude app's "Side panel, Terminal" button and a
    # sidebar link titled "Never type into a terminal unasked..."
    assert terminal_reason(chain) == ""


def test_console_windows_are_terminals_by_their_class():
    for cls in FIXTURES["window_classes"].values():  # ConsoleWindowClass (cmd), mintty (Git Bash)
        assert terminal_reason((), cls) == "window"
    assert terminal_reason((), "CASCADIA_HOSTING_WINDOW_CLASS") == "window"  # Windows Terminal
    assert terminal_reason((), "Chrome_WidgetWin_1") == ""


def test_in_terminal_needs_a_sign_where_types_into_shell_is_careful():
    assert in_terminal(CLAUDE, None, terminal=True) and types_into_shell(CLAUDE, None, terminal=True)
    assert not in_terminal(CLAUDE) and not types_into_shell(CLAUDE)  # the Claude app's chat box
    assert in_terminal(POWERSHELL) and in_terminal(WindowInfo(hwnd=1, app="WindowsTerminal"))
    assert not in_terminal(None)  # unknown: the command rules apply, but it does not count as a terminal
    named = Element(n=1, role="field", name="Terminal 1, powershell")
    assert in_terminal(VSCODE, named)


# --------------------------------------------------------------------------- the gate


@pytest.mark.parametrize("gate", [SafetyGate(), SafetyGate(allow_all=True), SafetyGate(confirmations=False)],
                         ids=["asks", "allow-everything", "confirmations-off"])
def test_typing_into_a_detected_terminal_asks_with_the_exact_text(gate):
    verdict = gate.check(Command("type", text=GUESS), mode="drive", window=CLAUDE, terminal=True)
    assert verdict.decision == "confirm" and GUESS in verdict.reason and not verdict.waived
    pasted = gate.check(parse_line(f'paste "{GUESS}"'), mode="drive", window=VSCODE, terminal=True)
    assert pasted.decision == "confirm" and "paste" in pasted.reason and GUESS in pasted.reason


@pytest.mark.parametrize("gate", [SafetyGate(), SafetyGate(allow_all=True), SafetyGate(confirmations=False)],
                         ids=["asks", "allow-everything", "confirmations-off"])
def test_enter_after_typing_into_a_shell_asks_showing_the_command(gate):
    for window, terminal in ((CLAUDE, True), (POWERSHELL, False)):
        verdict = gate.check(parse_line("press enter"), mode="drive", window=window, recent_text=GUESS,
                             terminal=terminal)
        assert verdict.decision == "confirm" and GUESS in verdict.reason, window.app
    blind = gate.check(parse_line("press enter"), mode="drive", window=CLAUDE, terminal=True)
    assert blind.decision == "confirm" and "command line" in blind.reason  # nothing typed: still runs what is there
    assert gate.check(parse_line("press ctrl+v"), mode="drive", window=CLAUDE, terminal=True).decision == "confirm"
    assert gate.check(parse_line("press tab"), mode="drive", window=CLAUDE, terminal=True).decision == "allow"


def test_the_claude_app_chat_box_is_not_a_terminal():
    gate = SafetyGate()
    assert gate.check(Command("type", text=GUESS), mode="drive", window=CLAUDE).decision == "allow"
    assert gate.check(Command("type", text="hello"), mode="drive", window=VSCODE).decision == "allow"


def test_a_dangerous_line_is_still_refused_in_an_embedded_terminal():
    verdict = SafetyGate().check(Command("type", text="rd /s /q c:\\"), mode="drive", window=VSCODE, terminal=True)
    assert verdict.decision == "deny"
    enter = SafetyGate().check(parse_line("press enter"), mode="drive", window=VSCODE, recent_text="rd /s /q c:\\",
                               terminal=True)
    assert enter.decision == "deny"


def test_practice_still_only_describes():
    verdict = SafetyGate().check(Command("type", text=GUESS), mode="dry-run", window=CLAUDE, terminal=True)
    assert verdict.decision == "allow"


# --------------------------------------------------------------------------- the executor reads the focus


class TerminalElements(Elements):
    def __init__(self, reason="xterm"):
        super().__init__()
        self.reason = reason
        self.asked: list[int] = []

    def focus_terminal(self, hwnd):
        self.asked.append(hwnd)
        return self.reason


def _executor(*, approve=False, reason="xterm", allow_all=""):
    s = Settings()
    if allow_all:
        s.allow_all = allow_all
    ev = Events(approve)
    shell = Shell()
    shell.window = CLAUDE
    shell.front = CLAUDE.hwnd
    elements = TerminalElements(reason)
    ex = Executor(settings=s, capture=Capture(), elements=elements, shell=shell, input_backend=Input(),
                  monitor=Monitor(), gate=SafetyGate(allow_all=bool(allow_all)), events=ev)
    return ex, ev, elements


def _ctx(**kw):
    return TurnContext(mode="drive", frame=FRAME, window=CLAUDE, drive_ok=True, **kw)


def test_typing_into_the_claude_apps_terminal_asks_and_a_no_types_nothing():
    ex, ev, elements = _executor(approve=False)
    res = run(ex.run(Command("type", text=GUESS), _ctx()))
    assert not res.ok and res.error == "cancelled"
    assert ev.confirms and GUESS in str(ev.confirms[0]["detail"])
    assert elements.asked == [CLAUDE.hwnd] and not ex.input.events


def test_enter_in_the_claude_apps_terminal_asks_even_with_allow_everything():
    ex, ev, _e = _executor(approve=False, allow_all="session")
    res = run(ex.run(parse_line("press enter"), _ctx(recent_text=GUESS)))
    assert not res.ok and res.error == "cancelled" and ev.confirms and not ex.input.events


def test_without_a_terminal_typing_in_the_claude_app_does_not_ask():
    ex, ev, _e = _executor(approve=False, reason="")
    res = run(ex.run(Command("type", text="hello"), _ctx()))
    assert res.ok and not ev.confirms


# --------------------------------------------------------------------------- "copy" means only copy


@pytest.mark.parametrize("request_text,only", [
    ("copy the Grok Build install command for PowerShell", True),
    ("Copy the install command", True),
    ("انسخ أمر التثبيت", True),
    ("copie la commande d'installation", True),
    ("kopieer het installatiecommando", True),
    ("copy it and paste it in PowerShell", False),
    ("انسخ الأمر والصقه في الطرفية", False),
    ("copy the command into the terminal", False),
    ("run the install command", False),
    ("type the install command", False),
    ("", False),
])
def test_what_counts_as_a_request_only_to_copy(request_text, only):
    assert asks_only_to_copy(request_text) is only


def test_a_copy_request_never_types_into_a_terminal():
    ex, ev, _e = _executor(approve=True)
    res = run(ex.run(Command("type", text=GUESS), _ctx(request="copy the Grok Build install command for PowerShell")))
    assert not res.ok and res.error == "denied" and "copy" in res.detail.lower()
    assert not ev.confirms and not ex.input.events, "refused before any question"


def test_after_copying_a_copy_request_types_and_pastes_nowhere():
    ex, ev, _e = _executor(approve=True, reason="")
    ctx = _ctx(request="copy the install command")
    copied = run(ex.run(parse_line("press ctrl+c"), ctx))
    assert copied.ok and ctx.copied
    for line in ('type "winget install xAI.GrokBuild"', 'paste "x"', "press ctrl+v"):
        res = run(ex.run(parse_line(line), ctx))
        assert not res.ok and res.error == "denied", line
    # Enter in a dialog is not typing: it goes on; in a terminal it would run the line, so it is refused
    assert run(ex.run(parse_line("press enter"), ctx)).ok
    ex2, _ev2, _e2 = _executor(approve=True)
    assert run(ex2.run(parse_line("press enter"), _ctx(request="copy the install command"))).error == "denied"
    # a new request that asks to paste is another matter
    ctx2 = _ctx(request="now paste it into Notepad", copied=True)
    assert run(ex.run(parse_line('type "hello"'), ctx2)).ok


def test_before_copying_a_copy_request_may_still_type_a_search():
    ex, ev, _e = _executor(approve=True, reason="")
    res = run(ex.run(parse_line('type "grok build install"'), _ctx(request="copy the Grok Build install command")))
    assert res.ok


def test_clipboard_set_marks_the_request_copied():
    ctx = _ctx(request="copy it")
    ctx.skill_out = {"skill": "clipboard.set", "status": "done", "ok": True}
    assert Executor._copies(Command("do", text='clipboard.set {"text": "x"}'), ctx)
    assert Executor._copies(Command("click", text="Copy"), ctx)
    assert not Executor._copies(parse_line("press ctrl+v"), ctx)


def test_the_live_tools_reset_the_copy_on_a_new_line():
    import inspect

    from voxling.brain.live import tools

    src = inspect.getsource(tools.LiveTools.on_user_line) if hasattr(tools, "LiveTools") else inspect.getsource(tools)
    assert "self._copied = False" in src
    assert 'out.get("skill") == "clipboard.set"' in inspect.getsource(tools)


def test_the_prompts_say_copy_means_copy_and_apps_install_is_the_winget_route():
    from voxling.brain import prompt
    from voxling.brain.live import prompt as live_prompt

    rule = prompt.INSTALLS_RULE
    assert '"Copy" means only copy' in rule and "clipboard.set" in rule
    assert "never guess a package id" in rule and "command.run refuses it" in rule
    assert "connections.setup" in rule and "voxling.settings" in rule and "Claude app" in rule
    from voxling.brain.live import topics

    assert "INSTALLS_RULE" in Path(topics.__file__).read_text(encoding="utf-8")  # live: the rules tool
    assert prompt.INSTALLS_RULE in topics.RULES["installs"]


# --------------------------------------------------------------------------- winget only through apps.install


@pytest.mark.parametrize("command", [
    "winget install xai.grok", "winget install --id xAI.GrokBuild -e", "winget upgrade --all", "winget uninstall vlc",
    "winget rm vlc", "winget add Git.Git", "& winget.exe install foo", "Get-Date; winget install foo",
    "C:\\Users\\me\\AppData\\Local\\Microsoft\\WindowsApps\\winget.exe install foo",
])
def test_command_run_sends_winget_changes_to_apps_install(command):
    from voxling.skills.command import USE_APPS_INSTALL, command_risk

    risk = command_risk(command)
    assert risk.level == "deny" and risk.reason == USE_APPS_INSTALL and "apps.install" in risk.reason


@pytest.mark.parametrize("command", ["winget search grok", "winget list", "winget show xAI.GrokBuild"])
def test_reading_winget_still_runs_with_a_yes(command):
    from voxling.skills.command import command_risk

    assert command_risk(command).level == "confirm"
