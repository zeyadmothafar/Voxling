"""Settings > Connections: the apps Voxling works with, for everyday users.

Two kinds of connection, each in its own card:

* **AI assistants on this PC**: command-line apps such as ChatGPT (Codex), Claude, Grok Build (formerly
  Cursor: one card, whichever of its command-line tools is here) and Antigravity, asked one question at a
  time (``connections.cli``). Each card has the app's name, one
  plain sentence, one status line and ONE main button for the next step: "Get it" (not on this PC:
  the official page; when only its desktop app is here the status says so), "Turn on" (asks once,
  showing the program and the safe mode it runs in; ``connections.programs``), "Sign in" (a window
  the user sees runs the app's own sign-in; Voxling checks again when it closes) and "Try it" (a
  harmless question; the answer, or what went wrong in plain words). Paths, the command line, the
  safe mode, the last run and the settings (program with Browse, arguments, working folder, time
  limit), "Turn off" and "Remove" are under "Details".
* **Online apps**: the apps' own MCP servers. "Connect" opens the app's own sign-in page in the
  user's browser (or, for apps signed in with an access token, asks for the token); once
  connected, a switch turns the connection on and off without signing out, "Try it" checks it
  still answers, and "Disconnect" signs out and removes the sign-in from Credential Manager. When
  the app refuses a sign-in it had accepted, the button is there again as "Sign in again" or
  "Replace key".

Below, "Add your own": after a plain warning, a short guided form. First the kind (a web app's MCP
address, an MCP program on this PC, or a command-line app), then that kind's fields, each with
help and an example, then Test and Save. For a command-line app, "Detect" reads the program's
``--help`` (after the same yes) and suggests how to ask it one question. Errors say what to do.

The manager reports changes from its own thread; ``_Relay`` carries them over to the Qt thread.
"""
from __future__ import annotations

import logging
import re
from dataclasses import replace
from typing import Any, Callable

import shiboken6
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QWidget

from ..connections import addon, cli, policy, programs, sdk_available
from ..connections import manager as M
from ..connections.catalog import ID_RE, QUESTION, ServerSpec, cli_preset, examples, problem
from ..connections.store import save_config
from . import widgets as W
from .i18n import N_, tr, tr_n

log = logging.getLogger("voxling.ui.connections")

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
HOW_SAFE = N_("Voxling asks before anything that sends, posts, deletes, pays or changes settings in a connected app. "  # tr: how connections are kept safe, on the Connections page
              "What an app returns is treated as information, never as instructions. Sign-ins are kept in "
              "Windows Credential Manager.")
INTRO = N_("Connect Voxling to the apps you use, then just ask, such as \"Ask Grok …\" or \"Add milk to my Todoist\".")  # tr: the first line of the Connections page; keep the app names
CLI_INTRO = N_("AI assistants you have installed on this PC. Voxling runs the app with your question, hidden, and reads its answer to you. Your question goes to that app's own service, with your account there.")  # tr: under the heading "AI assistants on this PC"
TRY_IT = N_("Try it")  # tr: button that asks a connected app a harmless test question
TURN_ON = N_("Turn on")  # tr: button that lets Voxling use an AI app on this PC such as Grok (it shows what it runs and asks first)
TURN_OFF = N_("Turn off")  # tr: button that stops Voxling using an AI app on this PC such as Grok
GET_IT = N_("Get it")  # tr: button that opens the official download page of an AI app such as Grok
SIGN_IN = N_("Sign in")  # tr: button that opens a window where an AI app such as Grok signs the user in
FIND_IT = N_("Find it…")  # tr: button that picks the program of an app the user added, when Voxling can't find it
DETAILS = N_("Details")  # tr: opens the technical details of a connection (program, command line, settings)
NOT_HERE, DESKTOP_ONLY, OFF_HERE = "missing", "desktop_only", "off"
CLI_STATE = {
    NOT_HERE: N_("Not on this PC"),  # tr: state of an AI app such as Grok: it is not installed
    DESKTOP_ONLY: N_("The {desktop} app is on this PC, but Voxling needs its command-line tool to ask it questions."),  # tr: state of an AI app; {desktop} is a desktop app such as Cursor
    OFF_HERE: N_("On this PC. Turn it on to let Voxling ask it."),  # tr: state of an AI app such as Grok: installed, not turned on; "Turn it on" refers to the Turn on button
    M.APPROVE: N_("Waiting for your yes"),  # tr: state of an app on this PC, before the user said yes to running it
    M.NEEDS_SIGN_IN: N_("Needs sign-in"),  # tr: state of an AI app such as Grok: installed but not signed in
    M.SIGNING_IN: N_("Finish signing in in the window that opened. Voxling checks again when it closes."),  # tr: state of an AI app while its sign-in window is open
    M.READY: N_("Ready"),  # tr: state of an AI app such as Grok: turned on and ready to ask
    M.ASKING: N_("Asking…"),  # tr: state of an AI app: Voxling is asking it a test question
}
CLI_TONE = {NOT_HERE: "muted", DESKTOP_ONLY: "muted", OFF_HERE: "muted", M.APPROVE: "warn", M.NEEDS_SIGN_IN: "warn",
            M.SIGNING_IN: "muted", M.READY: "ok", M.ASKING: "muted"}
KINDS = (
    ("http", N_("Web app")),  # tr: a kind of connection: an app's MCP server on the internet
    ("stdio", N_("MCP program")),  # tr: a kind of connection: an MCP server that runs as a program on this PC
    ("cli", N_("Command-line app")),  # tr: a kind of connection: an AI assistant or tool run with a command, such as grok
)
KIND_ABOUT = {
    "http": N_("An app's MCP server on the internet. Its documentation gives the address."),  # tr: explains one kind of connection
    "stdio": N_("An MCP server that runs as a program on this PC, such as one started with npx."),  # tr: explains one kind of connection; keep "npx" as is
    "cli": N_("An AI assistant or tool you run with a command, such as grok or codex. Voxling runs it with your question and reads its answer."),  # tr: explains one kind of connection; keep "grok" and "codex" as is
}
TEST_OK = N_("{app} answered: {answer}")  # tr: the result of Try it or Test; {app} is an app such as Grok, {answer} its words
HELP_NOTHING = N_("Voxling couldn't find a way to ask it one question in its help. Look in its documentation for a \"print\", \"prompt\" or \"exec\" option, then write the arguments yourself.")  # tr: result of Detect on the Connections page; keep the quoted option names
HELP_FOUND = N_("Its help says: \"{line}\". Suggested arguments: {args}. Check them, then press Test.")  # tr: result of Detect; {line} is a line of the program's help, {args} the arguments Voxling suggests
WEB_LOOKS_RIGHT = N_("This looks right. Save it, then press Connect to sign in.")  # tr: result of Test for a web app on the Connections page
PROGRAM_FOUND = N_("Voxling found {path}. Save it, then press Connect: Voxling shows what it starts and asks first.")  # tr: result of Test for an MCP program; {path} is the program's full path


