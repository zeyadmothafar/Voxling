"""The one place that talks to the official ``mcp`` SDK (an optional extra).

``open_session`` opens a server's transport, signs in, initialises the session and
yields it; leaving the ``async with`` closes it (and ends a stdio server's program).

Sign-in:
* ``oauth``: OAuth 2.1 with PKCE, through the SDK's ``OAuthClientProvider`` (it finds
  the authorization server from the server's Protected Resource Metadata, registers
  Voxling as a client when the server allows dynamic registration, and refreshes tokens).
  Tokens and the client registration live in Credential Manager (``store.Vault``).
  The browser opens only for an interactive sign-in (the user pressed Connect); a
  background reconnect that would need the browser raises ``NeedsSignIn`` instead.
  The redirect comes back to a one-time listener on 127.0.0.1 (``oauth.Loopback``).
* ``token``: a personal access token from Credential Manager, sent as a bearer token.
* A refused sign-in (the server answers 401, or 403 with a challenge that says so: an expired or revoked token, a
  failed refresh, a rejected key) is noticed by ``AuthWatch`` on the HTTP client,
  because the SDK reports such an answer only as a generic error. Opening then
  raises ``NeedsSignIn``; during a session the manager reads ``session.auth_watch``.
* stdio servers get the SDK's small default environment (no keys from Voxling's own
  environment), no console window, and their error output goes nowhere (it may hold
  private data).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from typing import Any, AsyncIterator, Callable

from .. import __version__
from ..core.private import httpx_guard
from ..core.redact import remember_secret
from .catalog import ServerSpec
from .manager import CONNECT_TIMEOUT_S, SIGN_IN_TIMEOUT_S, NeedsSignIn, refuses_sign_in
from .store import Vault

log = logging.getLogger("voxling.connections.sdk")


def _client_info() -> Any:
    from mcp.types import Implementation

    return Implementation(name="voxling", version=__version__)


class VaultTokenStorage:
    """The SDK's ``TokenStorage`` on Credential Manager."""

    def __init__(self, vault: Vault) -> None:
        self.vault = vault

    async def get_tokens(self):
        from mcp.shared.auth import OAuthToken

        raw = await asyncio.to_thread(self.vault.get_json, "tokens")
        if not raw:
            return None
        try:
            token = OAuthToken.model_validate(raw)
        except Exception:  # noqa: BLE001 - a broken entry is no sign-in
            return None
        for value in (token.access_token, token.refresh_token):
            if value:
                remember_secret(value)  # never in a log line or a result
        return token

    async def set_tokens(self, tokens) -> None:
        for value in (tokens.access_token, getattr(tokens, "refresh_token", None)):
            if value:
                remember_secret(value)
        await asyncio.to_thread(self.vault.set_json, "tokens", tokens.model_dump(mode="json", exclude_none=True))

    async def get_client_info(self):
        from mcp.shared.auth import OAuthClientInformationFull

        raw = await asyncio.to_thread(self.vault.get_json, "client")
        if not raw:
            return None
        try:
            return OAuthClientInformationFull.model_validate(raw)
        except Exception:  # noqa: BLE001
            return None

    async def set_client_info(self, client_info) -> None:
        secret = getattr(client_info, "client_secret", None)
        if secret:
            remember_secret(secret)
        await asyncio.to_thread(self.vault.set_json, "client",
                                client_info.model_dump(mode="json", exclude_none=True))


class AuthWatch:
    """Whether the app's server refused the sign-in (``manager.refuses_sign_in``; a later success, as
    after the SDK refreshed a token by itself, clears it)."""

    def __init__(self) -> None:
        self.refused = False

    async def on_response(self, response: Any) -> None:
        status = getattr(response, "status_code", 0)
        if refuses_sign_in(response):
            self.refused = True
        elif 200 <= status < 400:
            self.refused = False


class Session:
    """The entered ``mcp.Client``, with the ``AuthWatch`` of its HTTP client (None for stdio)."""

    def __init__(self, client: Any, auth_watch: AuthWatch | None) -> None:
        self._client = client
        self.auth_watch = auth_watch

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)


