"""The spoken language stays put: only the user asking to be spoken to in another language changes it.

On 20 Dec an English speaker asked, in English, for an email body in Arabic; every line Voxling said after
that was Arabic. Writing content in another language pulled the native-audio model into speaking it. Four
things hold it now (``LiveSession`` uses them):

- a note with the request: a user line that names another language for content ("in Arabic", "بالعربي",
  "translate to French") goes to the model with "write the text in Arabic, but keep speaking English";
- a drift catch: the model's own words are watched, and a turn in another language than the conversation's is
  cut off and gets one correction at once ("You are speaking Arabic. Speak English to the user ..."). On 22 Dec
  the correction said only "carry on in English": the model answered the note and dropped the user's question.
  Now it carries their words, and Voxling checks that the next turn answers them (``answer_note``, once);
- the screen notes end with the language to keep (``SCREEN_NOTE`` before it is known): in a live probe an Arabic
  page in front, noted just before an accented English question, got an Arabic answer in 5 of 7 runs, and in 0 of
  11 with that ending (``languageCode`` "en" changed nothing);
- a real request ("talk to me in Arabic", "كلمني بالعربي") still switches (``prompt.asked_language``).

Only text helpers live here; the session keeps the state.
"""
from __future__ import annotations

import re

from .prompt import language_name

DRIFT_LETTERS = 16  # fewer letters than this (after names, quotes and file names are taken out) say nothing
DRIFT_FIXES = 2  # corrections for one request at most: a model that keeps drifting is left to the user
ENGLISH_REPLIES = 2  # Voxling answered the user's English lines in English this often: the user speaks English

_NOT_LATIN = frozenset(("ar", "fa", "ur", "ru", "hi", "zh", "ja", "ko"))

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


def other_script(said: str, code: str) -> bool:
    """The words so far are in a script the language isn't written in: an Arabic start for an English speaker, or
    a Latin one for an Arabic speaker. Latin words that all begin with a capital are names there ("Google
    Chrome ..."), so they say nothing."""
    found = [ch for ch in str(said or "") if ch.isalpha()]
    if not found:
        return False
    latin = sum(1 for ch in found if ch.isascii() or 0xC0 <= ord(ch) <= 0x24F)
    if code in _NOT_LATIN:
        return latin * 2 > len(found) and any(w[0].islower() and w[0].isascii() for w in said.split())
    return latin * 2 < len(found)


# The user says their question got no answer. Only a short line that says little else, and only about a question or
# about them: "you didn't answer Dana's email" is a job.
_UNANSWERED = re.compile(
    r"\byou\s+(?:still\s+|just\s+)?(?:didn'?t|did not|haven'?t|have not|never)\s+(?:(?:really|actually|even|yet)\s+)?"
    r"(?:answer(?:ed)?|repl(?:y|ied)|respond(?:ed)?)"
    r"(?=\s*(?:$|[.!?,]|yet\b|me\b|it\b|that\b|to\s+(?:me|my|that)\b|(?:my|the|that)\s+(?:\w+\s+)?question))"
    r"|(?:^|[.!?,]\s*|\b(?:please|just|you)\s+)answer\s+(?:my|the)\s+question\b|\bwhat\s+about\s+my\s+question\b"
    r"|\bno\s+(?:me\s+)?(?:has\s+)?(?:respondiste|contestaste|respondido|contestado)"
    r"(?=\s*(?:$|[.!?,]|a?\s*(?:mi|la|esa)\s+pregunta|todav[ií]a|a[uú]n))"
    r"|\b(?:responde|contesta)\s+(?:a\s+)?mi\s+pregunta\b"
    r"|(?:\bn'|\bt'|\b(?:tu|vous)\s+)(?:as|avez)\s+(?:toujours\s+)?pas\s+(?:encore\s+)?répondu"
    r"(?=\s*(?:$|[.!?,]|à\s+(?:ma|la|cette)\s+question|à\s+[cç]a))|\bréponds?(?:ez)?\s+à\s+ma\s+question\b"
    r"|\b(?:je|jij|u)\s+(?:hebt|heeft)\s+(?:(?:mij|me|mijn\s+vraag|nog|er|op)\s+)*(?:niet|geen)\s+"
    r"(?:(?:op\s+)?mijn\s+vraag\s+)?(?:beantwoord|geantwoord|antwoord)"
    r"(?=\s*(?:$|[.!?,]|gegeven|op\s+(?:mijn|de|die)\s+vraag))|\bbeantwoord\s+mijn\s+vraag\b", re.I)
