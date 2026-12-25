"""Create and verify the drag-to-Applications disk image for a built Voxling.app."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import tempfile
import time
import tomllib
from pathlib import Path

from smoke_test import ROOT, smoke_test

DIST = ROOT / "dist" / "macos"
EJECT_WAITS_S = (2, 4, 8, 15)  # after each refusal; macOS may still be reading the app that just ran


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


def eject(mount: Path) -> None:
    """Eject the image at ``mount``: asked again when macOS refuses ("resource busy"), and forced as the last resort.
    It is mounted read-only, so force can lose nothing."""
    command = ["/usr/bin/hdiutil", "detach", mount]
    why = ""
    for wait in (*EJECT_WAITS_S, None):
        last = wait is None
        try:
            result = subprocess.run([*command, "-force"] if last else command,
                                    check=False, capture_output=True, text=True, timeout=60)
            if result.returncode == 0:
                return
            why = f"exit {result.returncode}: {(result.stderr or '').strip()}"
        except subprocess.TimeoutExpired:
            why = "no answer in 60 seconds"
        if not os.path.ismount(mount):
            return  # it went all the same
        if not last:
            print(f"macOS refused to eject the disk image ({why}). Trying again in {wait} seconds.", flush=True)
            time.sleep(wait)
    raise SystemExit(f"macOS refused to eject the disk image at {mount}, also by force ({why}).")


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
    except BaseException:
        try:
            eject(mount)
        except SystemExit as refused:
            print(refused)  # what is wrong with the image matters more
        raise
    eject(mount)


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

    # A folder that cannot be removed (an image still mounted in it) neither fails a finished build nor hides its error.
    with tempfile.TemporaryDirectory(prefix=".dmg-", dir=DIST, ignore_cleanup_errors=True) as directory:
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
