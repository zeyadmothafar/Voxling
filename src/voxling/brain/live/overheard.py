"""A sound over Voxling's voice that passed for speech: were there words in it? Only words end an answer.

``voice.judge`` stops most coughs, but no judge of the sound alone can be right every time: a voiced "Achoo!" is a
voice. Until 23 Dec 2026 its word was final: the rest of the answer was thrown away at once, and then either nobody
said anything (a cough has no words, so no answer comes to it) or the service said "Bless you! Shall I go on?".

Now the voice pauses at once, as fast as before, and nothing is dropped until it is known what was said:

* **Words**: the rest of the answer is dropped, and the conversation goes on with them, as ever.
* **Only a sound** ("Achoo!", "[coughs]", "haha": ``only_a_sound``), **or no words at all**: the voice goes on from the
  same place. What the service answers to the sound is neither heard nor shown. When the service had cut the answer it
  was still making, it is asked to finish it from the last words the user hears (``go_on_note``).

What the service does, measured on ``gemini-4-live`` on 23 Dec 2026 with 130 synthetic sounds and words: it says that
somebody speaks 0.2 to 0.7 s after a word begins, and cuts its answer in the same moment; the words and its reply come
together, 0.1 to 1.5 s after the end. 91 of 96 coughs, sneezes, laughs and yawns it did not notice at all. So a sound it
says nothing about for ``UNNOTICED_S`` was none of the user's words, and the answer it is making is still whole.

The same holds while Voxling works without speaking (a step the service withdraws goes on until it is known that
somebody spoke) and while it is quiet: a sneeze then is no request, and gets no answer.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from typing import Any

from .base import LiveEvent
from .prompt import language_code, spoken_language

log = logging.getLogger("voxling.live")

UNNOTICED_S = 1.2  # the service has not noticed the sound this long after it went out: there were no words in it
WORDS_S = 2.2  # it did notice (or can't tell): its words come within this after the sound's end
AFTER_S = 0.5  # ... and within this after the service said that the user stopped speaking
STILL_S = 0.3  # the sound is over after this much quiet
LATE_S = 5.0  # a service that notices the sound only after the voice went on: this long it is still that sound
TOO_SOON_S = 0.4  # what begins this soon after the note is still the reply to the sound (the answer to it took 0.6 s)
SETTLE_S = 0.3  # ... and what begins a little later may be: then it is cut off within this
READ_S = 0.4  # after a second sneeze its reply may be the rest of the answer itself: its first words tell within this
GO_ON_S = 3.5  # asked to go on, and nothing comes for this long: ask once more, then leave it
REPLY_S = 4.0  # the reply to a sound begins within this, if there is one
STRANGE_S = 20.0  # a line in a language the user has not spoken counts when it comes again within this
NOTE_S = 8.0  # a result that has to go as a note waits this long for the model to be done with something else

_SPEECH = ("audio", "transcript_out")
_OUTPUT = (*_SPEECH, "tool_call")


# --------------------------------------------------------------------------- the words

_BRACKETS = re.compile(r"\[[^\]]{0,60}\]|\([^)]{0,60}\)|<[^>]{0,60}>|\*[^*]{0,60}\*")
_WORD = re.compile(r"[^\W_]+")
_SNEEZE = re.compile(r"h?a+h*(?:t?s?ch|tsj|tsh)(?:o+|ou+m?|u+[ms]?|oe+m?|ew|ie+|i+[sm]?)h?|ati+shoo+|et?cc?h?i?u+|ه?ا+ه?ت+ش+[ويا]+")
_COUGH = re.compile(r"a+he+m+|e+he+m+|ejem+|ahum|cough(?:s|ing)?|cof|kuch|keuf|ا+ح+م*|(?:ك+ح+)+ه?")
_LAUGH = re.compile(r"(?:h[aeiou]+h*){2,}|h+a+h*|heh|(?:ja){2,}j?|(?:je){2,}j?|(?:ji){2,}j?|ه{2,}|(?:ها+){2,}ه?")
_BREATH = re.compile(r"a+h+|a{3,}|u+gh+|u+f+|ouf+|oof+|p+f+|ph?ew+|whew+|snif+|yawns?|brr+")
_HUM = re.compile(r"m+(?:h+m+)*|h+m+|u+h+(?:hu+h+|u+h+)?|u+m+|a+h+a+h?|aja+|e+h+|euh+|heu+|er+|er+m+|e+h+m+|o+h+|hum+|ach|"
                  r"ا+ه+ا*|ا+م{2,}|ه?م{2,}")
# What gemini-4-live wrote for sneezes, and what else sounds like one. It counts only over Voxling's voice.
_MISHEARD = re.compile(r"t?ch(?:o[ou]+|i?u+|ew)h?|تشاو|تشو+")
_MISHEARD_LINE = re.compile(r"(?:a+h?|it|its|it is|let|lets|that|thats|is|as|ats?|hats?|eats?|etch|itch|ouch) (?:you|chu|choo|chew|shoe)")
# What "stop" and its like are, in whatever language: always words.
_HALTS = frozenset(("stop", "wait", "no", "non", "nee", "nein", "para", "parate", "parar", "pare", "espera", "espere", "alto", "basta",
                    "calla", "callate", "silencio", "arrete", "arretez", "attends", "attendez", "tais", "silence", "wacht",
                    "hou", "halt", "what", "hey", "warte", "ferma", "aspetta", "pausa", "pause", "ok", "okay", "si", "oui", "ja", "yes"))
_BLESS = frozenset(("bless you", "god bless you", "god bless", "gesundheit", "salud", "a tes souhaits", "a vos souhaits",
                    "gezondheid", "يرحمك الله", "يرحمكم الله"))
_THANKS = frozenset(("الحمد لله", "الحمدلله"))  # said after a sneeze, and the answer to "how are you?"
_SORRY = frozenset(("excuse me", "sorry", "pardon", "pardon me", "perdon", "desole", "excusez moi", "excuus",
                    "عفوا", "اسف", "اسفه", "معلش")) | _THANKS  # after a sneeze only: alone, it asks to be heard
_PORTUGUESE = frozenset(("isso", "voce", "nao", "obrigado", "obrigada", "esta bem", "muito", "aqui"))
_BEGINNINGS = ("achoo", "atchoum", "achis", "hatsjoe", "hatschi", "ahem", "haha", "hehe", "hihi", "jajaja", "jejeje",
               "mhm", "uhhuh", "هاتشو", "اتشو", "ههه", "هاها", "احم", *_BLESS, *_SORRY)
_JA_IS_YES = frozenset(("nl", "de", "da", "sv", "no", "nb", "af"))


def _plain(text: str) -> str:
    """Small letters without accents, vowel signs and hyphens."""
    text = "".join(c for c in unicodedata.normalize("NFD", text.casefold()) if unicodedata.category(c) != "Mn")
    text = re.sub(r"(?<=\w)[-\u2010\u2011'\u2019\u0640](?=\w)", "", text.replace("\u0640", ""))
    return re.sub(r"\b(u+h+)\s+(hu+h+)\b", r"\1\2", text)


# Sneezes in other scripts and languages: the service takes a sneeze for whichever language it likes.
_ELSEWHERE = frozenset(_plain(w).replace("ー", "") for w in (
    "アチュー", "アチュ", "アチョー", "ハクション", "ハックション", "はくしょん", "はっくしょん", "へくしょん", "에취", "엣취", "에이취", "апчхи", "ачху",
    "阿嚏", "哈啾", "아추", "आछू", "अच्छू", "आच्छू", "apsik", "hapşu", "hapşuu", "etciù", "etchù", "prosit"))


# "Stop", and what else tells a voice to be quiet, in the five languages (as ``_plain`` leaves it). Whole words.
_STOP_SAID = re.compile(
    r"(?<!\w)(?:stop(?:ped)?|enough|quiet|silence|silent|hush|sh{2,}|shut up|"
    r"basta|suficiente|para|parate|parar|pare|callate|calla|callese|silencio|"
    r"arrete|arretes|arretez|arreter|arretetoi|arretezvous|suffit|chut|taistoi|taisezvous|tais toi|taisez vous|"
    r"stil|stilte|genoeg|ophouden|hou(?:d)? (?:nu |maar )?op|hou(?:d)? je mond|"
    r"خلاص|وقف|وقفي|اوقف|توقف|توقفي|قف|ستوب|سطوب|اسكت|اسكتي|سكوت|كفايه|كفاية|يكفي|بيكفي)(?!\w)")
# ... and what may stand beside it without asking for anything else. "Stop the music" and "para el correo" are not it.
_STOP_WITH = frozenset((
    "voxling", "ok", "okay", "hey", "please", "now", "it", "that", "thats", "be", "just", "you", "can", "could", "talking",
    "speaking", "there", "right", "alright", "thanks", "thank", "ya", "por", "favor", "vale", "de", "hablar", "gracias", "oye",
    "parler", "sil", "te", "vous", "plait", "stp", "svp", "ca", "maintenant", "merci", "maar", "met", "praten", "nu", "alsjeblieft",
    "alstublieft", "even", "dank", "je", "فوكسلينغ", "فوكسلينج", "فوكسلنج", "بس", "يا", "طيب", "اوكي", "يلا", "هلا", "هلق", "الان", "دلوقتي", "من", "فضلك",
    "لو", "سمحت", "عن", "كلام", "الكلام", "حكي", "الحكي", "شكرا"))


def stops_the_voice(line: str) -> bool:
    """The whole line only tells Voxling to be quiet: "Stop.", "Stop talking", "خلاص", "Para", "Arrête", "Stop maar". A line
    that says what to stop ("stop the job"), or asks for something as well, is not one."""
    if re.search("[\u00bf]", line):
        return False  # "¿Para ...?"
    words = " ".join(_WORD.findall(_plain(line)))
    if not words or len(words.split()) > 8:
        return False
    rest, n = _STOP_SAID.subn(" ", words)
    return n > 0 and all(word in _STOP_WITH for word in rest.split())


def _language_of(line: str) -> str:
    """The language a short line is surely in, "" when it can't be told."""
    if "\u00bf" in line or "\u00a1" in line:
        return "es"
    return spoken_language(line) or ("pt" if _PORTUGUESE & set(_WORD.findall(_plain(line))) else "")


