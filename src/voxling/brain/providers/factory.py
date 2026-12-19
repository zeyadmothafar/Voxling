"""Turning a ``"vendor:model"`` spec into a provider, and listing a vendor's models.

Adapters are imported only when asked for, so loading the catalogue never
pulls in an SDK.
"""
from __future__ import annotations

from typing import Any

from ...core.text import N_, fmt, marked
from ...core.types import Provider, ProviderInfo
from .base import base_url_for, log, make_error, read_key
from .catalog import CATALOG, info, split_spec


def _missing_key(row: ProviderInfo):
    if row.key_url:
        hint = fmt("Add your key in Settings > Your key. You can create one at {url}.", url=row.key_url)  # tr: hint under an error
    else:
        hint = N_("Add your key in Settings > Your key.")  # tr: hint under an error
    return make_error(fmt("No {service} key is saved.", service=marked(row.label)), status=401, hint=hint)


def _unknown_vendor(vendor: str):
    known = ", ".join(row.id for row in CATALOG)
    return make_error(
        fmt('Voxling does not know the provider "{vendor}".', vendor=vendor),
        hint=fmt("Pick one in Settings > Your key. Known providers: {known}.", known=known),  # tr: {known} is a list of ids such as gemini, openai
    )


def _build(vendor: str, model: str, settings: Any, secrets: Any, *, key: str = "", for_listing: bool = False) -> Any:
    """Construct the adapter for a canonical vendor id. Raises ProviderError."""
    row = info(vendor)
    if row is None:
        raise _unknown_vendor(vendor)
    model = model or row.default_model

    if vendor == "demo":
        from .fake import FakeProvider

        return FakeProvider(name="demo:")

    if vendor == "anthropic":
        from .anthropic_provider import LABEL, AnthropicProvider

        overrides = getattr(settings, "base_urls", None) or {}
        base_url = base_url_for(vendor, LABEL, settings, "") if (overrides.get(vendor) or "").strip() else ""
        # No saved key is fine: the SDK then looks for ANTHROPIC_API_KEY or an `ant auth login` profile.
        return AnthropicProvider(model, key=read_key(secrets, row.key_name, key), base_url=base_url)

    if vendor == "openai":
        from .openai_provider import DEFAULT_BASE_URL, LABEL, OpenAIProvider

        api_key = read_key(secrets, row.key_name, key)
        if not api_key:
            raise _missing_key(row)
        return OpenAIProvider(model, key=api_key, base_url=base_url_for(vendor, LABEL, settings, DEFAULT_BASE_URL))

    if vendor == "gemini":
        from .gemini_provider import DEFAULT_BASE_URL, LABEL, GeminiProvider

        api_key = read_key(secrets, row.key_name, key)
        if not api_key:
            raise _missing_key(row)
        return GeminiProvider(model, key=api_key, base_url=base_url_for(vendor, LABEL, settings, DEFAULT_BASE_URL))

    from .compatible import PROFILES, CompatibleProvider

    profile = PROFILES[vendor]
    overrides = getattr(settings, "base_urls", None) or {}
    if not profile.base_url and not (overrides.get(vendor) or "").strip():
        raise make_error(
            N_("No address is set for the OpenAI-compatible server."),
            hint=N_("Enter its base URL in Settings > Your key, for example https://example.com/v1."),
        )
    base_url = base_url_for(vendor, profile.label, settings, profile.base_url)
    api_key = read_key(secrets, row.key_name, key)
    if profile.needs_key and not api_key:
        raise _missing_key(row)
    if not model and not profile.local and not for_listing:
        raise make_error(
            fmt("No model is chosen for {service}.", service=marked(profile.label)),
            hint=N_("Type the model name in Settings > Your key."),
        )
    return CompatibleProvider(vendor, model, base_url=base_url, key=api_key)


def make_provider(spec: str, settings: Any, secrets: Any) -> Provider:
    """The provider for a ``"vendor:model"`` spec.

    Raises ProviderError with a hint when the vendor is unknown, its key is
    missing, or its address is unusable. Nothing is sent over the network here.
    """
    vendor, model = split_spec(spec)
    if not vendor:
        raise make_error(N_("No model is chosen."), hint=N_("Pick a provider and a model in Settings > Your key."))
    return _build(vendor, model, settings, secrets)


async def list_models(vendor: str, settings: Any, secrets: Any, key: str = "") -> list[str]:
    """Model ids the vendor offers for planning, best first.

    Asks the vendor's model-list endpoint (with ``key`` if given, else the saved
    key). On any failure, including a missing key, returns the catalogue's
    suggestions instead, so the UI always has something to show.
    """
    vendor, _ = split_spec(vendor)
    row = info(vendor)
    if row is None:
        return []
    suggestions = list(row.models)
    if vendor == "demo":
        return suggestions
    provider = None
    try:
        provider = _build(vendor, "", settings, secrets, key=key, for_listing=True)
        found = [m for m in await provider.list_models() if m]
    except Exception as exc:  # a list is a convenience: never fail the settings page over it
        log.info("model list for %s unavailable (%s); using suggestions", vendor, type(exc).__name__)
        return suggestions
    finally:
        if provider is not None:
            try:
                await provider.aclose()
            except Exception:
                pass
    if not found:
        return suggestions
    # Keep the recommended models on top when the vendor really offers them.
    top = [m for m in suggestions if m in found]
    return top + [m for m in found if m not in top]
