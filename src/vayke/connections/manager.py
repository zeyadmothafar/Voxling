"""Starts, watches and stops MCP connections, on a thread of its own.

Every server runs as one long task on the manager's own asyncio loop (its own
thread), so a slow or broken server never blocks a conversation, the planner or
the settings window, whichever loop they run on. Callers on any thread or loop
use ``call`` (async) or the plain methods (``connect``, ``disconnect``, ...).

For each switched-on server the task:

1. opens the transport (streamable HTTP, or a program on this PC over stdio),
   signing in with what Credential Manager holds and never opening a browser on
   its own: a server that needs a new sign-in shows "Sign in again";
2. initialises the session and lists its tools (each with a time limit);
3. stays connected, pinging it now and then; when the connection drops it
   reconnects with growing pauses (1 s, 2 s, 4 s ... 60 s) and gives up after
   ``MAX_FAILURES`` tries in a row, saying why, until the user connects again.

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
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..core.redact import scrub
from ..core.text import N_, fmt
from .catalog import ServerSpec
from .policy import ToolFacts
from .skills import NOT_CONNECTED, ConnectionProblem
from .store import ConnectionsConfig, Vault, load_config, save_config

log = logging.getLogger("vayke.connections")

CONNECT_TIMEOUT_S = 30.0  # opening the transport and initialising
LIST_TIMEOUT_S = 20.0
PING_EVERY_S = 60.0
PING_TIMEOUT_S = 10.0
CALL_WAIT_FOR_RECONNECT_S = 8.0  # a call to a reconnecting server waits this long for it
MAX_FAILURES = 6
BACKOFF_MAX_S = 60.0
SIGN_IN_TIMEOUT_S = 300.0  # the user has five minutes to finish signing in in the browser
STOP_WAIT_S = 5.0

# What the Connections page shows. Messages are plain sentences (N_ / fmt) the page translates.
OFF, SIGNED_OUT, CONNECTING, CONNECTED, RECONNECTING, ERROR, SIGNING_IN = (
    "off", "signed_out", "connecting", "connected", "reconnecting", "error", "signing_in")

NO_SDK = N_("Connections need an extra part of Vayke that is not installed.")  # tr: shown on the Connections page when the MCP package is missing
SIGN_IN_AGAIN = N_("Sign in again to keep using this connection.")  # tr: a connection's sign-in expired
GAVE_UP = N_("Vayke could not reach this app after several tries.")  # tr: a connection kept failing
CALL_TIMEOUT = N_("{app} took too long to answer, so Vayke stopped waiting.")  # tr: why a step did not work; {app} is an app such as Notion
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


Opener = Callable[[ServerSpec, Any, bool], Any]  # (spec, vault, interactive) -> async context manager -> session


class ConnectionManager:
    """``secrets``: Vayke's SecretStore. ``opener`` (tests) replaces the SDK: given a spec, its vault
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

    # ------------------------------------------------------------------ the thread

    def start(self) -> None:
        """Start the manager's loop and connect every switched-on server. Safe to call twice."""
        with self._lock:
            if self._thread is not None:
                return
            self._thread = threading.Thread(target=self._run_loop, name="vayke-connections", daemon=True)
            self._thread.start()
        self._started.wait(5)
        for spec in self.config.catalog().all():
            if self.config.is_on(spec.id):
                self.connect(spec.id)

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        self._started.set()
        try:
            loop.run_forever()
        finally:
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

    def time_limit(self, server_id: str) -> float:
        spec = self.spec(server_id)
        return spec.timeout_s if spec is not None else 45.0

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
        """(Re)start a server's connection with what is stored. Never opens a browser."""
        return self._submit(self._restart(server_id, interactive=False))

    def disconnect(self, server_id: str, *, forget: bool = False) -> concurrent.futures.Future:
        """Stop the connection; with ``forget`` also remove its sign-in from Credential Manager."""
        return self._submit(self._disconnect(server_id, forget))

    def sign_in(self, server_id: str) -> concurrent.futures.Future:
        """"Connect" on the Connections page: open the app's sign-in in the browser when needed,
        then connect. The future's result is "" on success or a plain sentence on failure."""
        self.config.enabled[server_id] = True
        self._persist()
        return self._submit(self._restart(server_id, interactive=True))

    def set_token(self, server_id: str, token: str) -> concurrent.futures.Future:
        """A personal access token for a server whose sign-in is a token (stored, then connect)."""
        Vault(self.secrets, server_id).set("token", token.strip())
        self.config.enabled[server_id] = True
        self._persist()
        return self.connect(server_id)

    async def _disconnect(self, server_id: str, forget: bool) -> None:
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

    async def _restart(self, server_id: str, *, interactive: bool) -> str:
        spec = self.spec(server_id)
        if spec is None:
            return N_("This connection is not available.")  # tr: a connection that no longer exists
        if not self._have_sdk():
            srv = self._servers.setdefault(server_id, _Server(spec))
            self._set(srv, ERROR, NO_SDK)
            return NO_SDK
        old = self._servers.pop(server_id, None)
        if old is not None:
            if old.stop is not None:
                old.stop.set()
            if old.task is not None and not old.task.done():
                await asyncio.wait({old.task}, timeout=STOP_WAIT_S)
        srv = _Server(spec)
        srv.stop, srv.dropped, srv.ready = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self._servers[server_id] = srv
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
        try:
            while not srv.stop.is_set():
                self._set(srv, CONNECTING if srv.failures == 0 and not srv.tools else RECONNECTING)
                started = time.perf_counter()
                try:
                    async with self._open(spec, interactive) as session:
                        interactive = False  # a later reconnect never opens the browser again
                        tools = await asyncio.wait_for(_list_tools(session, spec), LIST_TIMEOUT_S)
                        srv.tools, srv.session, srv.failures, pause = tools, session, 0, 1.0
                        srv.dropped.clear()
                        srv.ready.set()
                        self._set(srv, CONNECTED)
                        log.info("mcp %s: connected, %d tools, %.1f s", spec.id, len(tools),
                                 time.perf_counter() - started)
                        report("")
                        await self._stay(srv, session)
                except NeedsSignIn:
                    log.info("mcp %s: needs a new sign-in", spec.id)
                    srv.tools = []
                    self._set(srv, SIGNED_OUT, SIGN_IN_AGAIN)
                    report(SIGN_IN_AGAIN)
                    return
                except asyncio.CancelledError:
                    raise
                except BaseException as exc:  # noqa: BLE001 - anyio wraps errors in exception groups
                    message = _plain_failure(exc, spec)
                    srv.failures += 1
                    log.warning("mcp %s: connection failed (%s), try %d", spec.id, _kind(exc), srv.failures)
                    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                        raise
                    if srv.failures >= MAX_FAILURES or not srv.tools and srv.failures >= 2 or \
                            _is_sign_in(exc):
                        srv.tools = []
                        state = SIGNED_OUT if _is_sign_in(exc) else ERROR
                        self._set(srv, state, SIGN_IN_AGAIN if state == SIGNED_OUT else (message or GAVE_UP))
                        report(SIGN_IN_AGAIN if state == SIGNED_OUT else message or GAVE_UP)
                        return
                    if not srv.tools:
                        report(message)  # the first try failed: say so now, and keep trying once more
                finally:
                    srv.session = None
                    srv.ready.clear()
                if srv.stop.is_set():
                    break
                self._set(srv, RECONNECTING if srv.tools else CONNECTING)
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(srv.stop.wait(), pause)
                pause = min(BACKOFF_MAX_S, pause * 2)
        finally:
            srv.session = None
            if srv.stop.is_set():
                srv.tools = []
                if self._servers.get(spec.id) is srv:
                    self._set(srv, OFF)
            report("")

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
                raise ConnectionError("the connection dropped")
            if not done:
                try:
                    await asyncio.wait_for(session.send_ping(), PING_TIMEOUT_S)
                except asyncio.CancelledError:
                    raise
                except BaseException as exc:  # noqa: BLE001
                    raise ConnectionError("a ping got no answer") from exc

    # ------------------------------------------------------------------ calls

    async def call(self, server_id: str, tool: str, args: dict, *, timeout_s: float | None = None) -> dict:
        """Call one tool (from any loop). Returns ``{"content", "structured", "is_error"}``;
        raises ``ConnectionProblem`` with a plain sentence when it could not be done."""
        spec = self.spec(server_id)
        app = spec.name if spec is not None else server_id
        if spec is None or not self.config.is_on(server_id):
            raise ConnectionProblem(fmt(NOT_CONNECTED, app=app), code="not_connected")
        limit = float(timeout_s or spec.timeout_s)
        fut = self._submit(self._call(server_id, tool, args, limit))
        try:
            return await asyncio.wrap_future(fut)
        except asyncio.CancelledError:
            fut.cancel()
            raise

    async def _call(self, server_id: str, tool: str, args: dict, limit: float) -> dict:
        srv = self._servers.get(server_id)
        app = srv.spec.name if srv is not None else server_id
        started = time.perf_counter()
        outcome = "failed"
        try:
            if srv is None or srv.status.state not in (CONNECTED, RECONNECTING, CONNECTING):
                outcome = "not connected"
                raise ConnectionProblem(fmt(NOT_CONNECTED, app=app), code="not_connected")
            if srv.session is None and srv.ready is not None:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(srv.ready.wait(), CALL_WAIT_FOR_RECONNECT_S)
            session = srv.session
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
    """Every tool, following pages, as ``ToolFacts``."""
    out: list[ToolFacts] = []
    cursor = None
    for _ in range(20):
        result = await (session.list_tools(cursor=cursor) if cursor else session.list_tools())
        for t in getattr(result, "tools", None) or []:
            out.append(tool_facts(t, spec))
        cursor = getattr(result, "next_cursor", None) or getattr(result, "nextCursor", None)
        if not cursor:
            break
    return out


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


def _is_sign_in(exc: BaseException) -> bool:
    for e in _leaves(exc):
        if isinstance(e, NeedsSignIn):
            return True
        status = getattr(getattr(e, "response", None), "status_code", None)
        if status in (401, 403):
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