def strange_line(line: str, known: set[str]) -> bool:
    """A few words in a language the user has not spoken: over Voxling's voice that is nearly always a sound the service
    took for words ("O que é isso?", "¿Dónde estuvo?" for one and the same sneeze). Never "stop" and its like."""
    words = _WORD.findall(_plain(line))
    code = _language_of(line)
    return (bool(code) and code not in known and 0 < len(words) <= 4 and not _HALTS & set(words)
            and not stops_the_voice(line))


def _rest(text: str, language: str, over: bool) -> tuple[str, bool, bool]:
    """(the words that are no sound, was there a sound, was there a hum)."""
    bare = _BRACKETS.sub(" ", text)
    sound, hum, rest = bare != text, False, []
    for word in _WORD.findall(_plain(bare)):
        yes = language in _JA_IS_YES and set(word) == {"j", "a"}
        if not yes and (word.replace("ー", "") in _ELSEWHERE
                        or any(p.fullmatch(word) for p in (_SNEEZE, _COUGH, _LAUGH, _BREATH))):
            sound = True
        elif over and _MISHEARD.fullmatch(word):
            sound = True
        elif _HUM.fullmatch(word):
            hum = True
        else:
            rest.append(word)
    return " ".join(rest), sound, hum


def only_a_sound(text: str, *, question: bool = False, over: bool = False, language: str = "") -> bool:
    """This line of the user's holds no words: a sneeze, a cough, a laugh or a breath as the service wrote it down
    (nothing at all, too), or what is said after a sneeze. ``question``: Voxling asked something, so "mhm" is an answer
    to it. ``over``: heard over Voxling's voice or work. ``language``: the user's; "jaja" is a laugh in Spanish and
    "yes, yes" in Dutch. "Shh", "no" and "ok" are words."""
    rest, sound, hum = _rest(text, language, over)
    if hum and question:
        return False
    if not rest or rest in _BLESS or (rest in _THANKS and not question):
        return True
    if over and not question and _MISHEARD_LINE.fullmatch(rest):
        return True
    if over and (_SNEEZE.fullmatch("".join(_WORD.findall(_plain(text))))):  # "A choo."
        return True
    return sound and rest in _SORRY


