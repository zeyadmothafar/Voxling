"""Model providers: thin streaming adapters and the catalogue the UI shows.

    from voxling.brain.providers import make_provider, fast_spec_for, CATALOG, info, list_models, FakeProvider

Importing this package is cheap: adapters (and the Anthropic SDK) load only
when ``make_provider`` or ``list_models`` needs them.
"""
from __future__ import annotations

from .base import close_shared_clients
from .catalog import CATALOG, PLANNER_SPEEDS, canonical_vendor, fast_spec_for, info, planner_profile, split_spec
from .factory import list_models, make_provider
from .fake import FakeProvider

__all__ = [
    "CATALOG",
    "PLANNER_SPEEDS",
    "FakeProvider",
    "canonical_vendor",
    "close_shared_clients",
    "fast_spec_for",
    "info",
    "list_models",
    "make_provider",
    "planner_profile",
    "split_spec",
]
