"""Remove everything Vayke keeps for the signed-in user: what "Remove my data too" means when
Vayke is uninstalled (``vayke-cli.exe --remove-user-data``, run by the uninstaller).

That is the settings folder (%APPDATA%\\Vayke: settings, preferences, window state), the data
folder (%LOCALAPPDATA%\\Vayke: history, memory, logs, generated COM code), the keys saved in
Windows Credential Manager (``Vayke:*``) and the "start with Windows" entry. Nothing else.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path


def user_data_paths() -> list[Path]:
    """The folders (or, with VAYKE_HOME, the files and folder) that hold the user's data. Not created."""
    override = os.environ.get("VAYKE_HOME")
    if override:
        home = Path(override)
        return [home / "settings.json", home / "ui_state.json", home / "data"]
    roaming = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return [roaming / "Vayke", local / "Vayke"]


def remove_user_data(secrets=None, autostart_key: str | None = None) -> list[str]:
    """Delete it all. Returns plain sentences about anything that could not be removed."""
    problems: list[str] = []
    for path in user_data_paths():
        try:
            if path.is_dir():
                shutil.rmtree(path)
            elif path.exists():
                path.unlink()
        except OSError as exc:
            problems.append(f"Could not remove {path}: {exc.strerror or exc}")
    try:
        if secrets is None:
            from ..win.credentials import CredentialStore

            secrets = CredentialStore()
        secrets.delete_all()
    except Exception as exc:
        problems.append(f"Could not remove the saved keys from Windows Credential Manager: {exc}")
    try:
        from ..ui import autostart

        if autostart.current_command(autostart_key) is not None and not autostart.set_enabled(False, autostart_key):
            problems.append("Could not remove Vayke from the programs that start with Windows.")
    except Exception as exc:
        problems.append(f"Could not check the programs that start with Windows: {exc}")
    return problems
