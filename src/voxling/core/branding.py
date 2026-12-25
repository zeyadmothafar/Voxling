"""What a Voxling subscriber sees of the AI behind Voxling: only "Voxling".

A subscriber (a Voxling key is saved, ``core.subscription.is_subscriber``) pays Voxling for a plan; the
models and companies Voxling uses behind it are Voxling's business, so no window, notice, spoken error
or answer names them (the founder's reason: subscribers should not start comparing those models' prices
with the plans). Someone who brings their own key sees everything as before: every function here leaves
their text exactly as it was.

**One place decides.** ``is_subscriber(where)`` answers for a context (``ctx.secrets``), a key store or
None. ``public_name(vendor, model, subscriber=...)`` is "Voxling" for a subscriber and the real name
otherwise. ``neutral_notice(message, hint)`` turns a notice that names a service (in English, before it
is translated) into Voxling's own words of the same kind: a key problem, the allowance, the connection,
the voice. ``scrub_names`` is the blunt tool for technical English (the doctor's output): every model id
and service name becomes "Voxling".

The user's own apps (Codex, Claude Code, Grok Build, Antigravity in Connections) keep their names: they
are not Voxling's engine, so nothing here is applied to them. The log (``voxling.log``) keeps model names:
it stays on this PC and is for fixing problems.

Imports nothing heavy (no Qt).
"""
from __future__ import annotations

import re
from typing import Any

from .text import N_

PUBLIC_NAME = "Voxling"  # what a subscriber reads for the AI behind Voxling (a brand name: never translated)

# Products of these companies that are not the AI behind Voxling (the user's own apps and files) keep their name.
_GOOGLE_APPS = r"(?:Chrome|Drive|Docs|Sheets|Slides|Calendar|Maps|Photos|Meet|Keep|Forms|Play|Translate)"
# A service, company or model family name, as a user would read it in a sentence.
VENDOR_WORDS = re.compile(
    rf"\b(?:Gemini Live|OpenAI Realtime|Google(?!\s+{_GOOGLE_APPS}\b)|Gemini|OpenAI|ChatGPT|GPT|Claude|Anthropic|Groq|OpenRouter|Cloudflare|"
    r"Workers AI|Clef|Whisper|Ollama|LM Studio|Mistral|DeepSeek|Qwen|Llama|Realtime|AI Studio)\b")
# A model id ("gemini-4-live", "gpt-4o-mini-transcribe", "claude-opus-5-5", "whisper-large-v3-turbo") or a
# provider spec ("gemini:gemini-4-flash", "openai:gpt-6").
MODEL_IDS = re.compile(
    r"\b(?:(?:gemini|openai|anthropic|groq|openrouter|ollama|lmstudio|cloudflare|openai-compatible):[\w./@:-]+"
    r"|(?:gemini|gpt|claude|whisper|llama|qwen|mistral|deepseek|clef|chatgpt)-[\w.:-]+"
    r"|o\d(?:-[\w.]+)?|@cf/[\w./-]+)", re.I)


def is_subscriber(where: Any) -> bool:
    """A Voxling key is saved. ``where``: a context with ``.secrets``, a key store, or None (no)."""
    from .subscription import is_subscriber as has_key

    if where is None:
        return False
    secrets = getattr(where, "secrets", where) if not hasattr(where, "get") else where
    return has_key(secrets)


def names_vendor(text: str) -> bool:
    """``text`` names a service, company or model behind Voxling."""
    return bool(text) and bool(VENDOR_WORDS.search(text) or MODEL_IDS.search(text))


def public_name(vendor: str, model: str = "", *, subscriber: bool) -> str:
    """The name to show for the AI that does a job: "Voxling" for a subscriber; otherwise the service's
    own label, with the model after it when one is given ("Google Gemini · gemini-4-live")."""
    if subscriber:
        return PUBLIC_NAME
    label = vendor
    try:
        from ..brain.providers.catalog import info

        row = info(vendor)
        label = row.label if row is not None else vendor
    except Exception:  # noqa: BLE001 - the catalogue is not there (a stripped build, a test)
        pass
    return f"{label} · {model}" if model else label


