"""What the AI services charge for the calls Voxling makes outside a conversation: typed tasks,
checks, the screen worker and pictures. (A conversation's own prices are in ``brain.live.base``
for Gemini Live and ``brain.live.openai_realtime`` for OpenAI Realtime.)

Every amount is an estimate from these tables, not the provider's bill: providers round, add
tiers and change prices. Models on this PC (Ollama, LM Studio, a server on the user's own
network, the demo) cost $0.

Checked 2026-12-18 against the providers' own public pricing pages, standard paid tier:
- Google: https://aistudio.google.com/docs/pricing
- OpenAI: https://developers.openai.com/api/docs/pricing and .../docs/models/<id>
- Anthropic: https://platform.claude.com/docs/en/about-claude/pricing
- Groq: https://console.groq.com/docs/models
Long-context rates (OpenAI above 272k input tokens, Claude Haiku above 100k) are not modelled:
Voxling's requests stay far below them. Google lists gemini-3.8-flash at twice these prices from
2027-01-01; the table keeps the higher, later price so the estimate never runs low.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from ..core import spending
from ..core.types import Usage
from .providers.catalog import self_hosted, split_spec

log = logging.getLogger("voxling.prices")


@dataclass(frozen=True)
class TextPrice:
    """USD per million tokens. ``cached`` None: cached input costs the full input price."""

    input: float
    output: float
    cached: float | None = None


TEXT_PRICES: dict[str, TextPrice] = {
    # Google (Gemini API)
    "gemini-4-carbon": TextPrice(4.00, 20.00, 0.20),
    # Checked on Google's pricing page 22 Dec 2026 ("Planning model" can be neon): $3 in, $15 out (thinking
    # included), $0.15 cached; implicit caching only; cache writes cost 1.25x input from 12 Jan 2027.
    "gemini-4-neon": TextPrice(3.00, 15.00, 0.15),
    "gemini-4-hydrogen": TextPrice(1.50, 7.50, 0.075),
    "gemini-3.8-flash": TextPrice(1.50, 7.50, 0.15),  # $0.75 / $3.75 until 2026-12-31
    "gemini-3.6-flash": TextPrice(1.50, 7.50, 0.15),  # the same; gemini-3.5-flash is no longer listed
    "gemini-3.5-flash": TextPrice(1.50, 7.50, 0.15),  # not on the page: priced as its listed successor
    "gemini-3.5-flash-lite": TextPrice(0.30, 2.50, 0.03),
    "gemini-decision-2": TextPrice(0.10, 0.0),  # the Decisions API: input tokens only
    "gemini-decision-1": TextPrice(0.10, 0.0),
    # OpenAI
    "gpt-6.3-astra": TextPrice(8.00, 40.00, 0.40),
    "gpt-6.2-sol": TextPrice(2.00, 10.00, 0.10),
    "gpt-6.1-sol": TextPrice(2.00, 10.00, 0.10),
    "gpt-6.1-terra": TextPrice(1.00, 5.00, 0.05),
    "gpt-6-luna": TextPrice(0.10, 0.50, 0.01),
    # Anthropic (cache reads; writes cost a little more than input and are booked as input)
    "claude-opus-5-5": TextPrice(4.00, 20.00, 0.20),
    "claude-sonnet-5-5": TextPrice(2.00, 10.00, 0.10),
    "claude-haiku-5-5": TextPrice(0.10, 0.50, 0.01),
    # Groq
    "qwen/qwen3.8-27b": TextPrice(0.80, 4.00),
}

# A model the table does not know is priced like the dearest of its family, so the estimate
# runs high rather than low; a model nobody knows at a mid-range price.
FAMILY_FALLBACK: tuple[tuple[str, str], ...] = (
    ("claude-opus", "claude-opus-5-5"), ("claude-sonnet", "claude-sonnet-5-5"), ("claude-haiku", "claude-haiku-5-5"),
    ("claude", "claude-opus-5-5"),
    ("gemini-decision", "gemini-decision-2"), ("flash-lite", "gemini-3.5-flash-lite"), ("flash", "gemini-3.8-flash"),
    ("gemini", "gemini-4-carbon"),
    ("luna", "gpt-6-luna"), ("terra", "gpt-6.1-terra"), ("sol", "gpt-6.2-sol"), ("astra", "gpt-6.3-astra"),
    ("gpt", "gpt-6.3-astra"),
)
UNKNOWN = TextPrice(2.00, 10.00)

# Pictures: what one generated image costs (see voxling.skills.images: 1K resolution, medium quality).
# gemini-nano-banana-3: 1,120 output image tokens at $30 per million for a 1K image, plus the prompt
# at $1.50 per million. gpt-image-2.6-flare: OpenAI gives no per-image price for it; its token
# rates equal gpt-image-2's, whose medium-quality image costs $0.053 (1024x1024) to $0.041.
IMAGE_USD: dict[str, float] = {"gemini-nano-banana-3": 0.034, "gpt-image-2.6-flare": 0.053}
IMAGE_UNKNOWN_USD = 0.06


def _bare(model: str) -> str:
    """``"models/gemini-4-neon"``, ``"google/gemini-4-neon"``, ``"anthropic/claude-opus-5.5"`` -> table key."""
    m = (model or "").strip().lower()
    if m.startswith("models/"):
        m = m[len("models/"):]
    if m in TEXT_PRICES:
        return m
    if "/" in m:
        m = m.rsplit("/", 1)[1]
    if m.startswith("claude-"):
        m = re.sub(r"(\d)\.(\d)", r"\1-\2", m)  # OpenRouter writes claude-opus-5.5
        m = re.sub(r"-\d{8}$", "", m)  # dated snapshots
    return m


def text_price(model: str) -> TextPrice:
    m = _bare(model)
    if m in TEXT_PRICES:
        return TEXT_PRICES[m]
    for needle, key in FAMILY_FALLBACK:
        if needle in m:
            return TEXT_PRICES[key]
    return UNKNOWN


def text_cost(model: str, usage: Usage) -> float:
    """USD for one call's tokens. ``usage.input_tokens`` includes the cached ones."""
    p = text_price(model)
    cached = min(max(0, usage.cached_tokens), max(0, usage.input_tokens))
    fresh = max(0, usage.input_tokens) - cached
    cached_price = p.input if p.cached is None else p.cached
    return (fresh * p.input + cached * cached_price + max(0, usage.output_tokens) * p.output) / 1_000_000