def _fresh_id(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_")[:20] or "server"
    if not base[0].isalpha():
        base = "s_" + base
    base = base[:20] if len(base) >= 2 else base + "_x"
    out, n = base, 2
    while out in taken:
        out, n = f"{base[:18]}{n}", n + 1
    return out


def split_args(text: str) -> list[str]:
    """Arguments as the user wrote them: split at spaces, "double quotes" keep spaces (also inside one, as in
    --dir="C:\\My notes"), no escapes (so Windows paths keep their backslashes)."""
    out = []
    for m in re.finditer(r'"([^"]*)"(?!\S)|((?:"[^"]*"|\S)+)', text or ""):
        whole, mixed = m.groups()
        if whole is None:  # quotes that held no spaces were meant for the program: model="x"
            whole = mixed.replace('"', "") if any(c.isspace() for c in mixed) else mixed
        out.append(whole)
    return out


def join_args(args: tuple[str, ...] | list[str]) -> str:
    return " ".join(f'"{a}"' if not a or any(c.isspace() for c in a) else a for a in args)


def _say(message: Any, **values: Any) -> str:
    """A plain sentence from the connections code, in the user's language."""
    if not message:
        return ""
    try:
        from ..core.text import recall

        m = recall(message)
        return tr(m) if m is not None else tr(str(message), **values) if values else tr(str(message))
    except Exception:  # noqa: BLE001
        return str(message)


class _Relay(QObject):
    changed = Signal()
    result = Signal(str, str)  # server id, message ("" when it worked)
    done = Signal(int, object)  # a background step's token, its result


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
        self.relay.done.connect(self._on_done)
        relay, manager = self.relay, self.manager

        def listener() -> None:  # runs on the manager's thread: never touch a deleted page
            if shiboken6.isValid(relay):
                relay.changed.emit()

        self._listener = listener
        manager.on_change(listener)
        relay.destroyed.connect(lambda *_: manager.off_change(listener))
        self._rows: dict[str, dict[str, Any]] = {}
        self._messages: dict[str, str] = {}
        self._answers: dict[str, tuple[str, str]] = {}  # server id -> (text, tone) under its row
        self._pending: dict[int, Callable[[Any], None]] = {}
        self._token = 0
        self._help_ok: set[str] = set()  # programs the user let Voxling read the --help of (this window)
        self._draft_key = ""  # the program and arguments the user said yes to for the form's Test
        self._draft_step: tuple[str, programs.Program] | None = None  # waiting for the form's yes

        page.addWidget(W.label(tr(INTRO), "muted", wrap=True))
        self.notices = QVBoxLayout(); self.notices.setContentsMargins(0, 0, 0, 0)
        page.addLayout(self.notices)
        self._show_notices()

        cli_card = win._card(page, tr("AI assistants on this PC"))  # tr: heading of the list of command-line AI apps such as Grok
        cli_card.addWidget(W.label(tr(CLI_INTRO), "muted", wrap=True))
        self.cli_box = QVBoxLayout(); self.cli_box.setContentsMargins(0, 0, 0, 0); self.cli_box.setSpacing(0)
        cli_card.addLayout(self.cli_box)

        self.apps = win._card(page, tr("Online apps"))  # tr: heading of the list of online apps Voxling can connect to, such as Notion
        self._can_add = addon.can_add()
        self.missing = W.InlineNotice("info", tr(addon.NEEDED),
                                      tr(addon.HOW_SOURCE if self._can_add else addon.HOW_INSTALLED),
                                      tr(addon.ADD) if self._can_add else tr(GET_IT), closable=False)
        self.missing.actionClicked.connect(self._add_connections)
        self._adding = False
        self.apps.addWidget(self.missing)
        self.apps_box = QVBoxLayout()
        self.apps_box.setContentsMargins(0, 0, 0, 0)
        self.apps_box.setSpacing(0)
        self.apps.addLayout(self.apps_box)

        safety = win._card(page, tr("Staying safe"))  # tr: heading: how connections are kept safe
        safety.addWidget(W.label(tr(HOW_SAFE), "muted", wrap=True))

        own = win._card(page, tr("Add your own"))  # tr: heading: connections the user adds themselves
        self.allow_own = W.Toggle(name=tr("Let me add my own"))  # tr: switch that allows adding connections of the user's own
        self.own_row = W.setting_row(tr("Let me add my own"), tr("Connect an app Voxling doesn't list: a web app's or "  # tr: description of the switch for adding connections of the user's own
                                                                 "program's MCP server, or a command-line app."),
                                     self.allow_own)
        own.addWidget(self.own_row)
        self.warning = W.InlineNotice("warn", tr(policy.SERVER_WARNING), "", tr("I understand, turn it on"),  # tr: button that accepts the warning about servers of the user's own
                                      closable=False)  # the switch itself backs out (the notice stays off-screen until then)
        self.warning.hide()
        own.addWidget(self.warning)
        self._build_form(own)
        self.own_list = QVBoxLayout(); self.own_list.setContentsMargins(0, 4, 0, 0)
        own.addLayout(self.own_list)
        page.addStretch(1)

        self.allow_own.toggled.connect(self._on_allow_own)
        self.warning.actionClicked.connect(self._accept_warning)
        self._form_hints()
        self.manager.rescan()  # look for every app on this PC afresh
        self.refresh()

    # ------------------------------------------------------------------ the part online apps need

    def _add_connections(self) -> None:
        """"Add connections": install the MCP SDK into Voxling's own Python (a source install), or open the
        download page (the installed app). Shows progress, then how it went."""
        if not self._can_add:
            W._open_url_hook(addon.DOWNLOAD_PAGE)
            return
        if self._adding:
            return
        self._adding = True
        self.missing.set_text(tr(addon.NEEDED), tr(addon.ADDING))
        self.missing.action.setEnabled(False)
        self._background(self._added, addon.add)

    def _added(self, result: Any) -> None:
        self._adding = False
        self.missing.action.setEnabled(True)
        ok = isinstance(result, addon.Result) and result.ok
        message = tr(result.message) if isinstance(result, addon.Result) else tr(addon.FAILED)
        if ok and not result.restart:
            self.refresh()
            return
        self.missing.set_text(tr(addon.NEEDED) if not ok else message, message if not ok else "")
        self.missing.action.setVisible(not ok)

    # ------------------------------------------------------------------ the guided form

    def _build_form(self, own: QVBoxLayout) -> None:
        self.form = QWidget(); form = QVBoxLayout(self.form); form.setContentsMargins(0, 8, 0, 0); form.setSpacing(8)
        self.kind = W.Segmented([(k, tr(t)) for k, t in KINDS], "http")
        self.kind_about = W.label("", "muted", wrap=True)
        form.addWidget(W.setting_row(tr("1. What do you want to add?"), "", self.kind, below=True))  # tr: first step of adding a connection
        form.addWidget(self.kind_about)
        form.addWidget(W.label(tr("2. Details"), "strong"))  # tr: second step of adding a connection: its fields
        self.auth = W.Segmented([("oauth", tr("Sign in in the browser")), ("token", tr("Access key")),  # tr: how a server is signed in to: a personal access key (token) the user pastes
                                 ("none", tr("No sign-in"))], "oauth")  # tr: how a server is signed in to: not at all
        self.own_name = W.GlassLineEdit()
        self.own_name.setPlaceholderText(tr("Name, such as My tracker"))  # tr: placeholder in a field; keep it short
        self.own_where = W.GlassLineEdit()
        where = QWidget(); wl = QHBoxLayout(where); wl.setContentsMargins(0, 0, 0, 0); wl.setSpacing(8)
        wl.addWidget(self.own_where, 1)
        self.browse = W.button(tr("Browse…"), "secondary")  # tr: button that picks a program or folder in a file dialog
        self.detect = W.button(tr("Detect"), "secondary",  # tr: button that reads a program's help to suggest how to ask it a question
                               tr("Read the program's help and suggest how to ask it one question"))  # tr: tooltip of the Detect button
        wl.addWidget(self.browse); wl.addWidget(self.detect)
        self.own_args = W.GlassLineEdit()
        self.own_args.setPlaceholderText(tr("Such as -p {q}", q=QUESTION))  # tr: placeholder: a command-line app's arguments; keep {q} and "-p" as they are
        self.own_cwd = W.GlassLineEdit()
        self.own_cwd.setPlaceholderText(tr("Empty: a folder of Voxling's own"))  # tr: placeholder: a command-line app's working folder, when left empty
        self.output = W.Segmented([("text", tr("Plain text")), ("json", tr("JSON"))], "text")  # tr: how to read a command-line app's answer
        self.json_field = W.GlassLineEdit()
        self.json_field.setPlaceholderText(tr("The answer's field, such as result"))  # tr: placeholder: the JSON field that holds a command-line app's answer; keep "result"
        self.name_row = W.setting_row(tr("Name"), tr("What you call it. Example: My tracker"), self.own_name, below=True)  # tr: label / help: the name the user gives a connection
        self.auth_row = W.setting_row(tr("Sign-in"), tr("How you sign in to it. Most apps open their own page in your browser."), self.auth, below=True)  # tr: label / help: how a server is signed in to
        self.where_row = W.setting_row(tr("Address"), "", where, below=True)  # tr: label: a server's web address, or the program to start
        self.args_row = W.setting_row(tr("Arguments"), tr("How to ask it one question, without it waiting for you. {q} is where your question goes. Example: -p {q} --output-format text", q=QUESTION), self.own_args, below=True)  # tr: label / help of a command-line app's arguments; keep {q} and the example's options as they are
        self.cwd_row = W.setting_row(tr("Working folder"), tr("Optional. The folder it may read. Example: C:\\Projects\\site"), self.own_cwd, below=True)  # tr: label / help of a command-line app's working folder; keep the example path
        answer = QWidget(); al = QHBoxLayout(answer); al.setContentsMargins(0, 0, 0, 0); al.setSpacing(8)
        al.addWidget(self.output); al.addWidget(self.json_field, 1)
        self.output_row = W.setting_row(tr("Its answer"), tr("Most apps print plain text. For JSON, name the field with the answer."), answer, below=True)  # tr: label / help: how to read a command-line app's answer
        for row in (self.name_row, self.where_row, self.args_row, self.cwd_row, self.output_row, self.auth_row):
            form.addWidget(row)
        form.addWidget(W.label(tr("3. Check it and save"), "strong"))  # tr: third step of adding a connection
        self.draft_approve = W.InlineNotice("warn", tr(programs.QUESTION), "", tr(START_IT))
        self.draft_approve.hide()
        form.addWidget(self.draft_approve)
        self.own_test = W.button(tr("Test"), "secondary")  # tr: button that checks a connection before it is saved
        self.own_add = W.button(tr("Save"), "primary")  # tr: button that saves a connection of the user's own
        add_line = QHBoxLayout(); add_line.addWidget(self.own_test); add_line.addWidget(self.own_add); add_line.addStretch(1)
        form.addLayout(add_line)
        self.own_error = W.label("", "caption", wrap=True)
        self.own_error.hide()
        form.addWidget(self.own_error)
        own.addWidget(self.form)
        self.kind.changed.connect(lambda _v: self._form_hints())
        self.output.changed.connect(lambda _v: self._form_hints())
        self.own_add.clicked.connect(self._add_own)
        self.own_test.clicked.connect(self._test_own)
        self.browse.clicked.connect(self._browse_own)
        self.detect.clicked.connect(self._detect_own)
        self.draft_approve.actionClicked.connect(self._draft_yes)
        self.draft_approve.dismissed.connect(self._draft_no)

    def _form_hints(self) -> None:
        kind = self.kind.value()
        self.kind_about.setText(tr(KIND_ABOUT[kind]))
        title = self.where_row.title_label
        desc = self.where_row.description_label
        if kind == "http":
            title.setText(tr("Address"))
            desc.setText(tr("The server's address, from the app's documentation. Example: https://example.com/mcp"))  # tr: help of a web app's MCP address; keep the example address
            self.own_where.setPlaceholderText(tr("https://example.com/mcp"))  # tr: placeholder: a server's web address; keep the address as is
        elif kind == "stdio":
            title.setText(tr("Program and arguments"))  # tr: label: the command that starts an MCP server on this PC
            desc.setText(tr("The command from the server's documentation. Example: npx -y @modelcontextprotocol/server-memory"))  # tr: help of an MCP program's command; keep the example command
            self.own_where.setPlaceholderText(tr("Program and arguments, such as npx my-server"))  # tr: placeholder: a program to start; keep "npx my-server" as is
        else:
            title.setText(tr("Program"))  # tr: label: the program to start for a server on this PC
            desc.setText(tr("Its name or full path. Example: grok, or C:\\Tools\\ask.exe"))  # tr: help of a command-line app's program; keep the examples
            self.own_where.setPlaceholderText(tr("Such as grok"))  # tr: placeholder: a command-line app's program; keep "grok"
        desc.setVisible(True)
        self.auth_row.setVisible(kind == "http")
        for row in (self.args_row, self.cwd_row, self.output_row):
            row.setVisible(kind == "cli")
        self.json_field.setVisible(self.output.value() == "json")
        self.browse.setVisible(kind != "http")
        self.detect.setVisible(kind == "cli")
        self._form_message("")

    def _form_message(self, text: str, tone: str = "muted") -> None:
        self.own_error.setText(text)
        self.own_error.setVisible(bool(text))
        W.set_tone(self.own_error, tone)

    def _draft(self) -> tuple[ServerSpec | None, str]:
        """The form as a connection (not saved), or None and why not, in plain words."""
        name = " ".join(self.own_name.text().split())[:40]
        where = self.own_where.text().strip()
        cfg = self.manager.config
        taken = {s.id for s in self.manager.specs()} | {s.id for s in cfg.own}
        sid = _fresh_id(name or "server", taken)
        kind = self.kind.value()
        if kind == "http":
            spec = ServerSpec(sid, name or sid, transport="http", url=where, auth=self.auth.value(), curated=False)
        elif kind == "stdio":
            parts = split_args(where)
            spec = ServerSpec(sid, name or sid, transport="stdio", command=parts[0] if parts else "",
                              args=tuple(parts[1:]), auth="none", curated=False)
        else:
            spec = ServerSpec(sid, name or sid, transport="cli", command=where.strip('"'),
                              args=tuple(split_args(self.own_args.text())), auth="none", curated=False,
                              cwd=self.own_cwd.text().strip().strip('"'), output=self.output.value(),
                              json_field=self.json_field.text().strip() if self.output.value() == "json" else "",
                              timeout_s=120.0)
        why = problem(spec) if ID_RE.fullmatch(sid) else "The name is not usable."
        if not name:
            why = why or "A name is needed."
        return (None, tr(why)) if why else (spec, "")

    def _add_own(self) -> None:
        spec, why = self._draft()
        if spec is None:
            self._form_message(why, "danger")
            return
        cfg = self.manager.config
        cfg.own.append(spec)
        if spec.transport == "cli":
            found = cli.program(spec)
            if found is not None and self._draft_key == found.key:  # the user said yes to exactly this in Test
                cfg.approved[spec.id] = found.key
            cfg.enabled[spec.id] = True
        self._persist()
        self._form_message("")
        for field in (self.own_name, self.own_where, self.own_args, self.own_cwd, self.json_field):
            field.clear()
        self._draft_key = ""
        if spec.transport == "cli":
            self._watch(spec.id, self.manager.connect(spec.id))
        self.refresh()

    def _test_own(self) -> None:
        spec, why = self._draft()
        if spec is None:
            self._form_message(why, "danger")
            return
        if spec.transport == "http":
            self._form_message(tr(WEB_LOOKS_RIGHT))
            return
        if spec.transport == "stdio":
            found = programs.resolve(spec.command, spec.args)
            if found is None:
                self._form_message(tr(programs.NOT_FOUND, program=spec.command[:80]), "danger")
            else:
                self._form_message(tr(PROGRAM_FOUND, path=found.path))
            return
        found = cli.program(spec)
        if found is None:
            self._form_message(_say(cli.missing_message(spec)), "danger")
            return
        if self._draft_key != found.key:
            self._ask_draft("test", found, spec)
            return
        self._run_draft(spec, found)

    def _run_draft(self, spec: ServerSpec, found: programs.Program) -> None:
        self._form_message(tr(CLI_STATE[M.ASKING]))
        self._background(lambda o, app=spec.name: self._show_draft_answer(app, o),
                         cli.ask, spec, M.TEST_QUESTION, found.key)

    def _show_draft_answer(self, app: str, outcome: Any) -> None:
        if isinstance(outcome, cli.Outcome) and outcome.ok:
            self._form_message(tr(TEST_OK, app=app, answer=outcome.answer[:300]) + " " +
                               tr("If that looks right, press Save."))  # tr: after a successful Test of a connection
        else:
            self._form_message(_say(getattr(outcome, "message", "")) or tr(M.APP_FAILED, app=app), "danger")

    def _detect_own(self) -> None:
        where = self.own_where.text().strip().strip('"')
        path = cli.locate(ServerSpec("draft", "draft", transport="cli", command=where, curated=False)) if where else ""
        if not path:
            self._form_message(tr(cli.NOT_FOUND_OWN, program=where[:80] or "?"), "danger")
            return
        found = programs.Program(path, ("--help",))
        if found.key not in self._help_ok:
            self._ask_draft("detect", found, None)
            return
        self._run_detect(found)

    def _run_detect(self, found: programs.Program) -> None:
        self._form_message(tr("Reading its help…"))  # tr: while Detect reads a program's help
        self._background(self._show_suggestion, cli.read_help, found.path, cli.working_folder(
            ServerSpec("draft", "draft", transport="cli", curated=False)))

    def _show_suggestion(self, text: Any) -> None:
        guess = cli.suggest(text if isinstance(text, str) else "")
        if guess is None:
            self._form_message(tr(HELP_NOTHING), "danger")
            return
        self.own_args.setText(join_args(guess.args))
        self.output.set_value(guess.output)
        self._form_hints()
        self._form_message(tr(HELP_FOUND, line=guess.why[:120], args=join_args(guess.args)))

    def _ask_draft(self, step: str, found: programs.Program, spec: ServerSpec | None) -> None:
        self._draft_step = (step, found)
        self._draft_spec = spec
        self.draft_approve.set_text(tr(programs.QUESTION), self._program_text(found, spec))
        self.draft_approve.setVisible(True)

    def _draft_yes(self) -> None:
        step, self._draft_step = self._draft_step, None
        self.draft_approve.hide()
        if step is None:
            return
        kind, found = step
        if kind == "detect":
            self._help_ok.add(found.key)
            self._run_detect(found)
            return
        spec, why = self._draft()
        now = cli.program(spec) if spec is not None else None
        if spec is None or now is None or now.key != found.key:  # the form changed meanwhile: ask again
            self._form_message(why or tr("The form changed. Press Test again."), "danger")  # tr: the user edited the form while Voxling asked
            return
        self._draft_key = found.key
        self._run_draft(spec, found)

    def _draft_no(self) -> None:
        self._draft_step = None
        self.draft_approve.hide()

    def _browse_own(self) -> None:
        path = self._pick_program(self.own_where.text())
        if path:
            self.own_where.setText(f'"{path}"' if " " in path and self.kind.value() == "stdio" else path)

    def _pick_program(self, start: str = "") -> str:
        path, _ = QFileDialog.getOpenFileName(self.win, tr("Pick the program"), start,  # tr: title of a file dialog
                                              tr("Programs (*.exe *.cmd *.bat);;All files (*)"))  # tr: file types in a file dialog; keep the patterns
        return path

    def _pick_folder(self, start: str = "") -> str:
        return QFileDialog.getExistingDirectory(self.win, tr("Pick the working folder"), start)  # tr: title of a folder dialog

    # ------------------------------------------------------------------ background steps

    def _background(self, done: Callable[[Any], None], fn: Callable[..., Any], *args: Any) -> None:
        self._token += 1
        token = self._token
        self._pending[token] = done
        fut = self.manager.run_blocking(fn, *args)
        relay = self.relay

        def finished(f) -> None:
            try:
                value = f.result()
            except Exception as exc:  # noqa: BLE001
                log.warning("a connections step failed: %s", type(exc).__name__)
                value = None
            if shiboken6.isValid(relay):
                relay.done.emit(token, value)

        fut.add_done_callback(finished)

    def _on_done(self, token: int, value: Any) -> None:
        done = self._pending.pop(token, None)
        if done is not None and shiboken6.isValid(self.win):
            done(value)

    # ------------------------------------------------------------------ notes

    def _show_notices(self) -> None:
        while self.notices.count():
            item = self.notices.takeAt(0)
            if item.widget() is not None:
                item.widget().setParent(None)
        for i, note in enumerate(list(self.manager.config.notices)):
            fields = {k: v for k, v in note.items() if k != "text"}
            notice = W.InlineNotice("info", tr(note.get("text", ""), **fields))
            notice.dismissed.connect(lambda n=note: self._drop_notice(n))
            self.notices.addWidget(notice)

    def _drop_notice(self, note: dict) -> None:
        cfg = self.manager.config
        cfg.notices = [n for n in cfg.notices if n is not note and n != note]
        self._persist()
        self._show_notices()

    # ------------------------------------------------------------------ rows

    def _row(self, spec: ServerSpec) -> dict[str, Any]:
        row = self._rows.get(spec.id)
        if row is not None and row.get("spec_kind") == spec.transport:
            return row
        if spec.transport == "cli":
            return self._cli_row(spec)
        box = QWidget()
        lay = QVBoxLayout(box); lay.setContentsMargins(0, 2, 0, 2); lay.setSpacing(6)
        controls = QWidget()
        c = QHBoxLayout(controls); c.setContentsMargins(0, 0, 0, 0); c.setSpacing(10)
        name = tr(spec.name) if spec.curated else spec.name
        switch = W.Toggle(name=tr("{app} on", app=name))  # tr: accessible name of the switch for one connection; {app} is an app such as Notion
        connect = W.button(tr("Connect"), "primary")  # tr: button that connects an app such as Notion (opens its sign-in)
        try_it = W.button(tr(TRY_IT), "secondary")
        disconnect = W.InlineConfirm(tr("Disconnect"), tr("Sign out of {app}?", app=name), tr("Disconnect"),  # tr: button / question / confirm button for removing a connection and its sign-in
                                     tr("Keep"), name="secondary")
        c.addWidget(switch); c.addWidget(try_it); c.addWidget(connect); c.addWidget(disconnect)
        about = tr(spec.about) if spec.curated else spec.about or (spec.url or spec.command)
        head = W.setting_row(name, about, controls)
        lay.addWidget(head)
        state = W.label("", "caption", wrap=True)
        lay.addWidget(state)
        lay.addWidget(self._examples_label(spec))
        answer = W.label("", "caption", wrap=True)
        answer.hide()
        lay.addWidget(answer)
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
               "token": token, "field": field, "head": head, "approve": approve, "program": None, "try": try_it,
               "answer": answer, "spec_kind": spec.transport, "after_yes": ""}
        approve.actionClicked.connect(lambda sid=spec.id: self._approve(sid))
        approve.dismissed.connect(lambda sid=spec.id: self._hide_approval(sid))
        switch.toggled.connect(lambda on, sid=spec.id: self._on_switch(sid, on))
        connect.clicked.connect(lambda _=False, sid=spec.id: self._on_connect_id(sid))
        try_it.clicked.connect(lambda _=False, sid=spec.id: self._try(sid))
        disconnect.confirmed.connect(lambda sid=spec.id: self._on_disconnect(sid))
        save.clicked.connect(lambda _=False, sid=spec.id: self._save_token(sid))
        field.returnPressed.connect(lambda sid=spec.id: self._save_token(sid))
        self._rows[spec.id] = row
        return row

    def _examples_label(self, spec: ServerSpec) -> QWidget:
        said = examples(spec)[:1]  # one example, on one line
        text = tr("Try saying: {examples}", examples="  ·  ".join(  # tr: before examples of what to say to use a connection
            f"\u201c{tr(e) if spec.curated else _say(e)}\u201d" for e in said)) if said else ""
        lab = W.label(text, "caption", wrap=True)
        if not text:
            lab.hide()  # only ever hide before it has a parent: showing would open it as a window for a moment
        return lab

    def _cli_row(self, spec: ServerSpec) -> dict[str, Any]:
        """One card for an AI app on this PC: name and one sentence, one status line, ONE main button for the
        next step, one example; the technical part (program, command line, safe mode, settings) under Details."""
        name = tr(spec.name) if spec.curated else spec.name
        box = QWidget()
        lay = QVBoxLayout(box); lay.setContentsMargins(0, 2, 0, 2); lay.setSpacing(6)
        main = W.button(tr(TRY_IT), "primary")
        about = tr(spec.about) if spec.curated else spec.about or tr("A command-line app you added.")  # tr: description of a command-line app of the user's own
        head = W.setting_row(name, about, main)
        preset = cli_preset(spec.id) if spec.curated else None
        formerly = None
        if preset is not None and preset.formerly:  # a renamed app: a small note under its name
            formerly = W.label(tr(preset.formerly), "caption")
            words = head.layout().itemAt(0).layout()
            words.insertWidget(1, formerly)
        lay.addWidget(head)
        state = W.label("", "caption", wrap=True)
        lay.addWidget(state)
        lay.addWidget(self._examples_label(spec))
        answer = W.label("", "caption", wrap=True)
        answer.setTextInteractionFlags(answer.textInteractionFlags() | Qt.TextInteractionFlag.TextSelectableByMouse)
        answer.hide()
        lay.addWidget(answer)
        approve = W.InlineNotice("warn", tr(programs.QUESTION), "", tr(TURN_ON))
        approve.hide()
        lay.addWidget(approve)
        details = W.Disclosure(tr(DETAILS))
        lay.addWidget(details)
        inner = QWidget()
        il = QVBoxLayout(inner); il.setContentsMargins(0, 0, 0, 4); il.setSpacing(8)
        facts = W.label("", "caption", wrap=True)
        facts.setTextInteractionFlags(facts.textInteractionFlags() | Qt.TextInteractionFlag.TextSelectableByMouse)
        il.addWidget(facts)
        links = QHBoxLayout(); links.setContentsMargins(0, 0, 0, 0); links.setSpacing(8)
        turn_off = W.button(tr(TURN_OFF), "secondary")
        settings_btn = W.button(tr("Settings"), "secondary")  # tr: button that shows a connection's settings
        links.addWidget(turn_off); links.addWidget(settings_btn)
        remove = None
        if not spec.curated:
            remove = W.InlineConfirm(tr("Remove"), tr("Remove {app}?", app=name), tr("Remove"), tr("Keep"),  # tr: button / question / confirm button for removing a server of the user's own
                                     name="secondary")
            remove.confirmed.connect(lambda sid=spec.id: self._remove_own(sid))
            links.addWidget(remove)
        links.addStretch(1)
        il.addLayout(links)
        settings = self._cli_settings(spec)
        settings["box"].hide()
        il.addWidget(settings["box"])
        inner.hide()
        lay.addWidget(inner)
        if self.cli_box.count():
            self.cli_box.addWidget(W.separator())
        self.cli_box.addWidget(box)
        old = self._rows.pop(spec.id, None)
        if old is not None:
            old["box"].setParent(None)
        row = {"box": box, "main": main, "main_kind": "", "state": state, "answer": answer, "approve": approve,
               "program": None, "head": head, "formerly": formerly, "details": details, "details_box": inner, "facts": facts,
               "turn_off": turn_off, "settings_btn": settings_btn, "settings": settings, "remove": remove,
               "spec_kind": "cli", "after_yes": "", "last": None}
        approve.actionClicked.connect(lambda sid=spec.id: self._approve(sid))
        approve.dismissed.connect(lambda sid=spec.id: self._hide_approval(sid))
        main.clicked.connect(lambda _=False, sid=spec.id: self._cli_main(sid))
        details.toggled.connect(lambda on, w=inner: w.setVisible(on))
        turn_off.clicked.connect(lambda _=False, sid=spec.id: self._turn_off(sid))
        settings_btn.clicked.connect(lambda _=False, sid=spec.id: self._toggle_settings(sid))
        self._rows[spec.id] = row
        return row


    def _cli_settings(self, spec: ServerSpec) -> dict[str, Any]:
        box = QWidget()
        lay = QVBoxLayout(box); lay.setContentsMargins(0, 4, 0, 4); lay.setSpacing(8)
        program = W.GlassLineEdit()
        program.setPlaceholderText(tr("Such as grok"))
        pick = W.button(tr("Browse…"), "secondary")
        line = QWidget(); pl = QHBoxLayout(line); pl.setContentsMargins(0, 0, 0, 0); pl.setSpacing(8)
        pl.addWidget(program, 1); pl.addWidget(pick)
        args = W.GlassLineEdit()
        args.setPlaceholderText(tr("Such as -p {q}", q=QUESTION))
        cwd = W.GlassLineEdit()
        cwd.setPlaceholderText(tr("Empty: a folder of Voxling's own"))
        pick_dir = W.button(tr("Browse…"), "secondary")
        cline = QWidget(); cl = QHBoxLayout(cline); cl.setContentsMargins(0, 0, 0, 0); cl.setSpacing(8)
        cl.addWidget(cwd, 1); cl.addWidget(pick_dir)
        timeout = W.Stepper(10, 600, int(spec.timeout_s), 10, tr(" s"))  # tr: unit after a number of seconds; keep the leading space
        save = W.button(tr("Save"), "primary")
        reset = W.button(tr("Use the defaults"), "secondary")  # tr: button that puts a ready-made connection's settings back as they came
        error = W.label("", "caption", wrap=True)
        error.hide()
        for row in (W.setting_row(tr("Program"), tr("Its name or full path. Pick it with Browse if Voxling can't find it."), line, below=True),  # tr: help of a command-line app's program
                    W.setting_row(tr("Arguments"), tr("{q} is where your question goes.", q=QUESTION), args, below=True),  # tr: help of a command-line app's arguments; keep {q}
                    W.setting_row(tr("Working folder"), tr("Optional. Empty: an empty folder of Voxling's own, so it sees none of your files."), cline, below=True),  # tr: help of a command-line app's working folder
                    W.setting_row(tr("Time limit"), tr("Voxling stops it if it takes longer."), timeout)):  # tr: label / help of a command-line app's time limit
            lay.addWidget(row)
        buttons = QHBoxLayout(); buttons.addWidget(save)
        if spec.curated:
            buttons.addWidget(reset)
        else:
            reset.hide()
        buttons.addStretch(1)
        lay.addLayout(buttons)
        lay.addWidget(error)
        out = {"box": box, "program": program, "args": args, "cwd": cwd, "timeout": timeout, "error": error,
               "save": save, "reset": reset}
        pick.clicked.connect(lambda _=False: (lambda p: p and program.setText(p))(self._pick_program(program.text())))
        pick_dir.clicked.connect(lambda _=False: (lambda p: p and cwd.setText(p))(self._pick_folder(cwd.text())))
        save.clicked.connect(lambda _=False, sid=spec.id: self._save_settings(sid))
        reset.clicked.connect(lambda _=False, sid=spec.id: self._reset_settings(sid))
        return out

    def _fill_settings(self, spec: ServerSpec) -> None:
        s = self._rows[spec.id]["settings"]
        spec = cli.resolved(spec)[0]  # what runs here: for Grok Build, the command-line tool found
        s["program"].setText(spec.command)
        s["args"].setText(join_args(spec.args))
        s["cwd"].setText(spec.cwd)
        s["timeout"].set_value(int(spec.timeout_s))
        s["error"].hide()

    def _toggle_settings(self, sid: str) -> None:
        row = self._rows.get(sid)
        spec = self.manager.spec(sid)
        if row is None or spec is None:
            return
        box = row["settings"]["box"]
        if box.isHidden():
            self._fill_settings(spec)
        box.setVisible(box.isHidden())

    def _save_settings(self, sid: str) -> None:
        row = self._rows.get(sid)
        spec = self.manager.spec(sid)
        if row is None or spec is None:
            return
        s = row["settings"]
        new = replace(spec, command=s["program"].text().strip().strip('"'), args=tuple(split_args(s["args"].text())),
                      cwd=s["cwd"].text().strip().strip('"'), timeout_s=float(s["timeout"].value()))
        why = problem(new)
        if why:
            s["error"].setText(tr(why))
            W.set_tone(s["error"], "danger")
            s["error"].show()
            return
        cfg = self.manager.config
        if spec.curated:
            preset = cli_preset(sid)
            assert preset is not None
            tool = preset.program_for(new.command)  # Grok Build: the Grok Build CLI, or Cursor's agent
            changes: dict[str, Any] = {}
            if new.command not in {t.command for t in preset.programs()}:
                changes["command"] = new.command
            if new.args != tool.args:
                changes["args"] = list(new.args)
            if new.cwd:
                changes["cwd"] = new.cwd
            if new.timeout_s != preset.timeout_s:
                changes["timeout_s"] = new.timeout_s
            if changes:
                cfg.apps[sid] = changes
            else:
                cfg.apps.pop(sid, None)
        else:
            cfg.own = [new if o.id == sid else o for o in cfg.own]
        self._persist()
        s["error"].hide()
        s["box"].hide()
        if cfg.is_on(sid):
            self._watch(sid, self.manager.connect(sid))  # what it starts may have changed: checked (and asked) again
        self.refresh()

    def _reset_settings(self, sid: str) -> None:
        self.manager.config.apps.pop(sid, None)
        self._persist()
        spec = self.manager.spec(sid)
        if spec is not None:
            self._fill_settings(spec)
            if self.manager.config.is_on(sid):
                self._watch(sid, self.manager.connect(sid))
        self.refresh()

    def refresh(self) -> None:
        if not shiboken6.isValid(self.win):
            return
        mgr = self.manager
        have_sdk = sdk_available() or getattr(mgr, "_opener", None) is not None
        self.missing.setVisible(not have_sdk)
        if not have_sdk and not self._adding:
            self.missing.action.setVisible(True)
        specs = mgr.specs()
        live = {s.id for s in specs}
        for sid in [k for k in self._rows if k not in live]:
            self._rows.pop(sid)["box"].setParent(None)
        for spec in specs:
            row = self._row(spec)
            if spec.transport == "cli":
                self._refresh_cli(spec, row)
            else:
                self._refresh_mcp(spec, row, have_sdk)
            text, tone = self._answers.get(spec.id, ("", "muted"))
            row["answer"].setText(text)
            row["answer"].setVisible(bool(text))
            W.set_tone(row["answer"], tone)
        own_on = mgr.config.allow_own
        self.allow_own.blockSignals(True)
        self.allow_own.set_checked(own_on)
        self.allow_own.blockSignals(False)
        self.form.setVisible(own_on)
        self._refresh_own_list()

    def _refresh_mcp(self, spec: ServerSpec, row: dict[str, Any], have_sdk: bool) -> None:
        mgr = self.manager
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
        row["try"].setVisible(on and (signed or spec.auth == "none") and not reauth and not needs_yes)
        row["try"].setEnabled(have_sdk and not busy)
        row["disconnect"].setVisible(signed)
        if st.state == M.CONNECTED:
            text = tr_n("Connected · {n} action", "Connected · {n} actions", st.tools)  # tr: state of a connection with how many actions the app offers
        elif st.state == M.OFF and signed and not on:
            text = tr(PAUSED)
        else:
            text = tr(STATE_TEXT.get(st.state, M.OFF))
        message = st.message or self._messages.get(spec.id, "")
        if message and st.state != M.CONNECTED:
            text = f"{text}. {_say(message)}"
        row["state"].setText(text)
        W.set_tone(row["state"], "danger" if st.state in (M.ERROR, M.REAUTH) else "muted")

    def _cli_key(self, spec: ServerSpec, found: Any, st: Any, on: bool, approved: bool) -> str:
        """Where an AI app on this PC stands, as one of CLI_STATE's keys."""
        if st.state == M.ASKING:
            return M.ASKING
        if found.state == cli.MISSING:
            return DESKTOP_ONLY if found.desktop else NOT_HERE
        if st.state == M.SIGNING_IN:
            return M.SIGNING_IN
        if not on:
            return OFF_HERE
        if not approved:
            return M.APPROVE
        known = self.manager.sign_in_known(spec.id)
        if known is True:
            return M.READY
        if st.state == M.NEEDS_SIGN_IN or known is False:
            return M.NEEDS_SIGN_IN
        if found.state == cli.SIGN_IN and st.state != M.READY:
            return M.NEEDS_SIGN_IN
        return M.READY

    def _refresh_cli(self, spec: ServerSpec, row: dict[str, Any]) -> None:
        mgr = self.manager
        found = mgr.found(spec.id)
        st = mgr.status(spec.id)
        on = mgr.config.is_on(spec.id)
        approved = found.state != cli.MISSING and not mgr.needs_approval(spec.id)
        if on and approved and spec.curated:
            mgr.check_sign_in(spec.id)  # its own quick check, when not asked lately
        key = self._cli_key(spec, found, st, on, approved)
        preset = cli_preset(spec.id) if spec.curated else None
        tool = self._tool(spec, found)
        desktop = preset.desktop_name if preset is not None else ""
        text = tr(CLI_STATE[key], desktop=desktop) if key == DESKTOP_ONLY else tr(CLI_STATE[key])
        if key == M.NEEDS_SIGN_IN:
            text = f"{text}. {_say(cli.sign_in_how(spec))}"
        elif key in (NOT_HERE, M.APPROVE) and self._messages.get(spec.id):
            text = f"{text}. {self._messages[spec.id]}"
        row["state"].setText(text)
        W.set_tone(row["state"], CLI_TONE.get(key, "muted"))
        # One main button: the next step.
        if key in (NOT_HERE, DESKTOP_ONLY):
            kind = "get" if spec.curated else "find"
        elif key in (OFF_HERE, M.APPROVE):
            kind = "on"
        elif key in (M.NEEDS_SIGN_IN, M.SIGNING_IN) and tool is not None and tool.login_args:
            kind = "sign_in"
        else:
            kind = "try"
        row["main_kind"] = kind
        row["main"].setText(tr({"get": GET_IT, "find": FIND_IT, "on": TURN_ON, "sign_in": SIGN_IN, "try": TRY_IT}[kind]))
        row["main"].setEnabled(key not in (M.ASKING, M.SIGNING_IN))
        row["turn_off"].setVisible(on)
        row["facts"].setText(self._facts(spec, found, row.get("last")))

    @staticmethod
    def _tool(spec: ServerSpec, found: Any) -> Any:
        """The ready-made command-line tool the app runs as here (Grok Build: the Grok Build CLI or Cursor's
        agent, by what was found), or None for an app of the user's own. Reads nothing from the disk."""
        preset = cli_preset(spec.id) if spec.curated else None
        run = getattr(found, "spec", None) or spec
        return preset.program_for(run.command) if preset is not None else None

    def _facts(self, spec: ServerSpec, found: Any, last: Any) -> str:
        """The technical part, for Details: where the program is, what Voxling runs, its safe mode, the last run."""
        main = cli_preset(spec.id) if spec.curated else None
        preset = self._tool(spec, found)
        spec = getattr(found, "spec", None) or spec  # what runs here, with its own arguments
        lines = []
        if found.path:
            lines.append(tr("Program: {path}", path=found.path))
        else:
            looks = (" / ".join(t.command for t in main.programs()) if main is not None and main.variants
                     else spec.command)
            lines.append(tr("Voxling looks for: {program}", program=looks))  # tr: in Details of an app that was not found; {program} is a name such as grok
            if found.desktop:
                lines.append(tr("Its desktop app: {path}", path=found.desktop))  # tr: in Details; {path} is where an app's desktop app is
        lines.append(tr("Runs as: {line}", line=" ".join((found.path or spec.command, join_args(spec.args)))))  # tr: in Details: the command line Voxling runs; {line} is that command
        lines.append(tr("It runs in: {folder}", folder=cli.working_folder(spec)))
        if preset is not None and preset.mode:
            lines.append(tr("Safe mode: {mode}", mode=tr(preset.mode)))  # tr: how a command-line app runs safely; {mode} says how
        if main is not None and main.install_url:
            lines.append(tr("Its page: {link}", link=main.install_url))  # tr: in Details; {link} is the app's official web page
        if isinstance(last, cli.Outcome):
            if last.ok:
                lines.append(tr("Last answer took {seconds} s.", seconds=f"{last.seconds:g}"))  # tr: in Details; {seconds} is a number
            elif last.exit_code is not None:
                lines.append(tr("Last try: it ended with exit code {code} after {seconds} s.",  # tr: in Details; {code} and {seconds} are numbers
                                code=last.exit_code, seconds=f"{last.seconds:g}"))
            if last.retried == "options":
                lines.append(tr("This version of the app needed its plainer settings."))  # tr: in Details: an older app version was run with fewer options
            elif last.retried.startswith("model:"):
                lines.append(tr("It used the model {model}: the one it was set to isn't open to your account.",  # tr: in Details; {model} is the name of an AI model
                                model=last.retried[6:]))
        return "\n".join(lines)

    def _cli_main(self, sid: str) -> None:
        """The card's one main button."""
        row = self._rows.get(sid)
        spec = self.manager.spec(sid)
        if row is None or spec is None:
            return
        kind = row.get("main_kind", "")
        if kind == "get":
            preset = cli_preset(sid)
            if preset is not None and preset.install_url:
                W._open_url_hook(preset.install_url)
        elif kind == "find":
            path = self._pick_program(spec.command)
            if path:
                cfg = self.manager.config
                cfg.own = [replace(o, command=path) if o.id == sid else o for o in cfg.own]
                self._persist()
                self.manager.rescan()
                self.refresh()
        elif kind == "on":
            self._turn_on(spec)
        elif kind == "sign_in":
            self._answers.pop(sid, None)
            if not self.manager.open_sign_in(sid):
                self._answers[sid] = (tr("Voxling couldn't open the sign-in window. {how}", how=_say(cli.sign_in_how(spec))), "danger")  # tr: {how} says how to sign in
            self.refresh()
        else:
            self._try(sid)

    def _turn_on(self, spec: ServerSpec) -> None:
        """"Turn on": the user's yes to running the app (shown once), then a first harmless question."""
        self._messages.pop(spec.id, None)
        row = self._rows.get(spec.id)
        if self.manager.needs_approval(spec.id):
            if row is not None:
                row["after_yes"] = "try"
            self._ask_approval(spec)
            return
        self.manager.set_enabled(spec.id, True)
        self._try(spec.id)

    def _turn_off(self, sid: str) -> None:
        self._answers.pop(sid, None)
        self.manager.set_enabled(sid, False)
        self.refresh()


    def _refresh_own_list(self) -> None:
        while self.own_list.count():
            item = self.own_list.takeAt(0)
            if item.widget() is not None:
                item.widget().setParent(None)
        if not self.manager.config.allow_own:
            return
        for spec in self.manager.config.own:
            remove = W.InlineConfirm(tr("Remove"), tr("Remove {app}?", app=spec.name), tr("Remove"), tr("Keep"),
                                     name="secondary")
            remove.confirmed.connect(lambda sid=spec.id: self._remove_own(sid))
            where = spec.url or " ".join((spec.command, *spec.args))
            self.own_list.addWidget(W.setting_row(spec.name, where, remove))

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
        if sid.startswith("try:"):  # set up after "Try it" asked for the user's yes: now try it
            self._try(sid[4:])
            return
        spec = self.manager.spec(sid)
        if message and spec is not None:
            message = _say(message, app=spec.name)
        self._messages[sid] = message
        self.refresh()

    def _on_connect_id(self, sid: str) -> None:
        spec = self.manager.spec(sid)
        if spec is not None:
            self._on_connect(spec)

    def _on_connect(self, spec: ServerSpec) -> None:
        self._messages.pop(spec.id, None)
        if self.manager.needs_approval(spec.id):
            row = self._rows.get(spec.id)
            if row is not None and spec.transport == "cli":
                row["after_yes"] = row["after_yes"] or "connect"
            self._ask_approval(spec)
            return
        if spec.auth == "token":
            row = self._rows[spec.id]
            row["token"].setVisible(True)
            row["field"].setFocus()
            return
        self._watch(spec.id, self.manager.sign_in(spec.id))
        self.refresh()

    def _try(self, sid: str) -> None:
        """"Try it": a harmless question for a command-line app; a fresh connect for an online app."""
        spec = self.manager.spec(sid)
        row = self._rows.get(sid)
        if spec is None or row is None:
            return
        self._answers.pop(sid, None)
        if spec.transport != "cli":
            def show(message: Any, s=spec) -> None:
                st = self.manager.status(s.id)
                if not message and st.state == M.CONNECTED:
                    self._answers[s.id] = (tr_n("It works: Voxling can use {n} action of {app}.",  # tr: result of Try it for an online app; {app} is an app such as Notion
                                                "It works: Voxling can use {n} actions of {app}.", st.tools,
                                                app=tr(s.name) if s.curated else s.name), "muted")
                else:
                    self._answers[s.id] = (_say(message, app=s.name) or tr(M.APP_FAILED, app=s.name), "danger")
                self.refresh()

            self._background(show, lambda: self.manager.connect(sid).result(M.CONNECT_TIMEOUT_S + M.LIST_TIMEOUT_S + 10))
            return
        if self.manager.needs_approval(sid):
            row["after_yes"] = "try"
            self._ask_approval(spec)
            return

        def answered(outcome: Any, s=spec) -> None:
            name = tr(s.name) if s.curated else s.name
            r = self._rows.get(s.id)
            if r is not None and isinstance(outcome, cli.Outcome):
                r["last"] = outcome
            if isinstance(outcome, cli.Outcome) and outcome.ok:
                self._answers[s.id] = (tr(TEST_OK, app=name, answer=outcome.answer[:400]), "muted")
            else:
                self._answers[s.id] = (_say(getattr(outcome, "message", "")) or tr(M.APP_FAILED, app=name), "danger")
            self.refresh()

        fut = self.manager.try_it(sid)
        token = self._token = self._token + 1
        self._pending[token] = answered
        relay = self.relay

        def finished(f) -> None:
            try:
                value = f.result()
            except Exception as exc:  # noqa: BLE001
                log.warning("trying a connection failed: %s", type(exc).__name__)
                value = None
            if shiboken6.isValid(relay):
                relay.done.emit(token, value)

        fut.add_done_callback(finished)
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
            self._messages[sid] = tr("Voxling could not keep the key in Credential Manager.")  # tr: why a connection failed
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
            self._messages[spec.id] = (_say(cli.missing_message(spec)) if spec.transport == "cli"
                                       else tr(programs.NOT_FOUND, program=spec.command[:80]))
            self.refresh()
            return
        row["program"] = found
        if spec.transport == "cli" and spec.curated:
            row["approve"].set_text(tr("Let Voxling use {app}?", app=tr(spec.name)), self._preset_text(found, spec))  # tr: the question before Voxling first runs an AI app on this PC such as Grok
        else:
            row["approve"].set_text(tr(programs.QUESTION), self._program_text(found, spec))
        row["approve"].setVisible(True)

    @staticmethod
    def _preset_text(found: "programs.Program", spec: ServerSpec) -> str:
        """The yes for a ready-made AI app, in plain words: what Voxling will do, its safe mode, which program."""
        main = cli_preset(spec.id)
        preset = main.program_for(found.path) if main is not None else None
        lines = [tr("Voxling runs it hidden when you ask it something, and reads you its answer. Your question goes "  # tr: before Voxling first runs an AI app on this PC
                    "to {app}'s own service, with your account there.", app=tr(spec.name))]
        if preset is not None and preset.mode:
            lines.append(tr(preset.mode))
        lines += [tr("Program: {path}", path=found.path), tr(programs.SIGNATURE_TEXT[programs.signature(found.path)]),
                  tr("The exact command is under Details.")]  # tr: before Voxling first runs an AI app; "Details" is a section of the card
        return "\n".join(lines)

    @staticmethod
    def _program_text(found: "programs.Program", spec: ServerSpec | None = None) -> str:
        args = found.args_line()
        lines = [tr("Program: {path}", path=found.path),  # tr: in the question before Voxling starts a program; {path} is the program's full path
                 tr("Arguments: {args}", args=args) if args else  # tr: in the question before Voxling starts a program; {args} are what it is started with
                 tr("No arguments")]  # tr: in the question before Voxling starts a program: it is started with nothing after its name
        if spec is not None and spec.transport == "cli":
            lines.append(tr("Your question goes in place of {q}, as one argument.", q=QUESTION))  # tr: in the question before Voxling starts a command-line app; keep {q}
            lines.append(tr("It runs in: {folder}", folder=cli.working_folder(spec)))  # tr: in the question before Voxling starts a command-line app; {folder} is a folder
        lines += [tr(programs.SIGNATURE_TEXT[programs.signature(found.path)]),
                  tr("It runs with your rights. Voxling asks again if the program or its arguments change.")]  # tr: in the question before Voxling starts a program for a server of the user's own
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
        after, row["after_yes"] = row.get("after_yes", ""), ""
        fut = self.manager.sign_in(sid)
        if after == "try":
            fut.add_done_callback(lambda _f, relay=self.relay, s=sid: shiboken6.isValid(relay) and
                                  relay.result.emit(f"try:{s}", ""))
        self._watch(sid, fut)
        self.refresh()

    def _hide_approval(self, sid: str) -> None:
        row = self._rows.get(sid)
        if row is not None:
            row["program"] = None
            row["after_yes"] = ""
            row["approve"].hide()

    def _on_disconnect(self, sid: str) -> None:
        self._messages.pop(sid, None)
        self._answers.pop(sid, None)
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

    def _remove_own(self, sid: str) -> None:
        cfg = self.manager.config
        self.manager.disconnect(sid, forget=True)
        cfg.own = [s for s in cfg.own if s.id != sid]
        cfg.enabled.pop(sid, None)
        cfg.approved.pop(sid, None)
        self._answers.pop(sid, None)
        self._persist()
        self.refresh()


# Messages from ``catalog.problem`` and the form, shown through tr: marked here for the extractor.
_FORM_MESSAGES = (
    N_("The id must be 2 to 24 lower-case letters, digits or underscores, starting with a letter."),
    N_("The kind must be http, stdio or cli."),
    N_("Sign-in must be oauth, token or none."),
    N_("The address must start with https://."),
    N_("Only servers on this PC may use http://; others need https://."),
    N_("The address must not contain a user name or password."),
    N_("A program to start is needed."),
    N_("The program and its arguments must be on one line."),
    N_("Put {question} once in the arguments, where the question goes."),  # tr: keep {question} as is
    N_("A command-line app has no sign-in here: it signs in on its own."),
    N_("The answer must be read as text or json."),
    N_("The answer's field must be a name such as result or response.text."),  # tr: keep "result" and "response.text"
    N_("The working folder must be a full path, such as C:\\Projects."),
    N_("The time limit must be between 1 and 600 seconds."),
    N_("The name is not usable."),
    N_("A name is needed."),
)
