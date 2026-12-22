"""Moving the user's files from the app's old names to Voxling, once, on first start.

Voxling was called Vayke up to 0.4.0, and Amrak before that. Their folders
(%APPDATA%\\Vayke, %LOCALAPPDATA%\\Vayke and the Amrak ones) hold the user's
settings, connections, window state, memory, history, undo records, spending,
workflows and log. ``move_legacy_folders`` brings them to the new name:

* Only an old folder and no new one (the usual upgrade): the old folder is
  renamed, in one step, to the new name. Nothing is copied.
* Both exist, or the old one cannot be renamed (a file in it is open): every
  file the new folder lacks is copied in; a file the new folder already has
  is never overwritten. When the old folder held nothing that differs, it is
  removed; otherwise it stays where it is, untouched, so nothing is lost.
* The memory file and the log take the new name too (``vayke-memory.json`` ->
  ``voxling-memory.json``, ``vayke.log`` -> ``voxling.log``).

Only the newest old folder is used (Vayke before Amrak): an Amrak folder that
is still there beside a Vayke one is what the Vayke one was made from, and is
left alone. A note file in the new folder records the old name that was
handled, so an old folder that appears again later (an old copy started once
more) is never merged a second time: what the user deleted in Voxling cannot
come back from it.

Names, not Qt or the rest of Voxling: it runs before anything else reads a file.
"""
from __future__ import annotations

import filecmp
import os
import shutil
from datetime import date
from pathlib import Path

# Generated again when needed (core.frozen): an old copy is not worth carrying over.
_SKIP = frozenset({"comtypes_gen"})


def _note_name(old: str) -> str:
    return f"moved-from-{old}.txt"


def _new_file_name(name: str, old: str, new: str) -> str:
    """``vayke-memory.json`` -> ``voxling-memory.json``, ``vayke.log.1`` -> ``voxling.log.1``; others unchanged."""
    lo, ln = old.lower(), new.lower()
    if name.lower().startswith(lo + "-memory.json"):
        return ln + name[len(lo):]
    if name.lower().startswith(lo + ".log"):
        return ln + name[len(lo):]
    return name


def _rename_files(folder: Path, old: str, new: str) -> list[str]:
    """Give the memory file and the log their new names, where the new name is free. Returns problems."""
    problems: list[str] = []
    try:
        entries = list(folder.iterdir())
    except OSError:
        return problems
    for path in entries:
        target = _new_file_name(path.name, old, new)
        if target == path.name or not path.is_file():
            continue
        dest = path.with_name(target)
        if dest.exists():
            problems.append(path.name)  # the new name is taken: leave the old file as it is
            continue
        try:
            os.replace(path, dest)
        except OSError:
            problems.append(path.name)
    return problems


def _merge(src: Path, dst: Path, old: str, new: str, data_files_dir: Path) -> tuple[int, int]:
    """Copy into ``dst`` every file of ``src`` that ``dst`` lacks. Returns (copied, kept back):
    kept back counts files that ``dst`` already has with other content, and files that could not be copied."""
    copied = kept = 0
    for here, dirs, files in os.walk(src):
        rel = Path(here).relative_to(src)
        if rel == data_files_dir:
            dirs[:] = [d for d in dirs if d not in _SKIP]
        target_dir = dst / rel
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            kept += len(files)
            continue
        for name in files:
            if rel == Path(".") and name.startswith("moved-from-"):
                continue
            source = Path(here) / name
            target = target_dir / (_new_file_name(name, old, new) if rel == data_files_dir else name)
            if target.exists():
                try:
                    same = filecmp.cmp(source, target, shallow=False)
                except OSError:
                    same = False
                kept += 0 if same else 1
                continue
            try:
                shutil.copy2(source, target)
                copied += 1
            except OSError:
                kept += 1
    return copied, kept


def move_legacy_folder(
    root: Path, new: str, legacy: tuple[str, ...], *, data_files_dir: Path = Path(".")
) -> list[str]:
    """Bring ``root/<old>``, for the newest old name that has a folder, to ``root/<new>``. Returns
    one plain line for the log when something was done. Never raises for a file problem.

    App-named data files may be kept in a subdirectory of the profile.
    """
    lines: list[str] = []
    dest = root / new
    try:
        if any((dest / _note_name(old)).exists() for old in legacy):
            return lines  # done on an earlier start
    except OSError:
        return lines
    for old in legacy:
        src = root / old
        note = dest / _note_name(old)
        try:
            if not src.is_dir() or os.path.normcase(str(src)) == os.path.normcase(str(dest)):
                continue
        except OSError:
            continue
        renamed = False
        if not dest.exists():
            try:
                os.rename(src, dest)
                renamed = True
            except OSError:
                pass  # a file in it is open (an old copy still running): copy instead
        if renamed:
            leftover = _rename_files(dest / data_files_dir, old, new)
            line = f"moved {src} to {dest}"
            if leftover:
                line += f" ({len(leftover)} file(s) kept their old name)"
        else:
            copied, kept = _merge(src, dest, old, new, data_files_dir)
            if kept:
                line = (f"copied {copied} file(s) from {src} to {dest}; kept {src} because {kept} file(s) "
                        f"there differ from the ones in {dest}")
            else:
                shutil.rmtree(src, ignore_errors=True)
                line = f"copied {copied} file(s) from {src} to {dest} and removed {src}"
                if src.exists():
                    line += " (some of it could not be removed)"
        try:
            dest.mkdir(parents=True, exist_ok=True)
            note.write_text(f"{new} moved the files of {old}, its old name, from {src} to this folder on "
                            f"{date.today().isoformat()}.\n", encoding="utf-8")
        except OSError:
            pass
        lines.append(line)
        break  # the newest old name only: an older folder is what that one was made from
    return lines


def move_legacy_folders(roaming: Path, local: Path, new: str, legacy: tuple[str, ...]) -> list[str]:
    """Both of the app's folders: settings (``roaming``) and data (``local``)."""
    return move_legacy_folder(roaming, new, legacy) + move_legacy_folder(local, new, legacy)
