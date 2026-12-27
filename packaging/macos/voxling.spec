# An onedir .app with no additional unpacking at startup.
import os
import platform
import plistlib
import sys
import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

PACKAGING = Path(SPECPATH)
ROOT = PACKAGING.parent.parent
sys.path.insert(0, SPECPATH)
import mac_licences  # packaging/macos/mac_licences.py
sys.path.remove(SPECPATH)
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
SIGNING_IDENTITY = os.environ.get("VOXLING_MAC_SIGN_IDENTITY") or None

# The preview loads some native APIs conditionally, and its offline doctor imports
# dependencies by name. Include them even when Analysis cannot see the caller.
hiddenimports = collect_submodules("voxling.mac") + collect_submodules("voxling.voice")
hiddenimports += collect_submodules("voxling.connections")
hiddenimports += [
    "AVFoundation",
    "AppKit",
    "ApplicationServices",
    "CoreFoundation",
    "Foundation",
    "HIServices",
    "PIL.Image",
    "PySide6.QtMultimedia",
    "PySide6.QtWidgets",
    "Quartz",
    "ScreenCaptureKit",
    "Security",
    "Vision",
    "httpx",
    "numpy",
    "sounddevice",
    "voxling.brain.providers.openai_provider",
    "websockets",
]
# As in the Windows build, include the SDK's lazy transports and version metadata.
mcp_clients = collect_submodules("mcp.client")
if not any(name.startswith("mcp.client.") for name in mcp_clients):
    raise SystemExit('The MCP SDK is missing. Install the project with "python -m pip install ." first.')
hiddenimports += mcp_clients + collect_submodules("mcp.shared") + collect_submodules("mcp_types")
datas = collect_data_files("voxling", includes=["ui/assets/*", "ui/assets/fonts/*", "ui/locales/*.json", "voice/models/*"])
# Beside the package's own files, where voxling.core.frozen.licence_text() reads them, as in the Windows build.
datas += [(str(ROOT / name), "voxling") for name in ("LICENSE", "NOTICE")]
datas += copy_metadata("mcp")

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    hiddenimports=hiddenimports,
    datas=datas,
    excludes=["voxling.app", "voxling.doctor", "voxling.win", "voxling.bench", "pytest", "tkinter"],
)
# FFmpeg and Qt parts that must not ship, or that nothing uses. smoke_test.py checks that nothing left behind needs them.
a.binaries = [entry for entry in a.binaries if not mac_licences.left_out(entry[0])]
a.datas = [entry for entry in a.datas if not mac_licences.left_out(entry[0])]
names = [entry[0] for entry in a.binaries + a.datas]
extra_qt = mac_licences.unwanted_qt(names)
if extra_qt:
    raise SystemExit(f"Qt modules nobody decided on: {', '.join(extra_qt)}. Check their licence, then mac_licences.py.")
# The licence texts of what is in this very app, with the list of it: Settings > Open-source notices shows them.
texts = mac_licences.write_texts(Path(workpath) / "licences", VERSION, [entry[0] for entry in a.pure], names)
a.datas += [(f"{folder}/{Path(file).name}", file, "DATA") for file, folder in texts]

exe = EXE(
    PYZ(a.pure), a.scripts, [],
    name="Voxling",
    exclude_binaries=True,
    # Retain Terminal output for diagnostics invoked through Contents/MacOS/Voxling.
    console=True,
    target_arch=platform.machine(),  # arm64 or x86_64: the Mac it is built on
    codesign_identity=SIGNING_IDENTITY,
    entitlements_file=str(PACKAGING / "entitlements.plist") if SIGNING_IDENTITY else None,
    strip=False,
    upx=False,
)
info = plistlib.loads((PACKAGING / "Info.plist").read_bytes())
identifier = info.pop("CFBundleIdentifier")
info["CFBundleVersion"] = VERSION
app = BUNDLE(
    exe, a.binaries, a.datas,
    name="Voxling.app",
    version=VERSION,
    bundle_identifier=identifier,
    icon=str(ROOT / "src" / "voxling" / "ui" / "assets" / "voxling-app-256.png"),
    info_plist=info,
)
