"""What the Mac build does about other people's licences (used by voxling.spec, checked by smoke_test.py).

The Windows list (NOTICE, requirements/lock.txt) does not fit: the Mac app has another Qt, PyObjC, and packages whose
versions are not locked. So the build reads what really went into the app and writes it down beside the licence texts.

* ``left_out``: files that must not ship. FFmpeg (Qt's second way to the camera; the app uses macOS's own), Qt's virtual
  keyboard (GPL only, and only there because PySide6-Addons is installed) and what nothing else needs.
* ``unwanted_qt``: Qt modules nobody decided on.
* ``write_texts``: LGPL, GPL, the notices inside this Qt, PortAudio, and PACKAGES.txt with the list of contents.
"""
from __future__ import annotations

import importlib.metadata
import platform
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
import licences  # noqa: E402 - packaging/licences.py, shared with the Windows build

sys.path.remove(str(HERE.parent))

TEXTS = ROOT / "src" / "voxling" / "licences"
QT_NOTICES = HERE / "QT-THIRD-PARTY.txt"  # for the Mac's Qt: python packaging/qt_notices.py --mac
QT_MODULES = {"core", "gui", "widgets", "network", "svg", "dbus", "concurrent", "multimedia", "multimediawidgets"}
QT_SOURCES = ("qtbase", "qtsvg", "qtimageformats", "qttranslations", "qtmultimedia")

_FFMPEG = re.compile(r"^lib(ffmpegmediaplugin|avcodec|avformat|avutil|swresample|swscale)\b")
_QT_LEFT_OUT = re.compile(r"virtualkeyboard|^pdf|^qml|^quick|^opengl")
_PLUGINS_LEFT_OUT = {"libqtvirtualkeyboardplugin.dylib", "libqpdf.dylib"}


def _parts(name: str) -> list[str]:
    return re.split(r"[\\/]", str(name))


def _qt_module(name: str) -> str:
    """"multimedia" for PySide6/QtMultimedia.abi3.so and any file of QtMultimedia.framework, "" for other files."""
    for part in _parts(name):
        if found := re.fullmatch(r"Qt([A-Z0-9]\w*?)(?:\.framework|\.abi3\.so)?", part):
            return found.group(1).lower()
    return ""


def left_out(name: str) -> bool:
    base = _parts(name)[-1]
    return bool(_FFMPEG.match(base) or base in _PLUGINS_LEFT_OUT or _QT_LEFT_OUT.search(_qt_module(name)))


def unwanted_qt(names) -> list[str]:
    return sorted({m for m in map(_qt_module, names) if m and m not in QT_MODULES})


def shipped_packages(names) -> list[str]:
    """The installed packages that ``names`` (modules, or files in the app) come from."""
    owners = importlib.metadata.packages_distributions()
    tops = {_parts(name)[0].split(".")[0] for name in names}
    found = {re.sub(r"[-_.]+", "-", owner).lower() for top in tops for owner in owners.get(top, ())}
    return sorted((found - {"voxling"}) | {"pyinstaller"})


def _licence_name(package: str) -> str:
    if package == "pyinstaller":  # only its starter is in the app
        return "GPL-2.0 with an exception that allows it in any program"
    about = importlib.metadata.metadata(package)
    named = about.get("License-Expression") or about.get("License") or ""
    if not named.strip() or len(named) > 60 or named == "UNKNOWN":
        kinds = [c.split(" :: ")[-1] for c in about.get_all("Classifier") or [] if c.startswith("License ::")]
        named = ", ".join(kinds) or "see its text below"
    return " ".join(named.split())


def contents_text(version: str, packages: list[str], files) -> str:
    qt = importlib.metadata.version("PySide6-Essentials")
    title = f"What this copy of Voxling {version} for Mac contains"
    libraries = sorted({_parts(f)[-1] for f in files if str(f).endswith(".dylib") and "PySide6" not in _parts(f)})
    base = "https://download.qt.io/official_releases"
    out = [title, "=" * len(title), "", f"Made while Voxling was built, for {platform.machine()} Macs.", "",
           f"Qt {qt} and Qt for Python {qt} (PySide6 and Shiboken6). Copyright (C) The Qt Company Ltd. and other",
           "contributors. Voxling uses them under the GNU Lesser General Public License, version 3: LGPL-3.0.txt and",
           "GPL-3.0.txt. Other people's code inside Qt is in QT-THIRD-PARTY.txt. FFmpeg, which Qt for Python also",
           "brings, is not in this copy: the camera uses macOS's own. The source code of exactly these versions:"]
    out += [f"  {base}/qt/{qt.rpartition('.')[0]}/{qt}/submodules/{name}-everywhere-src-{qt}.tar.xz" for name in QT_SOURCES]
    out += [f"  {base}/QtForPython/pyside6/PySide6-{qt}-src/pyside-setup-everywhere-src-{qt}.tar.xz", "",
            f"Python {platform.python_version()}, and these packages:", ""]
    out += [f"  {name:<42} {importlib.metadata.version(name):<14} {_licence_name(name)}" for name in packages]
    out += ["", "Libraries inside Python and those packages:", ""] + [f"  {name}" for name in libraries]
    return "\n".join(out) + "\n\n\n"


def _portaudio() -> str:
    """PortAudio's part of the Windows list. The rest of that list is about files the Mac app does not have."""
    text = (TEXTS / "LIBRARIES.txt").read_text(encoding="utf-8")
    rule = "=" * 78
    parts = re.split(rf"^{rule}\n(.+?)\n{rule}\n", text, flags=re.M | re.S)
    body = next(body for head, body in zip(parts[1::2], parts[2::2]) if head.startswith("PortAudio"))
    head = "PortAudio (sound in and out; libportaudio.dylib, from the sounddevice package)\nhttps://github.com/PortAudio/portaudio"
    return f"{rule}\n{head}\n{rule}\n\n{body.strip()}\n"


def write_texts(folder: Path, version: str, modules, files) -> list[tuple[str, str]]:
    """The licence files of this app, written to ``folder``, as PyInstaller's (file, folder in the app)."""
    qt = importlib.metadata.version("PySide6-Essentials")
    notices = QT_NOTICES.read_text(encoding="utf-8")
    if not notices.startswith(f"Other people's code inside Qt {qt}\n"):
        raise SystemExit(f"{QT_NOTICES.name} is not for Qt {qt}: run python packaging/qt_notices.py --mac.")
    packages = shipped_packages([*modules, *files])
    texts = {
        "LGPL-3.0.txt": (TEXTS / "LGPL-3.0.txt").read_text(encoding="utf-8"),
        "GPL-3.0.txt": (TEXTS / "GPL-3.0.txt").read_text(encoding="utf-8"),
        "QT-THIRD-PARTY.txt": notices,
        "LIBRARIES.txt": _portaudio(),
        "PACKAGES.txt": contents_text(version, packages, files) + licences.packages_text(packages),
    }
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in texts.items():
        (folder / name).write_text(text, encoding="utf-8", newline="\n")
    print(texts["PACKAGES.txt"].partition("\n\n\n")[0])  # in the build's log
    return [(str(folder / name), "voxling/licences") for name in texts]
