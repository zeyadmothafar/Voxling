"""The provider catalogue shown in onboarding and Settings > Your key.

Model ids here are suggestions: every model field in the UI stays free text.
Defaults were checked against each provider's own documentation in December
2026. For the open-model routes (Groq, Ollama, LM Studio) the default is the
"balanced" pick of ``open_models`` and the list holds its picks for every kind
of PC, so the two never disagree. Imports nothing heavy, so the UI can load it
instantly.
"""
from __future__ import annotations

from typing import Any, Callable

from ...core.text import N_
from ...core.types import ProviderInfo

CATALOG: tuple[ProviderInfo, ...] = (
    ProviderInfo(
        id="gemini",
        label="Google (Gemini)",
        key_name="gemini",
        key_url="https://aistudio.google.com/apikey",
        default_model="gemini-4-hydrogen",
        fast_model="gemini-3.5-flash-lite",
        models=("gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon", "gemini-3.8-flash", "gemini-3.5-flash-lite"),
        supports_stt=True,
        note=N_("Recommended. One key reads your screen and also turns your speech into text."),
    ),
    ProviderInfo(
        id="openai",
        label="OpenAI (GPT)",
        key_name="openai",
        key_url="https://platform.openai.com/api-keys",
        default_model="gpt-6.1-terra",
        fast_model="gpt-6-luna",
        models=("gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.3-astra", "gpt-6-luna"),
        supports_stt=True,
        note=N_("GPT models. The same key can also turn your speech into text."),
    ),
    ProviderInfo(
        id="anthropic",
        label="Anthropic (Claude)",
        key_name="anthropic",
        key_url="https://platform.claude.com/settings/keys",
        default_model="claude-opus-5-5",
        fast_model="claude-haiku-5-5",
        models=("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"),
        note=N_("Claude reads screens accurately and sticks to the command format. Voice needs a second key."),
    ),
    ProviderInfo(
        id="openrouter",
        label="OpenRouter",
        key_name="openrouter",
        key_url="https://openrouter.ai/settings/keys",
        default_model="anthropic/claude-opus-5.5",
        fast_model="anthropic/claude-haiku-5.5",
        models=(
            "anthropic/claude-opus-5.5",
            "anthropic/claude-sonnet-5.5",
            "anthropic/claude-haiku-5.5",
            "openai/gpt-6.1-terra",
            "google/gemini-4-hydrogen",
        ),
        supports_stt=True,
        note=N_("One key for models from many companies."),
    ),
    ProviderInfo(
        id="groq",
        label="Groq",
        key_name="groq",
        key_url="https://console.groq.com/keys",
        default_model="qwen/qwen3.8-27b",  # Groq's only open model that can see images (a preview)
        fast_model="",
        models=("qwen/qwen3.8-27b",),
        supports_stt=True,
        note=N_("Very fast open models. Only some can see the screen. The same key can also turn your speech into text."),
    ),
    ProviderInfo(
        id="ollama",
        label=N_("Ollama (on this PC)"),  # tr: a choice of service; keep the name Ollama
        key_name=None,
        default_model="qwen3-vl:8b",
        fast_model="",  # checks reuse the main model: a second one would need its own memory
        models=("qwen3-vl:8b", "qwen3-vl:4b", "qwen3.8:27b"),
        local=True,
        note=N_("Runs on this PC with Ollama (ollama.com). No key, and nothing leaves your computer. Needs a model that can see images."),
    ),
    ProviderInfo(
        id="lmstudio",
        label=N_("LM Studio (on this PC)"),  # tr: a choice of service; keep the name LM Studio
        key_name=None,
        default_model="qwen/qwen3-vl-8b",
        fast_model="",
        models=("qwen/qwen3-vl-8b", "qwen/qwen3-vl-4b", "qwen/qwen3.8-27b"),
        local=True,
        note=N_("Runs on this PC with LM Studio (lmstudio.ai). No key. Load a model that can see images and start the local server."),
    ),
    ProviderInfo(
        id="openai-compatible",
        label=N_("OpenAI-compatible server"),  # tr: a choice of service: any server that works like OpenAI's
        key_name="openai-compatible",
        default_model="",
        fast_model="",
        models=(),
        note=N_("Any server that speaks the OpenAI chat API. Enter its address; the key is optional."),
    ),
    ProviderInfo(
        id="demo",
        label=N_("Demo (no key)"),  # tr: a choice of service: a scripted practice run that needs no key
        key_name=None,
        default_model="",
        fast_model="",
        models=(),
        local=True,
        note=N_("A scripted practice run. No key, no internet, and nothing is sent anywhere."),
    ),
)

_ALIASES = {
    "fake": "demo",
    "claude": "anthropic",
    "google": "gemini",
    "lm-studio": "lmstudio",
    "lm_studio": "lmstudio",
    "openai_compatible": "openai-compatible",
    "compatible": "openai-compatible",
    "custom": "openai-compatible",
}

_BY_ID = {row.id: row for row in CATALOG}


def canonical_vendor(vendor: str) -> str:
    v = (vendor or "").strip().lower()
    return _ALIASES.get(v, v)


