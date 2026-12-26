"""Starts, watches and stops MCP connections, on a thread of its own.

Every server runs as one long task on the manager's own asyncio loop (its own
thread), so a slow or broken server never blocks a conversation, the planner or
the settings window, whichever loop they run on. Callers on any thread or loop
use ``call`` (async) or the plain methods (``connect``, ``disconnect``, ...).

For each switched-on server the task:

1. opens the transport (streamable HTTP, or a program on this PC over stdio: only one the
   user approved as it is now, found and started by its full path; see ``programs``),
   signing in with what Credential Manager holds and never opening a browser on
   its own: a server that refuses the sign-in it was given (401/403, a failed
   token refresh, a rejected key) shows ``REAUTH``: "Sign in again" for apps
   signed in in the browser, "Replace key" for apps with an access key, and a
   call to it says to reconnect the app in Settings;
2. initialises the session and lists its tools (each with a time limit);
3. stays connected, pinging it now and then; when the connection drops it
   reconnects with growing pauses (1 s, 2 s, 4 s ... 60 s). After ``MAX_FAILURES``
   tries in a row it shows ``ERROR`` and why, keeps the tools it knew, and goes on
   trying now and then (``SLOW_RETRY_S`` ... ``SLOW_RETRY_MAX_S``), so an app comes
   back by itself after the PC was offline; a call to it tries at once.

Connecting happens once per server at a time: concurrent first calls, and a
``connect`` while another is still under way, share the one in progress, so a
server never gets two sessions (``_connect_shared``). A call to a switched-on
server that is not connected (never started, or shows ``ERROR``) starts that one
connect and waits for it (``reach`` when its tools were never listed).

Every tool a server lists is kept, however many (``known_tools``); which of them
are named to the model is decided in ``skills``.

Tool calls have their own time limit. A call whose connection drops is not sent
again (it may have reached the app already); the model hears that it failed.
Each call writes one log line: the server, the tool, how long, ok or why not.
Never the arguments or the result.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import logging
import re
import sys
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from ..core import private
from ..core.redact import scrub
from ..core.text import N_, fmt
from . import cli, programs
from .catalog import ServerSpec
from .policy import ToolFacts
from .skills import NOT_CONNECTED, RECONNECT, ConnectionProblem
from .store import ConnectionsConfig, Vault, load_config, save_config

log = logging.getLogger("voxling.connections")

CONNECT_TIMEOUT_S = 30.0  # opening the transport and initialising
LIST_TIMEOUT_S = 20.0
PING_EVERY_S = 60.0
PING_TIMEOUT_S = 10.0
CALL_WAIT_FOR_RECONNECT_S = 8.0  # a call to a reconnecting server waits this long for it
MAX_FAILURES = 6
BACKOFF_MAX_S = 60.0
SLOW_RETRY_S = 60.0  # after MAX_FAILURES: the first pause of the slow tries, doubled up to ...
SLOW_RETRY_MAX_S = 300.0
PRIVATE_CHECK_S = 1.0  # how often an app that waits for "On this PC only" to end looks whether it did
SIGN_IN_TIMEOUT_S = 300.0  # the user has five minutes to finish signing in in the browser
STOP_WAIT_S = 5.0

# What the Connections page shows. Messages are plain sentences (N_ / fmt) the page translates.
OFF, SIGNED_OUT, CONNECTING, CONNECTED, RECONNECTING, ERROR, SIGNING_IN, REAUTH, APPROVE = (
    "off", "signed_out", "connecting", "connected", "reconnecting", "error", "signing_in", "reauth", "approve")
# Command-line apps (``cli``): set up and ready to ask, installed but not signed in, not on this PC, a question
# under way (Try it)
READY, NEEDS_SIGN_IN, MISSING, ASKING = "ready", "needs_sign_in", "missing", "asking"
BUSY = (CONNECTING, RECONNECTING, SIGNING_IN, ASKING)
TEST_QUESTION = "Reply with one short sentence saying that you are ready. Do not use any tools."
FOUND_TTL_S = 15.0  # a command-line app's place on this PC is looked up again after this long
SIGNED_TTL_S = 600.0  # its own sign-in check is asked again after this long (or after a sign-in window)
MAX_LIST_PAGES = 500  # pages of tools/list followed (a server that never ends its list is cut here)
MAX_TOOLS = 5_000  # tools kept of one server

NO_SDK = N_("Connections need an extra part of Voxling that is not installed.")  # tr: shown on the Connections page when the MCP package is missing
SIGN_IN_AGAIN = N_("Sign in again to keep using this connection.")  # tr: a connection's sign-in expired
KEY_REFUSED = N_("{app} did not accept the access key. Replace it to keep using this connection.")  # tr: a connection's access key (token) was refused; {app} is an app such as GitHub
GAVE_UP = N_("Voxling could not reach this app after several tries.")  # tr: a connection kept failing
CALL_TIMEOUT = N_("{app} took too long to answer, so Voxling stopped waiting.")  # tr: why a step did not work; {app} is an app such as Notion
CALL_DROPPED = N_("The connection to {app} dropped during this step. It may or may not have been done; check in {app}.")  # tr: why a step did not work; {app} is an app such as Notion
APP_FAILED = N_("{app} could not be reached.")  # tr: why a connection failed; {app} is an app such as Notion


class NeedsSignIn(Exception):
    """The server wants a (new) sign-in, and this connection may not open a browser."""


@dataclass
class Status:
    state: str = OFF
    message: str = ""  # a plain sentence (N_/fmt), empty when all is well
    tools: int = 0
    since: float = 0.0


@dataclass
class _Server:
    spec: ServerSpec
    status: Status = field(default_factory=Status)
    tools: list[ToolFacts] = field(default_factory=list)
    session: Any = None
    task: asyncio.Task | None = None
    stop: asyncio.Event | None = None
    dropped: asyncio.Event | None = None
    ready: asyncio.Event | None = None
    failures: int = 0
    refused: bool = False  # the app refused the sign-in during a call: the task stops as REAUTH


Opener = Callable[[ServerSpec, Any, bool], Any]  # (spec, vault, interactive) -> async context manager -> session


def _kept_here(spec: ServerSpec) -> bool:
    """A private conversation is kept on this PC, and the app is not a server on this PC: it is neither pinged nor
    connected until that ends. A program Voxling starts for an app counts as online: it talks to the app's service."""
    return private.local_only() and not (spec.url and private.on_this_pc(spec.url))


