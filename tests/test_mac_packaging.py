"""Guard the on-disk macOS packaging contract without macOS or PyInstaller."""
from __future__ import annotations

import errno
import hashlib
import os
import plistlib
import runpy
import shutil
import subprocess
import time
import tomllib
from pathlib import Path

import pytest

from voxling.core import frozen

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
    (resources / "Voxling.icns").touch()
    shutil.copytree(ROOT / "src" / "voxling" / "ui" / "assets", resources / "voxling" / "ui" / "assets")
    shutil.copytree(ROOT / "src" / "voxling" / "ui" / "locales", resources / "voxling" / "ui" / "locales")
    shutil.copytree(ROOT / "src/voxling/voice/models", resources / "voxling/voice/models")
    for name in frozen.LICENCE_FILES:
        shutil.copy(ROOT / name, resources / "voxling" / name)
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


@pytest.mark.parametrize("resource", ["voxling/LICENSE", "voxling/NOTICE", "voxling/ui/assets/fonts/Tajawal-Regular.ttf",
                                      "voxling/voice/models/silero_vad_16k.safetensors"])
def test_mac_bundle_keeps_its_build_version_and_resources(bundle, resource):
    assert check_bundle(bundle) == bundle / "Contents" / "MacOS" / "Voxling"
    (bundle / "Contents" / "Resources" / resource).unlink()
    with pytest.raises(FileNotFoundError, match=Path(resource).name):
        check_bundle(bundle)


def test_the_licence_files_are_where_the_app_reads_them(bundle, monkeypatch):
    spec = (PACKAGING / "voxling.spec").read_text(encoding="utf-8")
    line = next(x for x in spec.splitlines() if x.startswith("datas +=") and "NOTICE" in x)
    scope = {"ROOT": ROOT, "datas": []}
    exec(line, scope)  # noqa: S102 - the build file's own line, to see which files go where
    assert scope["datas"] == [(str(ROOT / name), "voxling") for name in frozen.LICENCE_FILES]
    package = bundle / "Contents" / "Resources" / "voxling"
    monkeypatch.setattr(frozen, "__file__", str(package / "core" / "frozen.pyc"))
    for name in frozen.LICENCE_FILES:
        assert frozen.licence_text(name) == (ROOT / name).read_text(encoding="utf-8")
    (package / "NOTICE").write_text("another text", encoding="utf-8")
    with pytest.raises(ValueError, match="NOTICE"):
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


class FakeDiskImages:
    """``hdiutil`` for a build on any computer. It refuses the first ``refusals`` ejects, and the forced one too with
    ``stuck``. While the image is mounted nothing in it can be deleted, as on a Mac."""

    def __init__(self, refusals: int, stuck: bool = False, keeps_folder: bool = False) -> None:
        self.refusals, self.stuck, self.keeps_folder = refusals, stuck, keeps_folder
        self.ejects: list[bool] = []
        self.mounted = self.read_only = False

    def run(self, command, check=False, **_):
        name, code = Path(command[0]).name, 0
        if name == "ditto":
            shutil.copytree(command[1], command[2])
        elif command[1] == "create":
            Path(command[-1]).write_bytes(b"disk image")
        elif command[1] == "attach":
            mount = Path(command[command.index("-mountpoint") + 1])
            (mount / "Voxling.app").mkdir()
            (mount / "Applications").touch()
            self.mounted = self.read_only = True
        elif command[1] == "detach":
            forced = "-force" in command
            self.ejects.append(forced)
            code = 16 if len(self.ejects) <= self.refusals and not (forced and not self.stuck) else 0
            self.mounted = bool(code)
            self.read_only = self.mounted or self.keeps_folder
        if check and code:
            raise subprocess.CalledProcessError(code, command)
        return subprocess.CompletedProcess(command, code, stdout="", stderr="Resource busy" if code else "")


@pytest.fixture
def build(package_dmg, monkeypatch, tmp_path):
    """Runs the whole image build with ``disks``; returns the folder for the finished files and the apps it started."""
    def start(disks, smoke=lambda app: None):
        dist, started = tmp_path / "dist", []
        (dist / "Voxling.app").mkdir(parents=True, exist_ok=True)
        monkeypatch.delenv("VOXLING_MAC_SIGN_IDENTITY", raising=False)
        monkeypatch.delenv("VOXLING_MAC_NOTARY_PROFILE", raising=False)
        names = package_dmg["main"].__globals__
        monkeypatch.setitem(names, "DIST", dist)
        monkeypatch.setitem(names, "smoke_test", lambda app: (started.append(app.name), smoke(app)))
        monkeypatch.setattr(subprocess, "run", disks.run)
        monkeypatch.setattr(time, "sleep", lambda seconds: None)
        monkeypatch.setattr(os.path, "ismount", lambda path: disks.mounted)
        # Windows makes a symbolic link only for an administrator.
        monkeypatch.setattr(Path, "symlink_to", lambda self, target: self.touch())
        monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == "Applications")
        monkeypatch.setattr(Path, "readlink", lambda self: Path("/Applications"))
        unlink = os.unlink

        def guarded(path, *args, **kwargs):
            if disks.read_only and Path(path).name == "Applications":
                raise OSError(errno.EROFS, "Read-only file system", "Applications")
            return unlink(path, *args, **kwargs)

        monkeypatch.setattr(os, "unlink", guarded)
        return dist, started, package_dmg["main"]
    return start


@pytest.mark.parametrize("disks, ejects", [
    (FakeDiskImages(0), [False]),
    (FakeDiskImages(1), [False, False]),
    (FakeDiskImages(99), [False] * 4 + [True]),  # only force helps
    (FakeDiskImages(1, keeps_folder=True), [False, False]),  # ejected, and the folder still cannot be removed
], ids=["at once", "second try", "by force", "folder stays"])
def test_a_refused_eject_still_ends_with_a_disk_image(build, disks, ejects):
    dist, started, main = build(disks)
    main()
    image, = dist.glob("Voxling-*.dmg")
    assert started == ["Voxling.app"] and disks.ejects == ejects
    checksum = hashlib.sha256(image.read_bytes()).hexdigest()
    assert (dist / f"{image.name}.sha256").read_text() == f"{checksum}  {image.name}\n"


def test_an_eject_refused_for_good_is_named(build):
    dist, started, main = build(FakeDiskImages(99, stuck=True))
    with pytest.raises(SystemExit, match="refused to eject the disk image.*by force.*exit 16: Resource busy"):
        main()
    assert started == ["Voxling.app"] and not list(dist.glob("Voxling-*.dmg*"))


def test_an_app_that_does_not_start_is_told_also_when_the_eject_is_refused(build, capsys):
    def broken(app):
        raise ValueError("the app did not start")

    dist, _started, main = build(FakeDiskImages(99, stuck=True), broken)
    with pytest.raises(ValueError, match="the app did not start"):
        main()
    assert "refused to eject" in capsys.readouterr().out and not list(dist.glob("Voxling-*.dmg*"))
