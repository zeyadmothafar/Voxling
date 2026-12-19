"""Is there a newer Voxling? One question to GitHub, nothing more.

The check reads the latest release of the public repository
(``GET /repos/zeyadmothafar/Voxling/releases/latest``). The request carries no
cookies, no identifiers and nothing about this PC or its user: only the generic
``User-Agent`` GitHub requires. It runs at most once a day, only while
Settings > About > "Check for updates" is on, and never downloads or installs
anything itself: Voxling offers the download and the user decides.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

RELEASES_API = "https://api.github.com/repos/zeyadmothafar/Voxling/releases/latest"
RELEASES_PAGE = "https://github.com/zeyadmothafar/Voxling/releases/latest"
_TRUSTED_PREFIX = "https://github.com/zeyadmothafar/Voxling/"  # links offered to the user stay on the project
USER_AGENT = "Voxling-update-check"  # GitHub refuses requests without one; it says nothing about the user
CHECK_EVERY_S = 24 * 3600
TIMEOUT_S = 10.0
SETUP_ASSET = re.compile(r"^Voxling-Setup-[0-9][0-9A-Za-z.\-]*\.exe$")

_VERSION = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?$")


class UpdateCheckError(Exception):
    """The check could not be done (offline, GitHub busy, an unexpected answer)."""


@dataclass(frozen=True)
class Update:
    version: str  # "0.2.0"
    page_url: str  # the release page: what changed, and every download
    download_url: str  # Voxling-Setup-<version>.exe, or the release page when the release has none


def parse_version(text: str) -> tuple[int, int, int] | None:
    """``"v1.2"`` -> ``(1, 2, 0)``. None for anything else, pre-releases included."""
    m = _VERSION.match((text or "").strip())
    if not m:
        return None
    return tuple(int(part or 0) for part in m.groups())  # type: ignore[return-value]


def is_newer(candidate: str, current: str) -> bool:
    new, old = parse_version(candidate), parse_version(current)
    return new is not None and old is not None and new > old


def due(last_check: float, now: float) -> bool:
    """Time for the daily check? A clock set backwards counts as due."""
    return not last_check or now - last_check >= CHECK_EVERY_S or now < last_check


def _trusted(url: object) -> str:
    return url if isinstance(url, str) and url.startswith(_TRUSTED_PREFIX) else ""


def from_release(release: object, current: str) -> Update | None:
    """The update a release JSON offers over ``current``, or None. Drafts and pre-releases never count."""
    if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
        return None
    tag = str(release.get("tag_name") or "")
    if not is_newer(tag, current):
        return None
    version = ".".join(str(n) for n in parse_version(tag) or ())
    page = _trusted(release.get("html_url")) or RELEASES_PAGE
    download = ""
    for asset in release.get("assets") or []:
        if isinstance(asset, dict) and SETUP_ASSET.match(str(asset.get("name") or "")):
            download = _trusted(asset.get("browser_download_url"))
            if download:
                break
    return Update(version=version, page_url=page, download_url=download or page)


def check(current: str, client=None) -> Update | None:
    """Ask GitHub once. Returns the newer release, or None when ``current`` is the newest.
    Raises UpdateCheckError when there is no answer to trust."""
    import httpx

    from .private import local_only

    if local_only():  # a private conversation that stays on this PC: no call to GitHub either
        raise UpdateCheckError("private")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT}
    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT_S, follow_redirects=False, trust_env=True)
    try:
        response = client.get(RELEASES_API, headers=headers)
    except httpx.HTTPError as exc:
        raise UpdateCheckError(type(exc).__name__) from exc
    finally:
        if own:
            client.close()
    if response.status_code == 404:
        return None  # no release published yet
    if response.status_code != 200:
        raise UpdateCheckError(f"HTTP {response.status_code}")
    try:
        release = response.json()
    except ValueError as exc:
        raise UpdateCheckError("not JSON") from exc
    return from_release(release, current)
