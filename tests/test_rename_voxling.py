"""Vayke is now Voxling (0.5.0): what existing users keep, with no action of theirs.

Their folders move to the new name on first start (core.rename, called from core.config), their keys in
Credential Manager move on first use, VAYKE_HOME still works, an old Vayke still running is found instead
of being started beside, the "start with Windows" entry is replaced, and the installer upgrades Vayke in
place. Everything here runs on temporary folders, fake key stores and throwaway registry keys: never the
user's real %APPDATA%, %LOCALAPPDATA% or Credential Manager.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from voxling.core import config, rename, userdata
from voxling.win.credentials import LEGACY_PREFIXES, TARGET_PREFIX, CredentialStore

ROOT = Path(__file__).resolve().parents[1]
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


def _write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _old_profile(root: Path, name: str = "Vayke") -> tuple[Path, Path]:
    """What a Vayke (or Amrak) user has: settings in Roaming, data in Local."""
    roaming, local = root / "Roaming" / name, root / "Local" / name
    _write(roaming / "settings.json", json.dumps({"onboarded": True, "screenshots_show_vayke": False}))
    _write(roaming / "ui_state.json", "{}")
    _write(roaming / "connections.json", '{"enabled": {}}')
    low = name.lower()
    _write(local / f"{low}-memory.json", '{"facts": ["likes tea"]}')
    _write(local / f"{low}.log", "old log")
    _write(local / f"{low}.log.1", "older log")
    for sub in ("runs/2026-12-01.json", "undo/job1.json", "spending/2026-12.json", "workflows/morning.json",
                "attach/copy.docx", "comtypes_gen/_stale.py"):
        _write(local / sub)
    return roaming, local


@pytest.fixture
def profile(tmp_path, monkeypatch):
    """APPDATA and LOCALAPPDATA in a temporary folder, no VOXLING_HOME or VAYKE_HOME, and a fresh move."""
    monkeypatch.delenv("VOXLING_HOME", raising=False)
    monkeypatch.delenv("VAYKE_HOME", raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setattr(config, "_moved", set())
    monkeypatch.setattr(config, "_move_lines", [])
    return tmp_path


# --------------------------------------------------------------------------- the folders


def test_a_vayke_profile_moves_to_voxling_on_first_start(profile):
    old_roaming, old_local = _old_profile(profile)
    assert config.config_dir() == profile / "Roaming" / "Voxling"
    new_roaming, new_local = profile / "Roaming" / "Voxling", profile / "Local" / "Voxling"
    assert not old_roaming.exists() and not old_local.exists(), "renamed in place, not copied"
    assert {p.name for p in new_roaming.iterdir()} >= {"settings.json", "ui_state.json", "connections.json"}
    assert (new_local / "voxling-memory.json").read_text(encoding="utf-8") == '{"facts": ["likes tea"]}'
    assert (new_local / "voxling.log").read_text(encoding="utf-8") == "old log"
    assert (new_local / "voxling.log.1").read_text(encoding="utf-8") == "older log"
    assert not (new_local / "vayke-memory.json").exists() and not (new_local / "vayke.log").exists()
    for sub in ("runs", "undo", "spending", "workflows", "attach"):
        assert any((new_local / sub).iterdir()), sub
    # the settings keep their values, also the one whose name changed
    s = config.load_settings()
    assert s.onboarded is True and s.screenshots_show_voxling is False
    # one line for the log, per folder, handed over once
    lines = config.take_move_report()
    assert len(lines) == 2 and all(line.startswith("moved ") for line in lines)
    assert config.take_move_report() == []
    assert config.log_path() == new_local / "voxling.log"


def test_an_amrak_profile_moves_too(profile):
    _old_profile(profile, "Amrak")
    local = config.data_dir()
    assert local == profile / "Local" / "Voxling"
    assert (local / "voxling-memory.json").is_file() and (local / "voxling.log").is_file()
    assert (profile / "Roaming" / "Voxling" / "settings.json").is_file()
    assert not (profile / "Roaming" / "Amrak").exists()


def test_vayke_wins_over_an_older_amrak_folder_which_is_left_alone(profile):
    _old_profile(profile, "Vayke")
    _write(profile / "Roaming" / "Amrak" / "settings.json", '{"onboarded": false}')
    _write(profile / "Local" / "Amrak" / "runs" / "from-amrak.json")
    config.data_dir()
    assert json.loads((profile / "Roaming" / "Voxling" / "settings.json").read_text(encoding="utf-8"))["onboarded"]
    assert not (profile / "Local" / "Voxling" / "runs" / "from-amrak.json").exists(), "Amrak's history stays out"
    assert (profile / "Roaming" / "Amrak" / "settings.json").is_file(), "never deleted"


def test_both_folders_merge_without_losing_anything(profile):
    old_roaming, old_local = _old_profile(profile)
    new_roaming, new_local = profile / "Roaming" / "Voxling", profile / "Local" / "Voxling"
    _write(new_roaming / "settings.json", '{"onboarded": false}')  # Voxling was started once already
    _write(new_local / "runs" / "new.json", "new run")
    config.config_dir()
    # what the new folder had wins; everything it lacked came over, the memory and log under the new name
    assert json.loads((new_roaming / "settings.json").read_text(encoding="utf-8")) == {"onboarded": False}
    assert (new_roaming / "connections.json").is_file() and (new_roaming / "ui_state.json").is_file()
    assert (new_local / "runs" / "new.json").read_text(encoding="utf-8") == "new run"
    assert (new_local / "runs" / "2026-12-01.json").is_file()
    assert (new_local / "voxling-memory.json").read_text(encoding="utf-8") == '{"facts": ["likes tea"]}'
    assert not (new_local / "comtypes_gen").exists(), "generated code is made again, not copied"
    # The old settings file differs from the new one, so the old Roaming folder stays, untouched.
    assert (old_roaming / "settings.json").is_file()
    # Nothing in the old Local folder differed: everything was copied, so it is gone.
    assert not old_local.exists()
    lines = config.take_move_report()
    assert any("kept" in line and str(old_roaming) in line for line in lines)
    assert any("removed" in line and str(old_local) in line for line in lines)


def test_an_old_folder_that_comes_back_is_not_merged_again(profile):
    _old_profile(profile)
    config.data_dir()
    new_local = profile / "Local" / "Voxling"
    (new_local / "voxling-memory.json").unlink()  # the user cleared their memory in Voxling
    _write(profile / "Local" / "Vayke" / "vayke-memory.json", '{"facts": ["old"]}')  # an old Vayke ran once more
    config._moved.clear()
    config.data_dir()
    assert not (new_local / "voxling-memory.json").exists(), "what the user deleted does not come back"
    assert (new_local / "moved-from-Vayke.txt").is_file()


def test_a_folder_in_use_is_copied_instead(tmp_path, monkeypatch):
    _old_profile(tmp_path)

    def refuse(src, dst):
        raise PermissionError(32, "in use")

    monkeypatch.setattr(rename.os, "rename", refuse)
    lines = rename.move_legacy_folders(tmp_path / "Roaming", tmp_path / "Local", "Voxling", ("Vayke", "Amrak"))
    assert len(lines) == 2 and all(line.startswith("copied ") for line in lines)
    assert (tmp_path / "Local" / "Voxling" / "voxling-memory.json").is_file()
    assert (tmp_path / "Roaming" / "Voxling" / "settings.json").is_file()


def test_nothing_moves_with_a_home_folder(tmp_path, monkeypatch):
    _old_profile(tmp_path)
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(config, "_moved", set())
    config.config_dir()
    config.data_dir()
    assert (tmp_path / "Roaming" / "Vayke").is_dir() and not (tmp_path / "Roaming" / "Voxling").exists()


def test_removing_user_data_takes_the_old_folders_too(profile):
    paths = userdata.user_data_paths()
    for name in ("Voxling", "Vayke", "Amrak"):
        assert profile / "Roaming" / name in paths and profile / "Local" / name in paths
    from voxling.skills.base import is_voxling_data

    assert is_voxling_data(profile / "Local" / "Vayke" / "vayke-memory.json")
    from voxling.skills.files import is_secret_file

    assert is_secret_file(Path("vayke-memory.json")) and is_secret_file(Path("voxling-memory.json"))


# --------------------------------------------------------------------------- VAYKE_HOME


def test_vayke_home_is_still_honoured(tmp_path, monkeypatch):
    from voxling.win import instance

    monkeypatch.delenv("VOXLING_HOME", raising=False)
    monkeypatch.setenv("VAYKE_HOME", str(tmp_path / "old"))
    assert config.home_env() == str(tmp_path / "old")
    assert config.config_dir() == tmp_path / "old"
    assert config.data_dir() == tmp_path / "old" / "data"
    assert userdata.user_data_paths()[0] == tmp_path / "old" / "settings.json"
    old_names = (instance.mutex_name(), instance.event_name())
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "old"))
    assert (instance.mutex_name(), instance.event_name()) == old_names, "the same folder, the same names"
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "new"))
    assert config.config_dir() == tmp_path / "new", "VOXLING_HOME wins when both are set"


# --------------------------------------------------------------------------- keys in Credential Manager


class FakeCredentials(CredentialStore):
    """Credential Manager on a dict, keyed by the full target name."""

    def __init__(self, items: dict[str, str]) -> None:
        super().__init__()
        self.items = items

    def _read(self, target):
        return self.items.get(target)

    def set(self, name, value):
        if not value:
            self.delete(name)
        else:
            self.items[self._target(name)] = value

    def _delete_target(self, target):
        self.items.pop(target, None)


def test_keys_are_saved_under_voxling_and_found_under_vayke():
    assert TARGET_PREFIX == "Voxling:"
    assert LEGACY_PREFIXES[0] == "Vayke:" and "Amrak:" in LEGACY_PREFIXES


def test_a_vayke_key_is_moved_on_first_use():
    items = {"Vayke:gemini": "AIza-saved-in-vayke"}
    store = FakeCredentials(items)
    assert store.get("gemini") == "AIza-saved-in-vayke"
    assert items == {"Voxling:gemini": "AIza-saved-in-vayke"}
    assert store.get("gemini") == "AIza-saved-in-vayke"


def test_the_vayke_key_wins_over_an_older_amrak_one_and_deleting_removes_both():
    items = {"Vayke:openai": "sk-newer", "Amrak:openai": "sk-older"}
    store = FakeCredentials(items)
    assert store.get("openai") == "sk-newer"
    assert items["Voxling:openai"] == "sk-newer" and "Vayke:openai" not in items
    store.delete("openai")
    assert items == {} and store.get("openai") is None, "a deleted key cannot come back from an old name"


def test_a_saved_voxling_key_is_never_overwritten_by_an_old_one():
    items = {"Voxling:gemini": "current", "Vayke:gemini": "stale"}
    assert FakeCredentials(items).get("gemini") == "current"


# --------------------------------------------------------------------------- one app at a time


def test_instance_names_are_voxling_and_know_the_old_one(monkeypatch):
    from voxling.win import instance

    monkeypatch.delenv("VOXLING_HOME", raising=False)
    monkeypatch.delenv("VAYKE_HOME", raising=False)
    assert instance.mutex_name() == r"Local\VoxlingSingleInstance"
    assert instance.event_name() == r"Local\VoxlingShowPanel"
    assert r"Local\VaykeSingleInstance" in instance.LEGACY_MUTEX_NAMES


def test_a_test_profile_never_sees_an_old_vayke(monkeypatch, tmp_path):
    from voxling.win import instance

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    assert instance.legacy_running() is False


@windows_only
def test_a_running_vayke_is_found(monkeypatch):
    import ctypes
    from ctypes import wintypes

    from voxling.win import instance

    monkeypatch.delenv("VOXLING_HOME", raising=False)
    monkeypatch.delenv("VAYKE_HOME", raising=False)
    name = rf"Local\VoxlingTestOldApp{uuid.uuid4().hex}"  # stands in for Vayke's: the real one is never made here
    monkeypatch.setattr(instance, "LEGACY_MUTEX_NAMES", (name,))
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k.CreateMutexW.restype = wintypes.HANDLE
    assert instance.legacy_running() is False
    handle = k.CreateMutexW(None, False, name)
    try:
        assert instance.legacy_running() is True
    finally:
        k.CloseHandle(handle)
    assert instance.legacy_running() is False


def test_voxling_does_not_start_beside_a_running_vayke(monkeypatch):
    from voxling import app

    told, steps = [], []
    monkeypatch.setattr(app, "_legacy_running", lambda: True)
    monkeypatch.setattr(app, "_tell_legacy_running", lambda: told.append(True))
    monkeypatch.setattr(app, "_setup_logging", lambda verbose: steps.append("logging"))
    assert app.main([]) == 1
    assert told == [True] and steps == [], "nothing is moved or logged while Vayke may still write its files"


def test_the_message_names_both_and_is_translated():
    from voxling import app
    from voxling.ui import i18n

    assert "Vayke" in app.LEGACY_RUNNING and "Voxling" in app.LEGACY_RUNNING
    for code in ("ar", "es", "fr", "nl"):
        translated = i18n.load_catalogue(code).get(app.LEGACY_RUNNING, "")
        assert translated and "Vayke" in translated, code


# --------------------------------------------------------------------------- start with Windows


@windows_only
def test_the_vayke_startup_entry_becomes_voxlings():
    import winreg

    from voxling.ui import autostart

    parent = rf"Software\VoxlingTests-{uuid.uuid4().hex}"
    key = parent + r"\Run"
    try:
        assert autostart.replace_legacy(key) is False, "nothing to replace"
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "Vayke", 0, winreg.REG_SZ, r'"C:\old\Programs\Vayke\Vayke.exe"')
        assert autostart.legacy_names(key) == ["Vayke"]
        assert autostart.replace_legacy(key) is True
        assert autostart.current_command(key) == autostart.command()
        assert autostart.legacy_names(key) == []
        # turning it off also removes a value left under an old name
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "Vayke", 0, winreg.REG_SZ, r'"C:\old\Vayke.exe"')
        assert autostart.set_enabled(False, key)
        assert autostart.current_command(key) is None and autostart.legacy_names(key) == []
    finally:
        for path in (key, parent):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
            except OSError:
                pass


# --------------------------------------------------------------------------- the old name, spoken


def test_the_old_name_still_works_as_a_word_to_call_it_by():
    from voxling.brain import undo
    from voxling.core import access, allow_all

    for said in ("vayke undo that", "hey voxling undo that", "undo that please"):
        assert undo.is_undo_request(said), said
    assert access.match_share("Vayke, only look at Excel") == access.match_share("only look at Excel")
    assert allow_all.match_phrase("hey vayke ask me first") == allow_all.match_phrase("ask me first")


def test_the_model_calls_itself_voxling():
    text = (ROOT / "src" / "voxling" / "brain" / "live" / "prompt.py").read_text(encoding="utf-8")
    assert "You are Voxling" in text and "always call yourself Voxling" in text
    assert "You are Voxling" in (ROOT / "src" / "voxling" / "brain" / "prompt.py").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- files and the installer


def test_the_files_have_the_new_name():
    for rel in ("packaging/voxling.iss", "packaging/voxling.spec", "docs/assets/voxling-logo.png",
                "src/voxling/ui/assets/voxling.ico", "src/voxling/ui/assets/voxling-app.ico",
                "src/voxling/ui/assets/voxling-app-256.png", "src/voxling/ui/assets/voxling-mark.png"):
        assert (ROOT / rel).is_file(), rel
    for rel in ("packaging/vayke.iss", "packaging/vayke.spec", "docs/assets/vayke-logo.png",
                "docs/assets/vayke-banner.png", "src/voxling/ui/assets/vayke.ico"):
        assert not (ROOT / rel).exists(), rel
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "docs/assets/voxling-banner.png" in readme  # the new banner comes later; the logo is unchanged
    assert "github.com/zeyadmothafar/Voxling" in readme


def test_the_installer_upgrades_vayke_in_place():
    iss = (ROOT / "packaging" / "voxling.iss").read_text(encoding="utf-8-sig")
    assert "AppId={{5BF65AFF-2721-4C91-B5CE-6EF35D2FCFC8}" in iss, "Vayke's AppId: Voxling upgrades it"
    assert "AppName=Voxling" in iss and "OutputBaseFilename=Voxling-Setup-{#AppVersion}" in iss
    assert r"DefaultDirName={localappdata}\Programs\Voxling" in iss and "UsePreviousAppDir=no" in iss
    assert r"AppMutex=Local\VoxlingSingleInstance,Local\VaykeSingleInstance" in iss
    # the old program folder, Start menu, desktop and startup entries are replaced, only for a real Vayke
    assert "'Vayke.exe'" in iss and r"{autoprograms}\Vayke.lnk" in iss and r"{autodesktop}\Vayke.lnk" in iss
    assert "RegDeleteValue(HKCU, RunKey, 'Vayke')" in iss
    assert r"DelTree(ExpandConstant('{localappdata}\Vayke')" in iss
    spec = (ROOT / "packaging" / "voxling.spec").read_text(encoding="utf-8")
    assert 'name="Voxling"' in spec and 'name="voxling-cli"' in spec and "voxling-app.ico" in spec
    build = (ROOT / "packaging" / "build.ps1").read_text(encoding="utf-8")
    assert "voxling.iss" in build and "voxling.spec" in build and "Voxling-Setup-$Version.exe" in build
    smoke = (ROOT / "packaging" / "smoke_test.ps1").read_text(encoding="utf-8")
    assert r"Local\VaykeSingleInstance" in smoke, "the smoke test never upgrades a real Vayke"
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "Voxling-Setup-" in workflow


def test_the_rename_came_with_0_5_0_and_the_version_has_a_changelog_entry():
    import voxling

    major, minor, _patch = (int(x) for x in voxling.__version__.split("."))
    assert (major, minor) >= (0, 5)
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [0.5.0]" in changelog and "Vayke is now Voxling" in changelog
    assert f"## [{voxling.__version__}]" in changelog


def _version() -> str:
    import voxling

    return voxling.__version__


def test_python_m_vayke_still_starts_voxling():
    """An old "start with Windows" entry (pythonw -m vayke) or an old vaykew.exe launcher keeps working."""
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    out = subprocess.run([sys.executable, "-m", "vayke", "--version"], capture_output=True, text=True,
                         env=env, timeout=120, cwd=str(ROOT))
    assert out.returncode == 0 and out.stdout.strip() == f"Voxling {_version()}", out.stderr[-500:]
    from vayke.__main__ import main  # the old launchers' entry point

    assert callable(main)
