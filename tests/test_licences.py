"""The licences of others' work: what NOTICE says, what the app shows and what the build puts into the download.

The Windows download contains Python, Qt and every package in requirements/lock.txt. These tests fail when one of
them has no notice, when a version in NOTICE is not the one that ships, or when a licence text would stay behind.
"""
from __future__ import annotations

import importlib.util
import re
import tomllib
from pathlib import Path

import pytest

from voxling.core import frozen

ROOT = Path(__file__).resolve().parent.parent
TEXTS = ROOT / "src" / "voxling" / "licences"


def _tool(name: str):
    spec = importlib.util.spec_from_file_location(f"voxling_packaging_{name}", ROOT / "packaging" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


licences = _tool("licences")
NOTICE = (ROOT / "NOTICE").read_text(encoding="utf-8")
LOCK = licences.locked_packages()
QT = LOCK["pyside6-essentials"]


def _listed() -> dict[str, tuple[str, str]]:
    """NOTICE's table of packages: name -> (version, licence)."""
    table = NOTICE[NOTICE.index("Python and the packages\n"):NOTICE.index("certifi's list")]
    return {m[1]: (m[2], m[3]) for m in re.finditer(r"^  ([a-z0-9-]+) +(\d\S*) +(\S.*)$", table, re.M)}


def test_every_shipped_package_is_in_the_notices_at_its_version():
    listed = _listed()
    assert len(LOCK) > 40, "the lock file was read"
    assert {n: v for n, (v, _licence) in listed.items()} == LOCK, (
        "NOTICE's table and requirements/lock.txt differ: change the line in NOTICE, and look at the package's licence")
    assert all(licence.strip() for _v, licence in listed.values())
    assert listed["pyside6-essentials"][1].startswith("LGPL-3.0") and listed["shiboken6"][1].startswith("LGPL-3.0")
    assert listed["anthropic"][1].startswith("Apache-2.0") and listed["certifi"][1] == "MPL-2.0"


def test_the_notice_about_qt_says_what_the_lgpl_asks():
    at = NOTICE.index("Qt and PySide6 (LGPL)\n")
    assert at < NOTICE.index("Freefall\n----"), "before everything else"
    part = NOTICE[at:NOTICE.index("Freefall\n----")]
    assert LOCK["shiboken6"] == QT, "one version for both: the text names one"
    assert "GNU Lesser General Public License, version 3" in part and "Copyright (C) The Qt Company Ltd." in part
    assert "LGPL-3.0.txt" in part and "GPL-3.0.txt" in part
    # the source of exactly this version
    assert set(re.findall(r"\d+\.\d+\.\d+", part)) == {QT}, "a version that does not ship"
    for name in ("qtbase", "qtsvg", "qtimageformats", "qttranslations", "pyside-setup"):
        assert f"{name}-everywhere-src-{QT}.tar.xz" in part
    # how to use one's own
    assert r"%LOCALAPPDATA%\Programs\Voxling\_internal" in part and "PySide6" in part and "shiboken6" in part
    iss = (ROOT / "packaging" / "voxling.iss").read_text(encoding="utf-8-sig")
    assert r"DefaultDirName={localappdata}\Programs\Voxling" in iss, "the folder the text sends people to"


def test_the_licence_texts_are_the_real_ones():
    lgpl, gpl = ((TEXTS / name).read_text(encoding="utf-8") for name in ("LGPL-3.0.txt", "GPL-3.0.txt"))
    assert "GNU LESSER GENERAL PUBLIC LICENSE" in lgpl and "4. Combined Works." in lgpl and "6. Revised Versions" in lgpl
    assert "GNU GENERAL PUBLIC LICENSE" in gpl and "17. Interpretation of Sections 15 and 16." in gpl
    libraries = (TEXTS / "LIBRARIES.txt").read_text(encoding="utf-8")
    for part in ("PortAudio", "WebRTC audio processing", "Abseil", "Mesa", "LLVM"):
        assert part in libraries


def test_the_notices_inside_qt_are_for_the_qt_that_ships():
    text = (TEXTS / "QT-THIRD-PARTY.txt").read_text(encoding="utf-8")
    assert text.startswith(f"Other people's code inside Qt {QT}\n"), "run packaging/qt_notices.py"
    for part in ("PCRE2", "HarfBuzz", "LibPNG", "libtiff", "libwebp", "Unicode Character Database"):
        assert re.search(rf"^Licence text for: .*{part}", text, re.M | re.I), part


def test_no_address_of_a_person_is_in_the_texts_of_this_repository():
    for path in (*TEXTS.glob("*.txt"), ROOT / "NOTICE"):
        assert not re.search(r"[\w.+-]+@[\w-]+\.\w", path.read_text(encoding="utf-8")), path.name


def test_the_texts_go_into_the_wheel_the_download_and_the_window():
    assert {p.name for p in TEXTS.glob("*.txt")} == set(frozen.LICENCE_TEXTS), "a text the window would not show"
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "licences/*.txt" in project["tool"]["setuptools"]["package-data"]["voxling"]
    spec = (ROOT / "packaging" / "voxling.spec").read_text(encoding="utf-8")
    collected = re.search(r'datas = collect_data_files\("voxling", includes=\[(.*?)\]\)', spec, re.S).group(1)
    assert '"licences/*.txt"' in collected
    assert 'licences.packages_text([*licences.locked_packages(), "pyinstaller"])' in spec
    assert 'datas += [(str(packages), "voxling/licences")]' in spec and "PACKAGES.txt" in spec
    smoke = (ROOT / "packaging" / "smoke_test.ps1").read_text(encoding="utf-8")
    for name in (*frozen.LICENCE_TEXTS, *frozen.BUILT_LICENCE_TEXTS):
        assert f'"_internal\\voxling\\licences\\{name}"' in smoke, "looked for in the installed app"


def test_qt_stays_in_files_of_its_own():
    """The LGPL lets people run Voxling with their own Qt: one folder with Qt's files in it, never one packed program."""
    spec = (ROOT / "packaging" / "voxling.spec").read_text(encoding="utf-8")
    assert "exclude_binaries=True" in spec and "COLLECT(" in spec
    assert "licences.unwanted_qt(" in spec and "licences.unused_portaudio(" in spec
    smoke = (ROOT / "packaging" / "smoke_test.ps1").read_text(encoding="utf-8")
    assert r'"_internal\PySide6\Qt6Core.dll"' in smoke and r'"_internal\shiboken6\shiboken6.abi3.dll"' in smoke


def test_unwanted_files_are_told_from_the_ones_that_ship():
    ship = [r"PySide6\Qt6Core.dll", "PySide6/Qt6Gui.dll", "PySide6\\Qt6Widgets.dll", "Qt6Network.dll", "Qt6Svg.dll",
            r"PySide6\QtCore.pyd", r"PySide6\plugins\platforms\qwindows.dll"]
    assert licences.unwanted_qt(ship) == []
    assert licences.unwanted_qt([*ship, r"PySide6\Qt6Charts.dll", "PySide6/Qt6VirtualKeyboard.dll"]) == [
        "Qt6Charts.dll", "Qt6VirtualKeyboard.dll"]
    folder = "_sounddevice_data\\portaudio-binaries\\"
    assert not licences.unused_portaudio(folder + "libportaudio64bit.dll")
    for name in ("libportaudio64bit-asio.dll", "libportaudio32bit.dll", "libportaudioarm64.dll", "libportaudio.dylib"):
        assert licences.unused_portaudio(folder + name)
    assert not licences.unused_portaudio(folder + "README.md")


class _Package:
    def __init__(self, folder: Path, files: dict[str, str]):
        self.files = []
        for name, text in files.items():
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            entry = type("File", (), {"name": path.name, "locate": lambda self, path=path: path})()
            self.files.append(entry)


def test_the_build_gathers_every_package_s_own_text(tmp_path, monkeypatch):
    found = {
        "one": _Package(tmp_path / "one", {"one.dist-info/licenses/LICENSE": "Shared text", "one/licence.py": "code"}),
        "two": _Package(tmp_path / "two", {"two.dist-info/COPYING.txt": "Shared text\n", "two/NOTICE.md": "Second text"}),
        "bare": _Package(tmp_path / "bare", {"bare/readme.md": "nothing"}),
    }
    monkeypatch.setattr(licences.importlib.metadata, "distribution", found.__getitem__)
    monkeypatch.setattr(licences.importlib.metadata, "version", lambda name: "1.0")
    monkeypatch.setattr(licences, "_python_licence", lambda: "Python's text")
    text = licences.packages_text(["one", "two", "pyside6-essentials"])
    assert "Python's text" in text and "one 1.0\ntwo 1.0\n" in text and text.count("Shared text") == 1
    assert "Second text" in text and "code" not in text
    with pytest.raises(SystemExit, match="bare 1.0 carries no licence text"):
        licences.packages_text(["bare"])


def test_every_installed_package_has_a_text_the_build_would_find():
    """The real packages, where the tests run: a build that found none for one of them would stop."""
    import importlib.metadata

    checked = 0
    for name in LOCK:
        try:
            importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            continue  # not on this system
        if name not in ("pyside6-essentials", "shiboken6"):
            assert licences.licence_texts(name), name
            checked += 1
    assert checked > 20
    assert "PYTHON SOFTWARE FOUNDATION LICENSE" in licences._python_licence()


def test_a_download_without_the_texts_says_so(tmp_path, monkeypatch):
    assert frozen.lost_licences() == [], "from source: PACKAGES.txt is not expected"
    monkeypatch.setattr(frozen, "is_frozen", lambda: True)
    assert frozen.lost_licences() == ["PACKAGES.txt"], "a download brings the packages, so it must bring their licences"
    monkeypatch.setattr(frozen, "others_licences", lambda: {})
    assert frozen.lost_licences() == [*frozen.LICENCE_TEXTS, *frozen.BUILT_LICENCE_TEXTS]


def test_the_release_says_where_qt_s_source_is():
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    draft = workflow[workflow.index("Draft a release"):]
    assert "requirements/lock.txt" in draft and "LGPL" in draft and "--notes $notes" in draft
    assert "blob/${{ github.ref_name }}/NOTICE" in draft
