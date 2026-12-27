"""What changes when Voxling runs as an installed program instead of from source.

The Windows download is a PyInstaller one-folder build (``packaging/voxling.spec``):
``Voxling.exe`` starts Voxling without a console window, and ``voxling-cli.exe`` is the
same program with a console, for ``--doctor`` and ``--version``. Both sit in the
install folder (``%LOCALAPPDATA%\\Programs\\Voxling``) with the Python runtime in
``_internal``.

Four things differ from a source checkout:

* ``sys.executable`` is Voxling itself, not Python, so shortcuts and "start with
  Windows" point at ``Voxling.exe``, and the icon is the one inside it.
* The install folder belongs to the program: Voxling never writes there. Code that
  comtypes generates for COM interfaces goes to ``%LOCALAPPDATA%\\Voxling\\comtypes_gen``.
* Modules sit in an archive, so nothing may find modules by listing a folder
  (``voxling.skills.base.SKILL_MODULES`` is a fixed list for that reason).
* ``LICENSE`` and ``NOTICE`` sit in the ``voxling`` folder inside ``_internal``, not in a
  repository root (``licence_text``).
"""
from __future__ import annotations

import functools
import importlib.metadata
import logging
import re
import sys
import threading
import types
from pathlib import Path

log = logging.getLogger("voxling.frozen")

APP_EXE = "Voxling.exe"  # no console window: shortcuts, start with Windows
CLI_EXE = "voxling-cli.exe"  # with a console: --doctor, --version
LICENCE_FILES = ("LICENSE", "NOTICE")  # every copy of Voxling carries both
# The licence texts of others' work, in voxling/licences. Every copy has the first four; PACKAGES.txt is made by the
# build (packaging/licences.py), because only a download brings Python and the packages along.
LICENCE_TEXTS = ("LGPL-3.0.txt", "GPL-3.0.txt", "QT-THIRD-PARTY.txt", "LIBRARIES.txt")
BUILT_LICENCE_TEXTS = ("PACKAGES.txt",)

_comtypes_lock = threading.Lock()
_comtypes_dir: Path | None = None


def is_frozen() -> bool:
    """True inside a packaged build (PyInstaller sets ``sys.frozen``; so does Nuitka)."""
    return bool(getattr(sys, "frozen", False)) or "__compiled__" in globals()


@functools.lru_cache(maxsize=1)
def source_revision() -> str:
    """The commit a source checkout is on ("fce9377"), "" when installed or not a git checkout. Read from the files: no
    git is started. The installed app and the code can have the same version number and share their settings and log, so
    this is how the user and the log tell them apart (23 Dec 2026: a fix was tried in the old installed app)."""
    return "" if is_frozen() else _revision(Path(__file__).resolve().parents[3] / ".git")


def _revision(git: Path) -> str:
    try:
        if git.is_file():  # a worktree: "gitdir: <folder>"
            git = (git.parent / git.read_text(encoding="utf-8").partition(":")[2].strip()).resolve()
        common = git / "commondir"
        shared = (git / common.read_text(encoding="utf-8").strip()).resolve() if common.is_file() else git
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if head.startswith("ref:"):
            ref = head[4:].strip()
            loose, packed = shared / ref, shared / "packed-refs"
            if loose.is_file():
                head = loose.read_text(encoding="utf-8").strip()
            else:
                lines = packed.read_text(encoding="utf-8").splitlines() if packed.is_file() else []
                head = next((x.split()[0] for x in lines if x.endswith(f" {ref}")), "")
    except (OSError, UnicodeDecodeError, ValueError):
        return ""
    return head[:7] if re.fullmatch(r"[0-9a-f]{40,64}", head) else ""


def install_dir() -> Path | None:
    """The folder Voxling was installed to, or None when it runs from source."""
    return Path(sys.executable).resolve().parent if is_frozen() else None


