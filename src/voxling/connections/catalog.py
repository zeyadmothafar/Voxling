"""The MCP servers Voxling offers: a curated allowlist, plus servers the user adds.

Curated servers are the apps' own, official servers, checked by Voxling's maintainers:
the vendor runs or publishes them, sign-in goes through the vendor's own page in the
user's browser, and they are listed in the vendor's documentation. Everyone sees them.

Servers of the user's own (any URL, or a program to start on this PC) are offered
only after the user turns on "Let me add my own servers" in Settings > Connections,
which shows a plain warning first (``policy.SERVER_WARNING``).
"""
from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlparse

from ..core.text import N_, fmt

ID_RE = re.compile(r"[a-z][a-z0-9_]{1,23}")
CURATED_ID_RE = re.compile(r"[a-z][a-z0-9_-]{1,23}")  # a ready-made entry's id may hold a hyphen (grok-build)
JSON_FIELD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_\-]*(\.[A-Za-z0-9_\-]+){0,7}")
QUESTION = "{question}"  # in a command-line app's arguments: where the question goes


@dataclass(frozen=True)
class ServerSpec:
    id: str  # short and stable: the middle of mcp.<id>.<tool>
    name: str  # the app's name, shown as is
    about: str = ""  # one plain line for the user (N_-marked for curated servers)
    transport: str = "http"  # http (streamable HTTP) | stdio (an MCP program on this PC) | cli (a command-line app)
    url: str = ""  # http: the server's address
    command: str = ""  # stdio, cli: the program
    args: tuple[str, ...] = ()  # cli: one of them holds {question}, replaced by the question as one argument
    auth: str = "oauth"  # oauth (sign in in the browser) | token (paste a personal access token) | none
    token_url: str = ""  # auth "token": where the user makes one
    docs: str = ""  # the vendor's page about its server
    curated: bool = True
    scopes: tuple[str, ...] = ()  # OAuth scopes to ask for (empty: what the server advertises)
    timeout_s: float = 45.0  # one tool call (cli: one question)
    cwd: str = ""  # cli: the working folder ("": an empty folder of Voxling's own)
    output: str = "text"  # cli: text | json (read ``json_field`` of what it prints)
    json_field: str = ""  # cli, output json: the field with the answer, a dotted path such as result.text

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        d["args"] = list(self.args)
        d["scopes"] = list(self.scopes)
        return d

    @staticmethod
    def from_json(raw: Any) -> "ServerSpec | None":
        """A user's own server from connections.json, or None when it does not check out."""
        if not isinstance(raw, dict):
            return None
        try:
            spec = ServerSpec(
                id=str(raw.get("id", "")), name=str(raw.get("name", ""))[:40] or str(raw.get("id", "")),
                about=str(raw.get("about", ""))[:200], transport=str(raw.get("transport", "http")),
                url=str(raw.get("url", "")), command=str(raw.get("command", "")),
                args=tuple(str(a) for a in raw.get("args", []) if isinstance(a, (str, int, float)))[:40],
                auth=str(raw.get("auth", "oauth")), token_url=str(raw.get("token_url", "")),
                docs=str(raw.get("docs", "")), curated=False,
                scopes=tuple(str(s) for s in raw.get("scopes", []) if isinstance(s, str))[:20],
                timeout_s=float(raw.get("timeout_s", 45.0) or 45.0),
                cwd=str(raw.get("cwd", "") or "")[:400], output=str(raw.get("output", "text") or "text"),
                json_field=str(raw.get("json_field", "") or "")[:80],
            )
        except (TypeError, ValueError):
            return None
        return spec if not problem(spec) else None


