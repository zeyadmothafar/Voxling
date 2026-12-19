"""Which connections are on, and where their sign-in lives.

``connections.json`` (next to settings.json, in Vayke's own folder that skills never
touch) holds only switches and server definitions: which servers are on, whether
the user allowed servers of their own, those servers' addresses or programs, and the
programs the user said yes to starting (``programs``).
No token, key or password is ever written there.

Sign-in material (OAuth tokens, the OAuth client registration, a personal access
token) lives in Windows Credential Manager through Vayke's ``SecretStore``, under
``Vayke:mcp/<server>/<what>``. A Credential Manager entry holds at most 1280
characters, and OAuth tokens can be longer, so ``Vault`` splits a long value over
numbered entries (``…#1``, ``…#2``) and joins them again on reading.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.config import config_dir
from .catalog import Catalog, ServerSpec

log = logging.getLogger("vayke.connections.store")

CHUNK = 1200  # characters per Credential Manager entry (the limit is 1280)
MAX_CHUNKS = 16
_lock = threading.Lock()


def config_path() -> Path:
    return config_dir() / "connections.json"


@dataclass
class ConnectionsConfig:
    enabled: dict[str, bool] = field(default_factory=dict)  # server id -> switched on
    allow_own: bool = False  # the user accepted the warning and may add servers of their own
    own: list[ServerSpec] = field(default_factory=list)
    # server id -> the program the user said yes to starting (``programs.Program.key``: exact path and arguments)
    approved: dict[str, str] = field(default_factory=dict)

    def catalog(self) -> Catalog:
        return Catalog(own=list(self.own), allow_own=self.allow_own)

    def is_on(self, server_id: str) -> bool:
        return bool(self.enabled.get(server_id, False))

    def to_json(self) -> dict[str, Any]:
        return {"enabled": {k: bool(v) for k, v in self.enabled.items()}, "allow_own": self.allow_own,
                "own": [s.to_json() for s in self.own],
                "approved": {k: str(v) for k, v in self.approved.items()}}


def load_config(path: Path | None = None) -> ConnectionsConfig:
    """The saved switches; anything unreadable falls back to everything off."""
    p = path or config_path()
    cfg = ConnectionsConfig()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cfg
    if not isinstance(raw, dict):
        return cfg
    if isinstance(raw.get("enabled"), dict):
        cfg.enabled = {str(k): v for k, v in raw["enabled"].items() if isinstance(v, bool)}
    cfg.allow_own = raw.get("allow_own") is True
    if isinstance(raw.get("approved"), dict):
        cfg.approved = {str(k): v for k, v in raw["approved"].items() if isinstance(v, str)}
    for item in raw.get("own", []) if isinstance(raw.get("own"), list) else []:
        spec = ServerSpec.from_json(item)
        if spec is not None and all(s.id != spec.id for s in cfg.own):
            cfg.own.append(spec)
        elif spec is None:
            log.warning("a server of the user's own in connections.json was not usable and is ignored")
    return cfg


def save_config(cfg: ConnectionsConfig, path: Path | None = None) -> None:
    p = path or config_path()
    with _lock:
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg.to_json(), indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)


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
        """Store ``value`` (empty: remove it). Raises ``OSError``/``ValueError`` when the store refuses."""
        if self.secrets is None:
            raise OSError("There is nowhere to keep the sign-in.")
        self.delete(what)
        if not value:
            return
        if len(value) <= CHUNK and not value.startswith("parts="):
            self.secrets.set(self._name(what), value)
            return
        pieces = [value[i:i + CHUNK] for i in range(0, len(value), CHUNK)]
        if len(pieces) > MAX_CHUNKS:
            raise ValueError("The sign-in is too long to keep.")
        for i, piece in enumerate(pieces[1:], start=1):
            self.secrets.set(self._name(what, i), piece)
        self.secrets.set(self._name(what), f"parts={len(pieces)}|{pieces[0]}")

    def delete(self, what: str) -> None:
        if self.secrets is None:
            return
        for i in range(MAX_CHUNKS):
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
