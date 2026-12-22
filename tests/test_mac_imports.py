"""Every Mac module, and every shared module it uses, loads with no Windows module to be found.

The Mac bundle leaves ``voxling.win`` out (packaging/macos/voxling.spec), so an import of it anywhere on
the Mac's way is a crash that the other tests, run on Windows, would never show.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"

# Third-party packages and the standard library load first, as the machine they run on. From then on it is
# "a Mac": the platform says so and nothing of Windows, or of the Windows app, can be imported.
_CHECK = """
import importlib, pkgutil, sys
import asyncio, concurrent.futures, ctypes, httpx, mcp, multiprocessing, numpy, PIL.Image, platform, sounddevice
import ssl, subprocess, tempfile, urllib.request, uuid, webbrowser, websockets, zipfile
import PySide6.QtWidgets

GONE = {"winreg", "msvcrt", "_winapi", "winsound", "comtypes", "winrt", "pythoncom", "pywintypes", "win32api", "win32com"}

class NoWindows:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in GONE or name.startswith(("voxling.win", "voxling.app", "voxling.doctor", "voxling.bench")):
            raise ImportError(f"{name} is not part of the Mac app")

for name in [n for n in sys.modules if n.split(".")[0] in GONE]:
    del sys.modules[name]
sys.meta_path.insert(0, NoWindows())
sys.platform = "darwin"
import voxling.mac
names = [m.name for m in pkgutil.iter_modules(voxling.mac.__path__)]
for name in names:
    importlib.import_module("voxling.mac." + name)
print(len(names), "modules")
"""


def test_mac_modules_load_without_any_windows_module(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(SRC), "QT_QPA_PLATFORM": "offscreen", "VOXLING_HOME": str(tmp_path)}
    done = subprocess.run([sys.executable, "-c", _CHECK], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-3000:]
    assert int(done.stdout.split()[0]) >= 28
