#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."

python_bin="${PYTHON:-python3}"
"$python_bin" - <<'PY'
import os
import platform
import sys

version = platform.mac_ver()[0]
if sys.platform != "darwin" or platform.machine() not in ("arm64", "x86_64") or int(version.split(".")[0]) < 14:
    raise SystemExit("Build Voxling on macOS 14 or later with native Python.")
if sys.version_info < (3, 11):
    raise SystemExit("Voxling requires Python 3.11 or later.")

identity = os.environ.get("VOXLING_MAC_SIGN_IDENTITY")
if identity and not identity.startswith("Developer ID Application: "):
    raise SystemExit("VOXLING_MAC_SIGN_IDENTITY must be the name of a Developer ID Application identity.")
if os.environ.get("VOXLING_MAC_NOTARY_PROFILE") and not identity:
    raise SystemExit("Set VOXLING_MAC_SIGN_IDENTITY to notarize the disk image.")
PY

export PYINSTALLER_STRICT_BUNDLE_CODESIGN_ERROR=1
"$python_bin" -m PyInstaller --clean --noconfirm \
    --workpath build/macos --distpath dist/macos packaging/macos/voxling.spec
"$python_bin" packaging/macos/package_dmg.py
