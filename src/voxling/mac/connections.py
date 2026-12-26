"""Manual, reviewed reads from Voxling's curated MCP services. No model tool loop."""
from __future__ import annotations

import asyncio
import json
from collections import Counter
from dataclasses import replace

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
    QMessageBox, QPushButton, QTextEdit, QVBoxLayout,
)

from ..connections import policy, sdk_available
from ..connections.catalog import CURATED, curated
from ..connections.manager import (
    BUSY, CONNECTED, OFF, REAUTH, ConnectionManager,
)
from ..connections.store import ConnectionsConfig
from ..core.text import N_, fmt, fmt_n, join
from ..ui.i18n import notifier, tr
from .labels import Words
from .tasks import LocalTask


def readable(tool):
    """The app marks the tool read-only, its name says that it reads ("list_issues", "issue_read"), and without the app's
    word for it the name would still raise nothing worse than "some change"."""
    return (curated(tool.server) is not None and policy.safe_name(tool.name)
            and tool.read_only is True and tool.destructive is not True
            and policy.classify(tool) == "read" and policy._reads(tool)
            and policy.classify(replace(tool, read_only=None)) in ("read", "change"))


def parse_arguments(raw):
    if len(raw) > 4096:
        raise ValueError
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError
    json.dumps(value, allow_nan=False)
    return value


async def reviewed_read(manager, tool, args):
    spec = curated(tool.server)
    if (not readable(tool) or spec != manager.spec(tool.server)
            or manager.status(tool.server).state != CONNECTED
            or tool not in manager.connected_tools()):
        raise ValueError("The tool changed. Review again.")
    result = await manager.call(tool.server, tool.name, args, expected_tool=tool)
    _, data = policy.model_result(spec.name, spec.id, **result)
    return (tr("Service reported an error.") + "\n" if result.get("is_error") else "") + (
        data["untrusted"] or tr("No text returned."))


