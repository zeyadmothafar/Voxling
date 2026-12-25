"""Exercise curated Mac connections without real credentials, browser, or network."""
import asyncio
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from tests import mac_window
from voxling.connections import manager as mcp
from voxling.connections import oauth
from voxling.connections.oauth import Loopback, SignInFailed
from voxling.mac import connections


class MemoryStore(dict):
    def set(self, name, value):
        self[name] = value

    def delete(self, name):
        self.pop(name, None)


class FakeSession:
    def __init__(self):
        self.calls = []
        self.allowed = True

    async def list_tools(self):
        return SimpleNamespace(tools=[
            {"name": "list_issues", "title": "Open requests", "inputSchema": {"type": "object"},
             "annotations": {"readOnlyHint": self.allowed}},
            {"name": "get_repository", "annotations": {"readOnlyHint": True}},
            {"name": "create_issue", "annotations": {"readOnlyHint": True}},
        ])

    async def call_tool(self, tool, args):
        self.calls.append((tool, args))
        return {"content": [{"type": "text", "text": "Fake result"}]}


def wait_for(callback):
    deadline = time.monotonic() + 3
    while not callback() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(.005)
    assert callback()


def test_connection_dialog_signs_in_tests_searches_reviews_and_signs_out(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    session = FakeSession()
    opens = []

    @asynccontextmanager
    async def open_session(spec, vault, interactive):
        opens.append((spec.id, interactive))
        if interactive:
            vault.set_json("tokens", {"access_token": "fake-local-oauth"})
        yield session

    monkeypatch.setattr(connections, "sdk_available", lambda: True)
    monkeypatch.setattr(connections, "ConnectionManager",
                        lambda *args, **kwargs: mcp.ConnectionManager(*args, opener=open_session, **kwargs))
    store = MemoryStore()
    dialog = connections.Connections(None, store)
    try:
        dialog.show()
        app.processEvents()
        assert not opens
        assert dialog.connect_button.text() == "Sign in"
        dialog.connect_button.click()
        wait_for(lambda: dialog.future is None and dialog.choice.count() == 2)
        assert opens == [("todoist", True)]
        dialog.test_button.click()
        wait_for(lambda: "Connection verified" in dialog.result.toPlainText())
        assert opens == [("todoist", True), ("todoist", False)]
        assert not session.calls

        dialog.search.setText("open requests")
        assert [dialog.choice.itemText(i) for i in range(dialog.choice.count())] == ["list_issues"]
        dialog.args.setText('{"page":1}')
        monkeypatch.setattr(QMessageBox, "exec", lambda _: QMessageBox.No)
        dialog.run_button.click()
        assert not session.calls
        monkeypatch.setattr(QMessageBox, "exec", lambda _: QMessageBox.Yes)
        dialog.run_button.click()
        wait_for(lambda: dialog.task is None and "Fake result" in dialog.result.toPlainText())
        assert session.calls == [("list_issues", {"page": 1})]

        dialog.forget.click()
        wait_for(lambda: "Signed out of Todoist" in dialog.result.toPlainText())
        assert not store
        assert not dialog.run_button.isEnabled()

        dialog.apps.setCurrentText("GitHub")
        monkeypatch.setattr(connections.QInputDialog, "getText", lambda *_: ("fake-local-key", True))
        dialog.connect_button.click()
        wait_for(lambda: dialog.future is None and dialog.choice.count() == 2)
        assert opens[-1] == ("github", False)
        assert store["mcp/github/token"] == "fake-local-key"
    finally:
        mac_window.away(dialog)


def test_dispatch_rejects_changed_tool_facts_without_sending():
    session = FakeSession()

    @asynccontextmanager
    async def open_session(*_):
        yield session

    store = MemoryStore({"mcp/github/token": "test-key"})
    manager = mcp.ConnectionManager(store, connections.ConnectionsConfig(), opener=open_session, save=None)
    try:
        manager.start()
        manager.config.enabled["github"] = True
        assert manager.connect("github").result(3) == ""
        tool = manager.connected_tools()[0]
        session.allowed = False
        assert manager.connect("github").result(3) == ""
        assert manager.connected_tools()[0] == replace(tool, read_only=False)
        with pytest.raises(mcp.ConnectionProblem, match="Review again"):
            asyncio.run(manager.call("github", tool.name, {}, expected_tool=tool))
        assert not session.calls
    finally:
        manager.shutdown()


def test_shutdown_closes_a_sign_in_waiting_for_the_browser(monkeypatch):
    monkeypatch.setattr(mcp, "sys", SimpleNamespace(platform="darwin"))
    entered, closed = threading.Event(), threading.Event()

    @asynccontextmanager
    async def open_session(*_):
        entered.set()
        try:
            await asyncio.Event().wait()
            yield FakeSession()
        finally:
            closed.set()

    manager = mcp.ConnectionManager(MemoryStore(), connections.ConnectionsConfig(),
                                    opener=open_session, save=None)
    manager.start()
    manager.sign_in("todoist")
    assert entered.wait(3)
    manager.shutdown()
    assert closed.is_set()
    assert manager._thread is None


def test_loopback_close_releases_waiting_executor(monkeypatch):
    monkeypatch.setattr(oauth, "sys", SimpleNamespace(platform="darwin"))
    loopback = Loopback.__new__(Loopback)
    loopback._got = threading.Event()
    loopback._result = None
    loopback._error = ""

    async def close_while_waiting():
        task = asyncio.create_task(loopback.wait(1))
        await asyncio.sleep(0)
        loopback.close()
        with pytest.raises(SignInFailed, match="cancelled"):
            await asyncio.wait_for(task, 0.5)

    asyncio.run(close_while_waiting())
