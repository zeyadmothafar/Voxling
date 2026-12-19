"""Write requirements/lock.txt and requirements/lock-dev.txt from what is installed in this Python.

    python requirements/lock.py             # with hashes, looked up on PyPI
    python requirements/lock.py --no-hashes

Run it with the Python of an environment where Voxling is installed with its "dev" and
"connections" extras and the whole test suite passes (requirements/README.md). It reads
pyproject.toml, follows every requirement through the installed packages' own metadata (markers
evaluated for this Python on this PC: the files are for 64-bit CPython 3.11 on Windows) and pins
each package at the version installed here:

* lock.txt      what the installed app runs on: Voxling's dependencies and the "connections" extra
                (the installer always ships the MCP SDK). packaging/build.ps1 builds from it.
* lock-dev.txt  lock.txt and the test tools (the "dev" extra). The CI tests install it.

Each pin carries the sha256 of every file PyPI publishes for that version, so pip can check
whichever wheel it picks (``--require-hashes``). Only PyPI's JSON metadata is read; nothing is
downloaded or installed. A package that is missing here, or installed at a version its
requirement does not allow, stops the script: fix the environment first.
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import tomllib
import urllib.parse
import urllib.request
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parent.parent
HERE = ROOT / "requirements"
PYPI = "https://pypi.org/pypi/{name}/{version}/json"


def closure(roots: list[str]) -> dict[str, tuple[str, set[str]]]:
    """name -> (installed version, the packages that need it) for ``roots`` and all they need."""
    dists = {canonicalize_name(d.metadata["Name"]): d for d in metadata.distributions()}
    found: dict[str, tuple[str, set[str]]] = {}
    seen: set[tuple[str, frozenset[str]]] = set()
    problems: list[str] = []
    todo = [(Requirement(r), "voxling", frozenset({""})) for r in roots]
    while todo:
        req, parent, extras = todo.pop()
        if req.marker is not None and not any(req.marker.evaluate({"extra": e}) for e in extras):
            continue
        name = canonicalize_name(req.name)
        if name == "voxling":
            continue
        dist = dists.get(name)
        if dist is None:
            problems.append(f"{req} (for {parent}) is not installed")
            continue
        if not req.specifier.contains(dist.version, prereleases=True):
            problems.append(f"{req} (for {parent}) but {dist.version} is installed")
        version, via = found.setdefault(name, (dist.version, set()))
        via.add(parent)
        key = (name, frozenset(req.extras))
        if key in seen:
            continue
        seen.add(key)
        wanted = frozenset({""} | set(req.extras))
        todo.extend((Requirement(r), name, wanted) for r in dist.requires or [])
    if problems:
        sys.exit("This environment does not hold what pyproject.toml asks for:\n  " + "\n  ".join(problems))
    return found


def hashes(name: str, version: str) -> list[str]:
    url = PYPI.format(name=urllib.parse.quote(name), version=urllib.parse.quote(version, safe=""))
    req = urllib.request.Request(url, headers={"User-Agent": "voxling-requirements-lock", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - a fixed https URL
        files = json.load(resp)["urls"]
    found = sorted({f["digests"]["sha256"] for f in files if f.get("digests", {}).get("sha256")})
    if not found:
        sys.exit(f"PyPI lists no files for {name}=={version}")
    return found


def write(path: Path, title: str, pins: dict[str, tuple[str, set[str]]], with_hashes: bool,
          include: str | None = None) -> None:
    lines = [
        f"# {title}",
        "# Made by requirements/lock.py from the packages installed where Voxling's tests passed:",
        f"# CPython {platform.python_version()} ({platform.architecture()[0]}) on Windows. Refresh: requirements/README.md.",
    ]
    if with_hashes:
        lines.append(f"# Install: python -m pip install --require-hashes -r requirements/{path.name}")
    else:
        lines.append(f"# Install: python -m pip install -r requirements/{path.name}")
    lines.append("")
    if include:
        lines += [f"-r {include}", ""]
    for name in sorted(pins):
        version, via = pins[name]
        entry = f"{name}=={version}"
        if with_hashes:
            entry += " \\\n" + " \\\n".join(f"    --hash=sha256:{h}" for h in hashes(name, version))
        lines.append(entry)
        lines.append("    # via " + ", ".join(sorted(via)))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {path.relative_to(ROOT)}: {len(pins)} packages")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-hashes", action="store_true", help="pins only (no PyPI lookup)")
    args = parser.parse_args()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    extras = project.get("optional-dependencies", {})
    app = closure(list(project["dependencies"]) + list(extras.get("connections", [])))
    everything = closure(list(project["dependencies"]) + list(extras.get("connections", []))
                         + list(extras.get("dev", [])))
    dev_only = {k: v for k, v in everything.items() if k not in app}
    write(HERE / "lock.txt", "Voxling's runtime dependencies and the connections extra, at exact versions.",
          app, not args.no_hashes)
    write(HERE / "lock-dev.txt", "Everything lock.txt pins, and the test tools (the dev extra).",
          dev_only, not args.no_hashes, include="lock.txt")


if __name__ == "__main__":
    main()
