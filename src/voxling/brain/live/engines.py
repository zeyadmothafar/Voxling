"""Which engine a live conversation uses: it follows the provider the user picked.

Gemini (Gemini Live) and OpenAI (the Realtime API) can hold a spoken conversation. With another
cloud provider (Claude, Groq, OpenRouter, a compatible server), a conversation uses a saved Gemini
key, or else a saved OpenAI key, and the Settings page says so. With a model on this PC (Ollama,
LM Studio) no conversation starts: the voice and the screen would leave the PC.
"""
from __future__ import annotations

from typing import Any

from ...core.text import N_, fmt

LIVE_VENDORS = ("gemini", "openai")  # providers with a speech-to-speech model Voxling can drive
LABELS = {"gemini": "Google Gemini", "openai": "OpenAI"}
GEMINI_DEFAULT = "gemini-4-live"


def _has_key(secrets: Any, vendor: str) -> bool:
    try:
        from ..providers.base import read_key

        return bool(read_key(secrets, vendor))
    except Exception:  # noqa: BLE001 - no key store: say no
        return False


def _vendor(settings: Any) -> str:
    """The provider's vendor id, aliases ("google", "fake", "lm-studio") made canonical."""
    from ..providers.catalog import canonical_vendor

    return canonical_vendor(settings.vendor())


def _local(settings: Any) -> bool:
    """The user's model is self-hosted (Ollama, LM Studio, a compatible server on their own machine):
    a conversation would send the voice and the screen to a cloud service instead. The demo is not
    counted: its practice conversation is scripted and never leaves the PC."""
    from ..providers.catalog import self_hosted

    vendor = _vendor(settings)
    if vendor == "demo":
        return False
    # Ollama and LM Studio count even with one of Ollama's cloud models: the user picked a model app
    # on their PC, not Google or OpenAI.
    return vendor in ("ollama", "lmstudio") or self_hosted(getattr(settings, "provider", "") or "", settings)


def conversation_vendor(settings: Any, secrets: Any) -> str:
    """"gemini", "openai", or "" when no conversation can start with this provider."""
    vendor = _vendor(settings)
    if vendor in LIVE_VENDORS:
        return vendor
    if _local(settings):
        return ""
    for candidate in LIVE_VENDORS:  # another cloud provider: a saved Gemini key, then an OpenAI one
        if _has_key(secrets, candidate):
            return candidate
    return ""


def openai_models() -> tuple[str, ...]:
    try:
        from .openai_realtime import MODELS

        return tuple(MODELS)
    except Exception:  # noqa: BLE001 - the module is not there yet
        return ("gpt-realtime-2.1", "gpt-realtime-2.1-mini")


def models_for(vendor: str) -> tuple[str, ...]:
    """The conversation models offered for a vendor, the recommended one first."""
    if vendor == "gemini":
        return (GEMINI_DEFAULT, "gemini-live-1")
    if vendor == "openai":
        return openai_models()
    return ()


def model_for(settings: Any, vendor: str) -> str:
    """The conversation model the user chose for this vendor, or its default."""
    if vendor == "gemini":
        return (getattr(settings, "live_model", "") or GEMINI_DEFAULT).strip()
    chosen = (getattr(settings, "live_models", {}) or {}).get(vendor, "")
    return (chosen or (models_for(vendor) or ("",))[0]).strip()


def set_model(settings: Any, vendor: str, model: str) -> None:
    model = (model or "").strip()
    if vendor == "gemini":
        settings.live_model = model or GEMINI_DEFAULT
        return
    models = dict(getattr(settings, "live_models", {}) or {})
    if model:
        models[vendor] = model
    else:
        models.pop(vendor, None)
    settings.live_models = models


def note(settings: Any, secrets: Any) -> str:
    """One plain sentence (English, wrapped for translation) on what a conversation uses right now."""
    vendor = _vendor(settings)
    live = conversation_vendor(settings, secrets)
    if live and live == vendor:
        return fmt("Conversations use {service}, your chosen provider.", service=LABELS[live])
    if live:
        return fmt("Your provider can't hold a spoken conversation, so conversations use your saved {service} key.",
                   service=LABELS[live])
    if _local(settings):
        return N_("Conversations aren't available with a model on this PC: they would send your voice and screen "
                  "online. Hold the shortcut to talk instead.")
    return N_("Your provider can't hold a spoken conversation. Save a Gemini or OpenAI key to talk freely, or hold "
              "the shortcut to talk.")


def make_conversation_backend(settings: Any, secrets: Any):
    """The live backend for the user's provider. Raises ProviderError when none can be used."""
    from ..providers.base import ProviderError

    vendor = conversation_vendor(settings, secrets)
    if vendor == "openai":
        from .openai_realtime import make_openai_live_backend

        return make_openai_live_backend(settings, secrets)
    if vendor == "gemini":
        from .gemini import make_live_backend

        return make_live_backend(settings, secrets)
    raise ProviderError(N_("Your provider can't hold a spoken conversation."), status=400,
                        hint=N_("Save a Gemini or OpenAI key in Settings > Your key, or choose \"Hold to talk\" in "
                                "Settings > Conversation."))
