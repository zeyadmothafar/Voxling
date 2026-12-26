"""The connections audit of 26 Dec 2026: what each confirmed finding must not do again.

No server, assistant, Credential Manager, registry or network: the manager is a stand-in or runs against
``test_connections``' stand-in sessions, and assistants are never started."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from voxling.connections import manager as M
from voxling.connections.policy import ToolFacts
from voxling.connections.skills import CALL_SKILL, make_skills
from voxling.core import allow_all
from voxling.core.config import Settings
from voxling.skills.runner import SkillRunner


def run(coro):
    return asyncio.run(coro)


class Asker:
    def __init__(self, answer=False):
        self.answer = answer
        self.requests: list[dict] = []

    async def __call__(self, request):
        self.requests.append(request)
        return self.answer


class StandIn:
    """A manager that knows some tools and notes what was called."""

    def __init__(self, *tools: ToolFacts, apps=()):
        self.tools = list(tools)
        self.apps = list(apps)
        self.calls: list[tuple] = []
        self.asked: list[str] = []

    def known_tools(self):
        return self.tools

    connected_tools = known_tools

    def needs_reconnect(self):
        return []

    def cli_apps(self):
        return self.apps

    def time_limit(self, _server):
        return 5.0

    def status(self, _server):
        return M.Status(M.READY)

    async def call(self, server, tool, args, *, timeout_s=None):
        self.calls.append((server, tool, args))
        return {"content": [{"type": "text", "text": "ok"}], "structured": None, "is_error": False}


def tool(name, *, read_only=None, destructive=None, title="", params=None):
    return ToolFacts(server="shop", app="Shop", name=name, title=title, read_only=read_only, destructive=destructive,
                     params=params)


# --------------------------------------------------------------------------- 1. Allow everything through mcp.call

CARD = "card 4111 1111 1111 1111"


@pytest.mark.parametrize("name,args,area", [
    ("create_payment", {"amount": 5}, "money"),
    ("delete_page", {"id": "1"}, "security"),
    ("update_permissions", {"who": "x"}, "security"),
    ("send_message", {"body": CARD, "attachments": ["C:\\a.pdf"]}, "sensitive"),
    ("send_message", {"body": CARD}, "money"),
    ("send_message", {"message": {"body": CARD}}, "money"),
    ("send_message", {"messages": [{"parts": [{"text": CARD}]}]}, "money"),
    ("send_message", {"message": {"number": 4111111111111111}}, "money"),
    ("send_message", {"message": {"text": "see this", "attachments": ["C:\\a.pdf"]}}, "sensitive"),
    ("send_message", {"message": {"text": "running late"}}, ""),
    ("create_page", {"title": "Trip"}, ""),
])
def test_allow_everything_judges_a_tool_the_same_directly_and_through_mcp_call(name, args, area):
    for call, given in ((f"mcp.shop.{name}", args), (CALL_SKILL, {"app": "shop", "tool": name, "args": args})):
        mgr = StandIn(tool(name))
        r = SkillRunner(Settings(allow_all="session"), registry=make_skills(mgr))
        ask = Asker()
        out = run(r.call(call, given, mode="background", confirm=ask))
        if area:
            assert out["status"] == "declined" and len(ask.requests) == 1 and not mgr.calls, call
            assert str(allow_all.NOTES[area]) in str(ask.requests[0]["detail"]), call
        else:
            assert out["status"] == "done" and not ask.requests and mgr.calls == [("shop", name, args)], call


def test_allow_everything_never_gives_the_first_yes_to_a_program():
    from tests.test_connections_setup import FakeManager
    from voxling.skills import load_all

    mgr = FakeManager()
    M.install(mgr)
    try:
        r = SkillRunner(Settings(allow_all="always"), registry={"connections.setup": load_all()["connections.setup"]})
        ask = Asker()
        out = run(r.call("connections.setup", {"app": "Grok Build"}, mode="background", confirm=ask))
    finally:
        M.install(None)
    assert out["status"] == "declined" and len(ask.requests) == 1
    assert not mgr.approved and not [c for c in mgr.calls if c[0] in ("approve", "try_it")]
    assert str(allow_all.NOTES["security"]) in str(ask.requests[0]["detail"])
