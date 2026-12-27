# PyInstaller build of Voxling for Windows: one folder, two programs.
#
#   Voxling.exe      no console window: what the Start menu, the desktop and "start with Windows" run
#   voxling-cli.exe  the same program with a console, for `--doctor`, `--version` and `--verbose`
#
# Both share one _internal folder (Python, Qt, the rest). Build it with packaging\build.ps1, which
# installs Voxling into a clean virtual environment first; this file finds it there, not in src.
# Why one folder and not one file: a one-file build unpacks ~150 MB to %TEMP% at every start
# (slow, and antivirus software scans it each time), and Inno Setup compresses the folder anyway.
import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).parent
sys.path.insert(0, SPECPATH)
import licences  # packaging/licences.py
sys.path.remove(SPECPATH)
ICON = str(ROOT / "src" / "voxling" / "ui" / "assets" / "voxling-app.ico")
VERSION_FILE = os.environ.get("VOXLING_VERSION_FILE") or None  # written by build.ps1

# Every Voxling module, also the ones only imported by name (skills, providers): nothing may go
# missing because no import statement mentions it.
hiddenimports = collect_submodules("voxling")
# The Arabic font (Tajawal, ui/assets/fonts) is named on its own: "ui/assets/*" does not reach into folders.
# voice/models: the smart voice detector's weights (Silero VAD, voice/echo.py).
datas = collect_data_files("voxling", includes=["ui/assets/*", "ui/assets/fonts/*", "ui/locales/*.json", "voice/models/*",
                                                "licences/*.txt"])
# Voxling's licence and the notices for the open-source work in it: every copy must carry both. They go
# beside the package's own files, where voxling.core.frozen.licence_text() reads them (Settings > About).
datas += [(str(ROOT / name), "voxling") for name in ("LICENSE", "NOTICE")]
# The licence texts of Python and every package that ships, read from the build environment, beside the ones that are
# in the repository (src/voxling/licences: the LGPL and GPL, Qt's own parts, the libraries whose packages carry none).
packages = Path(workpath) / "PACKAGES.txt"
packages.write_text(licences.packages_text([*licences.locked_packages(), "pyinstaller"]), encoding="utf-8", newline="\n")
datas += [(str(packages), "voxling/licences")]

# Echo cancellation (voice/echo.py): aec-audio-processing loads WebRTC's DLL from its own files\ folder by
# path, so the DLL is placed there (the package also carries a macOS .dylib, left out). Imported inside a
# function, so its modules are named.
binaries = collect_dynamic_libs("aec_audio_processing", search_patterns=["*.dll"])
if not any(os.path.basename(src).lower().startswith("webrtc-audio-processing") for src, _ in binaries):
    raise SystemExit("aec-audio-processing is not installed in the build environment: build with packaging\\build.ps1.")
hiddenimports += ["aec_audio_processing", "aec_audio_processing.audio_processing", "aec_audio_processing.loader",
                  "aec_audio_processing._version", "aec_audio_processing._webrtc_audio_processing"]

# App connections (Settings > Connections) run on the MCP SDK, which build.ps1 installs with the
# "connections" extra. Voxling imports it inside functions and the SDK picks its transports at run
# time: take its whole client side. Its server side and pywin32, starlette, uvicorn, jsonschema and
# opentelemetry come along through their imports and pyinstaller-hooks-contrib's hooks.
# The metadata is for the version the doctor shows.
hiddenimports += collect_submodules("mcp.client") + collect_submodules("mcp.shared") + collect_submodules("mcp_types")
if not any(name.startswith("mcp.client.") for name in hiddenimports):
    raise SystemExit("The MCP SDK is not installed in the build environment: build with packaging\\build.ps1.")
datas += copy_metadata("mcp")
# Screen capture through the GPU (voxling/win/gpu_capture.py) imports these inside functions; named
# here so a build never quietly falls back to GDI, where full-screen games are black.
hiddenimports += ["winrt.windows.graphics.capture", "winrt.windows.graphics.capture.interop",
                  "winrt.windows.graphics.directx", "winrt.windows.graphics.directx.direct3d11",
                  "winrt.windows.graphics.directx.direct3d11.interop", "winrt.windows.graphics",
                  "comtypes", "numpy"]

excludes = [
    # optional extras Voxling only uses when the user installs them from source
    "faster_whisper", "ctranslate2", "onnxruntime", "torch",
    # never used at run time
    "tkinter", "_tkinter", "pytest", "IPython", "matplotlib", "setuptools", "pip", "pydoc_data", "lib2to3",
    # Qt modules Voxling does not use (it needs QtCore, QtGui and QtWidgets only)
    "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.QtSql",
    "PySide6.QtTest", "PySide6.QtXml", "PySide6.QtDBus", "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtSvg", "PySide6.QtSvgWidgets", "PySide6.QtConcurrent",
    "PySide6.QtPrintSupport", "PySide6.QtHelp", "PySide6.QtDesigner", "PySide6.QtUiTools",
]

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    hiddenimports=hiddenimports,
    binaries=binaries,
    datas=datas,
    excludes=excludes,
    noarchive=False,
    optimize=0,  # keep asserts and docstrings, as when running from source
)

# comtypes generates wrappers for COM interfaces on the PC that uses them (UIAutomationCore differs
# between Windows 10 and 11). Never ship the ones generated on the build machine: Voxling writes its
# own to %LOCALAPPDATA%\Voxling\comtypes_gen (voxling.core.frozen.prepare_comtypes).
a.pure = [entry for entry in a.pure if not entry[0].startswith("comtypes.gen.")]

# OpenCV's FFmpeg plugin (41 MB) reads and writes video files and network streams. Voxling uses
# OpenCV only to grab webcam frames, through DirectShow, which is built into cv2.pyd (the wheel ships
# no Media Foundation plugin, so OpenCV falls back to DirectShow either way). Without the plugin
# OpenCV just lists FFmpeg as unavailable.
def _ffmpeg(entry) -> bool:
    return os.path.basename(entry[0]).lower().startswith("opencv_videoio_ffmpeg")


# sounddevice brings PortAudio for every system, and a second set with Steinberg's ASIO code, which has terms of its
# own. Voxling loads one of them: only that one ships.
a.binaries = [entry for entry in a.binaries if not _ffmpeg(entry) and not licences.unused_portaudio(entry[0])]
a.datas = [entry for entry in a.datas if not _ffmpeg(entry) and not licences.unused_portaudio(entry[0])]
if not any(os.path.basename(entry[0]).lower() == licences.PORTAUDIO for entry in a.binaries + a.datas):
    raise SystemExit("PortAudio is missing from the build: did sounddevice rename its files? See packaging/licences.py.")

# Qt is used under the LGPL, and some Qt modules are offered under the GPL only: a new one is a decision, not a side effect.
extra_qt = licences.unwanted_qt(entry[0] for entry in a.binaries + a.datas)
if extra_qt:
    raise SystemExit(f"Qt modules nobody decided on: {', '.join(extra_qt)}. Check their licence, then packaging/licences.py and NOTICE.")

pyz = PYZ(a.pure)

common = dict(
    exclude_binaries=True,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # UPX-packed programs trip antivirus heuristics and start slower
    icon=ICON,
    version=VERSION_FILE,
)

app = EXE(pyz, a.scripts, [], name="Voxling", console=False, **common)
cli = EXE(pyz, a.scripts, [], name="voxling-cli", console=True, **common)

coll = COLLECT(app, cli, a.binaries, a.datas, strip=False, upx=False, name="Voxling")