def problem(spec: ServerSpec) -> str:
    """Why a server definition cannot be used (English, for the log and the add form), or ""."""
    if not (CURATED_ID_RE if spec.curated else ID_RE).fullmatch(spec.id):
        return "The id must be 2 to 24 lower-case letters, digits or underscores, starting with a letter."
    if spec.transport not in ("http", "stdio", "cli"):
        return "The kind must be http, stdio or cli."
    if spec.auth not in ("oauth", "token", "none"):
        return "Sign-in must be oauth, token or none."
    if spec.transport == "http":
        u = urlparse(spec.url)
        if u.scheme not in ("https", "http") or not u.hostname:
            return "The address must start with https://."
        if u.scheme == "http" and u.hostname not in ("127.0.0.1", "localhost", "::1"):
            return "Only servers on this PC may use http://; others need https://."
        if u.username or u.password:
            return "The address must not contain a user name or password."
    else:
        if not spec.command.strip():
            return "A program to start is needed."
        if any(c in spec.command for c in "\0\r\n") or any(c in a for a in spec.args for c in "\0\r\n"):
            return "The program and its arguments must be on one line."
    if spec.transport == "cli":
        if sum(a.count(QUESTION) for a in spec.args) != 1:
            return "Put {question} once in the arguments, where the question goes."
        if spec.auth != "none":
            return "A command-line app has no sign-in here: it signs in on its own."
        if spec.output not in ("text", "json"):
            return "The answer must be read as text or json."
        if spec.json_field and not JSON_FIELD_RE.fullmatch(spec.json_field):
            return "The answer's field must be a name such as result or response.text."
        if spec.cwd and not os.path.isabs(os.path.expandvars(spec.cwd)):
            return "The working folder must be a full path, such as C:\\Projects."
    if not 1 <= spec.timeout_s <= 600:
        return "The time limit must be between 1 and 600 seconds."
    return ""


# The curated allowlist. Every entry is the vendor's own server, documented by the vendor, and lets
# a desktop app sign in without the vendor approving it first (open client registration and a
# loopback redirect). Checked 2026-12-17; see docs/connections.md for the sources.
CURATED: tuple[ServerSpec, ...] = (
    ServerSpec(
        "todoist", "Todoist",
        N_("Add, find and complete your Todoist tasks and projects."),  # tr: what the Todoist connection does
        url="https://ai.todoist.net/mcp",
        docs="https://github.com/Doist/todoist-ai",
    ),
    ServerSpec(
        "notion", "Notion",
        N_("Search, read and write your Notion pages and databases."),  # tr: what the Notion connection does
        url="https://mcp.notion.com/mcp",
        docs="https://developers.notion.com/docs/get-started-with-mcp",
    ),
    ServerSpec(
        "atlassian", N_("Jira and Confluence"),  # tr: two Atlassian products, the name of one connection; keep the product names
        N_("Search and create Jira issues and Confluence pages in your Atlassian site."),  # tr: what the Atlassian connection does
        url="https://mcp.atlassian.com/v2/mcp",
        docs="https://support.atlassian.com/security-and-access-policies/docs/understand-atlassian-rovo-mcp-server/",
    ),
    ServerSpec(
        "linear", "Linear",
        N_("Find, create and update Linear issues, projects and comments."),  # tr: what the Linear connection does
        url="https://mcp.linear.app/mcp",
        docs="https://linear.app/docs/mcp",
    ),
    ServerSpec(
        "github", "GitHub",
        N_("Read and manage GitHub issues, pull requests and repositories."),  # tr: what the GitHub connection does
        url="https://api.githubcopilot.com/mcp/",
        auth="token",  # GitHub has no open client registration: a personal access token instead
        token_url="https://github.com/settings/personal-access-tokens/new",
        docs="https://github.com/github/github-mcp-server",
    ),
)


def curated(server_id: str) -> ServerSpec | None:
    return next((s for s in CURATED if s.id == server_id), None)


