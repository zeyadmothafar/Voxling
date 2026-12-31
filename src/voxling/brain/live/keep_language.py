"""The spoken language stays put: only the user asking to be spoken to in another language changes it.

On 20 Dec an English speaker asked, in English, for an email body in Arabic; every line Voxling said after
that was Arabic. Writing content in another language pulled the native-audio model into speaking it. These
things hold it now (``LiveSession`` uses them):

- a note with the request: a user line that names another language for content ("in Arabic", "بالعربي",
  "translate to French") goes to the model with "write the text in Arabic, but keep speaking English";
- a drift catch: the model's own words are watched, and no turn in another language than the conversation's is ever
  played (``wrong_language``). It is cut off and corrected, with the user's question; a second one starts the session
  again with the language pinned and asks the question there (``answer_note``); if that fails too, a notice on the
  screen says so. On 22 Dec there were two corrections a request at most, and the third Arabic answer was played;
- a sentence in Latin letters (Vietnamese to an English speaker, 31 Dec 2026) is wrong when it has everyday words of
  another language and none of its own (``foreign_words``). Names, titles and a quoted word say nothing;
- the user's own line names a language only by words that no close one shares (``line_language``), and once the
  conversation's is known, a line that is merely not recognised changes nothing (``odd_line``);
- its audio waits for its words: gemini-4-live sends the first words with the first audio (48 of 49 turns in the same
  message, once 16 ms later), so an ordinary reply does not wait, and a turn that starts wrong is never heard;
- the screen notes end with the language to keep (``SCREEN_NOTE`` before it is known): in a live probe an Arabic
  page in front, noted just before an accented English question, got an Arabic answer in 5 of 7 runs, and in 0 of
  11 with that ending (``languageCode`` "en" changed nothing);
- a real request ("talk to me in Arabic", "كلمني بالعربي") still switches (``prompt.asked_language``), and an answer
  may be in a language its question asks to hear ("how do you say thanks in Arabic?", ``may_speak``).

The slip itself came from the instruction: ``prompt._OWN_DIALECT``.

Only text helpers live here; the session keeps the state.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from . import foreign_words
from .prompt import (_COMMON_WORDS, _arabic_words, dialect_votes, language_name, languages_in, refused_language,
                     spoken_language)

DRIFT_LETTERS = 16  # fewer letters than this (after names, quotes and file names are taken out) say nothing yet
READ_OUT_LETTERS = 45  # a title or a name in another script, read out inside a sentence, may be this long
FIRST_LETTERS = 48  # by this many letters a turn in the wrong Latin-script language has been told by its words
NOTES = 1  # corrections sent as a note before the session starts again with the language pinned
NOTES_ONLY = 2  # ... and where the service can't start again (OpenAI Realtime, the cascade)
ANY = "*"  # ``may_speak``: whatever language the text on the screen is in
OTHER = "other"  # ``wrong_language``: a language Voxling can't name (a Thai answer, 22 Dec; a Vietnamese one, 31 Dec)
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


_OPEN_QUOTE = re.compile(r"(?:^|\s)[\"“«„][^\"”»]*$")  # a quote whose end has not come yet


def spoken_part(text: str, *, ended: bool = True) -> str:
    """What the model said, without the parts that are names: quoted text, file names, addresses. ``ended``: False
    while its words still come in, when a quote may be open."""
    plain = _QUOTED.sub(" ", unicodedata.normalize("NFC", str(text or "")))
    if not ended:
        plain = _OPEN_QUOTE.sub(" ", plain)
    return " ".join(_NAME_LIKE.sub(" ", plain).split())


def letters(text: str) -> int:
    return sum(1 for ch in str(text or "") if ch.isalpha())


def language_question(line: str) -> bool:
    """The user asks about a language or a dialect itself: words of it in the answer are not drift."""
    text = str(line or "")
    return bool(_LANGUAGE_QUESTION.search(text) or _ARABIC_LANGUAGE_QUESTION.search(text))


def same_script_family(a: str, b: str) -> bool:
    """Arabic, Persian and Urdu share a script: an Iraqi گ is not a switch to Persian."""
    return {a, b} <= {"ar", "fa", "ur"}


# A title or name inside a sentence, the small words between its capitals included.
_SMALL = r"(?:de|da|do|dos|das|del|della|di|der|die|den|dem|des|du|la|le|les|el|los|las|il|van|von|und|et|y|e|en|of|the|in|and|with|to|over|for)"
_CAPITAL = r"[^\W\d_a-zß-öø-ÿ][\w'-]*"
_TITLE = re.compile(rf"(?<=[^\W\d_][ ,:]) ?{_CAPITAL}(?: (?:{_SMALL} )*{_CAPITAL})*(?: {_SMALL}$)?")


def _latin(ch: str) -> bool:
    """A letter of the Latin alphabet, the tone-marked vowels of Vietnamese (U+1E00 to U+1EFF) included."""
    return ch.isascii() or 0xC0 <= ord(ch) <= 0x24F or 0x1E00 <= ord(ch) <= 0x1EFF


def other_script(said: str, code: str) -> bool:
    """The words so far are in a script the language isn't written in: an Arabic start for an English speaker, or
    a Latin one for an Arabic speaker. Latin words that all begin with a capital are names there ("Google
    Chrome ..."), so they say nothing."""
    found = [ch for ch in str(said or "") if ch.isalpha()]
    if not found:
        return False
    latin = sum(1 for ch in found if _latin(ch))
    if code in _NOT_LATIN:
        return latin * 2 > len(found) and any(w[0].islower() and _latin(w[0]) for w in said.split())
    return latin * 2 < len(found)


def in_latin(text: str) -> bool:
    """The line is written in Latin letters ("What's the Bitcoin price?"), whatever language it is in."""
    found = [ch for ch in str(text or "") if ch.isalpha()]
    return len(found) >= 2 and not other_script(text, "en")


def not_latin(code: str) -> bool:
    return code in _NOT_LATIN


_SENTENCE = re.compile(r"[.!?\u061f\u3002\u0964](?=\s|$)")


def _strange_run(said: str, code: str) -> tuple[list[str], bool, bool]:
    """The words at the end that are in another script than the language's: (the words, whether they began a
    sentence, whether anything in the right script came before them)."""
    run: list[str] = []
    begins, own, fresh = False, False, True
    for word in said.split():
        n = letters(word)
        name = code in _NOT_LATIN and _latin(word[0]) and not word[0].islower()  # "Google Chrome" in Arabic
        if n and not name:
            if other_script(word, code):
                begins = begins if run else fresh
                run.append(word)
            else:
                own, run = True, []
        if n or word[-1:] in ".!?":
            fresh = bool(_SENTENCE.search(word)) or (fresh and name)
    return run, begins, own


def _strange_latin(text: str, code: str, allowed: Iterable[str]) -> foreign_words.Evidence | None:
    """What these Latin letters say about their language, held against the conversation's and the others the turn may be
    in; None when that can't be told: a language there is no word list for, or one that was asked for."""
    codes = {code, *(ok for ok in allowed if ok not in _NOT_LATIN)}
    if not all(foreign_words.tells(c) for c in codes):
        return None
    return foreign_words.Evidence(text, codes)


def _at_home(text: str, code: str) -> bool:
    """Enough words of a sentence that has only begun say that it is in ``code``: "Je m'en occupe tout de suite" (two of
    them are Dutch as well)."""
    seen = _strange_latin(text, code, ())
    if seen is None or seen.at_home:
        return seen is not None
    rest = _TITLE.sub(" ", text)
    if rest == text or language_said(rest) not in ("", code):
        return False
    left = _strange_latin(rest, code, ())
    return left.known >= 2 and left.known * 3 >= left.words * 2


def _foreign(text: str, code: str, found: str) -> bool:
    """The text is in ``found`` and not in ``code``: it has everyday words of that language, and those of its own are
    missing (``foreign_words``). A title read out inside it ("It's called Das Leben der Anderen") counts for neither."""
    rest = _TITLE.sub(" ", text)
    theirs = foreign_words.everyday(rest, found, (code,))
    return theirs > 0 and foreign_words.missing(foreign_words.everyday(rest, code, (found,)), theirs)


def _last_sentence(text: str) -> tuple[str, str]:
    """(what came before the last sentence, the last sentence), the last one perhaps still being said."""
    ends = list(_SENTENCE.finditer(text.rstrip(".!? ")))
    at = ends[-1].end() if ends else 0
    return text[:at], text[at:].strip()


def _nameless(text: str, code: str, allowed: Iterable[str]) -> bool:
    """The turn, or its last sentence, is in a language with Latin letters that is none of these. After more than a word
    or two in the right language it takes a longer sentence: that may be a title or a line of text read out."""
    whole = _strange_latin(_TITLE.sub(" ", text), code, allowed)
    if whole is None:
        return False
    before, last = _last_sentence(text)
    if whole.strange:
        return True
    if not before or letters(last) < (READ_OUT_LETTERS if len(before.split()) > 2 else 0):
        return False
    return bool((end := _strange_latin(_TITLE.sub(" ", last), code, allowed)) and end.strange)


def odd_line(line: str, code: str) -> bool:
    """The user's own line, in Latin letters, is in another language than ``code``: they may speak one Voxling can't name,
    and then an answer in it is right. A line that is only not recognised ("Schedule dentist appointment Friday noon")
    says nothing."""
    text = spoken_part(line)
    if not in_latin(line) or not foreign_words.tells(code):
        return False
    return foreign_words.speaks_against(text, code) or foreign_words.Evidence(text, (code,)).strange


def line_language(line: str) -> str:
    """The language the user's line is in (``spoken_language``), "" when its words may as well be those of a language close
    to it: "Por favor, abre o Spotify" has three words of Spanish, and is Portuguese."""
    found = spoken_language(line)
    if not in_latin(line):
        return found
    return next((code for code in (found, "es", "fr", "nl") if code and foreign_words.proves(line, code)), "")


def _asked_for(found: str, said: str, allowed: Iterable[str]) -> bool:
    """These words are in one of the ``allowed`` languages (by script when their language can't be told)."""
    return any(ok == ANY or found == ok or same_script_family(found, ok)
               or (found in ("", OTHER) and ok not in _NOT_LATIN and in_latin(said)) for ok in allowed)


# Words replies often start with, to tell a Latin-script language by its first few. Shared ones are in each.
_FIRST_WORDS = {
    "en": frozenset("i i'm i've i'll i'd the it it's this that there here you your sure based looking looked let let's "
                    "of and to is are what we they my have done got as for on in with a an".split()),
    "es": frozenset("el los las la una según segun estoy voy creo está esta es que aquí aqui hay por para claro tus muy "
                    "busqué parece los del en no".split()),
    "fr": frozenset("le les la je j'ai c'est voici selon d'après vous il est des du une que bien d'accord et votre "
                    "j'ouvre sur en".split()),
    "nl": frozenset("ik het een je heb van volgens hier zijn wordt dat ga goed is dit jouw staat de in".split()),
    "de": frozenset("ich der das ein eine ist hier laut habe und sie dein in".split()),
}


def _votes(text: str) -> dict[str, int]:
    words = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", text.casefold().replace("\u2019", "'"))
    return {code: sum(w in common or w in _COMMON_WORDS[code] for w in words) for code, common in _FIRST_WORDS.items()}


def language_said(text: str) -> str:
    """Which language Voxling's words are in ("" when unsure): ``spoken_language``, else by the words replies start
    with ("Major banks have varying predictions for ...")."""
    found = spoken_language(text)
    if found:
        return found
    (best, code), (second, _) = sorted(((n, c) for c, n in _votes(text).items()), reverse=True)[:2]
    return code if best >= 2 and best > second else ""


def answer_language(line: str, *codes: str) -> str:
    """Which of these languages an answer the user heard was in: by its words, else by its script alone when only one
    of them is written that way ("Gold costs 4,000 dollars": English, not Arabic). "" when it can't be told."""
    text = spoken_part(line)
    found = language_said(text)
    if found or letters(text) < DRIFT_LETTERS:
        return found
    near = {c for c in codes if c and c != OTHER and not other_script(text, c)}
    return near.pop() if len(near) == 1 else ""


def wrong_language(said: str, code: str, *, allowed: Iterable[str] = (), ended: bool = False,
                   script_only: bool = False) -> str:
    """The language the model speaks in this turn, as a code (or ``OTHER``), when it is neither ``code`` nor one of
    ``allowed``; "" while its words are right, or too few to tell. A sentence that begins in another script counts
    from ``DRIFT_LETTERS`` on, a title read out inside one from ``READ_OUT_LETTERS`` on. ``ended``: no more words
    come (the turn is over, or a tool call follows): then a turn all in another script counts however short.
    ``script_only``: the user's language isn't known, only that they write it in Latin letters."""
    text = spoken_part(said, ended=ended)
    if not code or not text:
        return ""
    run, begins, own = _strange_run(text, code)
    strange = " ".join(run)
    if letters(strange) >= (DRIFT_LETTERS if begins else READ_OUT_LETTERS) or (
            ended and not own and letters(strange) >= 2):
        found = spoken_language(strange if own else text) or OTHER
        return "" if same_script_family(found, code) or _asked_for(found, strange, allowed) else found
    if script_only or run or code in _NOT_LATIN:
        return ""
    # Latin letters, as they should be: is it the right language? The whole turn, then its last sentence.
    own_script = " ".join(w for w in text.split() if not other_script(w, code))  # without the names read out in it
    last = _SENTENCE.split(own_script.rstrip(".!? "))[-1]
    for part in (own_script, last):
        found = language_said(part) if letters(part) >= DRIFT_LETTERS else ""
        if found and found != code and not _asked_for(found, part, allowed) and _foreign(part, code, found):
            return found
    return OTHER if _nameless(own_script, code, allowed) else ""


def _may_be_nameless(text: str, code: str, allowed: Iterable[str]) -> bool:
    before, last = _last_sentence(text)
    seen = _strange_latin(last, code, allowed)
    if seen is None:
        return False
    if before:  # in the middle of a turn only words that are surely not its language's wait
        return seen.leaning and seen.odd > 0
    return seen.leaning or seen.first_strange and seen.words == 1


def may_be_wrong(said: str, code: str, *, allowed: Iterable[str] = (), script_only: bool = False,
                 ended: bool = False) -> bool:
    """The latest words may be the start of a sentence in the wrong language: the audio waits for more of them.
    ``ended``: no more come, so words too few to tell a language Voxling can't name are let go."""
    text = spoken_part(said, ended=False)
    if not code or not text:
        return False
    run, begins, _ = _strange_run(text, code)
    if run:
        strange = " ".join(run)
        return begins and not _asked_for(spoken_language(strange) or OTHER, strange, allowed)
    if script_only or code not in _FIRST_WORDS or ANY in allowed:
        return False
    if not ended and _may_be_nameless(text, code, allowed):
        return True
    if letters(text) >= FIRST_LETTERS or not ended and _at_home(text, code):
        return False
    votes = _votes(text)
    if ended:  # in doubt it is heard: only words of another language, and more of them, keep the last ones back
        return any(n > votes[code] and _foreign(text, code, other)
                   for other, n in votes.items() if other != code and other not in allowed)
    if not votes[code] and code != "en" and "en" not in allowed:
        return True  # no word of the language yet: a searched answer to a French or Dutch speaker slips into English
    return any(n > votes[code] for other, n in votes.items() if other != code and other not in allowed)


# What the user wants to hear, not have written: the answer may then be in the language they name.
_HEAR = re.compile(
    r"\b(say|tell|read|sing|recite|pronounce|repeat|count|translat\w*|dime|di|cu[eé]nta\w*|lee(me)?|canta|traduc\w*|"
    r"dis|raconte|lis|chante|tradui\w*|zeg|vertel|lees|zing|vertaal\w*)\b|ترجم|قول|قل |احكي|إحكي|اقرا|اقرأ|غني", re.I)
_WRITTEN = re.compile(
    r"\b(writ(e|ing|ten)|draft|typ(e|ing)|e-?mails?|documents?|docs?|files?|letters?|messages?|reply|posts?|slides?|"
    r"sheets?|escrib\w*|redact\w*|correos?|documentos?|mensajes?|cartas?|[eé]cri\w*|r[eé]dige\w*|courriels?|"
    r"lettres?|schrijf\w*|brief|bericht\w*|bestand\w*)\b|اكتب|أكتب|كتابة|يميل|رسال|مستند|ملف|وورد", re.I)
_AS_WRITTEN = re.compile(
    r"\bread\b.{0,60}\b(aloud|out\s+loud|word\s+for\s+word|exactly|as\s+(it\s+is|it's|written)|"
    r"in\s+(the|its)\s+original)\b|\blee\w*\b.{0,60}\ben\s+voz\s+alta\b|\blis\b.{0,60}\b[aà]\s+(haute\s+voix|voix\s+haute)\b|"
    r"\blees\b.{0,60}\b(hardop|voor)\b|(اقر[اأ]\w*).{0,40}(كما هو|زي ما هو|زي ما هي|حرفيا)", re.I)
_AGAIN = re.compile(r"\b(again|once\s+more|one\s+more\s+time|repeat|slow(er|ly)|another\s+one|otra\s+vez|rep[ií]te\w*|"
                    r"encore|r[eé]p[eè]te\w*|opnieuw|nog\s+(een\s+keer|eens))\b|مرة ثانية|مرة تانية|كمان مرة|عيد", re.I)


def may_speak(line: str, before: frozenset[str] = frozenset()) -> frozenset[str]:
    """The languages, besides the conversation's own, that the answer to this line may be spoken in: the one it asks
    to hear ("tell me a joke in Arabic", "how do you say thanks in French?", "translate that to Dutch"), or ``ANY``
    for text to be read out as it is written. Text to write in a language ("an email in Arabic") is no such request.
    ``before``: what the last line allowed; "say it again, slower" still does."""
    text = str(line or "")
    if _AS_WRITTEN.search(text):
        return frozenset((ANY,))
    question = language_question(text)
    named = languages_in(text)
    if question:  # "what does شكرا mean?": the language of the word asked about too
        named += [c for c in (spoken_language(w) for w in text.split()) if c in _NOT_LATIN]
    if named and not refused_language(text) and (question or (_HEAR.search(text) and not _WRITTEN.search(text))):
        return frozenset(named)
    return before if _AGAIN.search(text) and not named and len(text.split()) <= 8 else frozenset()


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


def drift_note(found: str, speak: str, question: str = "", *, with_result: bool = False) -> str:
    """The correction sent when the model's own words are in another language than the conversation's.
    ``question``: the user's words that still wait for an answer ("" when that turn was reporting a job or a step).
    ``with_result``: it goes out with the result of a tool call that turn made, which may or may not be the answer."""
    speak = speak or USERS_LANGUAGE
    plain = speak.split(" (")[0]
    name = language_name(found)
    head = (f"[Voxling] You are speaking {name}. Speak {speak} to the user; only the text you write may be {name}. "
            if name else f"[Voxling] You are speaking the wrong language. Speak {speak} to the user. ")
    if question and with_result:
        return (head + f"The user did not hear what you just said. They asked: \"{_quoted(question)}\". If this result is "
                f"what they asked for, tell them about it in {plain}; if it is not, answer their question itself now in "
                f"{plain}. Never repeat a step that was already done. {_SILENTLY}")
    if question:
        return (head + f"Your answer was cut off and the user did not hear it. They asked: \"{_quoted(question)}\". "
                f"Answer that now in {plain}, from the start. {_SILENTLY}")
    return (head + f"The user did not hear what you just said: say it again in {plain}, from the start. {_SILENTLY} "
            "Never repeat a step that was already done.")


# Everyday Arabic words, as ``_arabic_words`` writes them: English written down in Arabic letters has none of them.
_ARABIC_COMMON = frozenset("في من على علي الى الي عن مع هل ما ايه ايش وش شو كيف ازاي ليه ليش متى متي امتى وين فين كم كام "
                           "انا انت هو هي هذا هذه هاد ده دي اللي الذي ولا لا او ان كل كان لو سمحت شكرا عشان لان بس "
                           "رايك السنه اليوم بكره عندي لي".split())


def sure_of(line: str, code: str) -> bool:
    """The line is in this language by its own everyday words, not only by its letters: "واتس ذا برايس" is English
    written down in Arabic letters."""
    if code == "ar":
        words = set(_arabic_words(line))
        return len(words & _ARABIC_COMMON) + sum(dialect_votes(line).values()) >= 2
    return code in _COMMON_WORDS  # ``spoken_language`` told it by two such words or more


def switch_note(new: str, question: str, *, with_result: bool = False) -> str:
    """The user's last line was written down in another language than the conversation's, and the answer does not fit
    it. The line may have been written down wrong, so this only says which language it looked like: the model heard the
    voice, and its next answer is played whichever of the two it is in. Live, 22 Dec: 2 of 2 then came in the language
    that was spoken (without the question in it, 0 of 2, and the model forgot what was asked)."""
    name = language_name(new) or "another language"
    what = ("If this result is what they asked for, tell them about it; if it is not, answer their question itself now. "
            if with_result else "Answer that now, from the start. ")
    return (f"[Voxling] The user may have changed to {name}, and did not hear what you just said. They asked: "
            f"\"{_quoted(question)}\". {what}If they spoke {name}, speak {name}; if not, the language you heard. "
            f"{_SILENTLY} Never repeat a step that was already done.")


USERS_LANGUAGE = "the language the user speaks to you"  # when it can't be named


def answer_note(question: str, speak: str, *, steps: bool = False) -> str:
    """Sent once when the turn after a correction, or after "you didn't answer", still gives no answer, and as the
    first words to a session started again with the language pinned."""
    where = f" in {speak}" if speak else ""
    again = " Never repeat a step that was already done." if steps else ""
    return (f"[Voxling] The user is still waiting for the answer to: \"{_quoted(question)}\". Give the answer itself "
            f"now{where}.{again} {_SILENTLY}")


def report_note(speak: str) -> str:
    """``answer_note`` for a session started again while Voxling was reporting a job, not answering a question."""
    return (f"[Voxling] The user has not heard how their latest request ended: tell them now in {speak or USERS_LANGUAGE}, "
            f"in a sentence or two. Never repeat a step that was already done. {_SILENTLY}")


# A screen note lists a window's own words, whatever language they are in. Until the user's language can be named:
SCREEN_NOTE = " (These words are from the screen: answer in the language the user speaks, whatever language they are in.)"


def result_reminder(content: str, speak: str) -> str:
    """Added to a tool result's ``answer_in`` while the model writes text in another language."""
    name = language_name(content) or content
    return f" Only the text you write is in {name}; speak {speak} to the user."