def info(vendor: str) -> ProviderInfo | None:
    """The catalogue row for a vendor id (aliases such as ``fake`` are accepted)."""
    return _BY_ID.get(canonical_vendor(vendor))


def split_spec(spec: str) -> tuple[str, str]:
    """``"vendor:model"`` -> (canonical vendor, model). The model may itself contain colons."""
    vendor, _, model = (spec or "").strip().partition(":")
    return canonical_vendor(vendor), model.strip()


PLANNER_SPEEDS: tuple[str, ...] = ("fast", "balanced", "careful")
_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def planner_profile(spec: str, settings: Any, speed: str | None = None, *,
                    fast_spec: Callable[[str], str] | None = None) -> tuple[str, str]:
    """(model spec, effort) the planner uses at a speed ("fast", "balanced", "careful").

    * fast: the vendor's fast model (``fast_spec_for``) at low effort. (Its least thinking,
      "minimal", was measured to type a full name into a "First name" field; "low" got the same
      form right.) Only a model of the same vendor is used, so the screen never goes to a service
      the user did not pick for planning; with no such model, the main model at low effort.
    * balanced: the main model at ``settings.effort`` (low by default).
    * careful: the main model one level of thinking above that, at least medium.

    Unknown speeds count as balanced. The adapters clamp the effort to what each model accepts.
    ``fast_spec`` replaces ``fast_spec_for`` (the controller and tests pass their own).
    """
    speed = speed if speed in PLANNER_SPEEDS else (getattr(settings, "planner_speed", "") or "balanced")
    if speed not in PLANNER_SPEEDS:
        speed = "balanced"
    effort = getattr(settings, "effort", "") or "low"
    if effort not in _EFFORTS:
        effort = "low"
    if speed == "careful":
        i = max(_EFFORTS.index(effort) + 1, _EFFORTS.index("medium"))
        return spec, _EFFORTS[min(i, _EFFORTS.index("high"))]
    if speed == "fast":
        fast = fast_spec(spec) if fast_spec is not None else fast_spec_for(spec, settings)
        if fast and fast != spec and split_spec(fast)[0] == split_spec(spec)[0]:
            return fast, "low"
        return spec, "low"
    return spec, effort


_CLOUD_SUFFIXES = (":cloud", "-cloud")  # Ollama's models that run on Ollama's servers, not this PC


def runs_online(spec: str) -> bool:
    """One of Ollama's own cloud models: picked in Ollama on this PC, answered by Ollama's servers."""
    return (spec or "").strip().casefold().endswith(_CLOUD_SUFFIXES)


def _host_of(url: str) -> str:
    from urllib.parse import urlsplit

    try:
        return (urlsplit((url or "").strip()).hostname or "").strip("[]").rstrip(".").lower()
    except ValueError:
        return ""


def _own_network_host(host: str) -> bool:
    """This PC or the user's own network: loopback, a private or link-local address, or a bare name or
    ``.local`` / ``.lan`` name a home network gives a machine. Pure: no DNS."""
    import ipaddress

    if not host:
        return False
    if host == "localhost" or host.endswith((".localhost", ".local", ".lan", ".home.arpa", ".internal")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." not in host and ":" not in host  # "nas", "gpu-box": a name on the local network
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_private or ip.is_link_local


def self_hosted(spec: str, settings: Any) -> bool:
    """Whether ``spec`` is answered by the user's own machine rather than a cloud service: the demo,
    Ollama or LM Studio (not one of Ollama's cloud models), or an OpenAI-compatible server at this PC's
    or the local network's address. With such a model nothing may send the screen, the voice or
    history to a cloud service on the side (a left-over fast model, a conversation engine)."""
    vendor, _model = split_spec(spec)
    if vendor == "demo":
        return True
    if vendor in ("ollama", "lmstudio"):
        return not runs_online(spec)
    if vendor == "openai-compatible":
        urls = getattr(settings, "base_urls", None) or {}
        address = str(urls.get("openai-compatible") or urls.get("compatible") or "").strip()
        return _own_network_host(_host_of(address))
    return False


def fast_spec_for(spec: str, settings: Any) -> str:
    """The model to use for quick checks.

    ``settings.fast_provider`` when the user set one, else the vendor's fast
    model, else ``spec`` itself. The screen goes to quick checks too, so a fast
    model is used only where it cannot reach a service the user did not pick:
    one of the same vendor as ``spec``, or one on the user's own machine. With
    a model on this PC only another self-hosted one is used. A fast model of
    another cloud service is ignored (it may be left over from an earlier
    provider; Settings never says the screen goes there).
    """
    vendor, _model = split_spec(spec)
    row = info(vendor)
    chosen = (getattr(settings, "fast_provider", "") or "").strip()
    if chosen:
        if self_hosted(spec, settings):
            usable = self_hosted(chosen, settings)
        else:
            usable = split_spec(chosen)[0] == vendor or self_hosted(chosen, settings)
        if usable:
            return chosen
    if row is not None and row.fast_model:
        return f"{row.id}:{row.fast_model}"
    return spec
