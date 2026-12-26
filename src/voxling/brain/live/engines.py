"""Which engine a live conversation uses: it follows the provider the user picked.

Gemini (Gemini Live) and OpenAI (the Realtime API) hear and speak inside the model. Every other provider
(Claude, Groq, OpenRouter, a compatible server, Ollama, LM Studio) talks through its own chat model, with
separate hearing and speaking (``cascade.py``, parts chosen in ``voice_parts.py``): slower, and Settings
says so. ``Settings.live_engine`` can instead send a conversation to Gemini Live or OpenAI Realtime with
a saved key (never with a model on this PC: the voice and the screen would leave the PC).
"""
from __future__ import annotations

from typing import Any

from ...core.text import N_, fmt, join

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


def worker_provider(settings: Any) -> bool:
    """Jobs of several steps may go to the job worker (``job_worker.py``, Google's models): the user chose Gemini.
    With any other provider the planner does them on that provider's own model, whatever other keys are saved."""
    return _vendor(settings) == "gemini"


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


def conversation_engine(settings: Any, secrets: Any) -> str:
    """"gemini", "openai" (their speech-to-speech models), "own" (the provider's own chat model with
    separate hearing and speaking), or "" for the demo (its practice conversation is scripted)."""
    vendor = _vendor(settings)
    if vendor == "demo":
        return ""
    if _local(settings):
        return "own"  # the automatic choice never sends the voice and the screen of a local model online
    choice = str(getattr(settings, "live_engine", "auto") or "auto").strip().lower()
    if choice in LIVE_VENDORS and (vendor == choice or _has_key(secrets, choice)):
        return choice
    if choice in ("auto", *LIVE_VENDORS) and vendor in LIVE_VENDORS:
        return vendor
    return "own"


def conversation_vendor(settings: Any, secrets: Any) -> str:
    """"gemini" or "openai" when one of their speech-to-speech models holds the conversation, else ""."""
    engine = conversation_engine(settings, secrets)
    return engine if engine in LIVE_VENDORS else ""


def engine_choices(settings: Any, secrets: Any) -> list[str]:
    """The ``live_engine`` values worth offering in Settings for this provider and these keys."""
    if _vendor(settings) == "demo" or _local(settings):
        return []
    out = ["auto"]
    if _vendor(settings) in LIVE_VENDORS:
        out.append("own")
    out += [v for v in LIVE_VENDORS if v != _vendor(settings) and _has_key(secrets, v)]
    if _vendor(settings) not in LIVE_VENDORS and len(out) == 1:
        return []  # nothing to choose: the provider's own model it is
    return out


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
    """Plain sentences (English, wrapped for translation) on what a conversation uses right now."""
    vendor = _vendor(settings)
    engine = conversation_engine(settings, secrets)
    if engine in LIVE_VENDORS and engine == vendor:
        return fmt("Conversations use {service}, your chosen provider.", service=LABELS[engine])
    if engine in LIVE_VENDORS:
        return fmt("Conversations use {service} with your saved key: the quickest way to talk.",
                   service=LABELS[engine])
    if engine == "own":
        from . import voice_parts

        return join(*(line for line in voice_parts.describe(settings, secrets) if line))  # each part translated
    return N_("The demo's practice conversation is scripted and needs no key.")


def make_conversation_backend(settings: Any, secrets: Any):
    """The live backend for the user's provider. Raises ProviderError when none can be used."""
    engine = conversation_engine(settings, secrets)
    if engine == "openai":
        from .openai_realtime import make_openai_live_backend

        return make_openai_live_backend(settings, secrets)
    if engine == "gemini":
        from .gemini import make_live_backend

        return make_live_backend(settings, secrets)
    if engine == "own":
        from .voice_parts import make_cascade_backend

        return make_cascade_backend(settings, secrets)
    from ..providers.base import ProviderError

    raise ProviderError(N_("The demo has no real conversation."), status=400,
                        hint=N_("Pick a provider and save its key in Settings > Your key."))
