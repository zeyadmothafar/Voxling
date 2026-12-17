# PyInstaller build of Vayke for Windows: one folder, two programs.
#
#   Vayke.exe      no console window: what the Start menu, the desktop and "start with Windows" run
#   vayke-cli.exe  the same program with a console, for `--doctor`, `--version` and `--verbose`
#
# Both share one _internal folder (Python, Qt, the rest). Build it with packaging\build.ps1, which
# installs Vayke into a clean virtual environment first; this file finds it there, not in src.
# Why one folder and not one file: a one-file build unpacks ~150 MB to %TEMP% at every start
# (slow, and antivirus software scans it each time), and Inno Setup compresses the folder anyway.
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent
ICON = str(ROOT / "src" / "vayke" / "ui" / "assets" / "vayke-app.ico")
VERSION_FILE = os.environ.get("VAYKE_VERSION_FILE") or None  # written by build.ps1

# Every Vayke module, also the ones only imported by name (skills, providers): nothing may go
# missing because no import statement mentions it.
hiddenimports = collect_submodules("vayke")
datas = collect_data_files("vayke", includes=["ui/assets/*", "ui/locales/*.json"])

excludes = [
    # optional extras Vayke only uses when the user installs them from source
    "faster_whisper", "ctranslate2", "onnxruntime", "torch",
    # never used at run time
    "tkinter", "_tkinter", "pytest", "IPython", "matplotlib", "setuptools", "pip", "pydoc_data", "lib2to3",
    # Qt modules Vayke does not use (it needs QtCore, QtGui and QtWidgets only)
    "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.QtSql",
    "PySide6.QtTest", "PySide6.QtXml", "PySide6.QtDBus", "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtSvg", "PySide6.QtSvgWidgets", "PySide6.QtConcurrent",
    "PySide6.QtPrintSupport", "PySide6.QtHelp", "PySide6.QtDesigner", "PySide6.QtUiTools",
]

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    hiddenimports=hiddenimports,
    datas=datas,
    excludes=excludes,
    noarchive=False,
    optimize=0,  # keep asserts and docstrings, as when running from source
)

# comtypes generates wrappers for COM interfaces on the PC that uses them (UIAutomationCore differs
# between Windows 10 and 11). Never ship the ones generated on the build machine: Vayke writes its
# own to %LOCALAPPDATA%\Vayke\comtypes_gen (vayke.core.frozen.prepare_comtypes).
a.pure = [entry for entry in a.pure if not entry[0].startswith("comtypes.gen.")]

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

app = EXE(pyz, a.scripts, [], name="Vayke", console=False, **common)
cli = EXE(pyz, a.scripts, [], name="vayke-cli", console=True, **common)

coll = COLLECT(app, cli, a.binaries, a.datas, strip=False, upx=False, name="Vayke")