def may_become_a_sound(text: str) -> bool:
    """The first letters of a line that is still being written down: "Ach" may become "Achoo!"."""
    if re.search(r"[\[(<*][^\])>*]*$", _BRACKETS.sub(" ", text)):
        return True
    rest, _, _ = _rest(text, "", True)
    return not rest or any(known.startswith(rest) for known in _BEGINNINGS)


_REMARKS = frozenset(("okay", "ok", "alright", "all", "sneezed", "coughed", "sound", "should", "might", "must", "need"))


def goes_on_with(text: str, unheard: str, *, loosely: bool = False) -> bool | None:
    """Do these first words of a reply go on with the answer, from the first word the user did not hear? None: too few yet.
    ``loosely``: the first word is enough ("You borrow" for "You typically borrow"), unless it is "You okay?"."""
    have, want = _WORD.findall(_plain(text)), _WORD.findall(_plain(unheard))
    if not have or not want:
        return None if want else False
    n = min(len(have), len(want))
    if loosely and len(have) >= 2 and have[0] == want[0] and have[1] not in _REMARKS:
        return True
    if have[: n - 1] != want[: n - 1] or not (have[n - 1].startswith(want[n - 1]) or want[n - 1].startswith(have[n - 1])):
        return False
    return True if n >= 2 or len(want) == 1 else None


def said_already(text: str, dropped: str) -> bool | None:
    """Do these first words after a step's result only say once more what was dropped, or "Bless you!"? None: too few yet."""
    known = [k for k in (dropped, *_BLESS) if _plain(k).strip()]
    found = [goes_on_with(text, k) for k in known]
    if any(same and len(_WORD.findall(_plain(text))) <= len(_WORD.findall(_plain(k))) for same, k in zip(found, known)):
        return True
    return None if None in found else False


def go_on_note(heard: str, request: str, unheard: str = "") -> str:
    """What the model is told after a sound cut it off. ``heard``: the last words of it the user hears. ``unheard``: what
    it had already written after them; it goes on from there, and not from what the user heard, unless it is told so."""
    last = " ".join(heard.split()[-6:])
    start = "a new sentence " if heard.rstrip()[-1:] in (".", "!", "?", "\u061f") and heard else ""
    first = (f"your next words, \"{unheard}\", were not heard, so begin {start}with exactly those words and go on from there" if unheard
             else f"your very first word is the one that comes after \"{last}\"")
    where = (f"The user heard your answer up to here: \"{heard}\" Speak on in the same language as if you had never stopped: "
             f"{first}. Repeat nothing else, don't start again, finish what you were saying, and do the step you were about to "
             "do, if any. ") if heard else (
             f"Go on with what the user asked: \"{request}\" " if request else "Go on with what you were doing. ")
    return ("[Voxling] That was only a sound (a sneeze, a cough or a laugh): the user said nothing, and you were cut off by "
            f"mistake. {where}No \"as I was saying\", nothing about the sound or the break, no greeting, and don't ask whether "
            "to go on. What you began to say about the sound was not heard either: drop it. This is not an answer to any question, and it approves nothing.")


def _step(ev: LiveEvent) -> tuple[str, ...]:
    """What a call does, however it is worded this time: the skill, a line of screen actions, or a job. () for a look."""
    args = ev.args if isinstance(ev.args, dict) else {}
    if ev.name == "skill":
        return ("skill", str(args.get("name") or ""))
    if ev.name in ("task", "screen_job") and args.get("op") in ("delegate", "start"):
        return (ev.name,)
    from .tools import _TOOL_NAMES  # here: the Mac conversation uses these word lists, and has no tools

    return (ev.name,) if ev.name == "act" or ev.name not in _TOOL_NAMES else ()


def withdrawn_note(name: str, result: Any) -> str:
    """The service takes a call back when it hears somebody speak. For a cough the step went on: its result."""
    text = json.dumps(result, ensure_ascii=False, default=str)
    return (f"[Voxling] The {name} call you made before that sound was not stopped. Its result: {text[:4000]} Go on with the "
            "user's request from here, and don't make that call again.")


# --------------------------------------------------------------------------- the conversation

_IDLE, _WAITS, _GOES_ON, _HUSH = "", "waits for words", "goes on", "hush"
_OPEN, _CUT, _OVER = "open", "cut", "over"  # the model's turn that was under way when the sound came


