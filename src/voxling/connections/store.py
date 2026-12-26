"""Which connections are on, and where their sign-in lives.

``connections.json`` (next to settings.json, in Voxling's own folder that skills never
touch) holds only switches and server definitions: which servers are on, whether
the user allowed servers of their own, those servers' addresses or programs, and the
programs the user said yes to starting (``programs``).
No token, key or password is ever written there. It is loaded and saved through ``core.safe_file``: a copy is
kept beside it (``connections.json.bak``), and a damaged file is set aside, never written over.

Sign-in material (OAuth tokens, the OAuth client registration, a personal access
token) lives in Windows Credential Manager through Voxling's ``SecretStore``, under
``Voxling:mcp/<server>/<what>``. A Credential Manager entry holds at most 1280
characters, and OAuth tokens can be longer, so ``Vault`` splits a long value over
numbered entries (``…#1``, ``…#2``) and joins them again on reading.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core import safe_file
from ..core.config import config_dir
from ..core.text import N_
from .catalog import QUESTION, RENAMED, Catalog, ServerSpec, cli_preset

log = logging.getLogger("voxling.connections.store")

CHUNK = 1200  # characters per Credential Manager entry (the limit is 1280)
MAX_CHUNKS = 16


def config_path() -> Path:
    return config_dir() / "connections.json"


@dataclass
class ConnectionsConfig:
    enabled: dict[str, bool] = field(default_factory=dict)  # server id -> switched on
    allow_own: bool = False  # the user accepted the warning and may add servers of their own
    own: list[ServerSpec] = field(default_factory=list)
    # server id -> the program the user said yes to starting (``programs.Program.key``: exact path and arguments)
    approved: dict[str, str] = field(default_factory=dict)
    # ready-made command-line app id -> the user's changes: command, args, cwd, timeout_s, output, json_field
    apps: dict[str, dict] = field(default_factory=dict)
    # one-time notes for the Connections page (an entry Voxling changed), until read: {"text": an N_ template,
    # and its fields}, so the page shows them in the user's language
    notices: list[dict[str, str]] = field(default_factory=list)
    migrated: bool = field(default=False, compare=False)  # load_config changed something: save it
    left_out: bool = field(default=False, compare=False)  # an entry could not be used: the next save keeps the old file

    def catalog(self) -> Catalog:
        return Catalog(own=list(self.own), allow_own=self.allow_own, apps=dict(self.apps))

    def is_on(self, server_id: str) -> bool:
        return bool(self.enabled.get(server_id, False))

    def to_json(self) -> dict[str, Any]:
        return {"enabled": {k: bool(v) for k, v in self.enabled.items()}, "allow_own": self.allow_own,
                "own": [s.to_json() for s in self.own],
                "approved": {k: str(v) for k, v in self.approved.items()},
                "apps": {k: dict(v) for k, v in self.apps.items() if isinstance(v, dict) and v},
                **({"notices": list(self.notices)} if self.notices else {})}


def load_config(path: Path | None = None) -> ConnectionsConfig:
    """The saved switches; a damaged file gives its copy, and without one everything is off."""
    p = path or config_path()
    cfg = ConnectionsConfig()
    raw = safe_file.load(p, "connections", rescue=lambda _damaged: {}).data
    if raw is None:
        return cfg
    if isinstance(raw.get("enabled"), dict):
        cfg.enabled = {str(k): v for k, v in raw["enabled"].items() if isinstance(v, bool)}
    cfg.allow_own = raw.get("allow_own") is True
    if isinstance(raw.get("approved"), dict):
        cfg.approved = {str(k): v for k, v in raw["approved"].items() if isinstance(v, str)}
    if isinstance(raw.get("apps"), dict):
        cfg.apps = {str(k): _app_overrides(v) for k, v in raw["apps"].items()
                    if (cli_preset(str(k)) or str(k) in RENAMED) and isinstance(v, dict)}
    if isinstance(raw.get("notices"), list):
        cfg.notices = [{str(k): str(v)[:200] for k, v in n.items()} for n in raw["notices"][:10]
                       if isinstance(n, dict) and n.get("text") in (MIGRATED_TO_PRESET, MIGRATED_TO_CLI)]
    for item in raw.get("own", []) if isinstance(raw.get("own"), list) else []:
        try:
            item = _migrate(item, cfg)
            if item is None:
                continue
            spec = ServerSpec.from_json(item)
        except (TypeError, ValueError, AttributeError, OverflowError):  # one damaged entry does not lose the others
            spec = None
        if spec is not None and all(s.id != spec.id for s in cfg.own):
            cfg.own.append(spec)
        elif spec is None:
            cfg.left_out = True
            log.warning("a server of the user's own in connections.json was not usable and is ignored")
    _rename(cfg)
    return cfg


def _rename(cfg: ConnectionsConfig) -> None:
    """Ready-made entries that were merged or renamed (``catalog.RENAMED``: Grok and Cursor became Grok Build):
    the user's switch, yes and changes move to the new id, once. It is on when any old one was on; the yes and
    the changes come from the one the user used most (on and approved, then on, then approved, then changed;
    Grok before Cursor), so the yes still fits the program it was given for (``programs.Program.key``: the tool
    found there runs with its own arguments, as before)."""
    merged: dict[str, list[str]] = {}
    for old, new in RENAMED.items():
        merged.setdefault(new, []).append(old)
    for new, olds in merged.items():
        had = [o for o in olds if o in cfg.enabled or o in cfg.approved or o in cfg.apps]
        if not had:
            continue

        def used(o: str) -> tuple[bool, bool, bool, bool]:
            on = cfg.enabled.get(o) is True
            return on and o in cfg.approved, on, o in cfg.approved, bool(cfg.apps.get(o))

        best = max(had, key=used)  # the first of the most used
        if new not in cfg.enabled and any(o in cfg.enabled for o in had):
            cfg.enabled[new] = any(cfg.enabled.get(o) is True for o in had)
        if new not in cfg.approved and best in cfg.approved:
            cfg.approved[new] = cfg.approved[best]
        if new not in cfg.apps and cfg.apps.get(best):
            cfg.apps[new] = cfg.apps[best]
        for o in had:
            cfg.enabled.pop(o, None)
            cfg.approved.pop(o, None)
            cfg.apps.pop(o, None)
        cfg.migrated = True
        log.info("ready-made %s became %s: on %s, yes kept %s, own settings %s", "+".join(had), new,
                 cfg.enabled.get(new, False), new in cfg.approved, bool(cfg.apps.get(new)))


_ALLOWED_OVERRIDES = {"command": str, "args": list, "cwd": str, "timeout_s": (int, float), "output": str,
                      "json_field": str}


def _app_overrides(raw: dict) -> dict:
    return {k: v for k, v in raw.items() if k in _ALLOWED_OVERRIDES and isinstance(v, _ALLOWED_OVERRIDES[k])
            and not isinstance(v, bool)}


# An argument that stands for the question in an entry written by hand ("question", "{prompt}", "<question>")
_PLACEHOLDER = re.compile(r"""["']?[{<$%\[]?\s*(?:question|prompt|query|your question|text|message)\s*[}>%\]]?["']?""", re.I)
_PROMPT_FLAGS = {"-p", "--prompt", "--print", "--single", "-q", "--query"}
# A program name that is a known command-line app -> the ready-made entry for it
_KNOWN_CLI = {"grok": "grok-build", "grok-build": "grok-build", "cursor-agent": "grok-build", "codex": "codex",
              "agy": "antigravity", "antigravity": "antigravity"}

MIGRATED_TO_PRESET = N_("Your connection {name} started a command-line app as if it were an MCP server, so it could not work. Voxling now uses its ready-made {app} entry instead: press Try it to check it.")  # tr: a one-time note on the Connections page; {name} is the user's name for it, {app} an app such as Grok
MIGRATED_TO_CLI = N_("Your connection {name} is a command-line app, not an MCP server, so Voxling now runs it as one, with the question as {question}. Press Try it to check it.")  # tr: a one-time note on the Connections page; {name} is the user's name for it; keep {question} as is


def _migrate(item: Any, cfg: ConnectionsConfig) -> Any:
    """An entry of the user's own that is really a command-line app (a stdio "server" whose arguments
    hold a prompt flag and a question placeholder, or whose program is a known AI command-line app):
    the ready-made entry for that app takes its place, or it becomes a command-line app of its own.
    Real MCP servers are left as they are. None: the entry is dropped (a ready-made one replaced it)."""
    if not isinstance(item, dict) or item.get("transport") != "stdio":
        return item
    command = str(item.get("command", "") or "").strip().strip('"')
    args = [str(a) for a in item.get("args", []) if isinstance(a, (str, int, float))]
    name = Path(command.replace("\\", "/")).name.lower()
    for ext in (".exe", ".cmd", ".bat"):
        name = name.removesuffix(ext)
    holder = next((i for i, a in enumerate(args) if _PLACEHOLDER.fullmatch(a.strip())), None)
    flagged = any(a in _PROMPT_FLAGS for a in args) and holder is not None
    preset_id = _KNOWN_CLI.get(name)
    if not flagged and preset_id is None:
        return item
    label = str(item.get("name", "") or item.get("id", ""))[:40]
    cfg.migrated = True
    if preset_id is not None:
        preset = cli_preset(preset_id)
        assert preset is not None
        old_id = str(item.get("id", ""))
        if old_id != preset_id:
            cfg.enabled.pop(old_id, None)
        cfg.enabled[preset_id] = True
        cfg.approved.pop(old_id, None)
        timeout = item.get("timeout_s")
        if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and timeout > preset.timeout_s:
            cfg.apps.setdefault(preset_id, {})["timeout_s"] = float(min(600, timeout))
        log.info("an own connection was a command-line app; the ready-made %s entry replaces it", preset_id)
        cfg.notices.append({"text": MIGRATED_TO_PRESET, "name": label, "app": preset.name})
        return None
    new_args = list(args)
    if holder is not None:
        new_args[holder] = QUESTION
    out = {**item, "transport": "cli", "args": new_args, "auth": "none"}
    cfg.approved.pop(str(item.get("id", "")), None)
    log.info("an own connection was a command-line app; it now runs as one")
    cfg.notices.append({"text": MIGRATED_TO_CLI, "name": label, "question": QUESTION})
    return out


def save_config(cfg: ConnectionsConfig, path: Path | None = None) -> None:
    """Write the switches and their copy. Raises ``OSError`` when they could not be saved."""
    p = path or config_path()
    if cfg.left_out:
        try:
            safe_file.set_aside(p)
        except FileNotFoundError:
            pass
        cfg.left_out = False
    safe_file.save(p, cfg.to_json())


class Vault:
    """A server's sign-in material in the ``SecretStore``, split over entries when long."""

    def __init__(self, secrets: Any, server_id: str) -> None:
        self.secrets = secrets
        self.server_id = server_id

    def _name(self, what: str, part: int = 0) -> str:
        base = f"mcp/{self.server_id}/{what}"
        return base if part == 0 else f"{base}#{part}"

    def get(self, what: str) -> str | None:
        if self.secrets is None:
            return None
        try:
            first = self.secrets.get(self._name(what))
        except Exception:  # noqa: BLE001 - a store that fails reads as nothing stored
            log.warning("reading a connection's sign-in failed")
            return None
        if first is None:
            return None
        head, sep, rest = first.partition("|")
        if not sep or not head.startswith("parts="):
            return first
        try:
            count = int(head[len("parts="):])
        except ValueError:
            return None
        parts = [rest]
        for i in range(1, min(count, MAX_CHUNKS)):
            piece = self.secrets.get(self._name(what, i))
            if piece is None:
                return None  # half a token is no token
            parts.append(piece)
        return "".join(parts)

    def set(self, what: str, value: str) -> None:
        """Store ``value`` (empty: remove it). Raises ``OSError``/``ValueError`` when the store refuses; what was
        stored before is then still there, so a sign-in that works is not lost to one that could not be kept."""
        if self.secrets is None:
            raise OSError("There is nowhere to keep the sign-in.")
        if not value:
            self.delete(what)
            return
        pieces = [value[i:i + CHUNK] for i in range(0, len(value), CHUNK)]
        if len(pieces) > MAX_CHUNKS:
            raise ValueError("The sign-in is too long to keep.")
        if len(pieces) > 1 or value.startswith("parts="):
            pieces[0] = f"parts={len(pieces)}|{pieces[0]}"
        names = [self._name(what, i) for i in range(len(pieces))]
        before = {name: self.secrets.get(name) for name in names}
        written: list[str] = []
        try:
            for name, piece in reversed(list(zip(names, pieces))):  # the first entry, which counts the others, last
                written.append(name)
                self.secrets.set(name, piece)
        except Exception:
            for name in written:
                try:
                    self.secrets.set(name, before[name]) if before[name] else self.secrets.delete(name)
                except Exception:  # noqa: BLE001 - the first error is the one to tell
                    log.warning("putting back a connection's sign-in failed")
            raise
        self.delete(what, since=len(pieces))  # parts of a longer one before it

    def delete(self, what: str, *, since: int = 0) -> None:
        if self.secrets is None:
            return
        for i in range(since, MAX_CHUNKS):
            try:
                self.secrets.delete(self._name(what, i))
            except Exception:  # noqa: BLE001
                log.warning("removing part of a connection's sign-in failed")

    def get_json(self, what: str) -> dict | None:
        text = self.get(what)
        if not text:
            return None
        try:
            value = json.loads(text)
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def set_json(self, what: str, value: dict | None) -> None:
        self.set(what, json.dumps(value, separators=(",", ":")) if value else "")

    def forget(self) -> None:
        """Remove everything kept for this server (Disconnect)."""
        for what in ("tokens", "client", "token"):
            self.delete(what)

    def signed_in(self, auth: str) -> bool:
        if auth == "none":
            return True
        if auth == "token":
            return bool(self.get("token"))
        return self.get_json("tokens") is not None
