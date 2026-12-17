"""The MCP servers Vayke offers: a curated allowlist, plus servers the user adds.

Curated servers are the apps' own, official servers, checked by Vayke's maintainers:
the vendor runs or publishes them, sign-in goes through the vendor's own page in the
user's browser, and they are listed in the vendor's documentation. Everyone sees them.

Servers of the user's own (any URL, or a program to start on this PC) are offered
only after the user turns on "Let me add my own servers" in Settings > Connections,
which shows a plain warning first (``policy.SERVER_WARNING``).
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlparse

from ..core.text import N_

ID_RE = re.compile(r"[a-z][a-z0-9_]{1,23}")


@dataclass(frozen=True)
class ServerSpec:
    id: str  # short and stable: the middle of mcp.<id>.<tool>
    name: str  # the app's name, shown as is
    about: str = ""  # one plain line for the user (N_-marked for curated servers)
    transport: str = "http"  # http (streamable HTTP) | stdio (a program on this PC)
    url: str = ""  # http: the server's address
    command: str = ""  # stdio: the program
    args: tuple[str, ...] = ()
    auth: str = "oauth"  # oauth (sign in in the browser) | token (paste a personal access token) | none
    token_url: str = ""  # auth "token": where the user makes one
    docs: str = ""  # the vendor's page about its server
    curated: bool = True
    scopes: tuple[str, ...] = ()  # OAuth scopes to ask for (empty: what the server advertises)
    timeout_s: float = 45.0  # one tool call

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
            )
        except (TypeError, ValueError):
            return None
        return spec if not problem(spec) else None


def problem(spec: ServerSpec) -> str:
    """Why a server definition cannot be used (English, for the log and the add form), or ""."""
    if not ID_RE.fullmatch(spec.id):
        return "The id must be 2 to 24 lower-case letters, digits or underscores, starting with a letter."
    if spec.transport not in ("http", "stdio"):
        return "The kind must be http or stdio."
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


@dataclass
class Catalog:
    """Every server the user can see: the curated ones, then their own (when allowed)."""

    own: list[ServerSpec] = field(default_factory=list)
    allow_own: bool = False

    def all(self) -> list[ServerSpec]:
        out = list(CURATED)
        if self.allow_own:
            taken = {s.id for s in out}
            out += [s for s in self.own if s.id not in taken]
        return out

    def get(self, server_id: str) -> ServerSpec | None:
        return next((s for s in self.all() if s.id == server_id), None)
