"""The one place that talks to the official ``mcp`` SDK (an optional extra).

``open_session`` opens a server's transport, signs in, initialises the session and
yields it; leaving the ``async with`` closes it (and ends a stdio server's program).

Sign-in:
* ``oauth``: OAuth 2.1 with PKCE, through the SDK's ``OAuthClientProvider`` (it finds
  the authorization server from the server's Protected Resource Metadata, registers
  Vayke as a client when the server allows dynamic registration, and refreshes tokens).
  Tokens and the client registration live in Credential Manager (``store.Vault``).
  The browser opens only for an interactive sign-in (the user pressed Connect); a
  background reconnect that would need the browser raises ``NeedsSignIn`` instead.
  The redirect comes back to a one-time listener on 127.0.0.1 (``oauth.Loopback``).
* ``token``: a personal access token from Credential Manager, sent as a bearer token.
* stdio servers get the SDK's small default environment (no keys from Vayke's own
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
from ..core.redact import remember_secret
from .catalog import ServerSpec
from .manager import CONNECT_TIMEOUT_S, SIGN_IN_TIMEOUT_S, NeedsSignIn
from .store import Vault

log = logging.getLogger("vayke.connections.sdk")


def _client_info() -> Any:
    from mcp.types import Implementation

    return Implementation(name="vayke", version=__version__)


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


def _oauth(spec: ServerSpec, vault: Vault, *, interactive: bool, translate: Callable[[str], str],
           on_signing_in: Callable[[], None] | None, stack: contextlib.AsyncExitStack) -> Any:
    from mcp.client.auth import OAuthClientProvider
    from mcp.shared.auth import OAuthClientMetadata

    from .oauth import Loopback, open_browser, registered_port

    port = registered_port(vault)
    loopback: Loopback | None = None
    if interactive:
        loopback = Loopback(translate=translate, preferred_port=port)
        port = loopback.port
        if port != registered_port(vault):
            vault.delete("client")  # registered for another address: register again with this one
        stack.callback(loopback.close)
    redirect = f"http://127.0.0.1:{port or 8765}/callback"
    metadata = OAuthClientMetadata(
        client_name="Vayke", redirect_uris=[redirect], grant_types=["authorization_code", "refresh_token"],
        response_types=["code"], token_endpoint_auth_method="none",
        scope=" ".join(spec.scopes) or None, client_uri="https://github.com/zeyadmothafar/Vayke",
    )

    async def redirect_handler(url: str) -> None:
        if loopback is None:
            raise NeedsSignIn()
        if on_signing_in is not None:
            on_signing_in()
        if not await asyncio.to_thread(open_browser, url):
            raise NeedsSignIn()

    async def callback_handler() -> tuple[str, str | None]:
        if loopback is None:
            raise NeedsSignIn()
        return await loopback.wait(SIGN_IN_TIMEOUT_S)

    return OAuthClientProvider(server_url=spec.url, client_metadata=metadata, storage=VaultTokenStorage(vault),
                               redirect_handler=redirect_handler, callback_handler=callback_handler)


def _streamable_http(url: str, headers: dict, auth: Any):
    """The SDK's streamable HTTP client, whichever name this SDK version gives it."""
    from mcp.client import streamable_http as sh

    fn = getattr(sh, "streamablehttp_client", None)
    if fn is not None:
        return fn(url, headers=headers or None, auth=auth, timeout=CONNECT_TIMEOUT_S)
    import httpx

    client = httpx.AsyncClient(headers=headers or None, auth=auth, timeout=httpx.Timeout(CONNECT_TIMEOUT_S, read=300))
    return sh.streamable_http_client(url, http_client=client)


@contextlib.asynccontextmanager
async def open_session(spec: ServerSpec, vault: Vault, *, interactive: bool, translate: Callable[[str], str],
                       on_signing_in: Callable[[], None] | None = None) -> AsyncIterator[Any]:
    from mcp import ClientSession

    async with contextlib.AsyncExitStack() as stack:
        if spec.transport == "stdio":
            from mcp import StdioServerParameters
            from mcp.client.stdio import stdio_client

            params = StdioServerParameters(command=spec.command, args=list(spec.args))
            errlog = stack.enter_context(open(os.devnull, "w", encoding="utf-8"))
            streams = await stack.enter_async_context(stdio_client(params, errlog=errlog))
        else:
            headers: dict[str, str] = {}
            auth = None
            if spec.auth == "token":
                token = await asyncio.to_thread(vault.get, "token")
                if not token:
                    raise NeedsSignIn()
                remember_secret(token)
                headers["Authorization"] = f"Bearer {token}"
            elif spec.auth == "oauth":
                auth = _oauth(spec, vault, interactive=interactive, translate=translate,
                              on_signing_in=on_signing_in, stack=stack)
            streams = await stack.enter_async_context(_streamable_http(spec.url, headers, auth))
        read, write = streams[0], streams[1]
        session = await stack.enter_async_context(ClientSession(read, write, client_info=_client_info()))
        limit = CONNECT_TIMEOUT_S + (SIGN_IN_TIMEOUT_S if interactive and spec.auth == "oauth" else 0)
        await asyncio.wait_for(session.initialize(), limit)
        yield session