class ConnectionManager:
    """``secrets``: Voxling's SecretStore. ``opener`` (tests) replaces the SDK: given a spec, its vault
    and whether a browser may open, it returns an async context manager yielding an initialised
    session with ``list_tools()``, ``call_tool(name, args)`` and ``send_ping()``."""

    def __init__(self, secrets: Any, config: ConnectionsConfig | None = None, *,
                 opener: Opener | None = None, save: Callable[[ConnectionsConfig], None] | None = save_config,
                 translate: Callable[[str], str] | None = None) -> None:
        self.secrets = secrets
        self.config = config if config is not None else load_config()
        self._opener = opener
        self._save = save
        self.translate = translate or (lambda s: s)
        self._servers: dict[str, _Server] = {}
        self._listeners: list[Callable[[], None]] = []
        self._lock = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._started = threading.Event()
        self._inflight: dict[str, asyncio.Task] = {}  # server id -> the connect under way (manager's loop only)
        self._generation: dict[str, int] = {}  # server id -> bumped by every disconnect
        self._found: dict[str, tuple[ServerSpec, float, cli.Found]] = {}  # command-line apps found lately
        self._signed: dict[str, tuple[float, bool | None]] = {}  # their own sign-in check, when it ran
        self._checking: set[str] = set()  # sign-in checks under way
        self.named: dict[str, float] = {}  # command-line app -> when the user last asked for it by name
        if self.config.migrated:  # an entry of the user's own was a command-line app: keep what it became
            self.config.migrated = False
            self._persist()

    # ------------------------------------------------------------------ the thread

    def start(self) -> None:
        """Start the manager's loop and connect every switched-on server. Safe to call twice."""
        with self._lock:
            if self._thread is not None:
                return
            self._thread = threading.Thread(target=self._run_loop, name="voxling-connections", daemon=True)
            self._thread.start()
        self._started.wait(5)
        for spec in self.config.catalog().all():
            if self.config.is_on(spec.id):
                self._submit(self._ensure(spec.id))

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        self._started.set()
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop) if sys.platform == "darwin" else ()
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.wait(pending, timeout=0.5))
            with contextlib.suppress(Exception):
                loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

    def shutdown(self) -> None:
        """Disconnect everything (stopping any programs started) and end the thread."""
        loop = self._loop
        if loop is None or not loop.is_running():
            return
        fut = asyncio.run_coroutine_threadsafe(self._stop_all(), loop)
        with contextlib.suppress(Exception):
            fut.result(STOP_WAIT_S + 1)
        loop.call_soon_threadsafe(loop.stop)
        if self._thread is not None:
            self._thread.join(STOP_WAIT_S)
        self._thread = None
        self._loop = None

    async def _stop_all(self) -> None:
        if sys.platform == "darwin":
            await self._stop_all_mac()
            return
        tasks = []
        for srv in list(self._servers.values()):
            if srv.stop is not None:
                srv.stop.set()
            if srv.task is not None:
                tasks.append(srv.task)
        if tasks:
            _done, pending = await asyncio.wait(tasks, timeout=STOP_WAIT_S)
            for t in pending:
                t.cancel()

    async def _stop_all_mac(self) -> None:
        """The Mac window closes while a browser sign-in may still wait: end that too, without the wait."""
        sessions = set()
        connecting = set(self._inflight.values())
        for sid, srv in list(self._servers.items()):
            self._generation[sid] = self._generation.get(sid, 0) + 1
            if srv.stop is not None:
                srv.stop.set()
            if srv.task is not None and not srv.task.done():
                sessions.add(srv.task)
                if srv.session is None:  # a handshake may be waiting for browser sign-in
                    srv.task.cancel()
        pending = sessions | connecting
        if pending:
            _, pending = await asyncio.wait(pending, timeout=STOP_WAIT_S)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.wait(pending, timeout=0.5)

    def _submit(self, coro) -> concurrent.futures.Future:
        if self._loop is None:
            self.start()
        assert self._loop is not None
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    # ------------------------------------------------------------------ listeners

    def on_change(self, listener: Callable[[], None]) -> None:
        """``listener()`` runs (on the manager's thread) whenever a status changes."""
        with self._lock:
            self._listeners.append(listener)

    def off_change(self, listener: Callable[[], None]) -> None:
        with self._lock:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

    def _changed(self) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for fn in listeners:
            try:
                fn()
            except Exception:  # noqa: BLE001
                log.debug("a connections listener failed", exc_info=True)

    def _set(self, srv: _Server, state: str, message: str = "") -> None:
        srv.status = Status(state, message, len(srv.tools) if state in (CONNECTED, RECONNECTING) else 0,
                            time.time())
        self._changed()

    # ------------------------------------------------------------------ what the UI and skills read

    def specs(self) -> list[ServerSpec]:
        return self.config.catalog().all()

    def spec(self, server_id: str) -> ServerSpec | None:
        return self.config.catalog().get(server_id)

    def status(self, server_id: str) -> Status:
        srv = self._servers.get(server_id)
        if srv is not None:
            return srv.status
        spec = self.spec(server_id)
        if spec is None or not self.config.is_on(server_id) or self.signed_in(server_id):
            return Status(OFF)
        return Status(SIGNED_OUT)

    def signed_in(self, server_id: str) -> bool:
        spec = self.spec(server_id)
        return spec is not None and Vault(self.secrets, server_id).signed_in(spec.auth)

    def connected_tools(self) -> list[ToolFacts]:
        """Tools of servers that are connected (or reconnecting after a drop) and switched on."""
        out: list[ToolFacts] = []
        for sid, srv in list(self._servers.items()):
            if srv.status.state in (CONNECTED, RECONNECTING) and self.config.is_on(sid):
                out.extend(srv.tools)
        return out

    def known_tools(self) -> list[ToolFacts]:
        """Every discovered tool of switched-on servers that are connected, reconnecting, not reachable
        now (a call to one tries to connect at once), or whose sign-in was refused (calls to those say
        to reconnect the app in Settings)."""
        out: list[ToolFacts] = []
        for sid, srv in list(self._servers.items()):
            if srv.status.state in (CONNECTED, RECONNECTING, ERROR, REAUTH) and self.config.is_on(sid):
                out.extend(srv.tools)
        return out

    def needs_reconnect(self) -> list[ServerSpec]:
        """Switched-on servers whose sign-in was refused: the user must sign in again or replace the key."""
        return [srv.spec for sid, srv in list(self._servers.items())
                if srv.status.state == REAUTH and self.config.is_on(sid)]

    def time_limit(self, server_id: str) -> float:
        spec = self.spec(server_id)
        return spec.timeout_s if spec is not None else 45.0

    # ------------------------------------------------------------------ programs on this PC

    def program(self, server_id: str) -> "programs.Program | None":
        """What a server that runs on this PC would start (full path and arguments; for a command-line app,
        its argument template), or None (not such a server, or the program cannot be found)."""
        spec = self.spec(server_id)
        if spec is None or spec.transport not in ("stdio", "cli"):
            return None
        if spec.transport == "cli":
            return cli.program(spec)
        return programs.resolve(spec.command, spec.args)

    def needs_approval(self, server_id: str) -> bool:
        """A server that runs a program on this PC, which the user has not said yes to as it is now."""
        spec = self.spec(server_id)
        if spec is None or spec.transport not in ("stdio", "cli"):
            return False
        found = self.program(server_id)
        return found is None or self.config.approved.get(server_id) != found.key

    def approve(self, server_id: str, program: "programs.Program | None" = None) -> "programs.Program | None":
        """The user's yes to starting ``program`` (what ``program(server_id)`` showed them) for this server:
        remembered for that exact path and those arguments. None, and nothing remembered, when the program
        cannot be found or is no longer what the server would start."""
        found = self.program(server_id)
        if found is None or (program is not None and program.key != found.key):
            return None
        self.config.approved[server_id] = found.key
        self._persist()
        log.info("mcp %s: the user approved its program", server_id)
        if self._loop is not None:
            self.check_sign_in(server_id, force=True)  # a command-line app: is it signed in?
        return found

    # ------------------------------------------------------------------ switching

    def set_enabled(self, server_id: str, on: bool) -> None:
        """The switch on the Connections page: remembered, and connects or disconnects now."""
        if self.spec(server_id) is None:
            return
        self.config.enabled[server_id] = bool(on)
        self._persist()
        if on:
            self.connect(server_id)
        else:
            self.disconnect(server_id)

    def _persist(self) -> None:
        if self._save is not None:
            try:
                self._save(self.config)
            except OSError:
                log.warning("saving the connections switches failed")

    def connect(self, server_id: str) -> concurrent.futures.Future:
        """(Re)start a server's connection with what is stored. Never opens a browser. While a
        connect is under way, this one shares it rather than opening a second session."""
        return self._submit(self._connect_shared(server_id))

    def disconnect(self, server_id: str, *, forget: bool = False) -> concurrent.futures.Future:
        """Stop the connection; with ``forget`` also remove its sign-in from Credential Manager."""
        return self._submit(self._disconnect(server_id, forget))

    def sign_in(self, server_id: str) -> concurrent.futures.Future:
        """"Connect" on the Connections page: open the app's sign-in in the browser when needed,
        then connect. The future's result is "" on success or a plain sentence on failure."""
        self.config.enabled[server_id] = True
        self._persist()
        return self._submit(self._connect_shared(server_id, interactive=True))

    def set_token(self, server_id: str, token: str) -> concurrent.futures.Future:
        """A personal access token for a server whose sign-in is a token (stored, then connect)."""
        Vault(self.secrets, server_id).set("token", token.strip())
        self.config.enabled[server_id] = True
        self._persist()
        return self._submit(self._connect_shared(server_id, fresh=True))  # with the new key, after any connect under way

    async def _connect_shared(self, server_id: str, *, interactive: bool = False, fresh: bool = False) -> str:
        """Start a server's connection once: a call while one is under way shares it. ``fresh`` (a new
        key) and ``interactive`` (the user pressed Connect, a browser may open) wait for the one under
        way and then start their own, since it may have used what was stored before."""
        while True:
            task = self._inflight.get(server_id)
            if task is None or task.done():
                break
            if not (fresh or interactive):
                return await asyncio.shield(task)
            await asyncio.wait({task})
        task = asyncio.ensure_future(self._restart(server_id, interactive=interactive,
                                                   same_sign_in=not (fresh or interactive)))
        self._inflight[server_id] = task

        def done(t: asyncio.Task, sid: str = server_id) -> None:
            if self._inflight.get(sid) is t:
                self._inflight.pop(sid, None)

        task.add_done_callback(done)
        return await asyncio.shield(task)

    async def _ensure(self, server_id: str) -> str:
        """Connect a server unless it is connected or connecting already (then: share that)."""
        task = self._inflight.get(server_id)
        if task is not None and not task.done():
            return await asyncio.shield(task)
        srv = self._servers.get(server_id)
        if srv is not None and srv.task is not None and not srv.task.done() and \
                srv.status.state in (CONNECTED, *BUSY):
            return ""
        return await self._connect_shared(server_id)

    async def _disconnect(self, server_id: str, forget: bool) -> None:
        self._generation[server_id] = self._generation.get(server_id, 0) + 1  # a connect under way stands down
        srv = self._servers.pop(server_id, None)
        if srv is not None:
            if srv.stop is not None:
                srv.stop.set()
            if srv.task is not None and not srv.task.done():
                _done, pending = await asyncio.wait({srv.task}, timeout=STOP_WAIT_S)
                for t in pending:
                    t.cancel()
        if forget:
            Vault(self.secrets, server_id).forget()
            self.config.enabled[server_id] = False
            self._persist()
        log.info("mcp %s: disconnected%s", server_id, " and signed out" if forget else "")
        self._changed()

    async def _restart(self, server_id: str, *, interactive: bool, same_sign_in: bool = True) -> str:
        spec = self.spec(server_id)
        if spec is None:
            return N_("This connection is not available.")  # tr: a connection that no longer exists
        if spec.transport == "cli":
            return self._check_cli(spec)
        if not self._have_sdk():
            srv = self._servers.setdefault(server_id, _Server(spec))
            self._set(srv, ERROR, NO_SDK)
            return NO_SDK
        generation = self._generation.get(server_id, 0)
        old = self._servers.pop(server_id, None)
        known = list(old.tools) if old is not None else []  # before its task ends and drops them
        if old is not None:
            if old.stop is not None:
                old.stop.set()
            if old.task is not None and not old.task.done():
                await asyncio.wait({old.task}, timeout=STOP_WAIT_S)
        if self._generation.get(server_id, 0) != generation:
            return ""  # disconnected meanwhile
        srv = _Server(spec)
        srv.stop, srv.dropped, srv.ready = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self._servers[server_id] = srv
        if spec.transport == "stdio":
            # A program on this PC starts only as the user approved it: found, and the exact path and
            # arguments they said yes to. It is started by that full path, never by the bare command.
            found = programs.resolve(spec.command, spec.args)
            if found is None:
                message = fmt(programs.NOT_FOUND, program=spec.command[:80])
                self._set(srv, ERROR, message)
                log.warning("mcp %s: its program was not found; not started", server_id)
                return message
            if self.config.approved.get(server_id) != found.key:
                self._set(srv, APPROVE, programs.NEEDS_YES)
                log.info("mcp %s: its program is not approved as it is now; not started", server_id)
                return programs.NEEDS_YES
            srv.spec = spec = replace(spec, command=found.path, args=found.args)
        if old is not None and old.spec == spec and same_sign_in:  # (a new sign-in may be another account's)
            srv.tools = known  # the same server: what it can do stays known while it cannot be reached
        if not interactive and not Vault(self.secrets, server_id).signed_in(spec.auth):
            self._set(srv, SIGNED_OUT)
            return ""
        first: asyncio.Future = asyncio.get_running_loop().create_future()
        srv.task = asyncio.ensure_future(self._serve(srv, interactive, first))
        try:
            limit = (SIGN_IN_TIMEOUT_S if interactive else 0) + CONNECT_TIMEOUT_S + LIST_TIMEOUT_S + 5
            return await asyncio.wait_for(asyncio.shield(first), limit)
        except asyncio.TimeoutError:
            return srv.status.message or fmt(APP_FAILED, app=spec.name)

    # ------------------------------------------------------------------ command-line apps

    def cli_apps(self) -> list[ServerSpec]:
        """Command-line apps that are switched on (their ``ask`` skills are offered)."""
        return [s for s in self.specs() if s.transport == "cli" and self.config.is_on(s.id)]

    def found(self, server_id: str) -> "cli.Found":
        """Where a command-line app is on this PC, and whether it seems signed in. Looked up again after
        ``FOUND_TTL_S`` or a ``rescan``: the page refreshes often, and finding a program walks PATH."""
        spec = self.spec(server_id)
        if spec is None or spec.transport != "cli":
            return cli.Found(cli.MISSING)
        now = time.monotonic()
        with self._lock:
            hit = self._found.get(server_id)
            if hit is not None and hit[0] == spec and now - hit[1] < FOUND_TTL_S:
                return hit[2]
        found = cli.detect(spec)
        with self._lock:
            self._found[server_id] = (spec, now, found)
        return found

    def rescan(self) -> None:
        """Look for every command-line app again (the Connections page opened, or a sign-in window closed),
        and ask the approved ones whether they are signed in."""
        with self._lock:
            self._found.clear()
            self._signed.clear()

    def sign_in_known(self, server_id: str) -> "bool | None":
        """What the app's own check said about its sign-in, while still fresh: True, False or None."""
        with self._lock:
            hit = self._signed.get(server_id)
        return hit[1] if hit is not None and time.monotonic() - hit[0] < SIGNED_TTL_S else None

    def check_sign_in(self, server_id: str, *, force: bool = False) -> concurrent.futures.Future | None:
        """Ask an approved command-line app whether it is signed in (its own quick check, hidden), unless that
        was asked lately or is under way. Afterwards the app is READY or NEEDS_SIGN_IN. None: nothing to do."""
        spec = self.spec(server_id)
        preset = cli.resolved(spec)[1] if spec is not None and spec.curated and spec.transport == "cli" else None
        if spec is None or spec.transport != "cli" or preset is None or not preset.status_args:
            return None
        if self.needs_approval(server_id):  # nothing runs before the user's yes
            return None
        with self._lock:
            hit = self._signed.get(server_id)
            if server_id in self._checking or (not force and hit is not None
                                               and time.monotonic() - hit[0] < SIGNED_TTL_S):
                return None
            self._checking.add(server_id)

        async def go() -> "bool | None":
            try:
                state = await asyncio.to_thread(cli.sign_in_state, spec)
            finally:
                with self._lock:
                    self._checking.discard(server_id)
            with self._lock:
                self._signed[server_id] = (time.monotonic(), state)
            log.info("cli %s: its own check says signed in: %s", server_id, state)
            srv = self._cli_srv(spec)
            if srv.status.state == ASKING:
                return state
            if state is False:
                self._set(srv, NEEDS_SIGN_IN, fmt(cli.NEEDS_SIGN_IN, app=spec.name, how=cli.sign_in_how(spec)))
            elif state is True and srv.status.state in (NEEDS_SIGN_IN, SIGNING_IN, OFF, APPROVE):
                self._set(srv, READY)
            else:
                self._changed()
            return state

        return self._submit(go())

    def open_sign_in(self, server_id: str) -> bool:
        """"Sign in" on the Connections page: the app's own sign-in in a window the user sees. When that
        window closes, Voxling asks the app again whether it is signed in. False: no window could open."""
        spec = self.spec(server_id)
        if spec is None or spec.transport != "cli":
            return False
        proc = cli.open_sign_in(spec)
        if proc is None:
            return False
        log.info("cli %s: the sign-in window opened", server_id)
        srv = self._cli_srv(spec)
        self._set(srv, SIGNING_IN)

        def watch() -> None:
            try:
                proc.wait()
            except Exception:  # noqa: BLE001
                pass
            with self._lock:
                self._found.pop(server_id, None)
            if srv.status.state == SIGNING_IN:
                self._set(srv, OFF)
            if self._loop is not None:
                self.check_sign_in(server_id, force=True)

        threading.Thread(target=watch, name=f"voxling-sign-in-{server_id}", daemon=True).start()
        return True

    def _cli_srv(self, spec: ServerSpec) -> _Server:
        srv = self._servers.get(spec.id)
        if srv is None or srv.spec != spec:
            srv = self._servers[spec.id] = _Server(spec, status=srv.status if srv is not None else Status())
        return srv

    def _check_cli(self, spec: ServerSpec) -> str:
        """A command-line app switched on: is it there, approved as it is now, and signed in? Starts nothing."""
        srv = self._cli_srv(spec)
        found = cli.detect(spec)
        program = cli.program(spec)
        if program is None:
            message = cli.missing_message(spec)
            self._set(srv, MISSING, message)
            return message
        if self.config.approved.get(spec.id) != program.key:
            self._set(srv, APPROVE, programs.NEEDS_YES)
            return programs.NEEDS_YES
        known = self.sign_in_known(spec.id)
        if known is None and srv.status.state == READY:  # it answered before: its own sign-in works, whatever the files say
            return ""
        if known is True:
            self._set(srv, READY)
            return ""
        if known is False or found.state == cli.SIGN_IN:
            message = fmt(cli.NEEDS_SIGN_IN, app=spec.name, how=cli.sign_in_how(spec))
            self._set(srv, NEEDS_SIGN_IN, message)
            return message
        self._set(srv, READY)
        return ""

    def _after_ask(self, spec: ServerSpec, outcome: "cli.Outcome") -> None:
        srv = self._cli_srv(spec)
        if outcome.ok or outcome.code in ("sign_in", "model", "limit"):  # it reached its service: signed in or not
            with self._lock:
                self._signed[spec.id] = (time.monotonic(), outcome.code != "sign_in")
        state = {"": READY, "missing": MISSING, "approve": APPROVE, "sign_in": NEEDS_SIGN_IN}.get(
            outcome.code, srv.status.state if srv.status.state != ASKING else READY)
        self._set(srv, state, "" if outcome.ok else outcome.message)

    async def ask(self, server_id: str, question: str, *, stop: threading.Event | None = None,
                  timeout_s: float | None = None) -> "cli.Outcome":
        """Ask a switched-on command-line app one question (from any loop); never raises for the app's
        own failures. Private mode on this PC only refuses: these apps send the question online."""
        spec = self.spec(server_id)
        app = spec.name if spec is not None else server_id
        if spec is None or spec.transport != "cli" or not self.config.is_on(server_id):
            return cli.Outcome(False, message=fmt(NOT_CONNECTED, app=app), code="not_connected")
        from ..core import private

        if private.local_only():
            return cli.Outcome(False, message=private.BLOCKED, code="private")
        stop = stop or threading.Event()
        try:
            outcome = await asyncio.to_thread(cli.ask, spec, question, self.config.approved.get(server_id),
                                              stop=stop, timeout_s=timeout_s)
        except asyncio.CancelledError:
            stop.set()  # the thread lives on after a cancel: it ends the app and all it started now
            raise
        self._after_ask(spec, outcome)
        return outcome

    def try_it(self, server_id: str) -> concurrent.futures.Future:
        """"Try it" on the Connections page: a harmless question; the future's result is a ``cli.Outcome``."""
        spec = self.spec(server_id)

        async def go() -> "cli.Outcome":
            if spec is None:
                return cli.Outcome(False, message=N_("This connection is not available."), code="missing")
            if not self.config.is_on(server_id):
                self.config.enabled[server_id] = True
                self._persist()
            message = self._check_cli(spec)
            srv = self._cli_srv(spec)
            if srv.status.state in (MISSING, APPROVE):
                return cli.Outcome(False, message=message, code="missing" if srv.status.state == MISSING else "approve")
            self._set(srv, ASKING)
            return await self.ask(server_id, TEST_QUESTION, timeout_s=min(spec.timeout_s, 120.0))

        return self._submit(go())

    def run_blocking(self, fn: Callable[..., Any], *args: Any) -> concurrent.futures.Future:
        """Run ``fn(*args)`` on a worker thread (the page's Test and Detect); the future has its result."""
        async def go() -> Any:
            return await asyncio.to_thread(fn, *args)

        return self._submit(go())

    def _have_sdk(self) -> bool:
        if self._opener is not None:
            return True
        from . import sdk_available

        return sdk_available()

    def _open(self, spec: ServerSpec, interactive: bool):
        vault = Vault(self.secrets, spec.id)
        if self._opener is not None:
            return self._opener(spec, vault, interactive)
        from ._sdk import open_session

        return open_session(spec, vault, interactive=interactive, translate=self.translate,
                            on_signing_in=lambda: self._set(self._servers[spec.id], SIGNING_IN)
                            if spec.id in self._servers else None)

    # ------------------------------------------------------------------ one server's life

    async def _serve(self, srv: _Server, interactive: bool, first: asyncio.Future) -> None:
        spec = srv.spec
        assert srv.stop is not None and srv.dropped is not None and srv.ready is not None

        def report(message: str) -> None:
            if not first.done():
                first.set_result(message)

        pause = 1.0
        listed = slow = False  # it connected in this task; it gave up trying quickly
        try:
            while not srv.stop.is_set():
                if _kept_here(spec):
                    interactive = False  # no browser opens by itself once the private conversation is over
                    self._set(srv, RECONNECTING if srv.tools else CONNECTING, private.BLOCKED)
                    report(private.BLOCKED)
                    while _kept_here(spec) and not srv.stop.is_set():
                        with contextlib.suppress(asyncio.TimeoutError):
                            await asyncio.wait_for(srv.stop.wait(), PRIVATE_CHECK_S)
                    continue
                if not slow:  # a slow try goes on quietly: the page keeps saying what is wrong
                    self._set(srv, CONNECTING if srv.failures == 0 and not srv.tools else RECONNECTING)
                started = time.perf_counter()
                try:
                    async with self._open(spec, interactive) as session:
                        interactive = False  # a later reconnect never opens the browser again
                        tools = await asyncio.wait_for(_list_tools(session, spec), LIST_TIMEOUT_S)
                        srv.tools, srv.session, srv.failures, pause = tools, session, 0, 1.0
                        listed, slow = True, False
                        srv.dropped.clear()
                        srv.ready.set()
                        self._set(srv, CONNECTED)
                        log.info("mcp %s: connected, %d tools, %.1f s", spec.id, len(tools),
                                 time.perf_counter() - started)
                        report("")
                        await self._stay(srv, session)
                except NeedsSignIn:
                    report(self._refused(srv))
                    return
                except asyncio.CancelledError:
                    raise
                except BaseException as exc:  # noqa: BLE001 - anyio wraps errors in exception groups
                    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                        raise
                    if _is_sign_in(exc):
                        report(self._refused(srv))
                        return
                    message = _plain_failure(exc, spec)
                    srv.failures += 1
                    log.warning("mcp %s: connection failed (%s), try %d", spec.id, _kind(exc), srv.failures)
                    report(message or GAVE_UP)  # the first try failed: say so now, and keep trying
                    if not slow and (srv.failures >= MAX_FAILURES or not listed and srv.failures >= 2):
                        slow, pause = True, SLOW_RETRY_S
                    if slow:
                        self._set(srv, ERROR, message or GAVE_UP)
                finally:
                    srv.session = None
                    srv.ready.clear()
                if srv.stop.is_set():
                    break
                if not slow:
                    self._set(srv, RECONNECTING if srv.tools else CONNECTING)
                await self._pause(srv, pause, slow)
                pause = min(SLOW_RETRY_MAX_S if slow else BACKOFF_MAX_S, pause * 2)
        finally:
            srv.session = None
            if srv.stop.is_set():
                srv.tools = []
                if self._servers.get(spec.id) is srv:
                    self._set(srv, OFF)
            report("")

    async def _pause(self, srv: _Server, seconds: float, slow: bool) -> None:
        """Wait before the next try (or until told to stop). No slow try while everything stays on this PC."""
        from ..core import private

        assert srv.stop is not None
        while True:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(srv.stop.wait(), seconds)
            if srv.stop.is_set() or not (slow and private.local_only()):
                return

    def _refused(self, srv: _Server) -> str:
        """The app refused the sign-in: ``REAUTH`` with what to do. The tools stay known, so a call
        to one says to reconnect the app rather than that it does not exist."""
        spec = srv.spec
        log.info("mcp %s: the app refused the sign-in; it needs a new one", spec.id)
        message = fmt(KEY_REFUSED, app=spec.name) if spec.auth == "token" else SIGN_IN_AGAIN
        if spec.auth == "none":  # nothing the user can sign in with: it just does not work
            srv.tools = []
            message = fmt(APP_FAILED, app=spec.name)
            self._set(srv, ERROR, message)
            return message
        self._set(srv, REAUTH, message)
        return message

    async def _stay(self, srv: _Server, session: Any) -> None:
        """Wait until told to stop or the connection drops; ping it now and then."""
        assert srv.stop is not None and srv.dropped is not None
        while not srv.stop.is_set():
            waiters = {asyncio.ensure_future(srv.stop.wait()), asyncio.ensure_future(srv.dropped.wait())}
            done, pending = await asyncio.wait(waiters, timeout=PING_EVERY_S, return_when=asyncio.FIRST_COMPLETED)
            for w in pending:
                w.cancel()
            if srv.stop.is_set():
                return
            if srv.dropped.is_set():
                if srv.refused:
                    raise NeedsSignIn()
                raise ConnectionError("the connection dropped")
            if not done and not _kept_here(srv.spec):
                try:
                    await asyncio.wait_for(session.send_ping(), PING_TIMEOUT_S)
                except asyncio.CancelledError:
                    raise
                except BaseException as exc:  # noqa: BLE001
                    if _sign_in_refused(session) or _is_sign_in(exc):
                        raise NeedsSignIn() from exc
                    raise ConnectionError("a ping got no answer") from exc

    # ------------------------------------------------------------------ calls

    async def reach(self, server_id: str) -> bool:
        """Connect a switched-on server whose tools were never listed (the PC was offline when Voxling
        started), from any loop. True once it is connected; the connect is shared like any other."""
        from ..core import private

        if self.spec(server_id) is None or not self.config.is_on(server_id) or private.local_only() or \
                self.status(server_id).state not in (OFF, ERROR) or not self.signed_in(server_id):
            return False
        fut = self._submit(self._ensure(server_id))
        try:
            await asyncio.wait_for(asyncio.wrap_future(fut), CONNECT_TIMEOUT_S)
        except asyncio.TimeoutError:
            return False
        return self.status(server_id).state == CONNECTED

    async def call(self, server_id: str, tool: str, args: dict, *, timeout_s: float | None = None,
                   expected_tool: ToolFacts | None = None) -> dict:
        """Call one tool (from any loop). Returns ``{"content", "structured", "is_error"}``;
        raises ``ConnectionProblem`` with a plain sentence when it could not be done.
        A manually reviewed call can require matching tool facts on a connected session."""
        spec = self.spec(server_id)
        app = spec.name if spec is not None else server_id
        if spec is None or not self.config.is_on(server_id):
            raise ConnectionProblem(fmt(NOT_CONNECTED, app=app), code="not_connected")
        from ..core import private

        if private.local_only():  # app connections reach online accounts: none in a conversation kept on this PC
            raise ConnectionProblem(private.BLOCKED, code="private")
        limit = float(timeout_s or spec.timeout_s)
        fut = self._submit(self._call(server_id, tool, args, limit, expected_tool))
        try:
            return await asyncio.wrap_future(fut)
        except asyncio.CancelledError:
            fut.cancel()
            raise

    async def _call(self, server_id: str, tool: str, args: dict, limit: float,
                    expected_tool: ToolFacts | None = None) -> dict:
        srv = self._servers.get(server_id)
        app = srv.spec.name if srv is not None else server_id
        started = time.perf_counter()
        outcome = "failed"
        try:
            if expected_tool is not None and (
                    srv is None or srv.status.state != CONNECTED or srv.session is None
                    or expected_tool.server != server_id or expected_tool.name != tool
                    or [facts for facts in srv.tools if facts.name == tool] != [expected_tool]):
                outcome = "reviewed tool changed"
                raise ConnectionProblem(N_("The tool changed. Review again."), code="failed")
            if (srv is None or srv.status.state in (OFF, ERROR)) and self.config.is_on(server_id) and \
                    self.signed_in(server_id):
                # Not connected (never started, or it could not be reached): connect once, shared with any other
                # call doing the same, and wait for it.
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(self._ensure(server_id)),
                                           CONNECT_TIMEOUT_S + LIST_TIMEOUT_S + 5)
                srv = self._servers.get(server_id)
                app = srv.spec.name if srv is not None else app
            if srv is not None and srv.status.state == REAUTH:
                outcome = "sign-in refused"
                raise ConnectionProblem(fmt(RECONNECT, app=app), code="sign_in")
            if srv is None or srv.status.state not in (CONNECTED, RECONNECTING, CONNECTING):
                outcome = "not connected"
                raise ConnectionProblem(fmt(NOT_CONNECTED, app=app), code="not_connected")
            if srv.session is None and srv.ready is not None:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(srv.ready.wait(), CALL_WAIT_FOR_RECONNECT_S)
            session = srv.session
            if session is None and srv.status.state == REAUTH:
                outcome = "sign-in refused"
                raise ConnectionProblem(fmt(RECONNECT, app=app), code="sign_in")
            if session is None:
                outcome = "not connected"
                raise ConnectionProblem(fmt(NOT_CONNECTED, app=app), code="not_connected")
            if tool not in {t.name for t in srv.tools}:
                outcome = "unknown tool"
                raise ConnectionProblem(fmt(N_("{app} has no such action now."), app=app), code="failed")  # tr: why a step did not work; {app} is an app such as Notion
            try:
                result = await asyncio.wait_for(session.call_tool(tool, args or {}), limit)
            except asyncio.TimeoutError:
                outcome = "timeout"
                raise ConnectionProblem(fmt(CALL_TIMEOUT, app=app), code="timeout") from None
            except asyncio.CancelledError:
                outcome = "cancelled"
                raise
            except ConnectionProblem:
                raise
            except BaseException as exc:  # noqa: BLE001
                if (_sign_in_refused(session) or _is_sign_in(exc)) and srv.spec.auth != "none":
                    # Expired, revoked or rejected: say so now, and stop the server's task as REAUTH
                    # (it never opens a browser by itself; the user reconnects in Settings).
                    srv.refused = True
                    self._refused(srv)
                    if srv.dropped is not None:
                        srv.dropped.set()
                    outcome = "sign-in refused"
                    raise ConnectionProblem(fmt(RECONNECT, app=app), code="sign_in") from None
                if _is_dropped(exc) and srv.dropped is not None:
                    srv.dropped.set()  # the server task reconnects; this call is not sent again
                    outcome = "dropped"
                    raise ConnectionProblem(fmt(CALL_DROPPED, app=app), code="failed") from None
                outcome = f"error {_kind(exc)}"
                raise ConnectionProblem(fmt(APP_FAILED, app=app), code="failed") from None
            parts = _result_parts(result)
            outcome = "ok" if not parts["is_error"] else "tool error"
            return parts
        finally:
            log.info("mcp %s: call %s, %.2f s, %s", server_id, tool if len(tool) <= 64 else tool[:64],
                     time.perf_counter() - started, outcome)


