"""Start Voxling when the user signs in to Windows.

One value named ``Voxling`` under the current user's Run key. Nothing here needs
administrator rights. The app was called Vayke up to 0.4.0 (and Amrak before):
``replace_legacy`` turns a value left under an old name into this one. The key path is a parameter so tests can use a throwaway
key instead of the real one.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "Voxling"
LEGACY_VALUE_NAMES: tuple[str, ...] = ("Vayke", "Amrak")  # the app's old names (core.config.LEGACY_APP_NAMES)


def _quote(path: str) -> str:
    return '"' + path.replace('"', "") + '"'


def command() -> str:
    """The command line that starts Voxling without a console window."""
    from ..core.frozen import app_executable, is_frozen

    if is_frozen():  # Voxling.exe, also when voxling-cli.exe (which has a console) turned this on
        return _quote(str(app_executable()))
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else exe
    return f"{_quote(str(launcher))} -m voxling"


def _winreg():
    if sys.platform != "win32":
        raise OSError("Start with Windows is only available on Windows.")
    import winreg

    return winreg


def current_command(key_path: str | None = None, name: str = VALUE_NAME) -> str | None:
    """The command registered to start Voxling (or, with ``name``, under an old name), or None."""
    try:
        winreg = _winreg()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path or RUN_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
            value, kind = winreg.QueryValueEx(key, name)
    except OSError:
        return None
    return str(value) if value else None


def legacy_names(key_path: str | None = None) -> list[str]:
    """The Run values left under the app's old names (Vayke, Amrak)."""
    return [n for n in LEGACY_VALUE_NAMES if current_command(key_path, n) is not None]


def _delete(winreg, path: str, name: str) -> None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, name)
    except FileNotFoundError:
        pass


def replace_legacy(key_path: str | None = None) -> bool:
    """First start after the rename: a "start with Windows" value left under an old name (it starts
    Vayke.exe or ``-m vayke``) becomes the ``Voxling`` value with this installation's command, so the
    user's choice is kept. Returns True when one was replaced."""
    old = legacy_names(key_path)
    if not old:
        return False
    path = key_path or RUN_KEY
    try:
        winreg = _winreg()
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            if current_command(key_path) is None:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command())
        for name in old:
            _delete(winreg, path, name)
    except OSError:
        return False
    return True


def launcher_of(command_line: str) -> str:
    """The program a Run command starts: its first (possibly quoted) word."""
    text = command_line.strip()
    if text.startswith('"'):
        end = text.find('"', 1)
        return text[1:end] if end > 0 else text[1:]
    return text.split(" ", 1)[0]


def is_enabled(key_path: str | None = None) -> bool:
    """True when Voxling will start with Windows.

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
            for name in (VALUE_NAME, *LEGACY_VALUE_NAMES):  # an old name's value would start it all the same
                _delete(winreg, path, name)
    except OSError:
        return False
    return (current_command(path) is not None) == enabled