def image_cost(model: str) -> float:
    return IMAGE_USD.get((model or "").strip().lower(), IMAGE_UNKNOWN_USD)


def is_free(vendor: str, *, local: bool = False, settings: Any = None) -> bool:
    """Models on this PC or the user's own network, and the demo, cost nothing."""
    if local or vendor in ("demo", "fake", "ollama", "lmstudio"):
        return True
    if vendor == "openai-compatible" and settings is not None:
        return self_hosted(f"{vendor}:", settings)
    return False


def book_call(provider: Any, kind: str | None = None) -> None:
    """Write a provider's last call (``provider.last_usage``) into the spending ledger. Never raises."""
    try:
        vendor = str(getattr(provider, "vendor", "") or split_spec(str(getattr(provider, "name", "")))[0])
        if is_free(vendor, local=bool(getattr(provider, "local", False))):
            return
        if vendor == "openai-compatible" and _own_network(str(getattr(provider, "base_url", "") or "")):
            return
        usage = getattr(provider, "last_usage", None)
        if not isinstance(usage, Usage) or (usage.input_tokens <= 0 and usage.output_tokens <= 0):
            return
        model = str(getattr(provider, "last_model", "") or getattr(provider, "model", "") or "")
        spending.record(kind, f"{vendor}:{model}", text_cost(model, usage),
                        tokens_in=usage.input_tokens, tokens_out=usage.output_tokens)
    except Exception:
        log.warning("booking a provider call failed", exc_info=True)


def _own_network(base_url: str) -> bool:
    from .providers.catalog import _host_of, _own_network_host

    return _own_network_host(_host_of(base_url))
