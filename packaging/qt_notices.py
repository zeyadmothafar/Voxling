"""Write src/voxling/licences/QT-THIRD-PARTY.txt: the notices of other people's code inside the Qt files Voxling ships.

The PySide6 wheel carries none of them. Qt's source does: a ``qt_attribution.json`` beside each piece of such code,
naming its licence file. Run this after PySide6 changes in requirements/lock.txt (tests/test_licences.py says when):

    .venv\\Scripts\\python packaging\\qt_notices.py

It reads the tag of the locked version from Qt's own mirror on GitHub. Only text files are fetched.
"""
from __future__ import annotations

import json
import posixpath
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "src" / "voxling" / "licences" / "QT-THIRD-PARTY.txt"
REPOSITORIES = ("qtbase", "qtsvg", "qtimageformats")  # what the shipped Qt files and plugins are built from
# Code for other systems, for Qt's tests and build, or for Qt modules Voxling does not ship. What only the Mac's Qt
# contains (cocoa) stays in: the Mac app can carry the same file.
LEFT_OUT = re.compile(r"android|gradle|wasm|wayland|/xcb|cmake|sqlite|dbus|testlib|testinternal|^tests/|^examples/|/jasper")
E_MAIL = re.compile(r"\s*[<(\[]?mailto:\S+|\s*[<(\[]?[\w.+-]+@[\w-]+(?:\.[\w-]+)+[>)\]]?")  # this repository holds nobody's address
STANDARD_TEXTS = {"Apache-2.0": "LICENSES/Apache-2.0.txt", "Unicode-3.0": "LICENSES/Unicode-3.0.txt"}


def locked_version() -> str:
    lock = (ROOT / "requirements" / "lock.txt").read_text(encoding="utf-8")
    return re.search(r"^pyside6-essentials==(\S+)", lock, re.M).group(1)


def _json(text: str) -> list[dict]:
    try:
        found = json.loads(text, strict=False)
    except json.JSONDecodeError:  # some of Qt's files end a list with a comma
        found = json.loads(re.sub(r",(\s*[}\]])", r"\1", text), strict=False)
    return found if isinstance(found, list) else [found]


def _lines(value) -> str:
    return "\n".join(value) if isinstance(value, list) else str(value or "")


def collect(version: str) -> str:
    with httpx.Client(timeout=30, follow_redirects=True) as web, ThreadPoolExecutor(8) as pool:
        def raw(repo: str, path: str) -> str:
            r = web.get(f"https://raw.githubusercontent.com/qt/{repo}/v{version}/{path}")
            r.raise_for_status()
            return r.text

        entries: list[tuple[str, str, dict]] = []
        for repo in REPOSITORIES:
            r = web.get(f"https://api.github.com/repos/qt/{repo}/git/trees/v{version}", params={"recursive": "1"})
            r.raise_for_status()
            tree = r.json()
            if tree.get("truncated"):
                raise SystemExit(f"GitHub shortened the file list of {repo}: notices could be missing.")
            files = [e["path"] for e in tree["tree"] if e["path"].endswith("qt_attribution.json")]
            files = sorted(f for f in files if not LEFT_OUT.search(f))
            for path, text in zip(files, pool.map(lambda p, repo=repo: raw(repo, p), files)):
                entries += [(repo, posixpath.dirname(path), entry) for entry in _json(text)]

        wanted: dict[tuple[str, str], list[str]] = {}  # licence file -> the parts under it
        blocks: list[str] = []
        for repo, folder, entry in entries:
            named = entry.get("LicenseFile") or entry.get("LicenseFiles") or []
            named = [(repo, posixpath.normpath(f"{folder}/{f}")) for f in ([named] if isinstance(named, str) else named)]
            for key, path in STANDARD_TEXTS.items():
                if not named and key in str(entry.get("LicenseId")):
                    named = [("qtbase", path)]
            name = entry["Name"] + (f" {entry['Version']}" if entry.get("Version") else "")
            for key in named:
                wanted.setdefault(key, []).append(name)
            blocks.append("\n".join(x for x in (
                name, f"Licence: {entry.get('License')} ({entry.get('LicenseId')})", _lines(entry.get("Copyright")).strip()) if x))
        texts = list(pool.map(lambda key: raw(*key), wanted))

    rule = "=" * 78
    out = [f"Other people's code inside Qt {version}",
           "=" * len(f"Other people's code inside Qt {version}"), "",
           "Made by packaging/qt_notices.py from the qt_attribution.json files in Qt's own source",
           f"({', '.join(REPOSITORIES)}, tag v{version}). The parts come first, then the licence texts they name.",
           "A few parts are only in Qt for macOS. E-mail addresses are left out; the originals are at",
           f"https://github.com/qt/qtbase/tree/v{version}/src/3rdparty and in Qt's source archives (see NOTICE).", ""]
    out += ["\n\n".join(blocks), ""]
    for (_repo, _path), names, text in zip(wanted, wanted.values(), texts):
        out += [rule, "Licence text for: " + "; ".join(dict.fromkeys(names)), rule, "", text.strip(), ""]
    return "\n".join(E_MAIL.sub("", line).rstrip() for line in "\n".join(out).splitlines()) + "\n"


if __name__ == "__main__":
    version = locked_version()
    TARGET.write_text(collect(version), encoding="utf-8", newline="\n")
    print(f"{TARGET.relative_to(ROOT)}: Qt {version}, {TARGET.stat().st_size:,} bytes")
    sys.exit(0)
