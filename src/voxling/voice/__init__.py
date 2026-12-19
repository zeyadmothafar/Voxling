"""Voice: microphone capture, speech to text, spoken replies.

    from voxling.voice import make_stt, stt_status, make_tts, list_voices, MicRecorder

Names are loaded on first use, so importing this package stays instant and the
audio libraries are only loaded by the part that needs them.
"""
from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

_EXPORTS = {
    "make_stt": "stt",
    "stt_status": "stt",
    "make_tts": "tts",
    "list_voices": "tts",
    "MicRecorder": "mic",
    "MicError": "mic",
    "trim_silence": "mic",
    "has_speech": "mic",
}
__all__ = sorted(_EXPORTS)

if TYPE_CHECKING:  # for editors and type checkers
    from .mic import MicError, MicRecorder, has_speech, trim_silence
    from .stt import make_stt, stt_status
    from .tts import list_voices, make_tts


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))