class Connections(QDialog):
    """Credentials persist in Keychain. Every network session starts by explicit choice."""

    def __init__(self, parent, store):
        super().__init__(parent)
        self.words = Words()
        put = self.words.put
        put(self.setWindowTitle, N_("App connections"))
        self.resize(580, 520)
        self.manager = ConnectionManager(store, ConnectionsConfig(), save=None)
        self.task = None
        self.show_read_result = False
        self.future = None
        self.operation = ""
        self.signed_in = None
        self.available = sdk_available()
        self.tools = []
        layout = QVBoxLayout(self)
        note = QLabel()
        put(note.setText, N_("Connect to an app and choose a read-only MCP tool. "
                             "Results stay in this window. Sign-in details go to macOS Keychain."))
        note.setWordWrap(True)
        layout.addWidget(note)
        row = QHBoxLayout()
        self.apps = QComboBox()
        self.apps.addItems([s.name for s in CURATED])
        put(self.apps.setAccessibleName, N_("App"))
        self.connect_button = QPushButton()
        self.test_button = QPushButton()
        put(self.test_button.setText, N_("Test connection"))
        self.forget = QPushButton()
        put(self.forget.setText, N_("Sign out"))
        for item in (self.apps, self.connect_button, self.test_button, self.forget):
            row.addWidget(item)
        layout.addLayout(row)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.search = QLineEdit()
        put(self.search.setAccessibleName, N_("Search read-only tools"))
        put(self.search.setPlaceholderText, N_("Search read-only tools"))
        layout.addWidget(self.search)
        self.choice = QComboBox()
        put(self.choice.setAccessibleName, N_("Read-only tool"))
        layout.addWidget(self.choice)
        self.schema = QTextEdit(readOnly=True)
        put(self.schema.setAccessibleName, N_("Tool and input schema"))
        layout.addWidget(self.schema)
        self.args = QLineEdit("{}")
        self.args.setMaxLength(4096)
        put(self.args.setAccessibleName, N_("JSON arguments"))
        layout.addWidget(self.args)
        self.run_button = QPushButton()
        put(self.run_button.setText, N_("Review request"))
        layout.addWidget(self.run_button)
        self.result = QTextEdit(readOnly=True)
        put(self.result.setAccessibleName, N_("Service result"))
        layout.addWidget(self.result, 2)
        self.close_button = QPushButton()
        put(self.close_button.setText, N_("Close"))
        layout.addWidget(self.close_button)
        for button in (self.connect_button, self.test_button, self.forget, self.run_button, self.close_button):
            button.setAutoDefault(False)
        self.connect_button.clicked.connect(self._connect)
        self.test_button.clicked.connect(self._test)
        self.forget.clicked.connect(self._forget)
        self.run_button.clicked.connect(self._review)
        self.search.textChanged.connect(self._refresh)
        self.choice.currentIndexChanged.connect(self._schema)
        self.apps.currentIndexChanged.connect(self._changed)
        self.close_button.clicked.connect(self.reject)
        notifier.languageChanged.connect(self._language)
        self.timer = QTimer(self, interval=500)
        self.timer.timeout.connect(self._refresh)
        self._refresh()

    def _language(self, *_):
        self.words.refresh()
        self._refresh()

    @property
    def spec(self):
        return CURATED[self.apps.currentIndex()]

    def showEvent(self, event):
        super().showEvent(event)
        self._check_keychain()
        self.timer.start()
        self._refresh()

    def done(self, result):
        self.timer.stop()
        self.show_read_result = False
        self.args.setText("{}")
        self.result.clear()
        super().done(result)

    def _changed(self):
        self.result.clear()
        self.args.setText("{}")
        self._check_keychain()
        self.search.clear()
        self._refresh()

    def _check_keychain(self):
        try:
            credential = "token" if self.spec.auth == "token" else "tokens"
            stored = self.manager.secrets.get(f"mcp/{self.spec.id}/{credential}")
            self.signed_in = bool(stored) and self.manager.signed_in(self.spec.id)
        except OSError:
            self.signed_in = None

    def _refresh(self):
        spec = self.spec
        message = ""
        operation = ""
        if self.future is not None and self.future.done():
            operation, self.operation = self.operation, ""
            future, self.future = self.future, None
            try:
                message = future.result() or ""
            except Exception:
                message = (N_("Could not remove the saved sign-in from Keychain.") if operation == "sign_out"
                           else N_("The connection failed. Check sign-in and Keychain access."))
            self._check_keychain()
        try:
            state = self.manager.status(spec.id)
            connected_tools = self.manager.connected_tools() if state.state == CONNECTED else []
        except OSError:
            self.signed_in = None
            state = None
            connected_tools = []
        state_name = state.state if state else OFF
        current = [tool for tool in connected_tools if tool.server == spec.id]
        counts = Counter(tool.name for tool in current)
        tools = [tool for tool in current if counts[tool.name] == 1 and readable(tool)]
        terms = self.search.text().casefold().split()
        matches = [
            tool for tool in tools
            if all(term in f"{tool.name} {tool.title} {tool.description}".casefold() for term in terms)
        ]
        self.choice.setPlaceholderText(tr("No matching tools") if tools and not matches
                                       else tr("No read-only tools available"))
        self._update_choices(matches)
        tool_count = fmt_n("{n} read-only tool is available.", "{n} read-only tools are available.", len(tools))
        if operation == "test" and not message:
            message = (join(N_("Connection verified."), tool_count)
                       if state_name == CONNECTED else N_("Could not verify the connection. Sign in again."))
        elif operation == "sign_out" and not message:
            message = (fmt("Signed out of {app}.", app=spec.name) if self.signed_in is False
                       else N_("Could not verify that the sign-in was removed from Keychain."))
        if message and self.isVisible():
            self.result.setPlainText(tr(message))

        busy = self.task is not None or self.future is not None
        can_connect = self.available and not busy and state_name not in BUSY
        if self.signed_in is None and self.isVisible():
            status = N_("Keychain is unavailable.")
        elif not self.available:
            status = "Install voxling[connections] for MCP support."
        elif state_name == OFF:
            status = (N_("Sign-in saved. Connect to browse read-only tools.") if self.signed_in
                      else N_("Signed out."))
        elif state_name == CONNECTED:
            status = join(N_("Connected."), tool_count)
        else:
            status = state.message or state_name.replace("_", " ").capitalize()
        self.status.setText(tr(status))
        sign_in_label = N_("Connect") if self.signed_in else N_("Sign in")
        if state_name == REAUTH:
            sign_in_label = N_("Replace key") if spec.auth == "token" else N_("Sign in again")
        self.connect_button.setText(tr(sign_in_label))
        self.connect_button.setEnabled(can_connect and self.signed_in is not None and state_name != CONNECTED)
        self.test_button.setEnabled(can_connect and bool(self.signed_in) and state_name != REAUTH)
        self.forget.setEnabled(not busy and bool(self.signed_in))
        self.apps.setEnabled(not busy)
        self.search.setEnabled(not busy and bool(tools))
        self.choice.setEnabled(not busy and bool(matches))
        self.args.setEnabled(not busy and bool(matches))
        self.run_button.setEnabled(not busy and 0 <= self.choice.currentIndex() < len(matches))

    def _update_choices(self, tools):
        if tools == self.tools:
            return
        index = self.choice.currentIndex()
        selected = self.tools[index] if 0 <= index < len(self.tools) else None
        self.tools = tools
        previous = self.choice.blockSignals(True)
        self.choice.clear()
        self.choice.addItems([tool.name for tool in tools])
        self.choice.setCurrentIndex(tools.index(selected) if selected in tools else (0 if tools else -1))
        self.choice.blockSignals(previous)
        if selected is None or selected not in tools:
            self._schema()

    def _watch(self, future, operation):
        self.future = future
        self.operation = operation
        self.result.clear()
        self._refresh()

    def _connect(self):
        if not self.connect_button.isEnabled():
            return
        spec = self.spec
        try:
            needs_sign_in = not self.signed_in or self.manager.status(spec.id).state == REAUTH
            if not needs_sign_in:
                self._connect_saved("connect")
            elif spec.auth == "token":
                key, ok = QInputDialog.getText(self, spec.name, tr("Personal access token"), QLineEdit.Password)
                if ok and key.strip():
                    self.manager.start()
                    self._watch(self.manager.set_token(spec.id, key), "connect")
            else:
                self.manager.start()
                self._watch(self.manager.sign_in(spec.id), "connect")
        except (OSError, ValueError):
            self.result.setPlainText(tr("Could not access Keychain."))

    def _connect_saved(self, operation):
        self.manager.start()
        self.manager.config.enabled[self.spec.id] = True
        self._watch(self.manager.connect(self.spec.id), operation)

    def _test(self):
        if self.test_button.isEnabled():
            self._connect_saved("test")

    def _forget(self):
        if self.forget.isEnabled():
            self._watch(self.manager.disconnect(self.spec.id, forget=True), "sign_out")

    def _schema(self):
        self.result.clear()
        idx = self.choice.currentIndex()
        self.args.setText("{}")
        self.schema.clear()
        if 0 <= idx < len(self.tools):
            tool = self.tools[idx]
            self.schema.setPlainText(tool.description[:500] + "\n" + json.dumps(tool.params or {}, indent=2)[:8000])

    def _review(self):
        idx = self.choice.currentIndex()
        if not self.run_button.isEnabled() or not 0 <= idx < len(self.tools):
            return
        tool = self.tools[idx]
        try:
            args = parse_arguments(self.args.text())
        except (ValueError, RecursionError):
            self.result.setPlainText(tr("Enter a JSON object with the arguments shown above."))
            return
        box = QMessageBox(self)
        box.setTextFormat(Qt.PlainText)
        box.setText(tr("Send this request to {app} using {tool}?", app=self.spec.name, tool=tool.name))
        box.setInformativeText(json.dumps(args, ensure_ascii=True))
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.button(QMessageBox.Yes).setText(tr("Yes"))
        box.button(QMessageBox.No).setText(tr("No"))
        box.setDefaultButton(QMessageBox.No)
        if box.exec() != QMessageBox.Yes:
            return

        def send():
            try:
                return asyncio.run(reviewed_read(self.manager, tool, args))
            except asyncio.CancelledError:
                return ""

        self.show_read_result = True
        self.task = LocalTask(send)
        self.task.result.connect(self._result)
        self.task.update.connect(self._failure)
        self.task.finished.connect(self._finished)
        self.result.setPlainText(tr("Waiting for the service…"))
        self._refresh()
        self.task.start()

    def _result(self, text):
        if self.isVisible() and self.show_read_result:
            self.result.setPlainText(text)

    def _failure(self, *_):
        self._result(tr("Request failed. Check the arguments and reconnect if needed."))

    def _finished(self):
        self.task.deleteLater()
        self.task = None
        self._refresh()

    def shutdown(self):
        self.timer.stop()
        if self.task:
            self.task.stop()
        self.manager.shutdown()
        if self.task:
            self.task.wait()
