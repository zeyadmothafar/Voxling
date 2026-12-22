from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from voxling.core import config


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def support_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("VOXLING_HOME", raising=False)
    monkeypatch.delenv("VAYKE_HOME", raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "wrong-roaming-location"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "wrong-local-location"))
    monkeypatch.setattr(config, "_moved", set())
    monkeypatch.setattr(config, "_move_lines", [])
    return tmp_path / "Library" / "Application Support"


def test_mac_preview_settings_and_local_data_move_together(support_dir):
    old = support_dir / "Vayke"
    new = support_dir / "Voxling"
    _write(old / "settings.json", '{"ui_language": "fr"}')
    _write(old / "connections.json", '{"enabled": {}}')
    _write(old / "data" / "spending" / "ledger.json", '{"calls": 2}')
    _write(old / "data" / "vayke.log.1", "prior log")

    assert config.load_settings().ui_language == "fr"
    assert config.config_dir() == new
    assert config.data_dir() == new / "data"
    assert (new / "connections.json").is_file()
    assert (config.data_dir() / "spending" / "ledger.json").read_text(encoding="utf-8") == '{"calls": 2}'
    assert config.log_path().with_suffix(".log.1").read_text(encoding="utf-8") == "prior log"
    assert not old.exists()


def test_mac_merge_preserves_current_files_and_does_not_repeat(support_dir):
    old = support_dir / "Vayke"
    new = support_dir / "Voxling"
    _write(old / "settings.json", '{"ui_language": "fr"}')
    _write(old / "data" / "vayke-memory.json", "legacy memory")
    _write(old / "data" / "spending" / "ledger.json", "{}")
    _write(new / "settings.json", '{"ui_language": "ar"}')
    _write(new / "data" / "voxling-memory.json", "current memory")

    assert config.load_settings().ui_language == "ar"
    memory = config.data_dir() / "voxling-memory.json"
    assert memory.read_text(encoding="utf-8") == "current memory"
    assert (old / "data" / "vayke-memory.json").read_text(encoding="utf-8") == "legacy memory"
    assert (config.data_dir() / "spending" / "ledger.json").is_file()

    memory.unlink()
    config._moved.clear()  # new Voxling process
    assert not (config.data_dir() / "voxling-memory.json").exists()


def test_mac_home_overrides_use_existing_portable_layout(support_dir, tmp_path, monkeypatch):
    legacy_home = tmp_path / "legacy-home"
    new_home = tmp_path / "new-home"
    old_profile = support_dir / "Vayke" / "settings.json"
    _write(old_profile, '{"ui_language": "fr"}')
    _write(legacy_home / "settings.json", '{"ui_language": "ar"}')
    monkeypatch.setenv("VAYKE_HOME", str(legacy_home))
    assert config.load_settings().ui_language == "ar"
    assert config.data_dir() == legacy_home / "data"

    monkeypatch.setenv("VOXLING_HOME", str(new_home))
    assert config.config_dir() == new_home
    assert config.data_dir() == new_home / "data"
    assert old_profile.is_file()
    assert not (support_dir / "Voxling").exists()
