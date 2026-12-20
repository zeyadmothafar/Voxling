"""The spoken language stays put: only the user asking to be spoken to in another language changes it.

On 20 Dec an English speaker asked, in English, for an email body in Arabic; every line Voxling said after
that was Arabic. Writing content in another language pulled the native-audio model into speaking it. Three
things hold it now (``LiveSession`` uses them):

- a note with the request: a user line that names another language for content ("in Arabic", "بالعربي",
  "translate to French") goes to the model with "write the text in Arabic, but keep speaking English";
- a drift catch: the model's own words are watched, and a turn in another language than the conversation's
  gets one correction at once ("You are speaking Arabic. Speak English to the user ...");
- a real request ("talk to me in Arabic", "كلمني بالعربي") still switches (``prompt.asked_language``).

Only text helpers live here; the session keeps the state.
"""
from __future__ import annotations

import re

from .prompt import language_name

DRIFT_LETTERS = 16  # fewer letters than this (after names, quotes and file names are taken out) say nothing
DRIFT_FIXES = 2  # corrections for one request at most: a model that keeps drifting is left to the user
ENGLISH_REPLIES = 2  # Voxling answered the user's English lines in English this often: the user speaks English

_QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”|«[^»]*»|„[^“”]*[“”]|'[^'\s][^']*[^'\s]'(?!\w)")
# File names, addresses, paths, e-mail and anything with a digit: names, never the language spoken.
_NAME_LIKE = re.compile(r"\S*[@/\\_\d]\S*|\S+\.[A-Za-z]{2,5}\b")

# The user asks about a language itself: the answer may say words of it ("how do you say thanks in Arabic?").
_LANGUAGE_QUESTION = re.compile(
    r"\b(how\s+(do|would|can)\s+(you|i|we)\s+(say|write|spell|pronounce)|how\s+to\s+(say|write|spell|pronounce)|"
    r"what\s+(does|do|is)\b.*\b(mean|meaning|means)\b|translat\w*\s+(of|for)\b|teach\s+me|pronoun\w*|"
    r"dialect|accent|phrase(s)?\s+in\b|word(s)?\s+(for|in)\b)", re.I)
_ARABIC_LANGUAGE_QUESTION = re.compile(r"(كيف\s+(اقول|تقول|نقول|اكتب|تكتب|تنطق)|ازاي\s+(اقول|تقول)|"
                                       r"(شو|ايش|وش|ايه|إيه|ما)\s+(يعني|معني|معنى)|يعني\s+(ايه|إيه|ايش|شو)|"
                                       r"معنى|معني|علمني|لهجه|لهجة|نطق)")


def spoken_part(text: str) -> str:
    """What the model said, without the parts that are names: quoted text, file names, addresses."""
    return " ".join(_NAME_LIKE.sub(" ", _QUOTED.sub(" ", str(text or ""))).split())


def letters(text: str) -> int:
    return sum(1 for ch in str(text or "") if ch.isalpha())


def language_question(line: str) -> bool:
    """The user asks about a language or a dialect itself: words of it in the answer are not drift."""
    text = str(line or "")
    return bool(_LANGUAGE_QUESTION.search(text) or _ARABIC_LANGUAGE_QUESTION.search(text))


def same_script_family(a: str, b: str) -> bool:
    """Arabic, Persian and Urdu share a script: an Iraqi گ is not a switch to Persian."""
    return {a, b} <= {"ar", "fa", "ur"}


def content_note(code: str, speak: str) -> str:
    """The note sent with a request for text in another language."""
    name = language_name(code) or code
    keep = speak or "the language the user speaks to you"
    return (f"[Voxling] Write the text the user asked for in {name}, but keep speaking {keep} to the user. "
            f"Writing {name} text is not a request to speak {name}.")


def drift_note(found: str, speak: str) -> str:
    """The correction sent when the model's own words are in another language than the conversation's."""
    name = language_name(found) or found
    return (f"[Voxling] You are speaking {name}. Speak {speak} to the user; only the text you write may be {name}. "
            f"Carry on in {speak.split(' (')[0]} from where you were, without apologising.")


def result_reminder(content: str, speak: str) -> str:
    """Added to a tool result's ``answer_in`` while the model writes text in another language."""
    name = language_name(content) or content
    return f" Only the text you write is in {name}; speak {speak} to the user."
