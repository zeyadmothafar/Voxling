"""Which certificates the voice connection trusts.

A WebSocket opened without a choice of its own trusts the list that OpenSSL finds at the place its Python was built for
(``/Library/Frameworks/Python.framework/...``). A Mac without that Python has nothing there, so every voice connection of
the installed app failed while typed questions worked: ``httpx`` brings the list of ``certifi`` along. Voice uses it too.
"""
from __future__ import annotations

import ssl
from typing import Any, Callable

from ..brain.providers.base import make_error
from ..core.text import N_, fmt

UNCHECKED_HINT = N_("Check this Mac's date and time, and any VPN or web filter, then try again.")


def context() -> ssl.SSLContext:
    """What this Mac's OpenSSL trusts, if anything, and the list that comes with the app."""
    import certifi

    trusted = ssl.create_default_context()
    trusted.load_verify_locations(certifi.where())
    return trusted


def checked(connect: Callable[..., Any], service: str) -> Callable[..., Any]:
    """``connect`` (a voice backend's own way to open its WebSocket) with these certificates."""

    async def opened(url: str, **options: Any) -> Any:
        if url.startswith("wss:"):
            options["ssl"] = context()
        try:
            return await connect(url, **options)
        except ssl.SSLCertVerificationError as exc:
            raise make_error(fmt("The secure connection to {service} could not be checked.", service=service),
                             hint=UNCHECKED_HINT, kind="certificate") from exc

    return opened