def _oauth(spec: ServerSpec, vault: Vault, *, interactive: bool, translate: Callable[[str], str],
           on_signing_in: Callable[[], None] | None, stack: contextlib.AsyncExitStack,
           watch: AuthWatch | None = None) -> Any:
    from mcp.client.auth import OAuthClientProvider
    from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata

    from .oauth import FIXED_PORT, Loopback, open_browser, registered_port

    port = registered_port(vault) or FIXED_PORT
    loopback: Loopback | None = None
    if interactive:
        loopback = Loopback(translate=translate, preferred_port=port)
        if loopback.port != registered_port(vault):
            vault.delete("client")  # registered for another address (or not at all): register with this one
        port = loopback.port
        stack.callback(loopback.close)
    metadata = OAuthClientMetadata(
        client_name="Voxling", redirect_uris=[f"http://127.0.0.1:{port}/callback"],
        grant_types=["authorization_code", "refresh_token"], response_types=["code"],
        token_endpoint_auth_method="none", application_type="native",
        scope=" ".join(spec.scopes) or None, client_uri="https://github.com/zeyadmothafar/Voxling",
    )

    async def redirect_handler(url: str) -> None:
        if loopback is None:
            if watch is not None:
                watch.refused = True  # the token was refused and could not be refreshed without the user
            raise NeedsSignIn()  # a background reconnect never opens the browser
        loopback.expect(url)
        if on_signing_in is not None:
            on_signing_in()
        if not await asyncio.to_thread(open_browser, url):
            raise NeedsSignIn()

    async def callback_handler() -> Any:
        if loopback is None:
            raise NeedsSignIn()
        code, state, iss = await loopback.wait(SIGN_IN_TIMEOUT_S)
        return AuthorizationCodeResult(code=code, state=state, iss=iss)  # the SDK checks state and iss (RFC 9207)

    return OAuthClientProvider(server_url=spec.url, client_metadata=metadata, storage=VaultTokenStorage(vault),
                               redirect_handler=redirect_handler, callback_handler=callback_handler)


@contextlib.asynccontextmanager
async def open_session(spec: ServerSpec, vault: Vault, *, interactive: bool, translate: Callable[[str], str],
                       on_signing_in: Callable[[], None] | None = None) -> AsyncIterator[Any]:
    """An entered ``mcp.Client`` (the SDK negotiates the protocol version: the stateless
    2026-07-28 one when the server offers it, the initialize handshake otherwise)."""
    from mcp import Client

    async with contextlib.AsyncExitStack() as stack:
        watch: AuthWatch | None = None
        if spec.transport == "stdio":
            from mcp import StdioServerParameters
            from mcp.client.stdio import stdio_client

            params = StdioServerParameters(command=spec.command, args=list(spec.args))
            errlog = stack.enter_context(open(os.devnull, "w", encoding="utf-8"))
            transport = stdio_client(params, errlog=errlog)  # the SDK starts it with no console window
        else:
            import httpx2
            from mcp.client.streamable_http import streamable_http_client

            headers: dict[str, str] = {"User-Agent": f"Voxling/{__version__}"}
            watch = AuthWatch()
            auth = None
            if spec.auth == "token":
                token = await asyncio.to_thread(vault.get, "token")
                if not token:
                    raise NeedsSignIn()
                remember_secret(token)
                headers["Authorization"] = f"Bearer {token}"
            elif spec.auth == "oauth":
                auth = _oauth(spec, vault, interactive=interactive, translate=translate,
                              on_signing_in=on_signing_in, stack=stack, watch=watch)
            http = await stack.enter_async_context(httpx2.AsyncClient(
                headers=headers, auth=auth, timeout=httpx2.Timeout(CONNECT_TIMEOUT_S, read=300.0),
                event_hooks={"request": [httpx_guard],  # "On this PC only": nothing leaves through it
                             "response": [watch.on_response]}))
            transport = streamable_http_client(spec.url, http_client=http)
        client = Client(transport, client_info=_client_info(), raise_exceptions=False)
        limit = CONNECT_TIMEOUT_S + (SIGN_IN_TIMEOUT_S if interactive and spec.auth == "oauth" else 0)
        # asyncio.timeout, not wait_for: the SDK's task groups must be entered and left in this same task
        try:
            async with asyncio.timeout(limit):
                await stack.enter_async_context(client)
        except NeedsSignIn:
            raise
        except Exception as exc:
            if watch is not None and watch.refused:
                raise NeedsSignIn() from exc  # 401/403: the sign-in was refused, not a broken server
            raise
        yield Session(client, watch)
