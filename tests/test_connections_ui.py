"""Settings > Connections, on Qt's offscreen platform, with a stand-in server (no SDK, no accounts)."""
from __future__ import annotations

import time

import pytest
from PySide6.QtWidgets import QApplication

from vayke.connections import manager as M
from vayke.connections.store import ConnectionsConfig, Vault, load_config
from vayke.core.config import Settings
from vayke.ui import motion
from vayke.ui.bridge import AppContext, Bridge
from vayke.win.credentials import MemorySecretStore

from .test_connections import FakeServer


@pytest.fixture(scope="module")
def app():
    qapp = QApplication.instance() or QApplication(["vayke-tests", "-platform", "offscreen"])
    if qapp.platformName() != "offscreen":
        pytest.skip("these tests open windows; they only run on Qt's offscreen platform")
    return qapp


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    monkeypatch.setenv("VAYKE_HOME", str(tmp_path))
    monkeypatch.setattr(motion, "_system_animations", lambda: False)
    server = FakeServer()
    secrets = MemorySecretStore()
    mgr = M.ConnectionManager(secrets, ConnectionsConfig(), opener=server.opener)
    M.install(mgr)
    from vayke.ui.settings import SettingsWindow

    win = SettingsWindow(AppContext(settings=Settings(), secrets=secrets, bridge=Bridge()))
    win.open_page("connections")
    yield win, mgr, server
    mgr.shutdown()
    M.install(None)
    win.close()
    win.deleteLater()
    app.processEvents()  # as the other window tests do: never flush every pending deletion at once


def settle(app, cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_connect_shows_state_and_disconnect_signs_out(app, window):
    win, mgr, server = window
    page = win.connections
    assert win.page() == "connections"
    row = page._rows["notion"]
    assert not row["connect"].isHidden() and row["disconnect"].isHidden()
    assert row["state"].text() == "Not connected"
    row["connect"].click()  # the stand-in signs in at once (a real app opens the browser)
    assert settle(app, lambda: mgr.status("notion").state == M.CONNECTED)
    Vault(mgr.secrets, "notion").set_json("tokens", {"access_token": "x" * 20})  # what a real sign-in leaves
    page.refresh()
    assert settle(app, lambda: row["state"].text().startswith("Connected · 6 actions"))
    assert row["connect"].isHidden() and not row["disconnect"].isHidden() and row["switch"].isChecked()
    assert load_config().is_on("notion")  # remembered in connections.json
    row["switch"].click()  # off without signing out
    assert settle(app, lambda: mgr.connected_tools() == [] and row["state"].text() == "Connected, switched off")
    row["disconnect"].confirmed.emit()
    assert settle(app, lambda: not mgr.signed_in("notion") and not row["connect"].isHidden())


def test_token_apps_ask_for_a_token(app, window):
    win, mgr, server = window
    row = win.connections._rows["github"]
    row["connect"].click()
    assert not row["token"].isHidden()
    row["field"].setText("ghp_" + "a" * 36)
    win.connections._save_token("github")
    assert row["field"].text() == "" and mgr.secrets.get("mcp/github/token") == "ghp_" + "a" * 36
    assert settle(app, lambda: mgr.status("github").state == M.CONNECTED)


def test_own_servers_need_the_warning_first(app, window):
    win, mgr, server = window
    page = win.connections
    assert page.form.isHidden()
    page.allow_own.click()
    assert not page.allow_own.isChecked() and not page.warning.isHidden() and not mgr.config.allow_own
    page.warning.actionClicked.emit()
    assert mgr.config.allow_own and not page.form.isHidden()
    page.own_name.setText("My tracker")
    page.own_where.setText("http://tracker.example/mcp")
    page._add_own()
    assert not page.own_error.isHidden() and mgr.config.own == []  # http to another PC is refused
    page.own_where.setText("https://tracker.example/mcp")
    page._add_own()
    assert [s.id for s in mgr.config.own] == ["my_tracker"] and "my_tracker" in page._rows
    page.allow_own.click()  # off again: own servers leave the list
    assert not mgr.config.allow_own and "my_tracker" not in page._rows


def _refuse_now(mgr, server, sid):
    """The app stops accepting the stored sign-in, and a call finds out."""
    import asyncio

    from vayke.connections.skills import ConnectionProblem

    server.refused = True
    with pytest.raises(ConnectionProblem) as e:
        asyncio.run(mgr.call(sid, "search", {"query": "x"}))
    assert e.value.code == "sign_in"


def test_an_expired_sign_in_shows_sign_in_again(app, window):
    win, mgr, server = window
    page = win.connections
    row = page._rows["notion"]
    row["connect"].click()
    assert settle(app, lambda: mgr.status("notion").state == M.CONNECTED)
    Vault(mgr.secrets, "notion").set_json("tokens", {"access_token": "x" * 20})  # what a real sign-in leaves
    page.refresh()
    assert settle(app, lambda: row["connect"].isHidden())
    _refuse_now(mgr, server, "notion")
    assert settle(app, lambda: mgr.status("notion").state == M.REAUTH and not row["connect"].isHidden())
    assert row["connect"].text() == "Sign in again" and row["connect"].isEnabled()
    assert "Sign in again to keep using this connection" in row["state"].text()
    assert not row["disconnect"].isHidden()  # signing out stays possible too
    row["connect"].click()  # opens the sign-in again (the stand-in accepts it at once)
    assert settle(app, lambda: mgr.status("notion").state == M.CONNECTED and row["connect"].isHidden())
    assert row["connect"].text() == "Connect"


def test_a_refused_key_shows_replace_key(app, window):
    win, mgr, server = window
    page = win.connections
    row = page._rows["github"]
    row["connect"].click()
    row["field"].setText("ghp_" + "a" * 36)
    page._save_token("github")
    assert settle(app, lambda: mgr.status("github").state == M.CONNECTED and row["connect"].isHidden())
    _refuse_now(mgr, server, "github")
    assert settle(app, lambda: mgr.status("github").state == M.REAUTH and not row["connect"].isHidden())
    assert row["connect"].text() == "Replace key"
    assert "did not accept the access key" in row["state"].text()
    row["connect"].click()
    assert not row["token"].isHidden()
    server.refused = False
    row["field"].setText("ghp_" + "b" * 36)
    page._save_token("github")
    assert settle(app, lambda: mgr.status("github").state == M.CONNECTED and row["connect"].isHidden())
    assert mgr.secrets.get("mcp/github/token") == "ghp_" + "b" * 36