@dataclass(frozen=True)
class CliPreset:
    """A ready-made command-line app: an AI assistant Voxling knows how to ask one question.

    The arguments come from each vendor's own documentation and ``--help`` (checked 2026-12-19; sources
    in docs/connections.md). Coding assistants can change files, so each runs in its read-only or
    "ask first" mode (which a run with no one to ask turns into "no"), in an empty folder of Voxling's
    own unless the user picks one."""

    id: str
    name: str
    about: str  # N_
    command: str  # the name Windows finds on PATH
    args: tuple[str, ...]
    install_url: str
    sign_in_hint: str  # N_: how to sign in, one plain sentence
    known_paths: tuple[str, ...] = ()  # where its installer puts it (%VARS% expanded), when it is not on PATH
    sign_in_files: tuple[str, ...] = ()  # any of these exists once signed in
    sign_in_env: tuple[str, ...] = ()  # or any of these environment variables is set
    output: str = "text"
    json_field: str = ""
    timeout_s: float = 180.0
    examples: tuple[str, ...] = ()  # N_: what the user can say
    mode: str = ""  # N_: the safe mode it runs in, in plain words
    login_args: tuple[str, ...] = ()  # its own sign-in command ("codex login"), run in a window the user sees
    status_args: tuple[str, ...] = ()  # a quick check run hidden: exit 0 (and no "not signed in") = signed in
    fallback_args: tuple[str, ...] = ()  # for an older version that does not know an option of ``args``
    droppable: tuple[str, ...] = ()  # or the options (each without a value) such a version may run without, one by one
    model_flag: str = ""  # the option that picks a model ("-m"), for one retry when the account can't use one
    models_files: tuple[str, ...] = ()  # where the app keeps the list of models the account may use
    desktop_name: str = ""  # its desktop app, which cannot answer Voxling on its own (shown by name)
    desktop_paths: tuple[str, ...] = ()  # where that desktop app is installed
    desktop_shortcuts: tuple[str, ...] = ()  # or its Start menu shortcut, under Programs
    also_on_path: tuple[str, ...] = ()  # other names of the same program on PATH (never the desktop app's launchers)
    # Other command-line tools that answer for the same app, tried in order after this one (each a CliPreset of
    # the same id and name: its own program, arguments, sign-in and safe mode). Used for an app that was renamed
    # (Grok Build, formerly Cursor): the tool found on this PC is the one that runs (``cli.resolved``).
    variants: tuple["CliPreset", ...] = ()
    formerly: str = ""  # N_: a small note under the name, for an app that was renamed ("formerly Cursor")
    also_called: tuple[str, ...] = ()  # other names the user may say for it ("Ask Cursor …"), for the model
    heard_as: tuple[str, ...] = ()  # and as speech is written down ("chat gpt", Arabic letters): did the user name it?

    def programs(self) -> tuple["CliPreset", ...]:
        """Every command-line tool that can answer for this app, in the order Voxling looks for them."""
        return (self, *self.variants)

    def program_for(self, command: str) -> "CliPreset":
        """The tool a program name or path stands for (cursor-agent.exe: Cursor's agent), else this one."""
        name = os.path.basename(str(command or "").strip().strip('"').replace("/", "\\").rstrip("\\")).lower()
        for ext in (".exe", ".cmd", ".bat"):
            name = name.removesuffix(ext)
        for program in self.programs():
            names = {program.command, *program.also_on_path}
            names |= {os.path.splitext(os.path.basename(p))[0].lower() for p in program.known_paths}
            if name in names:
                return program
        return self

    def spec(self, overrides: dict | None = None) -> ServerSpec:
        """This app as a connection, with the user's changes (program, arguments, folder, time limit)."""
        o = overrides if isinstance(overrides, dict) else {}
        args = o.get("args")
        own_args = isinstance(args, list) and bool(args) and all(isinstance(a, str) for a in args)
        output = str(o.get("output") or self.output)
        return ServerSpec(
            self.id, self.name, self.about, transport="cli", command=str(o.get("command") or self.command),
            args=tuple(args) if own_args else self.args, auth="none", docs=self.install_url, curated=True,
            timeout_s=_seconds(o.get("timeout_s"), self.timeout_s), cwd=str(o.get("cwd") or ""),
            output=output if output in ("text", "json") else self.output,
            json_field=str(o["json_field"]) if isinstance(o.get("json_field"), str) else self.json_field)


