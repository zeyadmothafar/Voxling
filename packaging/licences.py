"""What the build does about other people's licences (used by voxling.spec, checked by tests/test_licences.py).

* ``packages_text``: the licence texts of Python and of every package in the build, read from the build environment
  itself, so they are always those of the versions that ship. The app shows them (Settings > About).
* ``unwanted_qt``: Qt files that must not ship without a decision. Voxling uses Qt under the LGPL; some of Qt's other
  modules (charts, virtual keyboard, Quick 3D ...) are offered under the GPL only.
* ``unused_portaudio``: PortAudio files for other systems, and those with Steinberg's ASIO code inside.
"""
from __future__ import annotations

import importlib.metadata
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
QT_MODULES = {"core", "gui", "widgets", "network", "svg"}  # LGPL-3.0, all of them; named in NOTICE
QT_PACKAGES = ("pyside6-essentials", "pyside6-addons", "shiboken6")
PORTAUDIO = "libportaudio64bit.dll"  # the one sounddevice loads in 64-bit Python (SD_ENABLE_ASIO is never set)

_LICENCE_FILE = re.compile(r"licen[cs]e|copying|copyright|notice|patents", re.I)
_CODE = {".py", ".pyc", ".pyi", ".h", ".c", ".json", ".dll", ".pyd"}
_NOT_USED = {"LicenseRef-Qt-Commercial.txt"}  # PySide6's other offer: Voxling uses it under the LGPL


def locked_packages(lock: Path = ROOT / "requirements" / "lock.txt") -> dict[str, str]:
    """name -> version of everything the installed app runs on."""
    return dict(re.findall(r"^([A-Za-z0-9._-]+)==(\S+)", lock.read_text(encoding="utf-8"), re.M))


def _read(path: Path) -> str:
    data = path.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", "replace")
    return "\n".join(line.rstrip() for line in text.splitlines()).strip("\n")


def _python_licence() -> str:
    for folder in (Path(sys.base_prefix), Path(os.__file__).resolve().parent):
        if (folder / "LICENSE.txt").is_file():
            return _read(folder / "LICENSE.txt")
    raise SystemExit("Python's own LICENSE.txt was not found: the download must carry it.")


def licence_texts(name: str) -> list[str]:
    """The licence texts one installed package carries, each once."""
    texts: list[str] = []
    for file in importlib.metadata.distribution(name).files or []:
        if not _LICENCE_FILE.search(file.name) or file.name in _NOT_USED or Path(file.name).suffix.lower() in _CODE:
            continue
        path = Path(file.locate())
        if path.is_file() and (text := _read(path)) and text not in texts:
            texts.append(text)
    if not texts and name.startswith("pyobjc-") and name != "pyobjc-framework-cocoa":  # one project, one licence (Mac only)
        return licence_texts("pyobjc-framework-cocoa")
    return texts


def packages_text(names) -> str:
    """Python's licence and those of ``names``, as one text. Packages with the same text share it."""
    shared: dict[str, list[str]] = {_python_licence(): [f"Python {sys.version.split()[0]}"]}
    for name in names:
        label = f"{name} {importlib.metadata.version(name)}"
        if name in QT_PACKAGES:
            continue  # LGPL-3.0.txt and GPL-3.0.txt, beside this file
        texts = licence_texts(name)
        if not texts:
            raise SystemExit(f"{label} carries no licence text. Add it to src/voxling/licences/LIBRARIES.txt and name it here.")
        for text in texts:
            shared.setdefault(text, []).append(label)
    title = "Licences of Python and the packages in this copy of Voxling"
    out = [title, "=" * len(title), "", "Made while Voxling was built, from the packages themselves.", ""]
    for text, labels in shared.items():
        out += ["=" * 78, *labels, "=" * 78, "", text, ""]
    return "\n".join(out)


def unwanted_qt(names) -> list[str]:
    """The Qt libraries among ``names`` (file names or paths) that are not on the list above."""
    found = (re.fullmatch(r"qt6(\w+)\.dll", re.split(r"[\\/]", str(n))[-1], re.I) for n in names)
    return sorted({m.group(0) for m in found if m and m.group(1).lower() not in QT_MODULES})


def unused_portaudio(name: str) -> bool:
    base = re.split(r"[\\/]", name)[-1].lower()
    return base.startswith("libportaudio") and base != PORTAUDIO