# --------------------------------------------------------------------------- helpers

async def _list_tools(session: Any, spec: ServerSpec) -> list[ToolFacts]:
    """Every tool, following pages, as ``ToolFacts`` (up to ``MAX_TOOLS``; a server whose list
    never ends, or repeats a cursor, is cut there with a log line)."""
    out: list[ToolFacts] = []
    cursor = None
    seen: set[str] = set()
    for _ in range(MAX_LIST_PAGES):
        result = await (session.list_tools(cursor=cursor) if cursor else session.list_tools())
        for t in getattr(result, "tools", None) or []:
            out.append(tool_facts(t, spec))
        cursor = getattr(result, "next_cursor", None) or getattr(result, "nextCursor", None)
        if not cursor or len(out) >= MAX_TOOLS or str(cursor) in seen:
            break
        seen.add(str(cursor))
    if len(out) >= MAX_TOOLS or cursor:
        log.warning("mcp %s: the tool list was cut at %d tools", spec.id, min(len(out), MAX_TOOLS))
    return out[:MAX_TOOLS]


def _getter(obj: Any):
    """``get(camelName)`` for a dict or an SDK object, whose fields are snake_case in SDK 2.x."""
    if obj is None:
        return lambda k, d=None: d

    def get(key: str, default: Any = None) -> Any:
        snake = re.sub(r"([a-z])([A-Z])", r"\1_\2", key).lower()
        if isinstance(obj, dict):
            return obj.get(key, obj.get(snake, default))
        value = getattr(obj, snake, None)
        return value if value is not None else getattr(obj, key, default)

    return get


