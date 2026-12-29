"""Check the built preview, then run it offscreen with network access blocked."""
from __future__ import annotations

import argparse
import os
import platform
import plistlib
import runpy
import subprocess
import tempfile
import tomllib
from pathlib import Path

PACKAGING = Path(__file__).resolve().parent
ROOT = PACKAGING.parent.parent
LICENCE_FILES = ("LICENSE", "NOTICE")
LICENCE_TEXTS = ("LGPL-3.0.txt", "GPL-3.0.txt", "QT-THIRD-PARTY.txt", "LIBRARIES.txt", "PACKAGES.txt")
OFFLINE_SANDBOX = "(version 1) (allow default) (deny network*)"


def check_bundle(bundle: Path) -> Path:
    contents = bundle / "Contents"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    expected = plistlib.loads((PACKAGING / "Info.plist").read_bytes())
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    expected.update(
        CFBundleExecutable="Voxling",
        CFBundlePackageType="APPL",
        CFBundleShortVersionString=version,
        CFBundleVersion=version,
    )
    for key, value in expected.items():
        if info.get(key) != value:
            raise ValueError(f"{key} must be {value!r} in the built Info.plist")

    resources = contents / "Resources"
    packaged_files = [Path(info["CFBundleIconFile"]), *(Path("voxling") / name for name in LICENCE_FILES),
                      *(Path("voxling/licences") / name for name in LICENCE_TEXTS),
                      Path("certifi/cacert.pem"),
                      *(p.relative_to(ROOT / "src") for p in (ROOT / "src/voxling/voice/models").iterdir() if p.is_file())]
    ui = ROOT / "src" / "voxling" / "ui"
    packaged_files.extend(
        Path("voxling") / asset.relative_to(ui.parent)
        for pattern in ("assets/*", "assets/fonts/*", "locales/*.json")
        for asset in ui.glob(pattern)
        if asset.is_file()
    )
    for relative_path in packaged_files:
        if not (resources / relative_path).is_file():
            raise FileNotFoundError(f"Missing bundle resource {relative_path}")
    for name in LICENCE_FILES:
        if (resources / "voxling" / name).read_bytes() != (ROOT / name).read_bytes():
            raise ValueError(f"{name} in the bundle is not the repository's")
    rules = runpy.run_path(str(PACKAGING / "mac_licences.py"))
    names = [str(path.relative_to(contents)) for path in contents.rglob("*")]
    if found := [name for name in names if rules["left_out"](name)] + rules["unwanted_qt"](names):
        raise ValueError(f"The bundle holds what must not ship: {', '.join(found[:5])}")

    return contents / "MacOS" / "Voxling"


def check_qt_is_whole(bundle: Path) -> None:
    """Everything Qt's files load is in the app: leaving parts out must not leave a hole."""
    frameworks = bundle / "Contents" / "Frameworks"
    here = {path.name for path in frameworks.rglob("*")}
    files = [p for p in (frameworks / "PySide6").rglob("*") if p.is_file() and not p.is_symlink()
             and (p.suffix in (".dylib", ".so") or p.parent.parent.name == "Versions")]
    if len(files) < 10:
        raise SystemExit("Qt's files are not where they should be.")
    for path in files:
        needs = subprocess.check_output(["/usr/bin/otool", "-L", path], text=True).splitlines()
        lost = [line.split()[0] for line in needs if line.strip().startswith(("@rpath/", "@loader_path/", "@executable_path/"))
                and line.split()[0].rpartition("/")[2] not in here]
        if lost:
            raise SystemExit(f"{path.name} needs {', '.join(lost)}, which the app does not have.")


def smoke_test(bundle: Path) -> None:
    bundle = bundle.resolve()
    executable = check_bundle(bundle)

    check_qt_is_whole(bundle)
    arch = subprocess.check_output(["/usr/bin/lipo", "-archs", executable], text=True).strip()
    if arch != platform.machine():
        raise SystemExit(f"Expected {platform.machine()} code, found {arch}")
    subprocess.run(
        ["/usr/bin/codesign", "--verify", "--all-architectures", "--deep", "--strict", bundle],
        check=True, timeout=60,
    )

    with tempfile.TemporaryDirectory(prefix="voxling-bundle-smoke-") as profile:
        env = {
            "HOME": profile,
            "PATH": os.defpath,
            "QT_QPA_PLATFORM": "offscreen",
            "VOXLING_HOME": profile,
        }
        for flag in ("--smoke-test", "--doctor"):
            subprocess.run(
                ["/usr/bin/sandbox-exec", "-p", OFFLINE_SANDBOX, executable, flag],
                cwd=profile, env=env, check=True, timeout=60,
            )

    print(f"Offline smoke test passed for {bundle}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", nargs="?", type=Path, default=ROOT / "dist" / "macos" / "Voxling.app")
    smoke_test(parser.parse_args().app)


if __name__ == "__main__":
    main()