def _seconds(value: Any, default: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return v if 1 <= v <= 600 else default


# Grok Build, formerly Cursor: SpaceX (which merged with xAI) bought Cursor's maker Anysphere in 2026 and renamed the
# Cursor app Grok Build on 2026-11-30. The Start menu's "Grok Build" and "Cursor" both open one program, the desktop
# app, which cannot answer Voxling: only a command-line tool can. Two tools answer for it, and the one found runs:
# the Grok Build CLI (xAI's installer puts it in %GROK_HOME%\bin, else %USERPROFILE%\.grok\bin), then Cursor's
# agent CLI (cursor-agent, or agent, in %LOCALAPPDATA%\cursor-agent). The desktop app's own bin folder holds
# grok-build.cmd and cursor.cmd: editor launchers, never taken for the command-line tool (``cli.locate``).
_GROK_BUILD_ABOUT = N_("Ask Grok through the Grok Build app on this PC (formerly Cursor).")  # tr: what the Grok Build connection does; keep "Grok Build" and "Cursor"
_GROK_BUILD_DESKTOP = (r"%LOCALAPPDATA%\Programs\cursor\Cursor.exe", r"%ProgramFiles%\Cursor\Cursor.exe")
_GROK_BUILD_URL = "https://docs.grok.com/build/overview#install"  # the Grok Build CLI; Cursor's CLI pages redirect here

_CURSOR_AGENT = CliPreset(
    "grok-build", "Grok Build", _GROK_BUILD_ABOUT,
    "cursor-agent",
    # Cursor's headless CLI: print mode with one JSON result whose .result is the answer; "ask" mode only
    # reads, and without --force it changes no file. --trust: its own empty folder, no trust question.
    ("-p", "--output-format", "json", "--mode", "ask", "--trust", QUESTION),
    install_url=_GROK_BUILD_URL,
    sign_in_hint=N_("Press Sign in: a window opens where Cursor signs you in with your Cursor account."),  # tr: how to sign in to Cursor's command-line app; "Sign in" is a button
    known_paths=(r"%LOCALAPPDATA%\cursor-agent\cursor-agent.cmd", r"%LOCALAPPDATA%\cursor-agent\agent.cmd",
                 r"%USERPROFILE%\.local\bin\cursor-agent.exe"),
    output="json", json_field="result",
    mode=N_("Ask mode: it reads and answers, and changes nothing."),  # tr: the safe mode a command-line app runs in
    login_args=("login",), status_args=("status",),
    fallback_args=("-p", "--output-format", "json", "--mode", "ask", QUESTION),  # never without its reading mode
)

_GROK_BUILD = CliPreset(
    "grok-build", "Grok Build", _GROK_BUILD_ABOUT,
    "grok",
    # docs.grok.com/build/cli/headless-scripting and reference; the answer is .text of the JSON
    ("--no-auto-update", "-p", QUESTION, "--output-format", "json", "--permission-mode", "dontAsk",
     "--tools", "read_file,grep,list_dir"),
    install_url=_GROK_BUILD_URL,
    sign_in_hint=N_("Press Sign in: a window opens where Grok signs you in with your xAI account."),  # tr: how to sign in to Grok's command-line app; "Sign in" is a button
    known_paths=(r"%GROK_HOME%\bin\grok.exe", r"%USERPROFILE%\.grok\bin\grok.exe",
                 r"%GROK_HOME%\bin\grok-build.exe", r"%USERPROFILE%\.grok\bin\grok-build.exe",
                 r"%LOCALAPPDATA%\Programs\grok\grok.exe", r"%USERPROFILE%\.local\bin\grok.exe",
                 r"%APPDATA%\npm\grok.cmd"),
    sign_in_files=(r"%GROK_HOME%\auth.json", r"%USERPROFILE%\.grok\auth.json"),
    sign_in_env=("XAI_API_KEY",),
    output="json", json_field="text",
    examples=(N_("Ask Grok what's new in AI this week"),  # tr: an example of what the user can say
              N_("Ask Grok to explain this error in simple words")),  # tr: an example of what the user can say
    mode=N_("It can only read files, and only in its own folder."),  # tr: the safe mode a command-line app runs in
    login_args=("login",),
    desktop_name="Grok Build", desktop_paths=_GROK_BUILD_DESKTOP,
    desktop_shortcuts=(r"Grok Build\Grok Build.lnk", "Grok Build.lnk", "Cursor.lnk", r"Cursor\Cursor.lnk"),
    also_on_path=("grok-build",),
    variants=(_CURSOR_AGENT,),
    formerly=N_("formerly Cursor"),  # tr: a small note under the name Grok Build: the app was called Cursor before; keep "Cursor"
    also_called=("Grok", "Cursor"),
    heard_as=("xAI", "جروك", "غروك", "قروك", "كيرسر", "كورسر", "كرسر"),
)

# Ready-made entries that were merged or renamed: their old id -> the entry that took their place. The user's
# switch, yes and changes move over once (``store.load_config``); the old skill names keep working.
RENAMED: dict[str, str] = {"grok": "grok-build", "cursor": "grok-build"}

CLI_PRESETS: tuple[CliPreset, ...] = (
    CliPreset(
        "codex", N_("ChatGPT (Codex)"),  # tr: name of the connection to OpenAI's Codex command-line app; keep "ChatGPT" and "Codex"
        N_("Ask ChatGPT through OpenAI's Codex app on this PC."),  # tr: what the ChatGPT (Codex) connection does
        "codex",
        # codex exec --help (0.160): the final answer alone on stdout. --ignore-user-config leaves out the
        # user's own config.toml (its model, which a ChatGPT sign-in may not allow, and its MCP servers);
        # the sign-in still comes from CODEX_HOME. The --disable flags keep plugins, apps and hooks out.
        ("exec", "--ignore-user-config", "--ignore-rules", "--disable", "plugins", "--disable", "remote_plugin",
         "--disable", "apps", "--disable", "hooks", "--sandbox", "read-only", "--skip-git-repo-check",
         "--ephemeral", "--color", "never", "--", QUESTION),
        install_url="https://github.com/openai/codex",
        sign_in_hint=N_("Press Sign in: a window opens where Codex signs you in with your ChatGPT account."),  # tr: how to sign in to the Codex command-line app; "Sign in" is a button
        known_paths=(r"%APPDATA%\npm\codex.cmd", r"%LOCALAPPDATA%\pnpm\codex.cmd", r"%USERPROFILE%\.bun\bin\codex.exe",
                     r"%LOCALAPPDATA%\Programs\OpenAI\Codex\bin\codex.exe", r"%USERPROFILE%\.codex\bin\codex.exe"),
        sign_in_files=(r"%CODEX_HOME%\auth.json", r"%USERPROFILE%\.codex\auth.json"),
        sign_in_env=("CODEX_API_KEY",),
        examples=(N_("Ask ChatGPT for three names for my bakery"),  # tr: an example of what the user can say
                  N_("Ask ChatGPT to check this sentence for mistakes")),  # tr: an example of what the user can say
        mode=N_("Read-only: it cannot change your files."),  # tr: the safe mode a command-line app runs in
        login_args=("login",), status_args=("login", "status"),
        fallback_args=("exec", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "--color", "never",
                       "--", QUESTION),
        heard_as=("ChatGPT", "Chat GPT", "Chat G P T", "GPT", "Codex", "OpenAI", "شات جي بي تي", "تشات جي بي تي",
                  "جي بي تي", "كودكس", "كوديكس"),
        model_flag="-m", models_files=(r"%CODEX_HOME%\models_cache.json", r"%USERPROFILE%\.codex\models_cache.json"),
    ),
    CliPreset(
        "claude", "Claude",
        N_("Ask Claude through Anthropic's Claude Code app on this PC."),  # tr: what the Claude connection does; keep "Claude Code"
        "claude",
        # claude --help (2.1): print mode, one JSON result whose .result is the answer. --safe-mode leaves out
        # the user's CLAUDE.md, plugins, hooks and MCP servers; only the reading tools, and "dontAsk" says no
        # to anything else.
        ("-p", "--output-format", "json", "--safe-mode", "--tools=Read,Grep,Glob", "--permission-mode", "dontAsk",
         "--no-session-persistence", "--strict-mcp-config", "--", QUESTION),
        install_url="https://docs.claude.com/en/docs/claude-code/setup",
        sign_in_hint=N_("Press Sign in: a window opens where Claude Code signs you in with your Claude account."),  # tr: how to sign in to Claude's command-line app; "Sign in" is a button
        known_paths=(r"%APPDATA%\npm\claude.cmd", r"%USERPROFILE%\.local\bin\claude.exe",
                     r"%USERPROFILE%\.claude\local\claude.cmd"),
        output="json", json_field="result",
        examples=(N_("Ask Claude to explain this letter in simple words"),),  # tr: an example of what the user can say
        mode=N_("It can only read files, and only in its own folder."),  # tr: the safe mode a command-line app runs in
        login_args=("auth", "login"), status_args=("auth", "status"),
        # An older version runs without what it does not know, never without its list of reading tools or "dontAsk".
        droppable=("--safe-mode", "--no-session-persistence", "--strict-mcp-config"),
        heard_as=("Claude Code", "Anthropic", "كلود", "كلاود"),
    ),
    CliPreset(
        "antigravity", "Antigravity",
        N_("Have Google Antigravity's agent answer a question or plan a task, from its app on this PC."),  # tr: what the Antigravity connection does
        "agy",
        # agy --help (1.6.1): print mode; with no one to approve, edits and commands are refused. Slash commands
        # stay off (a question starting with "/" would run one). The answer is .response of the JSON.
        ("-p", QUESTION, "--sandbox", "--disable-slash-commands", "--output-format", "json"),
        install_url="https://antigravity.google/docs/getting-started?tab=cli",
        sign_in_hint=N_("Press Sign in: a window opens where Antigravity signs you in with your Google account."),  # tr: how to sign in to Antigravity's command-line app; "Sign in" is a button
        known_paths=(r"%LOCALAPPDATA%\agy\bin\agy.exe",),
        output="json", json_field="response",
        examples=(N_("Have Antigravity plan a website for my shop"),  # tr: an example of what the user can say
                  N_("Ask Antigravity how to speed up my laptop")),  # tr: an example of what the user can say
        mode=N_("It asks before any change, and with no one to answer, it changes nothing."),  # tr: the safe mode a command-line app runs in
        login_args=("login",), status_args=("login", "--status"),
        heard_as=("Anti gravity", "أنتيجرافيتي", "انتيجرافيتي", "أنتي جرافيتي", "انتي جرافيتي"),
    ),
    _GROK_BUILD,
)


def cli_preset(server_id: str) -> CliPreset | None:
    return next((p for p in CLI_PRESETS if p.id == server_id), None)


# What the user can say to use each online app (shown on the Connections page)
EXAMPLES: dict[str, tuple[str, ...]] = {
    "todoist": (N_("Add buy milk to my Todoist for tomorrow"),),  # tr: an example of what the user can say
    "notion": (N_("Find my Notion page about the trip"),),  # tr: an example of what the user can say
    "atlassian": (N_("Show my open Jira issues"),),  # tr: an example of what the user can say
    "linear": (N_("What Linear issues are assigned to me?"),),  # tr: an example of what the user can say
    "github": (N_("List my open GitHub pull requests"),),  # tr: an example of what the user can say
}


def examples(spec: ServerSpec) -> tuple[str, ...]:
    """What the user can say to use this connection (N_-marked for ready-made ones)."""
    preset = cli_preset(spec.id) if spec.curated and spec.transport == "cli" else None
    if preset is not None:
        return preset.examples
    if spec.curated:
        return EXAMPLES.get(spec.id, ())
    if spec.transport == "cli":
        return (fmt(N_("Ask {app} …"), app=spec.name),)  # tr: an example of what the user can say; {app} is a name the user gave
    return (fmt(N_("Use {app} to …"), app=spec.name),)  # tr: an example of what the user can say; {app} is a name the user gave


@dataclass
class Catalog:
    """Every server the user can see: the curated ones, then their own (when allowed)."""

    own: list[ServerSpec] = field(default_factory=list)
    allow_own: bool = False
    apps: dict[str, dict] = field(default_factory=dict)  # ready-made command-line apps: the user's changes

    def all(self) -> list[ServerSpec]:
        out = list(CURATED) + [p.spec(self.apps.get(p.id)) for p in CLI_PRESETS]
        if self.allow_own:
            taken = {s.id for s in out} | set(RENAMED)  # an old id stays the ready-made entry's: never someone else's
            out += [s for s in self.own if s.id not in taken]
        return out

    def get(self, server_id: str) -> ServerSpec | None:
        return next((s for s in self.all() if s.id == server_id), None)