def tool_facts(t: Any, spec: ServerSpec) -> ToolFacts:
    get = _getter(t)
    aget = _getter(get("annotations", None))
    title = get("title", None) or aget("title", None) or ""
    schema = get("inputSchema", None)

    def hint(name: str) -> bool | None:
        v = aget(name, None)
        return v if isinstance(v, bool) else None

    return ToolFacts(server=spec.id, app=spec.name, name=str(get("name", "")), title=str(title)[:80],
                     description=str(get("description", "") or "")[:4000],
                     params=schema if isinstance(schema, dict) else None,
                     read_only=hint("readOnlyHint"), destructive=hint("destructiveHint"),
                     open_world=hint("openWorldHint"))


def _result_parts(result: Any) -> dict:
    get = _getter(result)
    return {"content": list(get("content", None) or []), "structured": get("structuredContent", None),
            "is_error": bool(get("isError", False))}


def _leaves(exc: BaseException) -> list[BaseException]:
    subs = getattr(exc, "exceptions", None)
    if subs:
        out: list[BaseException] = []
        for e in subs:
            out.extend(_leaves(e))
        return out
    return [exc]


def _kind(exc: BaseException) -> str:
    leaves = _leaves(exc)
    return ",".join(sorted({type(e).__name__ for e in leaves}))[:80]


