"""Connections against a real local MCP server built with the official SDK (stdio and streamable HTTP).

Skipped when the ``mcp`` SDK is not installed (a dependency of Voxling, missing only in an older source install).
No real accounts: ``mcp_standin_server.py`` is a stand-in notes app on this PC."""
from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp")

from voxling.connections import catalog  # noqa: E402
from voxling.connections import manager as M  # noqa: E402
from voxling.connections.catalog import ServerSpec  # noqa: E402
from voxling.connections.skills import ConnectionProblem, catalogue, make_skills  # noqa: E402
from voxling.connections.store import ConnectionsConfig, Vault  # noqa: E402
from voxling.skills.runner import SkillRunner  # noqa: E402
from voxling.win.credentials import MemorySecretStore  # noqa: E402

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
    for s in specs:
        if s.transport == "stdio":
            mgr.approve(s.id)  # the user said yes to the program (None, and no yes, when it is not found)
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
    # the program ended: the manager notices, starts it again and its tools come back. Until it has
    # noticed, the old connection can still read as connected and a call on it drops: try again.
    def works_again() -> bool:
        if mgr.status("notes").state != M.CONNECTED:
            return False
        try:
            return asyncio.run(mgr.call("notes", "search", {"query": "milk"}))["is_error"] is False
        except ConnectionProblem:
            return False

    assert wait_for(works_again, 30)


