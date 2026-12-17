"""Start Vayke when the user signs in to Windows.

One value named ``Vayke`` under the current user's Run key. Nothing here needs
administrator rights. The key path is a parameter so tests can use a throwaway
key instead of the real one.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "Vayke"


def _quote(path: str) -> str:
    return '"' + path.replace('"', "") + '"'


def command() -> str:
    """The command line that starts Vayke without a console window."""
    from ..core.frozen import app_executable, is_frozen

    if is_frozen():  # Vayke.exe, also when vayke-cli.exe (which has a console) turned this on
        return _quote(str(app_executable()))
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else exe
    return f"{_quote(str(launcher))} -m vayke"


def _winreg():
    if sys.platform != "win32":
        raise OSError("Start with Windows is only available on Windows.")
    import winreg

    return winreg


def current_command(key_path: str | None = None) -> str | None:
    """The command registered to start Vayke, or None."""
    try:
        winreg = _winreg()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path or RUN_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
            value, kind = winreg.QueryValueEx(key, VALUE_NAME)
    except OSError:
        return None
    return str(value) if value else None


def launcher_of(command_line: str) -> str:
    """The program a Run command starts: its first (possibly quoted) word."""
    text = command_line.strip()
    if text.startswith('"'):
        end = text.find('"', 1)
        return text[1:end] if end > 0 else text[1:]
    return text.split(" ", 1)[0]


def is_enabled(key_path: str | None = None) -> bool:
    """True when Vayke will start with Windows.

    A Run value left by an installation that was moved or removed starts
    nothing: that reads as off, so the switch in Settings shows the truth and
    turning it on writes this installation's command."""
    registered = current_command(key_path)
    if registered is None:
        return False
    if is_current(key_path):
        return True
    launcher = os.path.expandvars(launcher_of(registered))
    if not launcher or not any(sep in launcher for sep in ("\\", "/")):
        return True  # a bare program name is found on PATH at sign-in: not ours to judge
    return Path(launcher).exists()


def is_current(key_path: str | None = None) -> bool:
    """True when the registered command starts this installation."""
    registered = current_command(key_path)
    return registered is not None and os.path.normcase(registered) == os.path.normcase(command())


def set_enabled(enabled: bool, key_path: str | None = None) -> bool:
    """Add or remove the Run value. Returns True when the registry now matches."""
    path = key_path or RUN_KEY
    try:
        winreg = _winreg()
        if enabled:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command())
        else:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, VALUE_NAME)
            except FileNotFoundError:
                pass
    except OSError:
        return False
    return (current_command(path) is not None) == enabled