def _is_dropped(exc: BaseException) -> bool:
    names = {type(e).__name__ for e in _leaves(exc)}
    return bool(names & {"ClosedResourceError", "BrokenResourceError", "EndOfStream", "ConnectionError",
                         "ConnectionResetError", "BrokenPipeError", "RemoteProtocolError", "ReadError",
                         "WriteError"}) or any("Connection closed" in str(e) for e in _leaves(exc))


def _sign_in_refused(session: Any) -> bool:
    """Did the app's server refuse this session's sign-in (``refuses_sign_in``, its last such answer)?"""
    watch = getattr(session, "auth_watch", None)
    return bool(getattr(watch, "refused", False))


_CHALLENGE = re.compile(r"\b(?:insufficient_scope|invalid_token)\b", re.I)


def refuses_sign_in(response: Any) -> bool:
    """Does this answer refuse the sign-in? 401 does. 403 only when it says so (a ``WWW-Authenticate`` challenge
    with insufficient_scope or invalid_token): any other 403 is about one page or action the user may not use."""
    status = getattr(response, "status_code", None)
    if status != 403:
        return status == 401
    headers = getattr(response, "headers", None)
    try:
        said = " ".join(str(v) for k, v in dict(headers or {}).items() if str(k).lower() == "www-authenticate")
    except (TypeError, ValueError):
        return False
    return bool(_CHALLENGE.search(said))


def _is_sign_in(exc: BaseException) -> bool:
    for e in _leaves(exc):
        if isinstance(e, NeedsSignIn):
            return True
        if refuses_sign_in(getattr(e, "response", None)):
            return True
        if type(e).__name__ in ("OAuthTokenError", "OAuthFlowError", "OAuthRegistrationError"):
            return True
    return False


def _plain_failure(exc: BaseException, spec: ServerSpec) -> str:
    for e in _leaves(exc):
        if isinstance(e, FileNotFoundError) and spec.transport == "stdio":
            return fmt(N_("The program for {app} was not found on this PC."), app=spec.name)  # tr: why a connection failed; {app} is the name of a connection
        if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
            return fmt(N_("{app} did not answer in time."), app=spec.name)  # tr: why a connection failed; {app} is an app such as Notion
        message = getattr(e, "plain_message", "")
        if message:
            return scrub(str(message))
    return fmt(APP_FAILED, app=spec.name)


# --------------------------------------------------------------------------- the app's one manager

_current: ConnectionManager | None = None


def install(manager: ConnectionManager | None) -> None:
    """Make ``manager`` the one skills and settings use (the app at start; tests)."""
    global _current
    _current = manager


def current() -> ConnectionManager | None:
    return _current
