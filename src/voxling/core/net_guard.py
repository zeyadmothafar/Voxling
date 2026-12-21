"""Fetching an address the model chose without reaching this PC or the local network, through DNS too.

A name check alone (``skills.web.is_local_address``) is not enough: ``127.0.0.1.nip.io`` is a public name for
this PC, and a name can be re-pointed between the check and the connection (DNS rebinding). ``PinnedTransport``
resolves the host before every request (each redirect hop is a request of its own), refuses when any address
it resolves to is not a public one, and connects to exactly the address it checked. TLS still checks the
certificate for the name (SNI and verification use the name, not the address) and the Host header keeps the name.

Runs in the caller's thread: ``web.read`` fetches in worker threads, never on the event loop.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import threading
from typing import Any, Callable, Iterable

import httpx

log = logging.getLogger("voxling.net_guard")

Resolver = Callable[..., list]


class LocalAddress(OSError):
    """The host is, or resolves to, an address on this PC or the local network."""

    def __init__(self, host: str, address: str) -> None:
        super().__init__(f"{host} leads to a local address")
        self.host, self.address = host, address


def is_public_ip(address: str) -> bool:
    """A global unicast address (not loopback, private, link-local, the cloud metadata address, CGNAT,
    multicast or unspecified). IPv4 inside IPv6 (``::ffff:127.0.0.1``, NAT64 aside) is judged as IPv4."""
    try:
        ip = ipaddress.ip_address(str(address).split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is not None:
            ip = ip.sixtofour
        elif ip.teredo is not None:
            ip = ip.teredo[1]
    return bool(ip.is_global) and not ip.is_multicast


def tunnels_local(address: str) -> bool:
    """An IPv6 address that carries a non-public IPv4 one (6to4 ``2002::/16``, Teredo)."""
    try:
        ip = ipaddress.ip_address(str(address).split("%", 1)[0])
    except ValueError:
        return False
    if not isinstance(ip, ipaddress.IPv6Address):
        return False
    inner = ip.sixtofour if ip.sixtofour is not None else ip.teredo[1] if ip.teredo is not None else None
    return inner is not None and (not inner.is_global or inner.is_multicast)


def resolve(host: str, port: int, *, resolver: Resolver | None = None) -> list[str]:
    """Every address ``host`` resolves to, in the resolver's order (an address literal is itself)."""
    host = str(host or "").strip("[]")
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
        return [host]
    except ValueError:
        pass
    infos = (resolver or socket.getaddrinfo)(host, port, type=socket.SOCK_STREAM)
    out: list[str] = []
    for info in infos:
        addr = str(info[4][0])
        if addr not in out:
            out.append(addr)
    if not out:
        raise socket.gaierror(f"{host} has no address")
    return out


def checked_addresses(host: str, port: int, *, local: Callable[[str], bool] | None = None,
                      resolver: Resolver | None = None) -> list[str]:
    """``resolve``, refusing (``LocalAddress``) when any address is local. ``local(address)`` decides what is
    local; by default anything ``is_public_ip`` does not accept."""
    addresses = resolve(host, port, resolver=resolver)
    judge = local or (lambda a: not is_public_ip(a))
    for addr in addresses:
        if judge(addr):
            raise LocalAddress(host, addr)
    return addresses


class PinnedTransport(httpx.BaseTransport):
    """An httpx transport that connects only to public addresses, and to exactly the address it checked.

    ``allow`` are hosts the user named themselves (and was asked about): those go through unchecked, as before.
    ``local(address)`` overrides what counts as local (tests); ``resolver`` replaces ``socket.getaddrinfo``.
    Keyword arguments go to each inner ``httpx.HTTPTransport`` (one per host, so a TLS connection made for one
    name is never reused for another name on the same address).
    """

    def __init__(self, *, allow: Iterable[str] = (), local: Callable[[str], bool] | None = None,
                 resolver: Resolver | None = None, **transport: Any) -> None:
        self.allow = frozenset(str(h).strip("[]").rstrip(".").lower() for h in allow if h)
        self._local = local
        self._resolver = resolver
        self._transport = transport
        self._pools: dict[tuple[str, str], httpx.HTTPTransport] = {}
        self._lock = threading.Lock()

    def _pool(self, scheme: str, host: str) -> httpx.HTTPTransport:
        with self._lock:
            pool = self._pools.get((scheme, host))
            if pool is None:
                pool = self._pools[(scheme, host)] = httpx.HTTPTransport(**self._transport)
            return pool

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        host = url.raw_host.decode("ascii", "replace").strip("[]").rstrip(".").lower()
        scheme = url.scheme
        pool = self._pool(scheme, host)
        if host in self.allow:
            return pool.handle_request(request)
        port = url.port or (443 if scheme == "https" else 80)
        addresses = checked_addresses(host, port, local=self._local, resolver=self._resolver)
        last: Exception | None = None
        for addr in addresses[:4]:
            # The Host header was set from the name when the request was built; SNI and the certificate check
            # use the name through the "sni_hostname" extension; the socket goes to the checked address.
            request.url = url.copy_with(host=addr)
            request.extensions = {**request.extensions, "sni_hostname": host}
            try:
                return pool.handle_request(request)
            except httpx.ConnectError as exc:
                last = exc
            finally:
                request.url = url
        assert last is not None
        raise last

    def close(self) -> None:
        with self._lock:
            pools, self._pools = list(self._pools.values()), {}
        for pool in pools:
            try:
                pool.close()
            except Exception:  # noqa: BLE001 - closing must not raise
                log.debug("closing a pinned pool failed", exc_info=True)


__all__ = ["LocalAddress", "PinnedTransport", "checked_addresses", "is_public_ip", "resolve", "tunnels_local"]
