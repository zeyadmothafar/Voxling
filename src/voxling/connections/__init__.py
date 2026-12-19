"""Connections: apps' own MCP (Model Context Protocol) servers, as background skills.

An app that publishes an MCP server (Notion, Linear, GitHub, Atlassian ...) offers
precise actions (create a page, list issues) that Voxling can call instead of
clicking through the app's screens. This package is the client side:

* ``catalog``   the servers Voxling offers (a curated allowlist) and custom ones
* ``store``     which are switched on (connections.json) and their sign-in tokens
                (Windows Credential Manager only, never a file)
* ``policy``    how risky each tool call is, and how its result is made safe to
                hand to the model (untrusted, scrubbed, size-limited)
* ``skills``    connected servers' tools as skills named ``mcp.<server>.<tool>``,
                run by the ordinary ``SkillRunner`` with its checks and questions
* ``manager``   starts and stops servers on a thread of its own, with a time
                limit on every call and reconnection when a connection drops
* ``oauth``     signing in through the user's browser (OAuth 2.1 with PKCE and a
                loopback redirect)

The official ``mcp`` Python SDK is an optional extra (``pip install voxling[connections]``).
Without it Voxling runs as before: the Connections page says what is missing and no
``mcp.*`` skills are offered.
"""
from __future__ import annotations

import importlib.util


def sdk_available() -> bool:
    """Is the ``mcp`` SDK installed? Checked without importing it."""
    try:
        return importlib.util.find_spec("mcp") is not None
    except (ImportError, ValueError):
        return False


def get_manager():
    """The process-wide connection manager (made on first use), or None before the app made one."""
    from .manager import current

    return current()


__all__ = ["sdk_available", "get_manager"]
