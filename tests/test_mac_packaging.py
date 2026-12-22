"""Guard the on-disk macOS packaging contract without macOS or PyInstaller."""
from __future__ import annotations

import plistlib
import runpy
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging" / "macos"
check_bundle = runpy.run_path(str(PACKAGING / "smoke_test.py"))["check_bundle"]


@pytest.fixture
def bundle(tmp_path):
    app = tmp_path / "Voxling.app"
    contents = app / "Contents"
    resources = contents / "Resources"
    resources.mkdir(parents=True)
    info = plistlib.loads((PACKAGING / "Info.plist").read_bytes())
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    info.update(
        CFBundleExecutable="Voxling",
        CFBundleIconFile="Voxling.icns",
        CFBundlePackageType="APPL",
        CFBundleShortVersionString=version,
        CFBundleVersion=version,
    )
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    for name in ("Voxling.icns", "LICENSE", "NOTICE"):
        (resources / name).touch()
    shutil.copytree(ROOT / "src" / "voxling" / "ui" / "assets", resources / "voxling" / "ui" / "assets")
    shutil.copytree(ROOT / "src" / "voxling" / "ui" / "locales", resources / "voxling" / "ui" / "locales")
    shutil.copytree(ROOT / "src/voxling/voice/models", resources / "voxling/voice/models")
    return app


def test_mac_bundle_metadata():
    info = plistlib.loads((PACKAGING / "Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == "io.github.zeyadmothafar.voxling"
    assert info["LSMinimumSystemVersion"] == "14.0"
    assert not info["LSBackgroundOnly"]
    assert "selected Safari pages" in info["NSAppleEventsUsageDescription"]
    for feature in ("Microphone", "Camera", "AppleEvents"):
        assert info[f"NS{feature}UsageDescription"].strip()


def test_mac_hardened_runtime_entitlements():
    entitlements = plistlib.loads((PACKAGING / "entitlements.plist").read_bytes())
    assert entitlements == {
        "com.apple.security.automation.apple-events": True,
        "com.apple.security.cs.allow-jit": True,
        "com.apple.security.device.audio-input": True,
        "com.apple.security.device.camera": True,
    }


@pytest.mark.parametrize("resource", ["NOTICE", "voxling/ui/assets/fonts/Tajawal-Regular.ttf",
                                      "voxling/voice/models/silero_vad_16k.safetensors"])
def test_mac_bundle_keeps_its_build_version_and_resources(bundle, resource):
    assert check_bundle(bundle) == bundle / "Contents" / "MacOS" / "Voxling"
    (bundle / "Contents" / "Resources" / resource).unlink()
    with pytest.raises(FileNotFoundError, match=Path(resource).name):
        check_bundle(bundle)


@pytest.mark.parametrize("feature", ["Microphone", "Camera", "AppleEvents"])
def test_mac_bundle_requires_usage_description(bundle, feature):
    key = f"NS{feature}UsageDescription"
    info_path = bundle / "Contents" / "Info.plist"
    info = plistlib.loads(info_path.read_bytes())
    del info[key]
    info_path.write_bytes(plistlib.dumps(info))
    with pytest.raises(ValueError, match=key):
        check_bundle(bundle)


@pytest.fixture
def package_dmg(monkeypatch):
    monkeypatch.syspath_prepend(str(PACKAGING))
    return runpy.run_path(str(PACKAGING / "package_dmg.py"))


@pytest.mark.parametrize(
    ("returncode", "output"),
    [(0, '{"status":"Invalid","id":"submission"}'), (1, ""), (0, "[]")],
)
def test_mac_notarization_requires_explicit_acceptance(package_dmg, monkeypatch, returncode, output):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, returncode, stdout=output, stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(SystemExit, match="did not return Accepted"):
        package_dmg["notarize"](Path("Voxling.dmg"), "local-profile")
    assert len(commands) == 1
    assert commands[0][1:3] == ["notarytool", "submit"]
    assert commands[0][4:6] == ["--keychain-profile", "local-profile"]


def test_mac_notarization_staples_and_validates(package_dmg, monkeypatch):
    commands = []

    def run(command, **kwargs):
        commands.append(command[1:3])
        return subprocess.CompletedProcess(command, 0, stdout='{"status":"Accepted"}', stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    package_dmg["notarize"](Path("Voxling.dmg"), "local-profile")
    assert commands == [["notarytool", "submit"], ["stapler", "staple"], ["stapler", "validate"]]