_AR_END = r"(?=\s*(?:$|[.,!؟،])|\s+(?:(?:علي|عليا|عليي|عن|على|ع)(?:\s+(?:سوالي|السوال))?|سوالي)\s*(?:$|[.,!؟،]))"
_UNANSWERED_AR = re.compile(
    r"(?:^|\s)(?:(?:(?:ما|لم|مو|مش)\s+(?:جاوبت|جاوبتي|جاوبتني|جاوبتيني|اجبت|اجبتني|تجب|تجبني|تجاوب|تجاوبني|رديت|رديتي|ترد)"
    r"|(?:ما\s*|م)(?:جاوبتش|جاوبتنيش|جاوبتينيش|رديتش|ردتش|جوبتش|جوبتنيش))" + _AR_END +
    r"|(?:جاوب|جاوبي|جاوبني|اجب|رد)\s+(?:(?:علي|عن|على|ع)\s+)?سوالي(?=\s|$|[.,!؟،]))")
UNANSWERED_WORDS = 14  # a longer line carries a request of its own


def says_unanswered(line: str) -> bool:
    """The user says the question they asked was not answered ("you didn't answer my question")."""
    text = " ".join(str(line or "").replace("\u2019", "'").split())
    if not text or len(text.split()) > UNANSWERED_WORDS:
        return False
    if _UNANSWERED.search(text):
        return True
    plain = re.sub(r"[\u064b-\u0652\u0640]", "", text)
    for a, b in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ؤ", "و")):
        plain = plain.replace(a, b)
    return bool(_UNANSWERED_AR.search(plain))


def content_note(code: str, speak: str) -> str:
    """The note sent with a request for text in another language."""
    name = language_name(code) or code
    keep = speak or "the language the user speaks to you"
    return (f"[Voxling] Write the text the user asked for in {name}, but keep speaking {keep} to the user. "
            f"Writing {name} text is not a request to speak {name}.")


_SILENTLY = "Say nothing about the language, don't apologise and don't ask them to repeat."


def _quoted(question: str) -> str:
    return " ".join(str(question or "").split())[:300].replace('"', "'")


def drift_note(found: str, speak: str, question: str = "") -> str:
    """The correction sent when the model's own words are in another language than the conversation's.
    ``question``: the user's words that turn was answering ("" when it was not answering a new line: a job's
    report, a step's result)."""
    name = language_name(found) or found
    plain = speak.split(" (")[0]
    head = f"[Voxling] You are speaking {name}. Speak {speak} to the user; only the text you write may be {name}. "
    if question:
        return (head + f"Your answer was cut off and the user did not hear it. They asked: \"{_quoted(question)}\". "
                f"Answer that now in {plain}, from the start. {_SILENTLY}")
    return (head + f"The user did not hear what you just said: say it again in {plain}, from the start. {_SILENTLY} "
            "Never repeat a step that was already done.")


def answer_note(question: str, speak: str) -> str:
    """Sent once when the turn after a correction, or after "you didn't answer", still gives no answer."""
    where = f" in {speak}" if speak else ""
    return (f"[Voxling] The user is still waiting for the answer to: \"{_quoted(question)}\". Give the answer itself "
            f"now{where}. {_SILENTLY}")


# A screen note lists a window's own words, whatever language they are in. Until the user's language can be named:
SCREEN_NOTE = " (These words are from the screen: answer in the language the user speaks, whatever language they are in.)"


def result_reminder(content: str, speak: str) -> str:
    """Added to a tool result's ``answer_in`` while the model writes text in another language."""
    name = language_name(content) or content
    return f" Only the text you write is in {name}; speak {speak} to the user."
