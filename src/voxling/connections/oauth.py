"""Signing in through the user's browser: the loopback redirect (RFC 8252).

The app's sign-in page opens in the user's own default browser (never inside Voxling,
so Voxling never sees the password). When the user approves, the browser is sent back
to ``http://127.0.0.1:<port>/callback?code=...&state=...``; ``Loopback`` is a tiny
listener on that address that takes exactly one such request, answers with a short
"you can close this tab" page, and closes. It listens on 127.0.0.1 only and accepts only
``/callback`` with the ``state`` of the sign-in it was opened for (``expect``): any web
page can make the browser ask for that address, and must not end the sign-in. The SDK
checks ``state`` again and the PKCE verifier.
"""
from __future__ import annotations

import asyncio
import hmac
import html
import logging
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import parse_qs, urlparse

from ..core.text import N_
from .store import Vault

log = logging.getLogger("voxling.connections.oauth")

# One fixed loopback port, so the redirect address a client was registered with stays the same
# from one sign-in to the next (some apps reject an address they did not register). Another free
# port, and a new registration, only when this one is taken.
FIXED_PORT = 33418

DONE_PAGE = N_("You are signed in. You can close this tab and go back to Voxling.")  # tr: a web page shown in the browser after signing in to an app for Voxling
FAILED_PAGE = N_("Signing in did not work. Close this tab and try again from Voxling.")  # tr: a web page shown in the browser when signing in to an app failed


def registered_port(vault: Vault) -> int:
    """The loopback port of the redirect address the client was registered with (0: none)."""
    client = vault.get_json("client") or {}
    for uri in client.get("redirect_uris") or []:
        try:
            u = urlparse(str(uri))
            if u.hostname in ("127.0.0.1", "localhost") and u.port:
                return int(u.port)
        except ValueError:
            continue
    return 0


def open_browser(url: str) -> bool:
    """Open ``url`` in the user's default browser. Only https addresses are opened."""
    if urlparse(url).scheme != "https":
        log.warning("refused to open a sign-in address that is not https")
        return False
    import webbrowser

    try:
        return bool(webbrowser.open(url, new=2))
    except Exception:  # noqa: BLE001
        log.warning("the browser could not be opened for signing in")
        return False


class _ExclusiveServer(ThreadingHTTPServer):
    """No address reuse: on Windows SO_REUSEADDR would let another program bind the same port and
    catch the sign-in code. SO_EXCLUSIVEADDRUSE keeps the port this listener's alone."""

    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self) -> None:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        super().server_bind()


class SignInFailed(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.plain_message = message


class Loopback:
    """A one-time listener for the sign-in redirect. ``wait`` returns ``(code, state, iss)``."""

    def __init__(self, *, translate: Callable[[str], str] | None = None, preferred_port: int = 0) -> None:
        self.translate = translate or (lambda s: s)
        self._result: tuple[str, str | None, str | None] | None = None
        self._error = ""
        self._state: str | None = None  # of the sign-in under way (``expect``); None: none yet
        self._got = threading.Event()
        handler = self._handler()
        server = None
        for port in [*dict.fromkeys(p for p in (preferred_port, FIXED_PORT) if p), 0]:
            try:
                server = _ExclusiveServer(("127.0.0.1", port), handler)
                break
            except OSError:
                continue
        if server is None:
            raise OSError("no port was free for the sign-in redirect")
        self._server = server
        self.port = int(server.server_address[1])
        self._thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2},
                                        name="voxling-sign-in", daemon=True)
        self._thread.start()

    def expect(self, sign_in_url: str) -> None:
        """The sign-in page about to open: only its own redirect, with the same ``state``, is taken."""
        self._state = (parse_qs(urlparse(sign_in_url).query).get("state") or [""])[0]

    def _handler(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:  # the query holds the code: never logged
                pass

            def do_GET(self) -> None:  # noqa: N802
                u = urlparse(self.path)
                if u.path != "/callback" or outer._got.is_set():
                    self.send_response(404)
                    self.end_headers()
                    return
                q = parse_qs(u.query)
                code = (q.get("code") or [""])[0]
                state = (q.get("state") or [None])[0]
                iss = (q.get("iss") or [None])[0]  # RFC 9207: the SDK checks it against the server's issuer
                if outer._state is None or not hmac.compare_digest((state or "").encode(), outer._state.encode()):
                    self.send_response(400)  # not the answer to this sign-in: go on waiting for that one
                    self.end_headers()
                    return
                ok = bool(code)
                if ok:
                    outer._result = (code, state, iss)
                else:
                    outer._error = (q.get("error") or ["denied"])[0][:40]
                page = outer.translate(DONE_PAGE if ok else FAILED_PAGE)
                body = (f"<!doctype html><meta charset=utf-8><title>Voxling</title>"
                        f"<body style=\"font:16px system-ui;margin:3em\"><p>{html.escape(page)}</p>").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(body)
                outer._got.set()

        return Handler

    async def wait(self, timeout_s: float) -> tuple[str, str | None, str | None]:
        got = await asyncio.to_thread(self._got.wait, timeout_s)
        await asyncio.to_thread(self.close)
        if not got:
            raise SignInFailed(N_("Signing in took too long. Try Connect again."))  # tr: why a connection failed
        if self._result is None:
            log.info("sign-in was not completed (%s)", self._error or "no code")
            raise SignInFailed(N_("Signing in was cancelled or refused in the browser."))  # tr: why a connection failed
        return self._result

    def close(self) -> None:
        """Stop listening (waits up to a fifth of a second for the listener thread), and end a ``wait``."""
        self._got.set()
        server, self._server = getattr(self, "_server", None), None
        if server is not None:
            server.shutdown()
            server.server_close()


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