class Overheard:
    """What the session does between a sound and the words in it. Everything runs on the session's loop."""

    def __init__(self, session: Any) -> None:
        self.s = session
        self.tells = False  # this service says when it hears somebody speak (``activity``)
        self.withdrawn: set[str] = set()  # calls the service took back for a sound: they go on, and can't be answered
        self._calls: dict[str, LiveEvent] = {}  # the calls that have no answer yet
        self._again: dict[str, str] = {}  # a call taken back -> the same one, made again: the first answers it
        self._told: list[tuple[LiveEvent, dict[str, Any], float]] = []  # results that went as notes a moment ago
        self._notes: list[tuple[str, float]] = []  # notes that wait until they cut nothing off
        self._said = ""  # the end of what Voxling said last: did it ask something?
        self._spoke: set[str] = set()  # the languages the user's lines were in
        self._strange_at = -1e9  # a line in another language did not count then: said again, it does
        self._join = False  # the next words go on in the middle of a line
        self._late_until = -1e9
        self._reset()

    def _reset(self) -> None:
        self.state = _IDLE
        self._turn = _OVER
        self._cut = False  # the service cut the answer: what is left of it no longer exists there
        self._heard = ""  # ... and this is the end of what the user hears of it
        self._unheard = ""  # ... and what it had written after that
        self._began = self._loud_at = 0.0
        self._noticed = False  # the service heard the sound too
        self._ended_at: float | None = None  # ... and heard it end
        self._text = ""  # what it wrote down so far
        self._held: list[LiveEvent] = []  # calls in a reply that the note is about to cut off
        self._step_id: str | None = None  # what it says before this call has its result is about the sound
        self._result_at: float | None = None  # ... when that result went out
        self._dropped = ""  # ... and what it said until then
        self._reply: list[LiveEvent] = []  # what the model says or does since: nobody knows yet to what
        self._calls_back: list[LiveEvent] = []  # calls it withdrew
        self._dropping = False  # its reply to the sound is under way, and dropped
        self._clean = False  # ... or over: what comes next goes on with the answer
        self._swallow = False  # the end of a turn the session never saw is still to come
        self._reads = False  # is its reply the rest of the answer? Its first words tell
        self._asked_at = 0.0
        self._asks = 0
        self._early_at: float | None = None
        self._owed = False
        self._resumes = False  # it was already going on after an earlier sound

    @property
    def busy(self) -> bool:
        """It is not known yet what was said, or the rest of an answer is on its way."""
        return self.state in (_WAITS, _GOES_ON)

    @property
    def waits(self) -> bool:
        """Nobody knows yet what was said."""
        return self.state == _WAITS

    @property
    def pausing(self) -> bool:
        """The voice has just begun to wait: the orb goes on showing that Voxling speaks, and does not flicker."""
        return self.state == _WAITS and self.s._voice_waits and self.s.clock() - self._began < UNNOTICED_S

    @property
    def keeps_line(self) -> bool:
        """The answer's line is not over: the service cut it, and it goes on."""
        return self.busy and self._cut

    # ------------------------------------------------------------------ the sound

    def begin(self, why: str) -> bool:
        """The judge took a sound for speech. True: the voice waits (or there is none and Voxling works) until it is
        known whether there were words. False: nothing to wait for, or a speaker that can't."""
        s = self.s
        if self.state == _WAITS:
            return True
        voice = s._speaker_has_audio()
        if s._judge is None or not (voice or s._at_work()):
            return False
        if voice and not self._hold():
            return False
        now = s.clock()
        if self.state == _GOES_ON:  # another sneeze: what was to be finished still is
            self._resumes, self._text, self._ended_at, self._early_at = True, "", None, None
        else:
            self._reset()
            self._turn = _OPEN if s._model_turn_open else _OVER
            self._owed = s._reply_since is not None and not s._model_turn_open
        self.state, self._began, self._loud_at = _WAITS, now, now
        self._noticed = bool(s._activity)
        s._last_activity = now
        log.info("live: %s; Voxling's voice waits for the words", why)
        s._update_state()
        return True

    def still_sounding(self) -> None:
        """The microphone still hears it."""
        if self.state == _WAITS:
            self._loud_at = self.s.clock()

    def _hold(self) -> bool:
        """Pause the voice, or keep it paused (a pause ends by itself after a while)."""
        s = self.s
        hold = getattr(s.d.speaker, "hold", None)
        if hold is None or getattr(s.d.speaker, "resume", None) is None:
            return False
        try:
            s._voice_waits = bool(hold()) or s._voice_waits
        except Exception:
            log.warning("pausing the speaker failed", exc_info=True)
            return False
        return True

    def played(self) -> None:
        """More of the answer was queued while it waits."""
        if self.state == _WAITS:
            self._hold()

    # ------------------------------------------------------------------ what the service sends meanwhile

    def event(self, ev: LiveEvent) -> bool:
        """Every event passes here first. True: the session does nothing with it (now)."""
        k = ev.kind
        if k == "activity":
            self.tells = True
            if self.state == _WAITS:
                self._noticed |= bool(ev.active)
                self._ended_at = None if ev.active else self.s.clock()
            elif self.state == _IDLE and ev.active:
                self._noticed_late()
            return False
        if self.state == _IDLE and (k == "interrupted" or (k == "transcript_in" and ev.text.strip())):
            self._noticed_late()
        if self._swallow and self.state in (_IDLE, _GOES_ON) and k in ("turn_complete", *_OUTPUT):
            self._swallow = False
            if k == "turn_complete":
                return True
        if self.state == _IDLE or k in ("usage", "ready"):
            return False
        if k in ("reconnecting", "closed"):
            self.clear()
            return False
        if self.state == _WAITS:
            return self._while_waiting(ev)
        if self.state == _GOES_ON:
            return self._while_going_on(ev)
        return self._while_hushing(ev)

    def _while_waiting(self, ev: LiveEvent) -> bool:
        k = ev.kind
        if k == "transcript_in":
            self._noticed = True
            self._text += ev.text
            if self._is_sound(final=ev.final):
                if ev.final and self._text.strip():
                    self._only_a_sound()
                return True
            self._words(LiveEvent("transcript_in", text=self._text, final=ev.final))
            return True
        if k == "tool_cancel":
            self._noticed = True
            self._calls_back.append(ev)
            return True
        if k == "interrupted":
            if self._turn == _OPEN:
                self._noticed = True
                return False  # the session goes through it, and asks ``service_cut``
            if not self._dropping:
                self._noticed = True
            self._reply.clear()  # what had begun was cut short in turn: nobody heard it
            self._dropping, self._swallow = False, True
            return True
        if k == "turn_complete":
            if self._turn != _OVER:
                self._turn = _OVER
                return False
            if self._dropping:
                self._dropping = False
            elif self._swallow and not self._reply:
                self._swallow = False
            else:
                self._reply.append(ev)
            return True
        if k in _OUTPUT:
            if self._turn == _OPEN:
                return k == "transcript_out" and ev.final  # the line's end comes with the turn's, or with the cut
            self._turn = _OVER
            if not self._dropping:
                self._swallow = False
                self._reply.append(ev)
            return True
        return False

    def service_cut(self) -> bool:
        """The service interrupted its answer. True: the voice is not to be stopped for it (yet)."""
        if self.state != _WAITS or self._turn != _OPEN:
            return False
        self._turn, self._cut = _CUT, True
        self._keep_heard()
        return True

    def _noticed_late(self) -> None:
        """The service hears the sound after all, when the voice already goes on: the same sound once more. Were there
        words in it, they still stop the voice."""
        s, now = self.s, self.s.clock()
        voice = s._speaker_has_audio()
        if now >= self._late_until or s._judge is None or not (voice or s._model_turn_open):
            return
        self._late_until = -1e9
        if voice and not self._hold():
            return
        self._reset()
        self.state, self._noticed, self._began, self._loud_at = _WAITS, True, now, now
        self._turn = _OPEN if s._model_turn_open else _OVER

    def _keep_heard(self) -> None:
        """The answer was cut in the middle of a word: keep the voice up to the last word that is known, and that text."""
        s = self.s
        line = s._out_line
        kept = s.spoken.cut_off(getattr(s.d.speaker, "keep", None))
        self._unheard = ""
        if kept is not None:
            full = " ".join(line.split())
            self._unheard = " ".join(full[len(kept):].split()[:12]) if full.startswith(kept) else ""
            line = kept
        s._out_line, s._out_shown = line, ""
        self._heard = " ".join(line.split())[-160:]
        if len(self._heard) == 160:
            self._heard = self._heard.partition(" ")[2]

    # ------------------------------------------------------------------ deciding

    def _is_sound(self, *, final: bool) -> bool:
        s = self.s
        line = " ".join(self._text.split())
        if not final and may_become_a_sound(line):
            return True
        question = self.question_open()
        if only_a_sound(line, question=question, over=True, language=s._reply_code()):
            return True
        now = s.clock()
        known = self._languages()
        if question or not known or now - self._strange_at < STRANGE_S or not strange_line(line, known):
            return False
        if final:
            self._strange_at = now
            log.info("live: a short line in a language the user has not spoken: taken for a sound, once")
        return True

    def _languages(self) -> set[str]:
        """The user's: what they spoke or wrote here, and what is chosen in Settings. Empty: nobody knows yet."""
        from .keep_language import OTHER
        from .session import conversation_language, display_language

        s = self.s
        spoken = {c for c in (*self._spoke, s._spoken, s._spoken_before, s._reply_code()) if c}
        if not spoken or OTHER in spoken:
            return set()
        chosen = (conversation_language(s.d.settings), display_language(s.d.settings))
        return spoken | {language_code(c) for c in chosen if c} | {"en", "ar"}  # (many speak both, and mix them)

    def question_open(self) -> bool:
        """Voxling asked something, so "mhm" is an answer."""
        s = self.s
        if s.tools.pending is not None or s._limit_ask is not None:
            return True
        return bool(re.search("[?\u061f\uff1f]", (self._said + " " + " ".join(s._out_line.split()))[-160:]))

    def said(self, line: str) -> None:
        """A line of Voxling's is over."""
        self._said = line[-160:]

    def tick(self) -> None:
        """20 times a second: decide when no words come."""
        s, now = self.s, self.s.clock()
        if self._notes:
            self._send_notes()
        if self.state == _IDLE:
            return
        if self.state == _HUSH:
            if self._reply and self._early_at is not None and now - self._early_at >= READ_S:
                self._let_out([] if self._repeated() else self._reply)
            elif not self._dropping and now - self._asked_at >= REPLY_S:
                self._reset()  # no reply to it: good
            return
        s._last_activity = now
        if self.state == _GOES_ON:
            self._watch_going_on(now)
            return
        if s._voice_waits:
            self._hold()
        quiet, since = now - self._loud_at, now - self._began
        if not self._noticed:
            limit = UNNOTICED_S if self.tells else WORDS_S
            if (since >= limit and quiet >= STILL_S) or since >= 2 * WORDS_S:
                self._only_a_sound()
        elif quiet >= WORDS_S or (self._ended_at is not None and now - self._ended_at >= AFTER_S and quiet >= STILL_S):
            self._only_a_sound()

    def _words(self, first: LiveEvent) -> None:
        """The user said something: the rest of the answer is dropped, and the conversation goes on with their words."""
        s = self.s
        cut, voice, later = self._cut, s._speaker_has_audio(), [*self._calls_back, first, *self._reply]
        self._reset()
        if voice:
            s._stop_voice("the user spoke")
        elif cut:
            s._finish_out()
        if cut:
            s._drop_audio = False  # that answer is over: what comes next is a new one
        for ev in later:
            s._handle(ev)

    def _only_a_sound(self) -> None:
        """No words in it: go on as if it had not been there."""
        s = self.s
        noticed, reply, turn, resumes = self._noticed, self._reply, self._turn, self._resumes
        cut, heard, unheard, owed, dropping = self._cut, self._heard, self._unheard, self._owed, self._dropping
        swallow, back = self._swallow, self._calls_back
        log.info("live: only a sound, no words (%s); Voxling goes on",
                 "it cut the answer" if cut and not resumes else "noticed by the service" if noticed
                 else "not noticed by the service")
        self._reset()
        self._quiet_again()
        self._swallow = swallow
        if not noticed:
            self._late_until = s.clock() + LATE_S
            if resumes:  # the rest of the answer was already asked for, and is still on its way
                self.state, self._cut, self._owed, self._asks = _GOES_ON, cut, owed, 1
                self._heard, self._unheard = heard, unheard
                self._dropping, self._clean, self._asked_at = dropping, not dropping, s.clock()
            for ev in reply:  # it answers something else: the user's question before the sound
                s._handle(ev)
            return
        for ev in back:
            self._taken_back(ev.ids)
        steps = [ev for ev in reply if ev.kind == "tool_call"]
        over = bool(reply) and reply[-1].kind == "turn_complete"
        if steps:  # the model goes on with the request by itself
            self._cut = cut
            if not over:
                self._goes_on_with_step(steps[-1])
            elif cut:
                s._finish_out()
            for ev in steps + (reply[-1:] if over else []):
                s._handle(ev)
            return
        self._turn = turn
        if (cut and (heard or not self._works())) or (owed and turn == _OVER):
            self.state, self._cut, self._heard, self._unheard, self._owed = _GOES_ON, cut, heard, unheard, owed
            if cut and resumes and unheard and not dropping:  # asked for already: the reply may be it
                self._reads, self._reply, self._asked_at = True, reply, s.clock()
                self._read()
            else:
                if reply:
                    self.forget_reply()
                self._dropping, self._clean = dropping or (bool(reply) and not over), over
                self._ask()
        elif turn != _OPEN and not over:
            if reply:
                self.forget_reply()
            self.state, self._dropping, self._asked_at = _HUSH, bool(reply), s.clock()
        elif reply:
            self.forget_reply()

    def _runs(self, call_id: str) -> bool:
        """This call has no answer yet: its step is under way, or the job it started."""
        tools, task = self.s.tools, self.s._tool_tasks.get(call_id)
        return (task is not None and not task.done()) or (bool(call_id) and call_id == tools.job_call and tools.job_running)

    def _works(self) -> bool:
        """A step or a job is under way: its end brings the model's next words."""
        s = self.s
        return bool(s._busy or s._tool_tasks_running() or s.tools.job_running or s.tools.screen_running)

    def _quiet_again(self) -> None:
        """The sound is forgotten: by the echo guard, the judge and the detector, and as something the user said."""
        s = self.s
        for part, name in ((s.d.echo, "shut"), (s._judge, "forget"), (s.d.detector, "reset")):
            call = getattr(part, name, None)
            if callable(call):
                try:
                    call()
                except Exception:
                    log.debug("forgetting a sound failed", exc_info=True)
        s._in_line = ""
        s._unheard_since = None
        s._awaiting = s._reply_since is not None
        s._voice_waits = False
        resume = getattr(s.d.speaker, "resume", None)
        if resume is not None:
            try:
                resume()
            except Exception:
                log.warning("letting the speaker go on failed", exc_info=True)

    def forget_reply(self) -> None:
        """A session started again is not told a reply nobody heard."""
        drop = getattr(self.s.d.backend, "drop_reply", None)
        if callable(drop):
            drop()

    # ------------------------------------------------------------------ the rest of the answer

    def _read(self, *, last: bool = False) -> None:
        """Another note would cut the rest of the answer off, and the model goes on after what it had said of it. So the
        reply's first words decide. ``last``: no more of them come."""
        text = "".join(ev.text for ev in self._reply if ev.kind == "transcript_out")
        same = goes_on_with(text, self._unheard, loosely=True)
        if same:
            log.info("live: the reply is the rest of the answer")
            self._goes_on()
        elif same is False or last:
            over = bool(self._reply) and self._reply[-1].kind == "turn_complete"
            if self._reply:
                self.forget_reply()
            self._reads, self._dropping, self._clean = False, bool(self._reply) and not over, over
            self._reply = []
            self._ask()

    def _ask(self) -> None:
        s = self.s
        self._asks += 1
        self._asked_at = s.clock()
        note = go_on_note(self._heard, s._job_request, self._unheard) + s._language_reminder()
        cut = getattr(s.d.backend, "cut_reply", None)
        if callable(cut) and cut():  # (Gemini stops by itself when a note comes in)
            self._dropping, self._clean = True, False
        s._spawn(s._send_text_safe(note, turn=self._asks > 1))

    def _while_going_on(self, ev: LiveEvent) -> bool:
        k, now = ev.kind, self.s.clock()
        if k == "transcript_in":
            self._text += ev.text
            if self._is_sound(final=ev.final):
                self._text = "" if ev.final else self._text
                return True
            self._words(LiveEvent("transcript_in", text=self._text, final=ev.final))
            return True
        if k == "tool_call" and not self._dropping:  # the model goes on with the request by itself
            if not self._clean and now - self._asked_at < TOO_SOON_S:
                self._held.append(ev)
                return True
            self._goes_on_with_step(ev)
            return False
        if k == "tool_cancel" and now - self._asked_at < LATE_S:  # the note did it, and no words of the user's
            self._held = [ev_ for ev_ in self._held if ev_.call_id not in ev.ids]
            self._taken_back(ev.ids)
            return True
        if k in _OUTPUT:
            self._turn = _OVER
            if self._reads:
                self._reply.append(ev)
                self._read()
                return True
            if self._dropping:
                return True
            if self._clean:
                self._goes_on()
                return False
            if self._early_at is None:
                self._early_at = now
                if self._too_soon():
                    self.forget_reply()
            if self._too_soon():
                return True
            self._reply.append(ev)
            if now - self._early_at >= SETTLE_S:
                self._goes_on()
            return True
        if self._reads and k in ("interrupted", "turn_complete") and self._turn != _CUT:
            if k == "interrupted":
                self._reply, self._swallow = [], True
            elif self._swallow and not self._reply:
                self._swallow = False
                return True
            else:
                self._reply.append(ev)
            self._read(last=True)
            return True
        if k == "interrupted":  # the note cut the reply to the sound off
            self._held.clear()
            self._dropping, self._clean, self._swallow, self._early_at = False, True, True, None
            self._reply.clear()
            return True
        if k == "turn_complete":
            if self._turn == _CUT:
                self._turn = _OVER
                return False  # the end of the answer that was cut, which the session has seen
            if self._dropping or self._too_soon():
                self._dropping, self._clean, self._early_at = False, True, None
            elif self._reply:
                self._reply.append(ev)
                self._goes_on()
            else:
                self._leave()  # an empty turn: there was nothing left to say
            return True
        return False

    def _too_soon(self) -> bool:
        """What the model says now began before it can have read the note: it is about the sound."""
        return self._early_at is not None and self._early_at - self._asked_at < TOO_SOON_S

    def _goes_on_with_step(self, ev: LiveEvent) -> None:
        """The answer's line is over. What the model still says before this step's result ("I'll get started") is part of
        its reply to the sound."""
        cut, dropped = self._cut, self._dropped + "".join(r.text for r in self._reply if r.kind == "transcript_out")
        self._reset()
        self.state, self._dropping, self._step_id, self._asked_at = _HUSH, True, ev.call_id, self.s.clock()
        self._dropped = dropped
        if cut:
            self.s._finish_out()

    def _watch_going_on(self, now: float) -> None:
        if self._held and now - self._asked_at >= TOO_SOON_S:  # the note did not cut it off
            held = self._held
            self._goes_on_with_step(held[-1])
            for ev in held:
                self.s._handle(ev)
            return
        if self._reads:
            if now - self._asked_at >= READ_S:
                self._read(last=True)
            return
        if self._early_at is not None and not self._too_soon():
            if now - self._early_at >= SETTLE_S:
                self._goes_on()
            return
        if self.s._speaker_has_audio() and now - self._asked_at < 2 * GO_ON_S:
            return  # the user still hears what was there
        if now - self._asked_at < GO_ON_S:
            return
        if self._asks < 2:
            log.info("live: the rest of the answer does not come; asking once more")
            self._ask()
            self._dropping, self._clean, self._early_at = False, True, None
        else:
            log.info("live: the rest of the answer never came")
            self._leave()

    def _goes_on(self) -> None:
        """The rest of the answer is here."""
        s, held, cut = self.s, self._reply, self._cut
        swallow = self._swallow
        self._reset()
        self._swallow = swallow
        self._join = cut and bool(s._out_line.strip())
        for ev in held:
            s._handle(ev)

    def _leave(self) -> None:
        """Nothing more comes: the line is over, and the checks of an unfinished request may go on."""
        s, cut, owed = self.s, self._cut, self._owed
        self._reset()
        if cut:
            s._finish_out()
        s._reply_since, s._awaiting = (s.clock() if owed else None), owed  # an answer still owed is asked for as ever
        s._last_out_at, s._stall_checked = s.clock(), -1
        s._update_state()

    def join(self, piece: str) -> str:
        """The first words after a break go on in the same line."""
        if self._join and piece.strip():
            self._join = False
            return " " + piece.lstrip()
        return piece

    # ------------------------------------------------------------------ Voxling is quiet

    def _while_hushing(self, ev: LiveEvent) -> bool:
        """The reply to a sound that needed none: not heard, not shown."""
        k = ev.kind
        if k == "turn_complete" and self._turn == _CUT:
            self._turn = _OVER
            return False
        if k in _SPEECH:
            self._turn = _OVER
            if self._result_at is not None:
                return self._after_result(ev)
            if not self._dropping:
                self._dropping = True
                self.forget_reply()
            self._dropped += ev.text
            return True
        if k in ("interrupted", "turn_complete"):
            step = self._step_id is not None
            if k == "turn_complete" and self._reply:
                self._let_out([] if self._repeated() else self._reply)
                return False
            self._reset()
            self._swallow = k == "interrupted"
            if step:  # the session knows of this turn: it had a call
                self.s._handle(ev if k == "turn_complete" else LiveEvent("turn_complete"))
            return True
        if k == "tool_call":
            self._goes_on_with_step(ev)
        elif k == "transcript_in" and ev.text.strip() and not may_become_a_sound(ev.text):
            self._reset()
        return False

    def _after_result(self, ev: LiveEvent) -> bool:
        """The step's result is out: what comes now is heard, but not the end of the dropped sentence, nor that once more."""
        now = self.s.clock()
        unfinished = self._dropped.strip() and self._dropped.strip()[-1] not in ".!?\u2026\u061f\u06d4\u3002"
        if unfinished and not self._reply and now - self._result_at < LATE_S:
            self._dropped += ev.text
            return True
        if self._early_at is None:
            self._early_at = now
        self._reply.append(ev)
        text = "".join(r.text for r in self._reply if r.kind == "transcript_out")
        again = said_already(text, self._dropped)
        if again:
            self._early_at = now
            if ev.kind == "transcript_out":
                self._reply = [LiveEvent("transcript_out", text=text)]  # the voice before it is dropped
        elif again is False:
            first = self._reply[0]
            self._let_out(self._reply[1:] if first.kind == "transcript_out" and said_already(first.text, self._dropped)
                          else self._reply)
        return True

    def _repeated(self) -> bool:
        return bool(said_already("".join(r.text for r in self._reply if r.kind == "transcript_out"), self._dropped))

    def _let_out(self, held: list[LiveEvent]) -> None:
        self._reset()
        for ev in held:
            self.s._handle(ev)

    # ------------------------------------------------------------------ calls the service took back for a sound

    def made(self, ev: LiveEvent) -> None:
        """This call of the model's starts now."""
        if ev.call_id:
            self._calls[ev.call_id] = ev
            while len(self._calls) > 60:
                del self._calls[next(iter(self._calls))]

    def _taken_back(self, ids: Any) -> None:
        """... and the service took these back for a sound: what they do goes on."""
        for old in [old for old, new in self._again.items() if new in ids]:
            del self._again[old]
        self.withdrawn.update(i for i in ids if self._runs(i))

    def stopped(self, ids: Any) -> list[str]:
        """The user spoke, and the service took these calls back: the steps to stop, those behind a repeated call too."""
        behind = [old for old, new in self._again.items() if new in ids]
        for old in behind:
            del self._again[old]
            self.withdrawn.discard(old)
        return [*ids, *behind]

    def same_again(self, ev: LiveEvent) -> bool:
        """The model makes a call again that was taken back for a sound (measured: nearly always). True: it does not
        run a second time; the one under way answers it, or the one that was done before the model could know."""
        what, now = _step(ev), self.s.clock()
        known = [i for i in self._calls if i in self.withdrawn and i not in self._again and self._runs(i)]
        same = [i for i in known if self._calls[i].name == ev.name and self._calls[i].args == ev.args]
        same += [i for i in known if what and _step(self._calls[i]) == what]
        if same and ev.call_id:
            log.info("live: the model makes a call again that is still under way: %s", ev.name)
            self._again[same[0]] = ev.call_id
            return True
        for call, result, at in self._told:
            if now - at < TOO_SOON_S and (call.name, call.args) == (ev.name, ev.args):
                self.s._spawn(self.s.d.backend.send_tool_result(ev.call_id, ev.name, result))
                return True
        return False

    def answers(self, call_id: str, *, last: bool = True) -> str | None:
        """The call to answer with what ``call_id`` did: itself, the same one made again, or None (it goes as a note)."""
        taken, new = call_id in self.withdrawn, self._again.get(call_id)
        if last:
            self._calls.pop(call_id, None)
            self._again.pop(call_id, None)
            self.withdrawn.discard(call_id)
        return new if taken else call_id

    def answered(self, call_id: str) -> None:
        """This call has its result: what the model says from now on is about that."""
        if self.state == _HUSH and self._step_id is not None and call_id == self._step_id:
            self._result_at = self.s.clock()

    def tell(self, text: str, ev: LiveEvent | None = None, result: dict[str, Any] | None = None) -> None:
        """A result that can't be an answer goes as a note. A note cuts off what the model says, and the service takes
        back what it called: this one waits until that is over."""
        now = self.s.clock()
        self._told = [t for t in self._told if now - t[2] < TOO_SOON_S]
        self._notes.append((text, now))
        if ev is not None and result is not None:
            self._told.append((ev, result, now))
        self._send_notes(ev.call_id if ev is not None else "")

    def _send_notes(self, but: str = "") -> None:
        s, now = self.s, self.s.clock()
        busy = any(i != but and not t.done() for i, t in s._tool_tasks.items()) or (s._model_turn_open and self.state != _HUSH)
        if busy and now - self._notes[0][1] < NOTE_S:
            return
        notes, self._notes = self._notes, []
        self._told = [(ev, result, now) for ev, result, _at in self._told]
        s._spawn(s._send_text_safe("\n".join(text for text, _at in notes)))

    def nothing_said(self, line: str) -> bool:
        """A line of the user's is over. True: it was only a sound, so it is no request, nobody is shown it, and the
        reply to it is not heard."""
        s = self.s
        if not line or not only_a_sound(line, question=self.question_open(), language=s._reply_code()):
            self._spoke.add(_language_of(line))
            return False
        log.info("live: only a sound, no words, while Voxling is quiet: no answer to it")
        s._unheard_since = None
        s._in_line = ""
        if self._owed:
            return True  # the answer to the question before it is still to come
        s._reply_since, s._awaiting, s._turn_end_due = None, False, False
        if self.state == _IDLE:
            self._reset()
            self.state, self._asked_at = _HUSH, s.clock()
        return True

    def line_begins(self, owed: bool) -> None:
        """The first words of a new line of the user's. ``owed``: the last one has no answer yet."""
        if self.state == _IDLE:
            self._owed = owed

    # ------------------------------------------------------------------ giving up on it

    def clear(self, *, resume: bool = True) -> None:
        """Something else happened (muted, Esc, typed words, a lost connection): nothing waits any more."""
        s = self.s
        if self.state == _IDLE:
            return
        waited, cut = self.state == _WAITS, self._cut
        back = self._calls_back
        self._reset()
        if waited and resume:
            self._quiet_again()
        s._voice_waits = False
        if cut:
            s._finish_out()
        for ev in back:
            s._handle(ev)
