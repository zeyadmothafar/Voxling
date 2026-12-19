"""Adding the MCP SDK to a source install that does not have it yet ("Add connections").

The SDK (``mcp``) is one of Voxling's dependencies and the Windows installer ships it, so only a source
install made before it became one lacks it. Settings > Connections then offers one button, which runs
``pip install`` in Voxling's own Python, hidden, and says in plain words how it went. A packaged Voxling
never runs pip: it is told to reinstall from the latest installer instead.

``run`` (tests) replaces starting pip: given the command, it returns (exit code, what pip printed).
"""
from __future__ import annotations

import importlib
import logging
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable

from ..core.text import N_

log = logging.getLogger("voxling.connections.addon")

PACKAGE = "mcp>=2.3,<3"  # as pyproject.toml asks for it
TIMEOUT_S = 600.0

NEEDED = N_("Online apps need one more part of Voxling.")  # tr: shown on the Connections page when the part for online apps (the MCP package) is missing
HOW_SOURCE = N_("Press Add connections: Voxling downloads it (about 20 MB) and adds it. It takes a minute or two.")  # tr: under "Online apps need one more part of Voxling"; "Add connections" is a button
HOW_INSTALLED = N_("Install the latest Voxling from its download page: it includes this part.")  # tr: under "Online apps need one more part of Voxling", for the installed app
ADD = N_("Add connections")  # tr: button that downloads and adds the part online apps need
ADDING = N_("Adding connections… This can take a minute or two.")  # tr: while the part online apps need is being added
DONE = N_("Connections are added. You can connect your online apps now.")  # tr: the part online apps need was added
DONE_RESTART = N_("Connections are added. Quit and start Voxling again to use them.")  # tr: the part online apps need was added, but Voxling must restart
OFFLINE = N_("Voxling couldn't download it. Check that this PC is online, then press Add connections again.")  # tr: adding the part online apps need failed for lack of internet
NO_RIGHTS = N_("Windows didn't let Voxling change its own folder. Start Voxling as the user who installed it, then try again.")  # tr: adding the part online apps need failed for lack of rights
FAILED = N_("Voxling couldn't add it this time. The details are in Voxling's log.")  # tr: adding the part online apps need failed for another reason
DOWNLOAD_PAGE = "https://github.com/zeyadmothafar/Voxling/releases/latest"

_OFFLINE_WORDS = re.compile(r"connection|network|resolve|getaddrinfo|timed? ?out|no matching distribution|"
                            r"could not find a version|proxy|ssl", re.I)
_RIGHTS_WORDS = re.compile(r"permission denied|access is denied|errno 13|winerror 5\b|consider using the `--user`",
                           re.I)

Runner = Callable[[list[str]], tuple[int, str]]


@dataclass
class Result:
    ok: bool
    message: str  # N_
    restart: bool = False


def can_add() -> bool:
    """Is this a source install, whose own Python can run pip? (A packaged Voxling cannot.)"""
    from ..core.frozen import is_frozen

    return not is_frozen() and bool(sys.executable) and os.path.isfile(sys.executable)


def command() -> list[str]:
    return [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-input", PACKAGE]


def _run(cmd: list[str]) -> tuple[int, str]:
    flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONPATH", "PYTHONHOME")}
    env["PIP_NO_INPUT"] = "1"
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT_S, env=env,
                          creationflags=flags)
    said = (proc.stdout or b"").decode("utf-8", "replace") + "\n" + (proc.stderr or b"").decode("utf-8", "replace")
    return proc.returncode, said


def add(run: Runner | None = None) -> Result:
    """Install the SDK into Voxling's own Python. Blocking (a minute or two). Never raises."""
    from ..core.redact import scrub
    from . import sdk_available

    if not can_add():
        return Result(False, HOW_INSTALLED)
    try:
        code, said = (run or _run)(command())
    except subprocess.TimeoutExpired:
        code, said = -1, "timed out"
    except OSError as exc:
        code, said = -1, f"could not start pip: {exc}"
    if code != 0:
        log.warning("adding connections failed (exit %s): %s", code, scrub(said.strip())[-1500:])
        if _RIGHTS_WORDS.search(said):
            return Result(False, NO_RIGHTS)
        if _OFFLINE_WORDS.search(said):
            return Result(False, OFFLINE)
        return Result(False, FAILED)
    importlib.invalidate_caches()
    log.info("connections added (the MCP SDK)")
    if sdk_available():
        return Result(True, DONE)
    return Result(True, DONE_RESTART, restart=True)


__all__ = ["Result", "add", "can_add", "command", "PACKAGE"]