def test_missing_program_fails_plainly():
    spec = ServerSpec("ghost", "Ghost", transport="stdio", command="no-such-program-voxling.exe", auth="none",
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


@contextlib.contextmanager
def standin_http(*extra: str, token: str | None = "standin-token-1234567890"):
    """The stand-in over streamable HTTP on a free port: ``(port, token)``. Stopped afterwards."""
    port = free_port()
    proc = subprocess.Popen([sys.executable, SERVER, "http", str(port), *([token] if token else []), *extra],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        assert wait_for(lambda: _listening(port), 20), "the stand-in HTTP server did not start"
        yield port, token
    finally:
        proc.kill()
        proc.wait(5)


@pytest.fixture
def http_server():
    with standin_http() as served:
        yield served


def standin(port: int, what: str):
    """The stand-in's own paths: ``stats`` (connections opened) or ``revoke`` (the token stops working)."""
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/standin/{what}", timeout=5) as r:
        body = r.read()
    return json.loads(body) if what == "stats" else body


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
        # a wrong token: the server says 401 and the connection asks for a new key, not a crash
        mgr.set_token("web", "wrong-token-0987654321").result(30)
        assert wait_for(lambda: mgr.status("web").state == M.REAUTH), mgr.status("web")
        assert "access key" in mgr.status("web").message
        skills = make_skills(mgr)
        assert not [n for n in skills if n.startswith("mcp.web.")]
        assert "Reconnect Web notes in Settings" in catalogue(skills)
    finally:
        M.install(None)
        mgr.shutdown()


def test_curated_entries_are_vendor_https_servers():
    for spec in catalog.CURATED:
        assert spec.url.startswith("https://") and spec.auth in ("oauth", "token")


def test_background_oauth_never_opens_the_browser(http_server, monkeypatch):
    from voxling.connections import oauth

    opened = []
    monkeypatch.setattr(oauth, "open_browser", lambda url: opened.append(url) or True)
    port, _token = http_server
    spec = ServerSpec("guarded", "Guarded", url=f"http://127.0.0.1:{port}/mcp", auth="oauth", curated=False,
                      timeout_s=10)
    secrets = MemorySecretStore()
    Vault(secrets, "guarded").set_json("tokens", {"access_token": "expired-token-1234", "token_type": "Bearer"})
    mgr = manager_for(spec, secrets=secrets)
    try:
        assert wait_for(lambda: mgr.status("guarded").state == M.REAUTH, 40), mgr.status("guarded")
        assert mgr.status("guarded").message == M.SIGN_IN_AGAIN
        assert opened == []  # a reconnect that needs a new sign-in says so; it never pops a browser up
    finally:
        M.install(None)
        mgr.shutdown()


def test_tokens_round_trip_through_credential_storage_and_are_scrubbed():
    from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

    from voxling.connections._sdk import VaultTokenStorage
    from voxling.core.redact import forget_secrets, scrub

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
    from voxling.connections.oauth import registered_port

    assert registered_port(store.vault) == 33418
    forget_secrets()


def test_connect_and_disconnect_cleanly(stdio_notes, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="voxling.connections")
    mgr = stdio_notes
    from tests.test_connections import settled

    assert wait_for(lambda: mgr.status("notes").state == M.CONNECTED) and settled(mgr, "notes")
    mgr.connect("notes").result(30)  # restart: the old session is closed in the task that opened it
    assert wait_for(lambda: mgr.status("notes").state == M.CONNECTED)
    mgr.disconnect("notes").result(30)
    assert not [r for r in caplog.records if "connection failed" in r.getMessage()]
    assert any("connected, 7 tools" in r.getMessage() for r in caplog.records)


# --------------------------------------------------------------------------- reliability (audit fixes)

def test_a_key_revoked_mid_session_says_reconnect_in_settings():
    with standin_http() as (port, token):
        spec = ServerSpec("web", "Web notes", url=f"http://127.0.0.1:{port}/mcp", auth="token", curated=False,
                          timeout_s=15)
        secrets = MemorySecretStore()
        Vault(secrets, "web").set("token", token)
        mgr = manager_for(spec, secrets=secrets)
        try:
            assert wait_for(lambda: mgr.status("web").state == M.CONNECTED), mgr.status("web")
            r = runner()
            assert asyncio.run(r.call("mcp.web.search", {"query": "milk"}, mode="background"))["status"] == "done"
            standin(port, "revoke")  # the key was revoked (or expired) on the app's side
            out = asyncio.run(r.call("mcp.web.search", {"query": "milk"}, mode="background"))
            assert out["status"] == "failed" and out["data"]["problem"] == "sign_in", out
            assert "Reconnect Web notes in Settings" in out["error"]  # what a Live conversation tells the user
            assert wait_for(lambda: mgr.status("web").state == M.REAUTH), mgr.status("web")
            assert "did not accept the access key" in mgr.status("web").message
            again = asyncio.run(r.call("mcp.web.search", {"query": "bread"}, mode="background"))
            assert "Reconnect Web notes in Settings" in again["error"]
            time.sleep(1.0)
            assert standin(port, "stats")["connects"] == 1  # no loop of reconnects with a refused key
        finally:
            M.install(None)
            mgr.shutdown()


def test_every_tool_of_a_big_server_is_reachable_and_long_schemas_stay_valid_json():
    from voxling.brain.live.tools import tool_specs
    from voxling.connections import skills as S
    from voxling.skills.runner import short_result

    with standin_http("--extra", "300", token=None) as (port, _token):
        spec = ServerSpec("web", "Web notes", url=f"http://127.0.0.1:{port}/mcp", auth="none", curated=False,
                          timeout_s=15)
        mgr = manager_for(spec)
        try:
            assert wait_for(lambda: mgr.status("web").state == M.CONNECTED, 30), mgr.status("web")
            assert len(mgr.known_tools()) == 7 + 300 + 1  # every tool, not the first 80
            r = runner()
            names = r.names()
            assert len([n for n in names if n.startswith("mcp.")]) <= S.OFFERED_PER_SERVER + 2
            assert len(r.catalogue().encode()) < 20_000 and "more (mcp.tools)" in r.catalogue()
            assert len(str(tool_specs(names))) < 20_000
            # beyond the old limit of 80: found by search, called by name and through mcp.call
            found = asyncio.run(r.call(S.HELP_SKILL, {"app": "web", "query": "note_250"}, mode="background"))
            assert found["data"]["tools"][0].startswith("mcp.web.note_250(")
            out = asyncio.run(r.call("mcp.web.note_250", {}, mode="background"))
            assert out["status"] == "done" and "note 250" in out["data"]["untrusted"]
            out = asyncio.run(r.call(S.CALL_SKILL, {"app": "web", "tool": "note_299", "args": {}}, mode="background"))
            assert out["status"] == "done" and "note 299" in out["data"]["untrusted"]
            declined = asyncio.run(r.call(S.CALL_SKILL, {"app": "web", "tool": "bulk_edit", "args": {
                "changes": [{"page_id": "p-1", "colour": "colour-01"}]}}, mode="background"))
            assert declined["status"] == "declined"  # a change asks first, through mcp.call too
            # a long, nested schema: shortened by structure, always whole JSON, required arguments kept
            one = asyncio.run(r.call(S.HELP_SKILL, {"app": "web", "tool": "bulk_edit"}, mode="background"))
            schema = json.loads(one["data"]["schema"])
            assert "changes" in schema["required"] and schema["properties"]["changes"]["type"] == "array"
            assert len(one["data"]["schema"]) <= S.SCHEMA_BUDGET + 50 and one["data"]["shortened"]
            assert json.loads(short_result(one))["data"]["schema"] == one["data"]["schema"]
            owner = asyncio.run(r.call(S.HELP_SKILL, {"app": "web", "tool": "bulk_edit", "argument": "changes.owner"},
                                       mode="background"))
            assert "name" in json.loads(owner["data"]["schema"]).get("properties", {}), owner
            # the listing, a page at a time, reaches every tool
            seen, cursor = [], None
            for _ in range(200):
                page = asyncio.run(r.call(S.HELP_SKILL, {"app": "web", **({"cursor": cursor} if cursor else {})},
                                          mode="background"))
                json.loads(short_result(page))
                seen += [e.split("(")[0] for e in page["data"]["tools"]]
                cursor = page["data"].get("next_cursor")
                if not cursor:
                    break
            assert len(seen) == len(set(seen)) == 308
        finally:
            M.install(None)
            mgr.shutdown()


def test_concurrent_first_calls_open_one_connection():
    with standin_http(token=None) as (port, _token):
        spec = ServerSpec("web", "Web notes", url=f"http://127.0.0.1:{port}/mcp", auth="none", curated=False,
                          timeout_s=15)
        cfg = ConnectionsConfig(enabled={}, allow_own=True, own=[spec])
        mgr = M.ConnectionManager(MemorySecretStore(), cfg, save=None)
        M.install(mgr)
        try:
            mgr.start()  # nothing on yet
            cfg.enabled["web"] = True  # on, not connected: the first calls connect it

            async def calls():
                return await asyncio.gather(*(mgr.call("web", "search", {"query": "milk"}) for _ in range(6)))

            assert all(not x["is_error"] for x in asyncio.run(calls()))
            assert standin(port, "stats")["connects"] == 1
            futures = [mgr.connect("web") for _ in range(3)]  # restarts at once: one new connection
            assert all(f.result(30) == "" for f in futures)
            assert standin(port, "stats")["connects"] == 2
        finally:
            M.install(None)
            mgr.shutdown()


def test_a_connect_while_a_program_is_starting_starts_it_once(tmp_path):
    count = tmp_path / "starts.txt"
    spec = ServerSpec("notes", "Notes", transport="stdio", command=sys.executable,
                      args=(SERVER, "stdio", "--count", str(count)), auth="none", curated=False, timeout_s=10)
    cfg = ConnectionsConfig(enabled={}, allow_own=True, own=[spec])
    mgr = M.ConnectionManager(MemorySecretStore(), cfg, save=None)
    assert mgr.approve("notes") is not None
    try:
        mgr.start()
        cfg.enabled["notes"] = True
        first = mgr.connect("notes")
        time.sleep(0.3)
        assert not first.done()  # the program is still starting
        second = mgr.connect("notes")  # e.g. the switch on the Connections page, at the same time
        assert first.result(30) == "" and second.result(30) == ""
        assert mgr.status("notes").state == M.CONNECTED
        assert count.read_text(encoding="utf-8").count("started") == 1
    finally:
        mgr.shutdown()
