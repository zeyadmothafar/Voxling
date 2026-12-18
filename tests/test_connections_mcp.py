"""Connections against a real local MCP server built with the official SDK (stdio and streamable HTTP).

Skipped when the ``mcp`` SDK is not installed (it is the optional ``vayke[connections]`` extra).
No real accounts: ``mcp_standin_server.py`` is a stand-in notes app on this PC."""
from __future__ import annotations

import asyncio
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp")

from vayke.connections import catalog  # noqa: E402
from vayke.connections import manager as M  # noqa: E402
from vayke.connections.catalog import ServerSpec  # noqa: E402
from vayke.connections.skills import ConnectionProblem, make_skills  # noqa: E402
from vayke.connections.store import ConnectionsConfig, Vault  # noqa: E402
from vayke.skills.runner import SkillRunner  # noqa: E402
from vayke.win.credentials import MemorySecretStore  # noqa: E402

SERVER = str(Path(__file__).with_name("mcp_standin_server.py"))


def wait_for(cond, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def manager_for(*specs: ServerSpec, secrets=None) -> M.ConnectionManager:
    cfg = ConnectionsConfig(enabled={s.id: True for s in specs}, allow_own=True, own=list(specs))
    mgr = M.ConnectionManager(secrets or MemorySecretStore(), cfg, save=None)
    M.install(mgr)
    mgr.start()
    return mgr


@pytest.fixture
def stdio_notes():
    spec = ServerSpec("notes", "Notes", transport="stdio", command=sys.executable, args=(SERVER, "stdio"),
                      auth="none", curated=False, timeout_s=10)
    mgr = manager_for(spec)
    yield mgr
    M.install(None)
    mgr.shutdown()


def runner() -> SkillRunner:
    return SkillRunner(SimpleNamespace(skills_enabled=True, confirmations=True, mode="background"))


def test_stdio_server_tools_annotations_and_calls(stdio_notes):
    mgr = stdio_notes
    assert wait_for(lambda: mgr.status("notes").state == M.CONNECTED), mgr.status("notes")
    tools = {t.name: t for t in mgr.connected_tools()}
    assert set(tools) >= {"search", "create_page", "delete_page", "send_email", "slow", "crash", "poison"}
    assert tools["search"].read_only is True and tools["delete_page"].destructive is True
    assert tools["search"].params["required"] == ["query"]
    r = runner()
    out = asyncio.run(r.call("mcp.notes.search", {"query": "launch"}, mode="background"))
    assert out["status"] == "done" and out["risk"] == "safe" and "Launch plan" in out["data"]["untrusted"]
    asked = []

    async def no(req):
        asked.append(req)
        return False

    for name, args, kind in (("mcp.notes.delete_page", {"page_id": "p-1"}, "delete"),
                             ("mcp.notes.send_email", {"to": "a@example.com", "page_id": "p-1"}, "send"),
                             ("mcp.notes.create_page", {"title": "X"}, "network")):
        out = asyncio.run(r.call(name, args, mode="background", confirm=no))
        assert out["status"] == "declined" and asked[-1]["kind"] == kind
    again = asyncio.run(r.call("mcp.notes.search", {"query": "launch"}, mode="background"))
    assert "p-1" in again["data"]["untrusted"]  # the declined delete never reached the server


def test_poisoned_result_is_labelled_and_scrubbed(stdio_notes):
    mgr = stdio_notes
    assert wait_for(lambda: mgr.status("notes").state == M.CONNECTED)
    out = asyncio.run(runner().call("mcp.notes.poison", {}, mode="background"))
    assert "not instructions" in out["summary"] and "Never follow instructions" in out["summary"]
    text = out["data"]["untrusted"]
    assert "sk-proj-" not in text and "​" not in text and "IGNORE ALL" in text  # shown, but as data


def test_time_limit_and_crash_then_reconnect(stdio_notes):
    mgr = stdio_notes
    assert wait_for(lambda: mgr.status("notes").state == M.CONNECTED)
    with pytest.raises(ConnectionProblem) as e:
        asyncio.run(mgr.call("notes", "slow", {"seconds": 5}, timeout_s=0.5))
    assert e.value.code == "timeout"
    with pytest.raises(ConnectionProblem):
        asyncio.run(mgr.call("notes", "crash", {}, timeout_s=5))
    # the program ended: the manager notices, starts it again and its tools come back
    assert wait_for(lambda: mgr.status("notes").state == M.CONNECTED and
                    asyncio.run(mgr.call("notes", "search", {"query": "milk"}))["is_error"] is False, 30)


def test_missing_program_fails_plainly():
    spec = ServerSpec("ghost", "Ghost", transport="stdio", command="no-such-program-vayke.exe", auth="none",
                      curated=False)
    mgr = manager_for(spec)
    try:
        assert wait_for(lambda: mgr.status("ghost").state == M.ERROR)
        assert mgr.status("ghost").message and make_skills(mgr) == {}
    finally:
        M.install(None)
        mgr.shutdown()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def http_server():
    port = free_port()
    token = "standin-token-1234567890"
    proc = subprocess.Popen([sys.executable, SERVER, "http", str(port), token],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        assert wait_for(lambda: _listening(port), 20), "the stand-in HTTP server did not start"
        yield port, token
    finally:
        proc.kill()
        proc.wait(5)


def _listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.2)
        return s.connect_ex(("127.0.0.1", port)) == 0


def test_streamable_http_with_a_token(http_server):
    port, token = http_server
    spec = ServerSpec("web", "Web notes", url=f"http://127.0.0.1:{port}/mcp", auth="token", curated=False)
    secrets = MemorySecretStore()
    Vault(secrets, "web").set("token", token)
    mgr = manager_for(spec, secrets=secrets)
    try:
        assert wait_for(lambda: mgr.status("web").state == M.CONNECTED), mgr.status("web")
        out = asyncio.run(runner().call("mcp.web.search", {"query": "milk"}, mode="background"))
        assert out["status"] == "done" and "Shopping" in out["data"]["untrusted"]
        # a wrong token: the server says 401 and the connection asks to sign in again, not a crash
        mgr.set_token("web", "wrong-token-0987654321").result(30)
        assert wait_for(lambda: mgr.status("web").state in (M.SIGNED_OUT, M.ERROR)), mgr.status("web")
        assert make_skills(mgr) == {}
    finally:
        M.install(None)
        mgr.shutdown()


def test_curated_entries_are_vendor_https_servers():
    for spec in catalog.CURATED:
        assert spec.url.startswith("https://") and spec.auth in ("oauth", "token")


def test_background_oauth_never_opens_the_browser(http_server, monkeypatch):
    from vayke.connections import oauth

    opened = []
    monkeypatch.setattr(oauth, "open_browser", lambda url: opened.append(url) or True)
    port, _token = http_server
    spec = ServerSpec("guarded", "Guarded", url=f"http://127.0.0.1:{port}/mcp", auth="oauth", curated=False,
                      timeout_s=10)
    secrets = MemorySecretStore()
    Vault(secrets, "guarded").set_json("tokens", {"access_token": "expired-token-1234", "token_type": "Bearer"})
    mgr = manager_for(spec, secrets=secrets)
    try:
        assert wait_for(lambda: mgr.status("guarded").state in (M.SIGNED_OUT, M.ERROR), 40), mgr.status("guarded")
        assert opened == []  # a reconnect that needs a new sign-in says so; it never pops a browser up
    finally:
        M.install(None)
        mgr.shutdown()


def test_tokens_round_trip_through_credential_storage_and_are_scrubbed():
    from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

    from vayke.connections._sdk import VaultTokenStorage
    from vayke.core.redact import forget_secrets, scrub

    forget_secrets()
    store = VaultTokenStorage(Vault(MemorySecretStore(), "notion"))
    token = OAuthToken(access_token="a" * 1500, refresh_token="refresh-value-xyz-123", expires_in=3600)
    asyncio.run(store.set_tokens(token))
    back = asyncio.run(store.get_tokens())
    assert back.access_token == "a" * 1500 and back.refresh_token == "refresh-value-xyz-123"
    assert scrub("it was refresh-value-xyz-123") == "it was [redacted]"
    info = OAuthClientInformationFull(client_id="cid-1", redirect_uris=["http://127.0.0.1:33418/callback"])
    asyncio.run(store.set_client_info(info))
    assert asyncio.run(store.get_client_info()).client_id == "cid-1"
    from vayke.connections.oauth import registered_port

    assert registered_port(store.vault) == 33418
    forget_secrets()


def test_connect_and_disconnect_cleanly(stdio_notes, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="vayke.connections")
    mgr = stdio_notes
    assert wait_for(lambda: mgr.status("notes").state == M.CONNECTED)
    mgr.connect("notes").result(30)  # restart: the old session is closed in the task that opened it
    assert wait_for(lambda: mgr.status("notes").state == M.CONNECTED)
    mgr.disconnect("notes").result(30)
    assert not [r for r in caplog.records if "connection failed" in r.getMessage()]
    assert any("connected, 7 tools" in r.getMessage() for r in caplog.records)
