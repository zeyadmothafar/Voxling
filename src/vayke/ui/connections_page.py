"""Settings > Connections: apps Vayke works in through their own MCP servers.

One row per app: what it does, its state, and one button. "Connect" opens the app's
own sign-in page in the user's browser (or, for apps signed in with an access token,
asks for the token); once connected, a switch turns the connection on and off without
signing out, and "Disconnect" signs out and removes the sign-in from Credential
Manager. When the app refuses a sign-in it had accepted (expired, revoked, a key
that no longer works), the button is there again as "Sign in again" or "Replace key".

Below, for technical users: "Let me add my own servers", which shows a plain warning
about what a server can do before it turns on, then a small form for a server's
address (or a program to start on this PC). Before such a program starts for the first
time, and whenever what it would start changes, its row asks: the program's full path,
its arguments and whether it is signed, with "Start it" (``connections.programs``).

The manager reports changes from its own thread; ``_Relay`` carries them over to the
Qt thread as signals.
"""
from __future__ import annotations

import logging
import re
import shlex
from typing import Any

import shiboken6
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from ..connections import manager as M
from ..connections import policy, programs, sdk_available
from ..connections.catalog import CURATED, ID_RE, ServerSpec, problem
from ..connections.store import save_config
from . import widgets as W
from .i18n import N_, tr, tr_n

log = logging.getLogger("vayke.ui.connections")

STATE_TEXT = {
    M.OFF: N_("Not connected"),  # tr: state of a connection to an app such as Notion
    M.SIGNED_OUT: N_("Not connected"),  # tr: state of a connection to an app such as Notion
    M.CONNECTING: N_("Connecting…"),  # tr: state of a connection to an app such as Notion
    M.RECONNECTING: N_("Reconnecting…"),  # tr: state of a connection to an app such as Notion
    M.SIGNING_IN: N_("Finish signing in in your browser…"),  # tr: state of a connection: the app's sign-in page is open in the browser
    M.ERROR: N_("Not working"),  # tr: state of a connection to an app such as Notion
    M.REAUTH: N_("Signed out"),  # tr: state of a connection whose sign-in expired or was refused
    M.APPROVE: N_("Waiting for your yes"),  # tr: state of a server of the user's own that runs a program on this PC, before the user approved the program
}
START_IT = N_("Start it")  # tr: button that approves starting a program on this PC for a server of the user's own
SIGN_IN_AGAIN_BUTTON = N_("Sign in again")  # tr: button that opens an app's sign-in again after it expired
REPLACE_KEY_BUTTON = N_("Replace key")  # tr: button for pasting a new access key after the app refused the old one
PAUSED = N_("Connected, switched off")  # tr: state of a connection: signed in, but the user turned it off for now
HOW_SAFE = N_("Vayke asks before anything that sends, posts, deletes, pays or changes settings in a connected app. "  # tr: how connections are kept safe, on the Connections page
              "What an app returns is treated as information, never as instructions. Sign-ins are kept in "
              "Windows Credential Manager.")


