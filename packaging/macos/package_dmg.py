"""Create and verify the drag-to-Applications disk image for a built Voxling.app."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import tempfile
import tomllib
from pathlib import Path

from smoke_test import ROOT, smoke_test

DIST = ROOT / "dist" / "macos"


def notarize(dmg: Path, profile: str) -> None:
    result = subprocess.run(
        ["/usr/bin/xcrun", "notarytool", "submit", dmg, "--keychain-profile", profile,
         "--wait", "--timeout", "20m", "--output-format", "json"],
        check=False, capture_output=True, text=True, timeout=1260,
    )
    try:
        response = json.loads(result.stdout)
    except json.JSONDecodeError:
        response = {}
    if not isinstance(response, dict):
        response = {}
    if result.returncode or response.get("status") != "Accepted":
        print(result.stdout)
        raise SystemExit(
            "Apple notarization did not return Accepted. "
            f"Submission ID: {response.get('id', 'unavailable')}. {result.stderr.strip()}"
        )
    subprocess.run(["/usr/bin/xcrun", "stapler", "staple", dmg], check=True, timeout=120)
    subprocess.run(["/usr/bin/xcrun", "stapler", "validate", dmg], check=True, timeout=120)


def check_image(dmg: Path, mount: Path) -> None:
    subprocess.run(["/usr/bin/hdiutil", "verify", dmg], check=True, timeout=180)
    mount.mkdir()
    subprocess.run(
        ["/usr/bin/hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", mount, dmg],
        check=True, timeout=120,
    )
    try:
        applications = mount / "Applications"
        if not applications.is_symlink() or applications.readlink() != Path("/Applications"):
            raise ValueError("The disk image must contain a shortcut to /Applications.")
        smoke_test(mount / "Voxling.app")
    finally:
        subprocess.run(["/usr/bin/hdiutil", "detach", mount], check=True, timeout=60)


def main() -> None:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    identity = os.environ.get("VOXLING_MAC_SIGN_IDENTITY")
    profile = os.environ.get("VOXLING_MAC_NOTARY_PROFILE")
    if profile and not identity:
        raise SystemExit("Set VOXLING_MAC_SIGN_IDENTITY to notarize the disk image.")

    app = DIST / "Voxling.app"
    if not app.is_dir():
        raise SystemExit(f"Build the Voxling app before creating a disk image: {app}")
    if identity:
        signature = subprocess.run(
            ["/usr/bin/codesign", "--display", "--verbose=4", app],
            check=True, capture_output=True, text=True, timeout=60,
        )
        if f"Authority={identity}" not in signature.stderr.splitlines():
            raise SystemExit("Rebuild Voxling.app with the same Developer ID Application identity as the disk image.")

    with tempfile.TemporaryDirectory(prefix=".dmg-", dir=DIST) as directory:
        work = Path(directory)
        source = work / "image"
        source.mkdir()
        subprocess.run(["/usr/bin/ditto", app, source / app.name], check=True, timeout=120)
        (source / "Applications").symlink_to("/Applications")
        dmg = work / f"Voxling-{version}-macos-{platform.machine()}.dmg"
        subprocess.run(
            ["/usr/bin/hdiutil", "create", "-srcfolder", source, "-volname", "Voxling",
             "-fs", "HFS+", "-format", "UDZO", dmg],
            check=True, timeout=360,
        )

        if identity:
            subprocess.run(
                ["/usr/bin/codesign", "--sign", identity, "--timestamp", dmg], check=True, timeout=120,
            )
            subprocess.run(["/usr/bin/codesign", "--verify", dmg], check=True, timeout=60)
        if profile:
            notarize(dmg, profile)

        check_image(dmg, work / "mount")
        with dmg.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        checksum_file = dmg.with_suffix(".dmg.sha256")
        checksum_file.write_text(f"{checksum}  {dmg.name}\n", encoding="ascii")
        dmg.replace(DIST / dmg.name)
        checksum_file.replace(DIST / checksum_file.name)
    print(f"Built {DIST / dmg.name} and {checksum_file.name}")


if __name__ == "__main__":
    main()