def scrub_names(text: str) -> str:
    """Technical English with every model id and service name replaced by "Voxling" (the doctor's lines)."""
    if not text:
        return text
    out = MODEL_IDS.sub(PUBLIC_NAME, text)
    out = VENDOR_WORDS.sub(PUBLIC_NAME, out)
    out = re.sub(r"\bVoxling(?:[\s/·,(-]+Voxling\b\)?)+", PUBLIC_NAME, out)  # "Voxling (Voxling)" -> "Voxling"
    return out


# --------------------------------------------------------------------------- notices, errors and hints

# Each kind of problem in Voxling's own words (English: the interface translates them, like every notice).
KEY = (N_("Voxling could not use your subscription key."),  # tr: a notice for a subscriber
       N_("Check your Voxling key in Settings > Your key."))  # tr: a hint for a subscriber; keep "Settings > Your key" as the page is named
ALLOWANCE = (N_("You have used this month's allowance for now."),  # tr: a notice for a subscriber: the plan's monthly allowance is used up
             N_("Settings > Spending shows when it starts again."))  # tr: a hint for a subscriber
VOICE = (N_("Voxling's voice did not accept the voice or language setting."),  # tr: a notice for a subscriber
         N_("Pick another voice or language in Settings > Conversation."))  # tr: a hint for a subscriber
TIMEOUT = (N_("Voxling's service did not answer in time."),  # tr: a notice for a subscriber
           N_("Check your internet connection and try again."))
NETWORK = (N_("The connection to Voxling's service was lost."),  # tr: a notice for a subscriber
           N_("Check your internet connection, then try again."))
ENDED = (N_("Voxling's service ended the conversation."),  # tr: a notice for a subscriber
         N_("Start the conversation again."))
DECLINED = (N_("Voxling declined this request. Nothing more was done."),  # tr: a notice for a subscriber
            "")
TROUBLE = (N_("Voxling's service is having trouble right now."),  # tr: a notice for a subscriber
           N_("Try again in a moment."))
VOICE_FELL_BACK = N_("Voxling's voice did not answer, so a Windows voice spoke instead.")  # tr: a subscriber's voice test

_KINDS: tuple[tuple[re.Pattern[str], tuple[str, str]], ...] = (
    (re.compile(r"quota|credit|billing|used up|out of money|plan\b", re.I), ALLOWANCE),
    (re.compile(r"\bkeys?\b|sign-?in|account", re.I), KEY),
    (re.compile(r"voice|language setting", re.I), VOICE),
    (re.compile(r"declined|safety", re.I), DECLINED),
    (re.compile(r"in time|timed? ?out|time limit|too long to answer", re.I), TIMEOUT),
    (re.compile(r"connection|reach|dropped|was lost|internet|network", re.I), NETWORK),
    (re.compile(r"\bended\b|\bclosed\b|continue|nothing was sent", re.I), ENDED),
)
# A hint that sends a subscriber to a choice they do not have (a model, another service).
_OWN_KEY_HINT = re.compile(r"\bmodel\b|another service|Your key and paste|key page|billing", re.I)


def neutral_notice(message: str, hint: str = "") -> tuple[str, str]:
    """A subscriber's notice: the same message and hint when neither names a service; otherwise Voxling's own
    words for that kind of problem. English in, English out (the caller translates)."""
    message, hint = message or "", hint or ""
    if not names_vendor(message):
        if hint and (names_vendor(hint) or _OWN_KEY_HINT.search(hint)):
            return message, _kind(message)[1]  # the message says what went wrong: its kind's hint
        return message, hint
    return _kind(message, hint)


def neutral_sentence(text: str) -> str:
    """One status sentence for a subscriber: as it is, or Voxling's own words when it names a service."""
    return _kind(text)[0] if names_vendor(text) else text


def _kind(text: str, hint: str = "") -> tuple[str, str]:
    """What happened is in the message; the hint is read only when that says nothing. The name of the page in it ("Settings > Your
    key") says nothing about the key: a slow answer was told as a key that could not be used."""
    for said in (text, hint.replace("Settings > Your key", "")):
        for pattern, words in _KINDS:
            if pattern.search(said):
                return words
    return TROUBLE