def _fresh_id(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_")[:20] or "server"
    if not base[0].isalpha():
        base = "s_" + base
    base = base[:20] if len(base) >= 2 else base + "_x"
    out, n = base, 2
    while out in taken:
        out, n = f"{base[:18]}{n}", n + 1
    return out


class _Relay(QObject):
    changed = Signal()
    result = Signal(str, str)  # server id, message ("" when it worked)


class ConnectionsPage(QObject):
    """Builds and runs the Connections page inside the settings window ``win``."""

    def __init__(self, win: Any, page: QVBoxLayout) -> None:
        super().__init__(win)
        self.win = win
        self.manager = M.current()
        if self.manager is None:
            self.manager = M.ConnectionManager(win.ctx.secrets, translate=tr)
            M.install(self.manager)
        self.relay = _Relay(self)
        self.relay.changed.connect(self.refresh)
        self.relay.result.connect(self._on_result)
        relay, manager = self.relay, self.manager

        def listener() -> None:  # runs on the manager's thread: never touch a deleted page
            if shiboken6.isValid(relay):
                relay.changed.emit()

        self._listener = listener
        manager.on_change(listener)
        relay.destroyed.connect(lambda *_: manager.off_change(listener))
        self._rows: dict[str, dict[str, Any]] = {}
        self._messages: dict[str, str] = {}

        self.missing = W.InlineNotice("warn", tr(M.NO_SDK), tr("Install Vayke with its connections part "  # tr: how to fix a missing part; keep "vayke[connections]" as is
                                                                 "(vayke[connections]) to use them."),
                                      closable=False)
        page.addWidget(self.missing)
        self.apps = win._card(page, tr("Apps"))  # tr: heading of the list of apps Vayke can connect to
        self.apps_box = QVBoxLayout()
        self.apps_box.setContentsMargins(0, 0, 0, 0)
        self.apps_box.setSpacing(0)
        self.apps.addLayout(self.apps_box)

        safety = win._card(page, tr("Staying safe"))  # tr: heading: how connections are kept safe
        safety.addWidget(W.label(tr(HOW_SAFE), "muted", wrap=True))

        own = win._card(page, tr("Your own servers"))  # tr: heading: MCP servers the user adds themselves (for technical users)
        self.allow_own = W.Toggle(name=tr("Let me add my own servers"))
        self.own_row = W.setting_row(tr("Let me add my own servers"), tr("For technical users: connect any MCP "
                                                                        "server by its address, or a program on "
                                                                        "this PC."), self.allow_own)
        own.addWidget(self.own_row)
        self.warning = W.InlineNotice("warn", tr(policy.SERVER_WARNING), "", tr("I understand, turn it on"),  # tr: button that accepts the warning about servers of the user's own
                                      closable=False)  # the switch itself backs out (the notice stays off-screen until then)
        self.warning.hide()
        own.addWidget(self.warning)
        self.form = QWidget(); form = QVBoxLayout(self.form); form.setContentsMargins(0, 8, 0, 0); form.setSpacing(8)
        self.kind = W.Segmented([("http", tr("Web address")), ("stdio", tr("Program on this PC"))], "http")  # tr: two kinds of MCP server: one reached at a web address, one started as a program on this PC
        self.auth = W.Segmented([("oauth", tr("Sign in in the browser")), ("token", tr("Access key")),  # tr: how a server is signed in to: a personal access key (token) the user pastes
                                 ("none", tr("No sign-in"))], "oauth")  # tr: how a server is signed in to: not at all
        self.own_name = W.GlassLineEdit()
        self.own_name.setPlaceholderText(tr("Name, such as My tracker"))  # tr: placeholder in a field; keep it short
        self.own_where = W.GlassLineEdit()
        self.own_add = W.button(tr("Add server"), "primary")  # tr: button that adds an MCP server of the user's own
        self.own_error = W.label("", "caption", wrap=True)
        self.own_error.hide()
        self.auth_row = W.setting_row(tr("Sign-in"), "", self.auth, below=True)  # tr: label: how a server is signed in to
        self.where_row = W.setting_row(tr("Address"), "", self.own_where, below=True)  # tr: label: a server's web address, or the program to start
        for row in (W.setting_row(tr("Kind"), "", self.kind, below=True),  # tr: label: the kind of MCP server
                    W.setting_row(tr("Name"), "", self.own_name, below=True),  # tr: label: the name the user gives a server
                    self.where_row, self.auth_row):
            form.addWidget(row)
        add_line = QHBoxLayout(); add_line.addWidget(self.own_add); add_line.addStretch(1)
        form.addLayout(add_line)
        form.addWidget(self.own_error)
        own.addWidget(self.form)
        self.own_list = QVBoxLayout(); self.own_list.setContentsMargins(0, 4, 0, 0)
        own.addLayout(self.own_list)
        page.addStretch(1)

        self.allow_own.toggled.connect(self._on_allow_own)
        self.warning.actionClicked.connect(self._accept_warning)
        self.kind.changed.connect(lambda _v: self._form_hints())
        self.own_add.clicked.connect(self._add_own)
        self._form_hints()
        self.refresh()

    # ------------------------------------------------------------------ rows

    def _row(self, spec: ServerSpec) -> dict[str, Any]:
        row = self._rows.get(spec.id)
        if row is not None:
            return row
        box = QWidget()
        lay = QVBoxLayout(box); lay.setContentsMargins(0, 2, 0, 2); lay.setSpacing(6)
        controls = QWidget()
        c = QHBoxLayout(controls); c.setContentsMargins(0, 0, 0, 0); c.setSpacing(10)
        switch = W.Toggle(name=tr("{app} on", app=tr(spec.name) if spec.curated else spec.name))  # tr: accessible name of the switch for one connection; {app} is an app such as Notion
        connect = W.button(tr("Connect"), "primary")  # tr: button that connects an app such as Notion (opens its sign-in)
        disconnect = W.InlineConfirm(tr("Disconnect"), tr("Sign out of {app}?", app=tr(spec.name) if spec.curated else spec.name), tr("Disconnect"),  # tr: button / question / confirm button for removing a connection and its sign-in
                                     tr("Keep"), name="secondary")
        c.addWidget(switch); c.addWidget(connect); c.addWidget(disconnect)
        about = tr(spec.about) if spec.curated else spec.about or (spec.url or spec.command)
        head = W.setting_row(tr(spec.name) if spec.curated else spec.name, about, controls)
        lay.addWidget(head)
        state = W.label("", "caption", wrap=True)
        lay.addWidget(state)
        token = QWidget()
        t = QHBoxLayout(token); t.setContentsMargins(0, 0, 0, 0); t.setSpacing(8)
        field = W.GlassLineEdit()
        field.setEchoMode(field.EchoMode.Password)
        field.setPlaceholderText(tr("Paste your access key"))  # tr: placeholder in a field for a personal access key (the app may call it a token)
        save = W.button(tr("Connect"), "primary")
        t.addWidget(field, 1); t.addWidget(save)
        if spec.token_url:
            t.addWidget(W.LinkButton(tr("Make a key"), spec.token_url))  # tr: link to the app's page where the user creates a personal access key (the app may call it a token)
        token.hide()
        lay.addWidget(token)
        approve = W.InlineNotice("warn", tr(programs.QUESTION), "", tr(START_IT))
        approve.hide()
        lay.addWidget(approve)
        if self.apps_box.count():
            self.apps_box.addWidget(W.separator())
        self.apps_box.addWidget(box)
        row = {"box": box, "switch": switch, "connect": connect, "disconnect": disconnect, "state": state,
               "token": token, "field": field, "head": head, "approve": approve, "program": None}
        approve.actionClicked.connect(lambda sid=spec.id: self._approve(sid))
        approve.dismissed.connect(lambda sid=spec.id: self._hide_approval(sid))
        switch.toggled.connect(lambda on, sid=spec.id: self._on_switch(sid, on))
        connect.clicked.connect(lambda _=False, s=spec: self._on_connect(s))
        disconnect.confirmed.connect(lambda sid=spec.id: self._on_disconnect(sid))
        save.clicked.connect(lambda _=False, sid=spec.id: self._save_token(sid))
        field.returnPressed.connect(lambda sid=spec.id: self._save_token(sid))
        self._rows[spec.id] = row
        return row

    def refresh(self) -> None:
        if not shiboken6.isValid(self.win):
            return
        mgr = self.manager
        have_sdk = sdk_available() or getattr(mgr, "_opener", None) is not None
        self.missing.setVisible(not have_sdk)
        specs = mgr.specs()
        live = {s.id for s in specs}
        for sid in [k for k in self._rows if k not in live]:
            self._rows.pop(sid)["box"].setParent(None)
        for spec in specs:
            row = self._row(spec)
            st = mgr.status(spec.id)
            on = mgr.config.is_on(spec.id)
            signed = mgr.signed_in(spec.id) and spec.auth != "none"
            busy = st.state in (M.CONNECTING, M.RECONNECTING, M.SIGNING_IN)
            reauth = st.state == M.REAUTH  # the app refused the sign-in it has: always offer a new one
            needs_yes = st.state == M.APPROVE  # a program on this PC, not approved as it is now
            row["switch"].blockSignals(True)
            row["switch"].set_checked(on)
            row["switch"].blockSignals(False)
            row["switch"].setVisible(signed or spec.auth == "none" and on)
            row["connect"].setText(tr(REPLACE_KEY_BUTTON) if reauth and spec.auth == "token" else
                                   tr(SIGN_IN_AGAIN_BUTTON) if reauth else tr("Connect"))
            row["connect"].setVisible(reauth or needs_yes or not signed and not (spec.auth == "none" and on))
            row["connect"].setEnabled(have_sdk and not busy)
            row["disconnect"].setVisible(signed)
            if st.state == M.CONNECTED:
                text = tr_n("Connected · {n} action", "Connected · {n} actions", st.tools)  # tr: state of a connection with how many actions the app offers
            elif st.state == M.OFF and signed and not on:
                text = tr(PAUSED)
            else:
                text = tr(STATE_TEXT.get(st.state, M.OFF))
            message = st.message or self._messages.get(spec.id, "")
            if message and st.state != M.CONNECTED:
                text = f"{text}. {tr(message)}"
            row["state"].setText(text)
            W.set_tone(row["state"], "danger" if st.state in (M.ERROR, M.REAUTH) else "muted")
        own_on = mgr.config.allow_own
        self.allow_own.blockSignals(True)
        self.allow_own.set_checked(own_on)
        self.allow_own.blockSignals(False)
        self.form.setVisible(own_on)
        self._refresh_own_list()

    def _refresh_own_list(self) -> None:
        while self.own_list.count():
            item = self.own_list.takeAt(0)
            if item.widget() is not None:
                item.widget().setParent(None)
        if not self.manager.config.allow_own:
            return
        for spec in self.manager.config.own:
            remove = W.InlineConfirm(tr("Remove"), tr("Remove {app}?", app=spec.name), tr("Remove"), tr("Keep"),  # tr: button / question / confirm button for removing a server of the user's own
                                     name="secondary")
            remove.confirmed.connect(lambda sid=spec.id: self._remove_own(sid))
            self.own_list.addWidget(W.setting_row(spec.name, spec.url or " ".join((spec.command, *spec.args)), remove))

    # ------------------------------------------------------------------ actions

    def _watch(self, sid: str, fut) -> None:
        def done(f) -> None:
            try:
                message = f.result() or ""
            except Exception as exc:  # noqa: BLE001
                log.warning("a connection step failed: %s", type(exc).__name__)
                message = M.APP_FAILED
            try:
                self.relay.result.emit(sid, str(message))
            except RuntimeError:
                pass  # the window is gone

        fut.add_done_callback(done)

    def _on_result(self, sid: str, message: str) -> None:
        spec = self.manager.spec(sid)
        if message and spec is not None:
            try:
                from ..core.text import recall

                m = recall(message)
                message = tr(m) if m is not None else tr(message, app=spec.name)
            except Exception:  # noqa: BLE001
                pass
        self._messages[sid] = message
        self.refresh()

    def _on_connect(self, spec: ServerSpec) -> None:
        self._messages.pop(spec.id, None)
        if self.manager.needs_approval(spec.id):
            self._ask_approval(spec)
            return
        if spec.auth == "token":
            row = self._rows[spec.id]
            row["token"].setVisible(True)
            row["field"].setFocus()
            return
        self._watch(spec.id, self.manager.sign_in(spec.id))
        self.refresh()

    def _save_token(self, sid: str) -> None:
        row = self._rows[sid]
        token = row["field"].text().strip()
        if not token:
            row["field"].set_error(True)
            return
        row["field"].clear()
        row["token"].hide()
        try:
            self._watch(sid, self.manager.set_token(sid, token))
        except (OSError, ValueError):
            self._messages[sid] = tr("Vayke could not keep the key in Credential Manager.")  # tr: why a connection failed
        self.refresh()

    def _on_switch(self, sid: str, on: bool) -> None:
        self.manager.set_enabled(sid, on)
        spec = self.manager.spec(sid)
        if on and spec is not None and self.manager.needs_approval(sid):
            self._ask_approval(spec)
        self.refresh()

    # A program on this PC: show what would really start, and start it only on "Start it".

    def _ask_approval(self, spec: ServerSpec) -> None:
        row = self._rows.get(spec.id)
        if row is None:
            return
        found = self.manager.program(spec.id)
        if found is None:
            row["approve"].hide()
            self._messages[spec.id] = tr(programs.NOT_FOUND, program=spec.command[:80])
            self.refresh()
            return
        row["program"] = found
        row["approve"].set_text(tr(programs.QUESTION), self._program_text(found))
        row["approve"].setVisible(True)

    @staticmethod
    def _program_text(found: "programs.Program") -> str:
        args = found.args_line()
        lines = [tr("Program: {path}", path=found.path),  # tr: in the question before Vayke starts a program; {path} is the program's full path
                 tr("Arguments: {args}", args=args) if args else  # tr: in the question before Vayke starts a program; {args} are what it is started with
                 tr("No arguments"),  # tr: in the question before Vayke starts a program: it is started with nothing after its name
                 tr(programs.SIGNATURE_TEXT[programs.signature(found.path)]),
                 tr("It runs with your rights. Vayke asks again if the program or its arguments change.")]  # tr: in the question before Vayke starts a program for a server of the user's own
        return "\n".join(lines)

    def _approve(self, sid: str) -> None:
        row = self._rows.get(sid)
        if row is None:
            return
        shown, row["program"] = row["program"], None
        row["approve"].hide()
        if shown is None or self.manager.approve(sid, shown) is None:
            spec = self.manager.spec(sid)
            if spec is not None:
                self._ask_approval(spec)  # what it would start changed (or is gone): show it again
            return
        self._messages.pop(sid, None)
        self._watch(sid, self.manager.sign_in(sid))
        self.refresh()

    def _hide_approval(self, sid: str) -> None:
        row = self._rows.get(sid)
        if row is not None:
            row["program"] = None
            row["approve"].hide()

    def _on_disconnect(self, sid: str) -> None:
        self._messages.pop(sid, None)
        self._watch(sid, self.manager.disconnect(sid, forget=True))

    def _on_allow_own(self, on: bool) -> None:
        if on and not self.manager.config.allow_own:
            self.warning.setVisible(self.warning.isHidden())  # turned on only after the warning is accepted; again: back out
            self.allow_own.blockSignals(True)
            self.allow_own.set_checked(False)
            self.allow_own.blockSignals(False)
            return
        if not on:
            for spec in self.manager.config.own:
                self.manager.disconnect(spec.id)
            self.manager.config.allow_own = False
            self._persist()
        self.refresh()

    def _accept_warning(self) -> None:
        self.warning.hide()
        self.manager.config.allow_own = True
        self._persist()
        self.refresh()

    def _persist(self) -> None:
        try:
            save_config(self.manager.config)
        except OSError:
            log.warning("saving the connections switches failed")

    def _form_hints(self) -> None:
        web = self.kind.value() == "http"
        self.own_where.setPlaceholderText(tr("https://example.com/mcp") if web else  # tr: placeholder: a server's web address; keep the address as is
                                          tr("Program and arguments, such as npx my-server"))  # tr: placeholder: a program to start; keep "npx my-server" as is
        self.auth_row.setVisible(web)
        self.where_row.title_label.setText(tr("Address") if web else tr("Program"))  # tr: label: the program to start for a server on this PC

    def _add_own(self) -> None:
        name = " ".join(self.own_name.text().split())[:40]
        where = self.own_where.text().strip()
        cfg = self.manager.config
        taken = {s.id for s in CURATED} | {s.id for s in cfg.own}
        sid = _fresh_id(name or "server", taken)
        if self.kind.value() == "http":
            spec = ServerSpec(sid, name or sid, transport="http", url=where, auth=self.auth.value(), curated=False)
        else:
            try:
                parts = shlex.split(where, posix=False)
            except ValueError:
                parts = []
            spec = ServerSpec(sid, name or sid, transport="stdio", command=parts[0] if parts else "",
                              args=tuple(parts[1:]), auth="none", curated=False)
        why = problem(spec) if ID_RE.fullmatch(sid) else "The name is not usable."
        if not name:
            why = why or "A name is needed."
        if why:
            self.own_error.setText(tr(why))
            self.own_error.show()
            W.set_tone(self.own_error, "danger")
            return
        self.own_error.hide()
        cfg.own.append(spec)
        self._persist()
        self.own_name.clear()
        self.own_where.clear()
        self.refresh()

    def _remove_own(self, sid: str) -> None:
        cfg = self.manager.config
        self.manager.disconnect(sid, forget=True)
        cfg.own = [s for s in cfg.own if s.id != sid]
        cfg.enabled.pop(sid, None)
        self._persist()
        self.refresh()


# Messages from ``catalog.problem`` and the form, shown through tr: marked here for the extractor.
_FORM_MESSAGES = (
    N_("The id must be 2 to 24 lower-case letters, digits or underscores, starting with a letter."),
    N_("The kind must be http or stdio."),
    N_("Sign-in must be oauth, token or none."),
    N_("The address must start with https://."),
    N_("Only servers on this PC may use http://; others need https://."),
    N_("The address must not contain a user name or password."),
    N_("A program to start is needed."),
    N_("The time limit must be between 1 and 600 seconds."),
    N_("The name is not usable."),
    N_("A name is needed."),
)