def app_executable() -> Path:
    """The program that starts Voxling without a console window.

    Installed: ``Voxling.exe`` beside the running program (also when the running
    program is ``voxling-cli.exe``). From source: the ``voxlingw.exe`` launcher pip
    made in the virtual environment."""
    exe = Path(sys.executable)
    if is_frozen():
        gui = exe.with_name(APP_EXE)
        return gui if gui.is_file() else exe
    for candidate in (exe.with_name("voxlingw.exe"), exe.parent / "Scripts" / "voxlingw.exe"):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("voxlingw.exe was not found next to this Python. "
                            "Run `pip install -e .` in the Voxling folder, then try again.")


def app_icon() -> Path:
    """The file holding Voxling's icon. Installed, that is ``Voxling.exe`` itself: a path into
    PyInstaller's temporary folder would break as soon as Voxling closes."""
    if is_frozen():
        return app_executable()
    return Path(__file__).resolve().parent.parent / "ui" / "assets" / "voxling-app.ico"


def licence_text(name: str) -> str:
    """The text of ``LICENSE`` or ``NOTICE``, "" when this copy lost it.

    Installed: beside the package's own files, where ``packaging/voxling.spec`` puts both. From
    source: the repository root. Installed with pip: the package's metadata, where
    pyproject.toml's ``license-files`` puts them."""
    package = Path(__file__).resolve().parent.parent
    places = [package / name]
    root = package.parent.parent
    if (root / "pyproject.toml").is_file():  # a checkout, not whatever folder holds site-packages
        places.append(root / name)
    for path in places:
        try:
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    try:
        return importlib.metadata.distribution("voxling").read_text(f"licenses/{name}") or ""
    except (importlib.metadata.PackageNotFoundError, OSError, UnicodeDecodeError):
        return ""


def others_licences() -> dict[str, str]:
    """File name -> text of the licences of others' work that this copy carries (``voxling/licences``)."""
    folder = Path(__file__).resolve().parent.parent / "licences"
    texts: dict[str, str] = {}
    for name in (*LICENCE_TEXTS, *BUILT_LICENCE_TEXTS):
        try:
            texts[name] = (folder / name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return texts


def lost_licences() -> list[str]:
    """The licence files this copy should have and does not. Not PACKAGES.txt from source: nothing built it."""
    here = others_licences()
    needed = (*LICENCE_TEXTS, *(BUILT_LICENCE_TEXTS if is_frozen() else ()))
    return [name for name in LICENCE_FILES if not licence_text(name)] + [name for name in needed if not here.get(name)]


def comtypes_cache_dir() -> Path:
    """Where comtypes writes the code it generates for COM interfaces, in a packaged build."""
    from .config import data_dir

    return data_dir() / "comtypes_gen"


def prepare_comtypes(frozen: bool | None = None) -> Path | None:
    """Point comtypes' generated code away from the install folder. Call before the first
    ``import comtypes.client``; safe to call again. Returns the folder used, or None from source.

    comtypes writes a Python module the first time an interface is used
    (``GetModule("UIAutomationCore.dll")``, ``CreateObject("SAPI.SpVoice")``) and by default
    puts it inside its own package. In an install that is the program folder: Program Files
    is read-only, and a per-user install would leave generated files the uninstaller does not
    know about and an upgrade would keep using. The modules are generated on this PC, not
    shipped, because UIAutomationCore differs between Windows 10 and 11.
    """
    global _comtypes_dir
    if not (is_frozen() if frozen is None else frozen):
        return None
    with _comtypes_lock:
        target = comtypes_cache_dir()
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError:
            log.warning("could not create the comtypes cache folder", exc_info=True)
            return None
        import comtypes

        try:
            import comtypes.gen as gen
        except ImportError:  # a build that left the package out: an in-memory one will do
            gen = types.ModuleType("comtypes.gen")
            gen.__path__ = []
            sys.modules["comtypes.gen"] = gen
            comtypes.gen = gen
        # First on the path: comtypes.client checks that the first entry is writable when it is
        # imported, and otherwise makes a folder of its own under %TEMP%.
        entries = [p for p in list(gen.__path__) if Path(p) != target]
        gen.__path__ = [str(target), *entries]
        import comtypes.client

        comtypes.client.gen_dir = str(target)
        _comtypes_dir = target
        log.info("comtypes generates its code in the Voxling data folder")
        return target
