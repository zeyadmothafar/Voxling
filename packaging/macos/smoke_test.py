"""Check the built preview, then run it offscreen with network access blocked."""
from __future__ import annotations

import argparse
import os
import platform
import plistlib
import subprocess
import tempfile
import tomllib
from pathlib import Path

PACKAGING = Path(__file__).resolve().parent
ROOT = PACKAGING.parent.parent
LICENCE_FILES = ("LICENSE", "NOTICE")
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

    return contents / "MacOS" / "Voxling"


def smoke_test(bundle: Path) -> None:
    bundle = bundle.resolve()
    executable = check_bundle(bundle)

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
