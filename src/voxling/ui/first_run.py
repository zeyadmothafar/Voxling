"""What the first start needs besides the setup window's own widgets.

* ``looks_like_key``: is this text (usually the clipboard) a key for that
  service? Only a pattern check: the text is never shown, logged or kept.
* ``key_problem`` and ``key_help``: why a key test failed, in four plain
  kinds (a wrong key, no free use left, not available in this country, no
  connection), each with what to do next.
* ``MicCheck``: "say something", with a level meter. It opens the microphone
  only when the user clicks, for a few seconds, and keeps nothing it hears.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

from .i18n import N_, tr

log = logging.getLogger("voxling.ui.first_run")

# Where each service hands out keys, and the shape of its keys. Patterns are
# deliberately strict: a sentence on the clipboard must never look like a key.
KEY_PATTERNS: dict[str, re.Pattern[str]] = {
    "gemini": re.compile(r"AIza[0-9A-Za-z_\-]{35}"),
    "anthropic": re.compile(r"sk-ant-[0-9A-Za-z_\-]{20,200}"),
    "openrouter": re.compile(r"sk-or-[0-9A-Za-z_\-]{20,200}"),
    "openai": re.compile(r"sk-(?!ant-|or-)[0-9A-Za-z_\-]{20,200}"),
    "groq": re.compile(r"gsk_[0-9A-Za-z]{20,200}"),
}

GOOGLE_KEY_URL = "https://aistudio.google.com/apikey"
MIC_PRIVACY_URL = "ms-settings:privacy-microphone"
SOUND_SETTINGS_URL = "ms-settings:sound"


def looks_like_key(text: str | None, vendor: str) -> bool:
    """True when ``text`` is one key for ``vendor`` and nothing else."""
    pattern = KEY_PATTERNS.get(vendor)
    if pattern is None or not text:
        return False
    value = text.strip()
    if len(value) > 240 or any(c.isspace() for c in value):
        return False
    return pattern.fullmatch(value) is not None


# --------------------------------------------------------------------------- a failed key test

# Lower-case pieces of the English sentences a key check can end with (from
# the providers' own errors, which keep the service's words in brackets).
_BILLING_FIRST = ("enable billing", "billing on your project", "free tier is not available")
_REGION = ("location is not supported", "not available in your country", "unsupported_country",
           "country, region, or territory", "not available in your region", "not available in your area",
           "not available where you are", "in your country yet")
_BILLING = ("out of credit", "rate limiting", "rate limit", "billing", "quota", "resource_exhausted",
            "insufficient_quota", "credit")
_KEY = ("rejected the key", "api key not valid", "api_key_invalid", "did not accept this key", "invalid api key",
        "invalid x-api-key", "incorrect api key", "unauthorized", "unauthenticated", "permission_denied")
_NETWORK = ("could not reach", "no connection", "internet", "did not answer in time", "timed out",
            "took too long", "dropped", "no answer yet")

KEY_PROBLEMS: tuple[str, ...] = ("key", "billing", "region", "network", "other")


def key_problem(message: str) -> str:
    """Which of ``KEY_PROBLEMS`` the result of a failed key test describes.
    ``message`` is the sentence from ``keyCheckResult`` (English, before ``tr``)."""
    text = (message or "").lower()
    if any(w in text for w in _BILLING_FIRST):
        return "billing"
    if any(w in text for w in _REGION):
        return "region"
    if any(w in text for w in _BILLING):
        return "billing"
    if any(w in text for w in _KEY):
        return "key"
    if any(w in text for w in _NETWORK):
        return "network"
    return "other"


# What the user reads for each kind: a short line and what to do next. English
# here, shown through ``tr``. {service} is the service's name, such as Google.
KEY_HELP: dict[str, tuple[str, str]] = {
    "key": (N_("{service} did not accept this key."),  # tr: {service} is a service such as Google
            N_("Copy it again and paste the whole key.")),
    "billing": (N_("This key has no free use left right now."),
                N_("Wait a minute and test again. If it keeps happening, turn on billing for the key on the page "
                   "where you made it.")),
    "region": (N_("{service} does not offer this in your country yet."),  # tr: {service} is a service such as Google
               N_("Choose another service under Other options, or try Voxling without a key for now.")),
    "network": (N_("Voxling could not reach {service}."),  # tr: {service} is a service such as Google
                N_("Check that this PC is online, then test again.")),
    "other": (N_("The key could not be checked."),
              N_("Test again in a moment. If it still fails, choose another service under Other options.")),
}


GOOGLE_KEY_HINT = N_("Copy it again and paste the whole key. A Google key starts with AIza.")  # tr: AIza are the first letters of every Google key; keep them as they are


def key_help(problem: str, service: str, vendor: str = "") -> tuple[str, str]:
    """(message, what to do), in the interface language."""
    message, hint = KEY_HELP.get(problem, KEY_HELP["other"])
    if problem == "key" and vendor == "gemini":
        hint = GOOGLE_KEY_HINT
    return tr(message, service=service), tr(hint)


# --------------------------------------------------------------------------- the microphone check

MIC_OUTCOMES: tuple[str, ...] = ("heard", "quiet", "no-mic", "blocked", "error", "cancelled")


def _default_recorder() -> Any:
    from ..voice import MicRecorder  # type: ignore[attr-defined]

    return MicRecorder()


def _default_available() -> tuple[bool, str]:
    from ..voice import MicRecorder  # type: ignore[attr-defined]

    return MicRecorder.available()


class MicCheck(QObject):
    """Listen for a few seconds and say whether a voice came through.

    ``level`` carries the loudness (0..1) about 20 times a second. ``finished``
    carries one of ``MIC_OUTCOMES`` and a sentence in English for ``tr`` (empty
    for "heard" and "quiet": the caller has its own words for those). The
    microphone closes as soon as a voice is heard or the time is up, and the
    sound is thrown away."""

    level = Signal(float)
    finished = Signal(str, str)

    SECONDS = 7.0
    HEARD = 0.34  # a level speech reaches and room noise does not (see voice.mic.level_from_db)
    HEARD_BLOCKS = 4  # about 0.2 s of it

    def __init__(self, parent: QObject | None = None, *,
                 recorder: Callable[[], Any] | None = None,
                 available: Callable[[], tuple[bool, str]] | None = None) -> None:
        super().__init__(parent)
        self._recorder = recorder or _default_recorder
        self._available = available or _default_available
        self._running = False
        self._cancel = threading.Event()
        self._loud = 0
        self._peak = 0.0

    def running(self) -> bool:
        return self._running

    def start(self) -> None:
        """Begin listening on a worker thread (opening a microphone can take a moment)."""
        if self._running:
            return
        self._running = True
        self._cancel.clear()
        threading.Thread(target=self.run, name="voxling-mic-check", daemon=True).start()

    def cancel(self) -> None:
        self._cancel.set()

    def _on_level(self, value: float) -> None:
        value = max(0.0, min(1.0, float(value)))
        self._peak = max(self._peak, value)
        self._loud = self._loud + 1 if value >= self.HEARD else max(0, self._loud - 1)
        self.level.emit(value)

    def run(self) -> None:
        """The whole check, start to finish (tests call it directly)."""
        self._running = True
        self._loud, self._peak = 0, 0.0
        try:
            outcome, sentence = self._listen()
        except Exception:  # never let a check take the setup window down
            log.warning("the microphone check failed", exc_info=True)
            outcome, sentence = "error", N_("Could not check for a microphone.")
        self._running = False
        self.finished.emit(outcome, sentence)

    def _listen(self) -> tuple[str, str]:
        from ..voice.mic import NO_MIC, MicError

        try:
            ok, message = self._available()
        except Exception:
            ok, message = False, NO_MIC
        if not ok:
            return "no-mic", str(message or NO_MIC)
        rec = self._recorder()
        try:
            rec.start(on_level=self._on_level)
        except MicError as exc:
            return ("no-mic" if str(exc) == NO_MIC else "blocked"), str(exc)
        deadline = time.monotonic() + self.SECONDS
        try:
            while time.monotonic() < deadline and not self._cancel.is_set():
                if self._loud >= self.HEARD_BLOCKS:
                    break
                time.sleep(0.05)
        finally:
            try:
                rec.stop()  # the sound is dropped here: nothing is kept or sent
            except MicError as exc:
                if self._loud < self.HEARD_BLOCKS:
                    return "blocked", str(exc)
            except Exception:
                log.debug("stopping the microphone check failed", exc_info=True)
        if self._cancel.is_set() and self._loud < self.HEARD_BLOCKS:
            return "cancelled", ""
        return ("heard", "") if self._loud >= self.HEARD_BLOCKS else ("quiet", "")
