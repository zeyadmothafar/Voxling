"""Remove everything Voxling keeps for the signed-in user: what "Remove my data too" means when
Voxling is uninstalled (``voxling-cli.exe --remove-user-data``, run by the uninstaller).

That is the settings folder (%APPDATA%\\Voxling: settings, preferences, window state), the data
folder (%LOCALAPPDATA%\\Voxling: history, memory, logs, generated COM code), the keys saved in
Windows Credential Manager (``Voxling:*``) and the "start with Windows" entry, and the same under
the app's old names (Vayke, Amrak) where any is left. Nothing else.
"""
from __future__ import annotations

import shutil
from pathlib import Path

from .safe_file import family


def user_data_paths() -> list[Path]:
    """The folders (or, with VOXLING_HOME, the files and folder) that hold the user's data. Not created.

    The folders of the app's old names (Vayke, Amrak) count too: one left behind by the move to the new
    name (core.rename) still holds the user's data."""
    from .config import APP_NAME, LEGACY_APP_NAMES, home_env, local_root, roaming_root

    override = home_env()
    if override:
        home = Path(override)
        files = [home / "settings.json", home / "ui_state.json", home / "connections.json"]
        # with the copies and damaged files kept beside them (core.safe_file)
        return files + [p for f in files for p in family(f) if p != f] + [home / "data"]
    names = (APP_NAME, *LEGACY_APP_NAMES)
    return [roaming_root() / n for n in names] + [local_root() / n for n in names]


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

        registered = autostart.current_command(autostart_key) is not None or autostart.legacy_names(autostart_key)
        if registered and not autostart.set_enabled(False, autostart_key):
            problems.append("Could not remove Voxling from the programs that start with Windows.")
    except Exception as exc:
        problems.append(f"Could not check the programs that start with Windows: {exc}")
    return problems
