"""Settings > Connections, on Qt's offscreen platform, with a stand-in server (no SDK, no accounts)."""
from __future__ import annotations

import sys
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


# --------------------------------------------------------------------------- command-line apps


def _fake_cli(tmp_path):
    from .test_connections_cli import FAKE

    folder = tmp_path / "apps"
    folder.mkdir(exist_ok=True)
    script = folder / "fake.py"
    script.write_text(FAKE, encoding="utf-8")
    return script


def _only_codex(monkeypatch, tmp_path):
    """Ready-made apps as on a PC with only a fake Codex installed (never the real ones)."""
    from vayke.connections import cli

    fake = tmp_path / "codex.exe"
    fake.write_bytes(b"MZ")
    monkeypatch.setattr(cli, "locate", lambda spec: str(fake) if spec.id == "codex" else "")
    monkeypatch.setattr(cli, "signed_in", lambda preset: True)
    return fake


def test_ready_made_apps_show_install_state_examples_and_safe_mode(app, window, monkeypatch, tmp_path):
    win, mgr, _server = window
    fake = _only_codex(monkeypatch, tmp_path)
    page = win.connections
    page.refresh()
    grok, codex = page._rows["grok"], page._rows["codex"]
    assert grok["state"].text().startswith("Not installed") and "docs.grok.com" in grok["state"].text()
    assert not grok["install"].isHidden() and grok["try"].isHidden() and grok["connect"].isHidden()
    assert codex["state"].text().startswith("Installed") and str(fake) in codex["state"].text()
    assert not codex["connect"].isHidden() and codex["install"].isHidden() and codex["try"].isHidden()
    texts = [w.text() for w in codex["box"].findChildren(type(codex["state"]))]
    assert any("Ask ChatGPT for three names" in t for t in texts)
    assert any(t.startswith("Safe mode: Read-only") for t in texts)
    codex["connect"].click()  # Set up: shows exactly what it would run, and asks
    assert not codex["approve"].isHidden()
    shown = codex["approve"].hint
    assert str(fake) in shown and "--sandbox read-only" in shown and "{question}" in shown
    codex["approve"].dismissed.emit()  # no: nothing is approved or run
    assert codex["approve"].isHidden() and mgr.needs_approval("codex")


def test_add_a_command_line_app_test_it_save_it_and_try_it(app, window, tmp_path):
    win, mgr, _server = window
    page = win.connections
    script = _fake_cli(tmp_path)
    page.allow_own.click()
    page.warning.actionClicked.emit()
    page.kind.set_value("cli", emit=True)
    assert not page.args_row.isHidden() and page.auth_row.isHidden() and not page.detect.isHidden()
    page.own_name.setText("Helper")
    page.own_where.setText(sys.executable)
    page.own_args.setText(f'"{script}" -p')
    page.own_test.click()
    assert "{question}" in page.own_error.text() and not page.own_error.isHidden()  # explained, nothing ran
    page.own_args.setText(f'"{script}" -p {{question}}')
    page.own_test.click()
    assert not page.draft_approve.isHidden() and sys.executable in page.draft_approve.hint
    page.draft_approve.actionClicked.emit()
    assert settle(app, lambda: page.own_error.text().startswith("Helper answered: You asked:"), 20)
    page.own_add.click()
    assert [s.id for s in mgr.config.own] == ["helper"] and mgr.config.is_on("helper")
    assert not mgr.needs_approval("helper")  # the yes given in Test counts: asked once
    row = page._rows["helper"]
    assert settle(app, lambda: not row["try"].isHidden() and row["state"].text().startswith("Ready"))
    row["try"].click()
    assert settle(app, lambda: row["answer"].text().startswith("Helper answered: You asked: Reply"), 20)


def test_detect_reads_the_help_after_a_yes(app, window, tmp_path):
    win, mgr, _server = window
    page = win.connections
    script = _fake_cli(tmp_path)
    bat = script.parent / "helper.cmd"
    bat.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    page.allow_own.click()
    page.warning.actionClicked.emit()
    page.kind.set_value("cli", emit=True)
    page.own_where.setText(str(bat))
    page.detect.click()
    assert not page.draft_approve.isHidden() and "--help" in page.draft_approve.hint
    page.draft_approve.actionClicked.emit()
    assert settle(app, lambda: page.own_args.text().startswith("-p"), 20)
    assert page.own_args.text().endswith("{question}") and "non-interactively" in page.own_error.text()


def test_a_missing_program_is_explained_with_the_fix(app, window):
    win, _mgr, _server = window
    page = win.connections
    page.allow_own.click()
    page.warning.actionClicked.emit()
    page.kind.set_value("cli", emit=True)
    page.own_name.setText("Grok")
    page.own_where.setText("no-such-grok-xyz")
    page.own_args.setText("-p {question}")
    page.own_test.click()
    text = page.own_error.text()
    assert "couldn't find the program no-such-grok-xyz" in text and "Browse" in text


def test_a_migration_note_shows_once(app, tmp_path, monkeypatch):
    import json as _json

    from vayke.core.config import Settings
    from vayke.ui.bridge import AppContext, Bridge
    from vayke.ui.settings import SettingsWindow

    monkeypatch.setenv("VAYKE_HOME", str(tmp_path))
    monkeypatch.setattr(motion, "_system_animations", lambda: False)
    from .test_connections_cli import USERS_ENTRY

    (tmp_path / "connections.json").write_text(_json.dumps({"allow_own": True, "own": [USERS_ENTRY],
                                                            "enabled": {"grok": True}}), encoding="utf-8")
    mgr = M.ConnectionManager(MemorySecretStore(), load_config())
    M.install(mgr)
    win = SettingsWindow(AppContext(settings=Settings(), secrets=MemorySecretStore(), bridge=Bridge()))
    try:
        win.open_page("connections")
        page = win.connections
        notes = [page.notices.itemAt(i).widget() for i in range(page.notices.count())]
        assert len(notes) == 1 and "ready-made Grok entry" in notes[0].message
        notes[0].dismissed.emit()
        assert page.notices.count() == 0 and load_config().notices == []
    finally:
        mgr.shutdown()
        M.install(None)
        win.close()
        win.deleteLater()
        app.processEvents()
