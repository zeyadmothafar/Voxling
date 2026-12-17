"""What changes when Vayke runs as an installed program instead of from source.

The Windows download is a PyInstaller one-folder build (``packaging/vayke.spec``):
``Vayke.exe`` starts Vayke without a console window, and ``vayke-cli.exe`` is the
same program with a console, for ``--doctor`` and ``--version``. Both sit in the
install folder (``%LOCALAPPDATA%\\Programs\\Vayke``) with the Python runtime in
``_internal``.

Three things differ from a source checkout:

* ``sys.executable`` is Vayke itself, not Python, so shortcuts and "start with
  Windows" point at ``Vayke.exe``, and the icon is the one inside it.
* The install folder belongs to the program: Vayke never writes there. Code that
  comtypes generates for COM interfaces goes to ``%LOCALAPPDATA%\\Vayke\\comtypes_gen``.
* Modules sit in an archive, so nothing may find modules by listing a folder
  (``vayke.skills.base.SKILL_MODULES`` is a fixed list for that reason).
"""
from __future__ import annotations

import logging
import sys
import threading
import types
from pathlib import Path

log = logging.getLogger("vayke.frozen")

APP_EXE = "Vayke.exe"  # no console window: shortcuts, start with Windows
CLI_EXE = "vayke-cli.exe"  # with a console: --doctor, --version

_comtypes_lock = threading.Lock()
_comtypes_dir: Path | None = None


def is_frozen() -> bool:
    """True inside a packaged build (PyInstaller sets ``sys.frozen``; so does Nuitka)."""
    return bool(getattr(sys, "frozen", False)) or "__compiled__" in globals()


def install_dir() -> Path | None:
    """The folder Vayke was installed to, or None when it runs from source."""
    return Path(sys.executable).resolve().parent if is_frozen() else None


def app_executable() -> Path:
    """The program that starts Vayke without a console window.

    Installed: ``Vayke.exe`` beside the running program (also when the running
    program is ``vayke-cli.exe``). From source: the ``vaykew.exe`` launcher pip
    made in the virtual environment."""
    exe = Path(sys.executable)
    if is_frozen():
        gui = exe.with_name(APP_EXE)
        return gui if gui.is_file() else exe
    for candidate in (exe.with_name("vaykew.exe"), exe.parent / "Scripts" / "vaykew.exe"):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("vaykew.exe was not found next to this Python. "
                            "Run `pip install -e .` in the Vayke folder, then try again.")


def app_icon() -> Path:
    """The file holding Vayke's icon. Installed, that is ``Vayke.exe`` itself: a path into
    PyInstaller's temporary folder would break as soon as Vayke closes."""
    if is_frozen():
        return app_executable()
    return Path(__file__).resolve().parent.parent / "ui" / "assets" / "vayke-app.ico"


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
        log.info("comtypes generates its code in the Vayke data folder")
        return target
