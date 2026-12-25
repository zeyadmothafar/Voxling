"""A day and time in the user's own words, on this PC's clock: "tomorrow at 4pm", "next week Tuesday 10 to 11",
"in 2 hours", "غدا الساعة 4 العصر", "mañana a las 5 menos cuarto", "ce soir à 8h", "vrijdag om half vijf".

The calendar skill (``skills.events``) parses the words here, in code, so the model never works out a date: on
21 Dec it put "tomorrow Tuesday at 4 pm" on Monday. Everything is wall-clock time on the PC (naive ``datetime``);
the skill adds the zone's offset when it builds a link.

Two steps. ``_prepare`` turns the phrases of five languages into tokens ("{d1}" tomorrow, "{wd4}" Friday, "{w1}"
next week, "{evening}", "{c4:30a}" a clock time...). ``parse_when`` works out the day and the hour from the tokens.
A token or a time word it did not use means that it did not understand everything: it asks (``WhenAsk``), never
guesses. The rules, so the same words always give the same result:

* A weekday ("Monday", "this Monday", "coming Monday", "el lunes que viene", "lundi prochain", "الاثنين الجاي") is
  the next one after today, 1 to 7 days ahead. English "next" and Dutch "volgende" ask when it could also be the one
  a week later ("next Friday" on a Tuesday). "The Friday after next" is one week after the coming Friday.
* "Next week Tuesday" is in the next calendar week: from Monday; English weeks may also start on Sunday, Arabic ones
  on Saturday or Sunday. When that changes the date, it asks.
* No day: today if the time is still ahead, else tomorrow. A start that has passed is asked about.
* A month day without a year: this year, or next year once that day has passed.
* "3/4" is refused (March 4 or 3 April?) unless one number is above 12. ISO dates (2026-12-22) always work.
* An hour without am/pm, a 24-hour form or a part of the day ("in the afternoon", "العصر") is read as office
  hours: 1 to 6 in the afternoon, 7 to 11 in the morning, 12 noon. The result says so (``guessed``).
* 12 at night, and "tonight at 1", are after midnight: the night of the day that was said. "Friday at midnight" asks.
* A range ("10 to 11") sets the end; "for 30 minutes" sets the length; else ``duration`` (default 60 minutes).
* Two different days or two times in the words are refused, never settled by a guess.

``When.interpreted`` says why the words were more than simple ("next week", "after midnight"), so the exact day and
time (``When.exact``) should be said before anything is saved.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from ..core.text import N_, fmt, marked

DEFAULT_MINUTES = 60

WEEKDAYS_EN = (N_("Monday"), N_("Tuesday"), N_("Wednesday"), N_("Thursday"), N_("Friday"), N_("Saturday"), N_("Sunday"))
MONTHS_EN = (N_("January"), N_("February"), N_("March"), N_("April"), N_("May"), N_("June"), N_("July"), N_("August"),
             N_("September"), N_("October"), N_("November"), N_("December"))


WHICH_TIME = N_("Which day and time do you mean?")


class WhenError(ValueError):
    """The words give no single clear start: the message says what is missing, for the model to ask."""


class WhenAsk(WhenError):
    """The words can be read, but not surely: the user must be asked. ``kind`` is "two" (they have two common
    meanings: ``options``), "past" (the start, ``options[0]``, has passed), "time" (the hour does not fit the part of
    the day), "left" (time words were not understood: ``reading`` is what the rest says) or "check" (is
    ``options[0]`` right?). ``question`` makes the question."""

    def __init__(self, message: str, kind: str, options: tuple[datetime, ...] = (), reading: When | None = None):
        super().__init__(message)
        self.kind, self.options, self.reading = kind, options, reading


@dataclass
class When:
    start: datetime  # wall clock on this PC, no zone
    end: datetime
    guessed: str = ""  # how an hour without am/pm was read ("" when nothing was guessed)
    sure: bool = True  # the day and the time were both said outright (no office-hours guess, no default day)
    said_length: bool = False  # an end ("10 to 11") or a length ("for 30 minutes") was in the words
    interpreted: str = ""  # why the words were more than simple ("next week"): say ``exact`` before saving

    @property
    def exact(self) -> str:
        """"Tuesday 22 December 2026, 16:00 to 17:00"."""
        return spoken(self)


# --------------------------------------------------------------------------- words (normalized spellings)


def _table(rows: tuple[tuple[str, ...], ...], first: int = 0) -> dict[str, int]:
    return {word: i for i, words in enumerate(rows, start=first) for word in words}


# English short forms ("fri") are read only beside a date word: "mon" is French for "my", "sun" and "sat" are words.
_WEEKDAYS = _table((
    ("monday", "lunes", "lundi", "maandag", "الاثنين", "الاتنين", "التنين"),
    ("tuesday", "martes", "mardi", "dinsdag", "الثلاثاء", "ثلاثاء", "التلاتاء", "التلاتا", "التلات", "الثلاثا", "الثلوث"),
    ("wednesday", "miercoles", "mercredi", "woensdag", "الاربعاء", "اربعاء", "الاربعا", "الاربع", "الربوع"),
    ("thursday", "jueves", "jeudi", "donderdag", "الخميس", "خميس"),
    ("friday", "viernes", "vendredi", "vrijdag", "الجمعه", "جمعه"),
    ("saturday", "sabado", "samedi", "zaterdag", "السبت", "سبت"),
    ("sunday", "domingo", "dimanche", "zondag", "الاحد", "الحد")))
# "وال...", "بال...", "لل...": and, on, for.
_WEEKDAYS.update({pre + w[cut:]: n for w, n in list(_WEEKDAYS.items()) if w.startswith("ال")
                  for pre, cut in (("و", 0), ("ب", 0), ("لل", 2))})
_SHORT_DAYS = _table((("mon",), ("tue", "tues"), ("wed", "weds"), ("thu", "thur", "thurs"), ("fri",), ("sat",),
                      ("sun",)))
_MONTHS = _table((
    ("january", "jan", "enero", "janvier", "januari", "يناير", "كانون الثاني"),
    ("february", "feb", "febrero", "fevrier", "februari", "فبراير", "شباط"),
    ("march", "mar", "marzo", "mars", "maart", "مارس", "اذار"),
    ("april", "apr", "abril", "avril", "ابريل", "نيسان"),
    ("may", "mayo", "mai", "mei", "مايو", "ايار"),
    ("june", "jun", "junio", "juin", "juni", "يونيو", "حزيران"),
    ("july", "jul", "julio", "juillet", "juli", "يوليو", "تموز"),
    ("august", "aug", "agosto", "aout", "augustus", "اغسطس", "اب"),
    ("september", "sep", "septiembre", "septembre", "سبتمبر", "ايلول"),
    ("october", "oct", "octubre", "octobre", "oktober", "okt", "اكتوبر", "تشرين الاول"),
    ("november", "nov", "noviembre", "novembre", "نوفمبر", "تشرين الثاني"),
    ("december", "dec", "diciembre", "decembre", "dic", "ديسمبر", "كانون الاول")), first=1)
# Hours, minutes and lengths as words (a speech transcript sometimes spells them out).
_NUMBER_WORDS = _table((
    ("one", "uno", "una", "un", "une", "een", "واحد", "واحده", "وحده"),
    ("two", "dos", "deux", "twee", "اتنين", "ثنتين", "اثنين", "تنتين"),
    ("three", "tres", "trois", "drie", "ثلاث", "ثلاثه", "تلاته", "تلات"),
    ("four", "cuatro", "quatre", "vier", "اربع", "اربعه"),
    ("five", "cinco", "cinq", "vijf", "خمس", "خمسه"),
    ("six", "seis", "zes", "ست", "سته"),
    ("seven", "siete", "sept", "zeven", "سبع", "سبعه"),
    ("eight", "ocho", "huit", "acht", "ثمان", "ثماني", "ثمانيه", "تمانيه", "تمنيه", "تمن"),
    ("nine", "nueve", "neuf", "negen", "تسع", "تسعه"),
    ("ten", "diez", "dix", "tien", "عشره", "عشر"),
    ("eleven", "once", "onze", "elf", "حداش", "احدعش", "حداعش", "احد عشر"),
    ("twelve", "doce", "douze", "twaalf", "اتناش", "اثناعش", "اطناعش", "اثنا عشر"),
    ("thirteen", "trece", "treize", "dertien"),
    ("fourteen", "catorce", "quatorze", "veertien"),
    ("fifteen", "quince", "quinze", "vijftien", "خمستاشر", "خمسه عشر"),
    ("sixteen", "dieciseis", "seize", "zestien"),
    ("seventeen", "diecisiete", "dix-sept", "zeventien"),
    ("eighteen", "dieciocho", "dix-huit", "achttien"),
    ("nineteen", "diecinueve", "dix-neuf", "negentien"),
    ("twenty", "veinte", "vingt", "twintig", "عشرين", "عشرون"),
    ("twenty-one", "veintiuna", "veintiuno", "vingt-et-une", "vingt-et-un", "eenentwintig"),
    ("twenty-two", "veintidos", "vingt-deux", "tweeentwintig"),
    ("twenty-three", "veintitres", "vingt-trois", "drieentwintig"),
    ("twenty-four", "veinticuatro", "vingt-quatre", "vierentwintig"),
    ("twenty-five", "veinticinco", "vingt-cinq", "vijfentwintig")), first=1)
_NUMBER_WORDS.update({w: n for n, words in (
    (30, "thirty treinta trente dertig ثلاثين تلاتين"), (35, "thirty-five trente-cinq"), (40, "forty cuarenta "
     "quarante veertig اربعين"), (45, "forty-five quarante-cinq vijfenveertig"), (50, "fifty cincuenta cinquante "
     "vijftig خمسين"), (55, "fifty-five cinquante-cinq")) for w in words.split()})
# Also words of their own ("a", "once", "elf"): numbers only where an hour or a count must be (``_numbers``).
_GUARDED = {"un", "une", "een", "una", "uno", "once", "elf", "ست", "سبع", "وحده", "اثنين", "عشر"}
_ORDINALS = _table((("first",), ("second",), ("third",), ("fourth",), ("fifth",), ("sixth",), ("seventh",), ("eighth",),
                    ("ninth",), ("tenth",), ("eleventh",), ("twelfth",), ("thirteenth",), ("fourteenth",),
                    ("fifteenth",), ("sixteenth",), ("seventeenth",), ("eighteenth",), ("nineteenth",), ("twentieth",),
                    ("twenty-first",), ("twenty-second",), ("twenty-third",), ("twenty-fourth",), ("twenty-fifth",),
                    ("twenty-sixth",), ("twenty-seventh",), ("twenty-eighth",), ("twenty-ninth",), ("thirtieth",),
                    ("thirty-first",)), first=1)
_ARABIC_HOURS = _table((("الواحده",), ("الثانيه", "التانيه"), ("الثالثه", "التالته"), ("الرابعه",), ("الخامسه",),
                        ("السادسه",), ("السابعه",), ("الثامنه", "التامنه"), ("التاسعه",), ("العاشره",),
                        ("الحاديه عشره", "الحاديه عشر"), ("الثانيه عشره", "الثانيه عشر")), first=1)
# Words that tell the language (for the few phrases that differ: "half 5", the first day of the week, "hier").
_HINTS = {
    "en": "the at on next this tomorrow today tonight from to of and in past after with for monday tuesday "
          "wednesday thursday friday saturday sunday o'clock an half quarter until coming",
    "nl": "om uur morgen vandaag vanavond vanmiddag vanochtend overmorgen volgende komende op het een van tot over met "
          "voor maandag dinsdag woensdag donderdag vrijdag zaterdag zondag kwart deze maak half middag avond ochtend",
    "fr": "le la a demain heures heure prochain prochaine ce soir de et du dans lundi mardi mercredi jeudi vendredi "
          "samedi dimanche moins quart h apres-midi midi matin un une hier",
    "es": "el la las manana que viene proximo proxima de y por en hoy lunes martes miercoles jueves viernes sabado "
          "domingo tarde noche a menos cuarto un una del"}
_HINTS = {lang: frozenset(words.split()) for lang, words in _HINTS.items()}
_SHARED = {w for lang, words in _HINTS.items() for w in words if any(w in _HINTS[o] for o in _HINTS if o != lang)}
# The first day of a week (0 Monday, 5 Saturday, 6 Sunday) people who speak it may mean.
_WEEK_STARTS = {"en": (0, 6), "nl": (0,), "fr": (0,), "es": (0,), "ar": (6, 5)}

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_ARABIC_MARKS = re.compile("[\u064b-\u0652\u0640\u0670]")  # short vowels, tatweel
_LETTERS = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "’": "'", "‘": "'", "–": "-", "—": "-",
                          "،": ",", "؟": "?", "à": "a", "{": " ", "}": " "})


def _plain(c: str) -> str:
    """A Latin letter without its accent (é -> e, ñ -> n); any other character as it is."""
    if c.isascii():
        return c
    base = unicodedata.normalize("NFD", c)[0]
    return base if base.isascii() else c


def normalize(text: str) -> str:
    """Lower case, ASCII digits, no accents, one spelling of Arabic letters, "p.m." as "pm"."""
    t = unicodedata.normalize("NFKC", str(text or "")).translate(_DIGITS).casefold()
    t = "".join(c for c in t if unicodedata.category(c) != "Cf")
    t = _ARABIC_MARKS.sub("", t).translate(_LETTERS)
    t = "".join(_plain(c) for c in t)
    t = re.sub(r"(?<![a-z])([ap])\s*\.\s*m\b\.?", r"\1m", t)
    t = re.sub(r"(?<=\d) ?([ap]) m\b\.?", r" \1m", t)  # "10 p m", as a model writes it
    return " ".join(t.split())


# --------------------------------------------------------------------------- step 1: phrases to tokens

_W = r"(?<![\w'{])"  # a word starts here, not inside a token (Arabic letters are word characters too)
_E = r"(?![\w'])"


def _any(words) -> str:
    return "|".join(sorted((re.escape(w) for w in words), key=len, reverse=True))


def _rules(*rows: tuple[str, object]) -> tuple:
    """(compiled whole-word pattern, replacement) rows, applied in order."""
    return tuple((re.compile(rf"{_W}(?:{pattern}){_E}"), out if callable(out) else f" {out} ") for pattern, out in rows)


def _apply(s: str, rules: tuple) -> str:
    for pattern, out in rules:
        s = pattern.sub(out, s)
    return s


_WD = _any(_WEEKDAYS)
_MO = _any(_MONTHS)
_GREETINGS = _rules(
    (r"good (?:morning|afternoon|evening|night)|buenos dias|buenas (?:tardes|noches)|bonjour|bonsoir|"
     r"bonne (?:nuit|soiree|journee)|goeden? ?(?:morgen|middag|avond|nacht)|(?:صباح|مساء) (?:الخير|النور|الفل)", ""))
_EVERY = _rules(
    (r"daily|weekly|monthly|yearly|dagelijkse?|wekelijkse?|maandelijkse?|diari[oa]|semanal|mensual|quotidien(?:ne)?|"
     r"hebdomadaire|mensuel(?:le)?|يوميا|اسبوعيا|شهريا", "{often}"),  # "weekly" in a name, beside one date, is no repeat
    (r"every|each|elke?|iedere?|cada|todos los|todas las|tous les|toutes les|chaque|weekdays|diariamente|semanalmente|"
     r"(?:mon|tues|wednes|thurs|fri|satur|sun)days|(?:lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche)s|"
     r"los (?:lunes|martes|miercoles|jueves|viernes|sabados|domingos)|(?:maan|dins|woens|donder|vrij|zater|zon)dag(?:s|en)|"
     r"كل(?= (?:يوم|اسبوع|شهر|ال))", "{every}"))

# Days counted from today, and parts of the day; longer phrases first. "Mañana" and "morgen" are "tomorrow" or
# "morning", "hier" is French "yesterday" and Dutch "here".
_DAYS = {
    "en": _rules(
        (r"(?:the )?day after tomorrow", "{d2}"), (r"(?:the )?day before yesterday", "{d-2}"),
        (r"tomorrow", "{d1}"), (r"yesterday", "{d-1}"), (r"last night", "{d-1} {night}"),
        (r"tonight", "{d0} {evening}"), (r"this morning", "{d0} {morning}"), (r"this (?:afternoon|arvo)",
                                                                             "{d0} {afternoon}"),
        (r"this evening", "{d0} {evening}"), (r"today|this day", "{d0}"),
        (r"(?:at |by )?midnight", "{mid}"), (r"(?:at |in the )?(?:noon|midday|noontime)", "{noon}"),
        (r"(?:in the |the |early |late )*morning", "{morning}"), (r"(?:in the |the |early |late )*afternoon",
                                                                 "{afternoon}"),
        (r"(?:in the |the |early |late )*evening", "{evening}"), (r"(?:at |in the |the )?night", "{night}")),
    "nl": _rules(
        (r"overmorgen", "{d2}"), (r"eergisteren", "{d-2}"), (r"gister(?:en)?avond", "{d-1} {evening}"),
        (r"gister(?:en)?", "{d-1}"), (r"vandaag", "{d0}"), (r"vanavond", "{d0} {evening}"),
        (r"vanmiddag", "{d0} {afternoon}"), (r"van(?:ochtend|morgen)", "{d0} {morning}"),
        (r"vannacht", "{d0} {night}"), (r"morgen ?(?:ochtend|vroeg)", "{d1} {morning}"),
        (r"morgen ?middag", "{d1} {afternoon}"), (r"morgen ?avond", "{d1} {evening}"),
        (r"morgen ?nacht", "{d1} {night}"),
        (r"'?s ?(?:morgens|ochtends)", "{morning}"), (r"'?s ?middags", "{afternoon}"),
        (r"'?s ?avonds", "{evening}"), (r"'?s ?nachts", "{snachts}"),
        (r"(?:om )?middernacht", "{mid}"), (r"morgen", "{d1}"),
        (r"(?:in de |de )?ochtend", "{morning}"), (r"(?:in de |de )?middag", "{afternoon}"),
        (r"(?:in de |de )?avond", "{evening}"), (r"(?:in de |de )?nacht", "{night}")),
    "fr": _rules(
        (r"apres[- ]?demain", "{d2}"), (r"avant[- ]?hier", "{d-2}"), (r"ce matin", "{d0} {morning}"),
        (r"ce soir", "{d0} {evening}"), (r"cet(?:te)? (?:apres[- ]?midi|aprem)", "{d0} {afternoon}"),
        (r"cette nuit", "{d0} {night}"), (r"ce midi", "{d0} {noon}"), (r"demain", "{d1}"),
        (r"aujourd'hui", "{d0}"),
        (r"(?:de l'|l'|dans l'|en |d')?(?:apres[- ]midi|aprem)", "{afternoon}"),
        (r"(?:du |le |au |dans la |en )?(?:matin|matinee)|du mat", "{morning}"),
        (r"(?:du |le |au |dans la |en )?(?:soir|soiree)", "{evening}"),
        (r"(?:de la |de |dans la |la )?nuit", "{night}"),
        (r"(?:a |vers )?minuit", "{mid}"), (r"(?:a |du |vers )?midi", "{noon}")),
    "es": _rules(
        (r"pasado manana", "{d2}"), (r"anteayer|antes de ayer", "{d-2}"), (r"ayer", "{d-1}"),
        (r"anoche", "{d-1} {night}"), (r"esta manana", "{d0} {morning}"), (r"esta tarde", "{d0} {afternoon}"),
        (r"esta noche", "{d0} {night}"), (r"esta madrugada", "{d0} {dawn}"),
        (r"manana (?:por|en|a) la manana|manana temprano", "{d1} {morning}"),
        (r"(?:de|por|en|a) la manana", "{morning}"), (r"(?:de|por|en|a) la tarde", "{afternoon}"),
        (r"(?:de|por|en|a) la noche|de noche", "{night}"), (r"(?:de|por|en) la madrugada|de madrugada", "{dawn}"),
        (r"(?:a (?:la )?)?medianoche", "{mid}"), (r"(?:al? |del )?mediodia", "{noon}"), (r"hoy", "{d0}"),
        (r"manana", "{d1}")),
    "ar": _rules(
        (r"(?:بعد|عقب) (?:غد|الغد|غدا|بكره|بكرا|بكر|باكر|باجر)", "{d2}"),
        (r"(?:اول|قبل) (?:امس|امبارح|مبارح|البارح)", "{d-2}"),
        (r"ليله (?:امس|امبارح)", "{d-1} {night}"), (r"امس|امبارح|مبارح|البارح|البارحه", "{d-1}"),
        (r"[ولب]?(?:الليله|هالليله)(?: دي| هذي| هاي)?", "{d0} {night}"),
        (r"[ولب]?(?:اليوم|هاليوم|النهارده|انهارده|هالنهار)", "{d0}"),
        (r"[ولب]?(?:غدا|الغد|غد|بكره|بكرا|باكر|باجر)", "{d1}"),
        (r"(?:بعد )?منتصف الليل (?:ب|ال)?", "{mid}"),
        (r"(?:في |ب|عند )?(?:منتصف|نص) الليل", "{mid}"),
        (r"(?:في )?(?:بعد|عقب) (?:الظهر|الضهر|الظهيره|الظهير)", "{afternoon}"), (r"قبل (?:الظهر|الضهر)", "{morning}"),
        (r"(?:(?:بعد|وقت|صلاه) )*(?:الفجر|فجرا)", "{dawn}"),
        (r"(?:في |وقت )?(?:صباحا|صباح|الصبح|الصباح|الصبحيه|بالصبح|الضحي|ضحي)", "{morning}"),
        (r"(?:وقت |في )?(?:الظهر|ظهرا|الضهر|الظهيره)", "{noon}"),
        (r"(?:(?:بعد|وقت|صلاه|في) )*(?:العصر|عصرا|عصر|العصريه|العصاري)", "{afternoon}"),
        (r"(?:(?:بعد|وقت|صلاه|في) )*(?:المغرب|المغربيه)", "{evening}"),
        (r"(?:(?:بعد|وقت|صلاه) )+(?:العشا|العشاء)|(?<=\d )(?:العشا|العشاء)", "{evening}"),
        (r"(?:في )?(?:مساء|مساءا|المسا|المساء|بالمسا|المسيه)", "{evear}"),
        (r"(?:في )?(?:بالليل|ليلا|الليل|بليل|ليل)", "{night}")),
}
_YESTERDAY_FR = _rules((r"hier soir", "{d-1} {evening}"), (r"hier", "{d-1}"))
_NOW = _rules((r"(?:right |just )?now|ahora(?: mismo)?|maintenant|nu|الان|دلوقتي|هلق|الحين", "{now}"))
# "Next", "coming", "this", "last" beside a weekday (checked only there) or a week or month.
_BEFORE = {"next": r"next|volgende", "coming": r"(?:this |the )?(?:coming|upcoming)|komende|aankomende|aanstaande|"
           r"eerstvolgende|(?:este )?proximo", "this": r"this|deze|este|ce|هذا|هاد|هاي", "last": r"last|afgelopen|vorige"}
_AR_NEXT = (r"القادم|القادمه|الجاي|الجايه|الجي|الجاى|اللي جاي|اللي جايه|المقبل|المقبله|جاي|جايه|الياي|اليايه|"
            r"اللي ياي|التالي")
_AFTER = {"near": rf"que viene|proximo|siguiente|prochain|qui vient|qui arrive|{_AR_NEXT}",
          "this": r"هذا|هذي|هاد|ده|دي|دا", "last": r"pasado|dernier|passe|الماضي|الماضيه|اللي فات|اللي فاتت|الفايت|الفايته|الفائت|الفائته", "next": r"next",
          "coming": r"a\.? ?s\.?"}
_AR_WEEK = r"[ولب]?الاسبوع|بالاسبوع|اسبوع"
_OF = r"(?:(?:of|in|de|del|en|van|in de|من|في) )?(?:(?:the|la|el|le|de) )?"
_PERIODS = _rules(
    (r"(?:the )?week after next|de week na (?:de )?volgende(?: week)?|la semana siguiente a la proxima|"
     rf"(?:{_AR_WEEK}) (?:اللي )?بعد (?:{_AR_NEXT})", "{w2}"),
    (rf"{_OF}(?:next week|volgende week|semana que viene|proxima semana|semana proxima|semana siguiente|semana "
     rf"entrante|semaine prochaine|semaine qui vient|(?:{_AR_WEEK}) (?:{_AR_NEXT}))", "{w1}"),
    (rf"{_OF}(?:(?:this )?(?:coming|upcoming) week|(?:aan)?komende week|aanstaande week)", "{w9}"),
    (rf"{_OF}(?:this week|deze week|esta semana|cette semaine|(?:هذا|هاد) الاسبوع|هالاسبوع|الاسبوع (?:هذا|ده|دا|هاد))",
     "{w0}"),
    (rf"{_OF}(?:last week|vorige week|afgelopen week|semana pasada|semaine (?:derniere|passee)|"
     rf"الاسبوع (?:الماضي|اللي فات|الفايت|الفائت))", "{w-1}"),
    (rf"{_OF}(?:next month|volgende maand|proximo mes|mes que viene|mes proximo|mois prochain|(?:ال)?شهر (?:{_AR_NEXT}))",
     "{mo1}"),
    (rf"{_OF}(?:this month|deze maand|este mes|ce mois(?:-ci)?|هذا الشهر|هالشهر|الشهر (?:هذا|ده|دا))", "{mo0}"))
_BASE = r"(?=\s+(?:(?:on|the|de|op|el|le|يوم)\s+)*(?:\{(?:next|near|coming|this)\}\s+)?\{(?:d|wd)-?\d)"
_AFTER_NEXT = _rules(
    (r"after (?:the )?next(?: one)?|(?:siguiente al|despues del) proximo|(?:d')?apres (?:le )?prochain|"
     rf"na (?:de )?(?:eerst)?(?:volgende|komende|aankomende)|(?:اللي )?بعد (?:{_AR_NEXT})", "{s7}"))

# --- lengths and "in ...": minutes, days or months of "2 hours", "an hour and a half", "ساعتين", "3 semaines"
_UNITS = (
    (r"minutes?|mins?|minutos?|minuten|minuut|minuutjes|دقيقه|دقائق|دقايق", "m", 1),
    (r"hours?|hrs?|uren|uurtjes?|ساعه|ساعات", "h", 60),
    (r"horas?|heures?|uur|hs|h", "x", 60),  # "16 heures", "2 uur" are also a time of day
    (r"days?|dias?|jours?|dagen|dag|يوم|ايام", "d", 1),
    (r"weeks?|semanas?|semaines?|weken|اسبوع|اسابيع", "d", 7),
    (r"fortnights?", "d", 14),
    (r"months?|mes|meses|mois|maand|maanden|شهر|شهور|اشهر", "o", 1))
_HALF = r"(?:and a half|y media|et demie?|en een half|و ?نص|و ?نصف)"
_AND_MINUTES = r"(?: (?:and|y|et|en|و)? ?(\d{1,2}) ?(?:minutes?|mins?|min|minutos?|minuten|دقيقه|دقائق|دقايق))?"
_FIXED = {  # minutes
    r"(?:a |una |une |een |an )?(?:half an hour|half[ -]hour|media hora|demi-?heure|half uur|halfuur|halfuurtje)|"
    r"(?:نص|نصف) ساعه": 30,
    r"(?:a |un |een )?(?:quarter of an hour|quarter hour|cuarto de hora|quart d'heure|kwartier|kwartiertje)|ربع ساعه": 15,
    r"(?:3 )(?:quarters of an hour|cuartos de hora|quarts d'heure|kwartier)|ساعه الا ربع": 45,
    r"(?:ثلث|تلت) ساعه": 20, r"ساعه و ?ربع": 75, r"ساعتين الا ربع": 105,
    r"an hour and a half|hour and a half|anderhalf uur|ساعه و ?نصف?": 90,
    r"ساعتين و ?نصف?": 150, r"ساعتين": 120, r"دقيقتين": 2, r"ساعه": 60, r"(?:1 )?hora y media": 90}
_FIXED_DAYS = {r"يومين": 2, r"اسبوعين": 14, r"اسبوع": 7, r"a fortnight|fortnight": 14, r"une quinzaine(?: de jours)?": 14}


def _lengths(kinds: str, days: bool = True) -> str:
    """The pattern of a length in these kinds of units."""
    units = "|".join(p for p, kind, _ in _UNITS if kind in kinds)
    fixed = [*_FIXED, *(_FIXED_DAYS if days else ()), *(("شهرين", "شهر") if days else ())]
    return (rf"(?:{'|'.join(fixed)}|(?:\d{{1,3}}(?:[.,]\d+)?|an?|half an?|un|une|una|een)[ -]?(?:{_HALF} )?(?:{units})"
            rf"(?: {_HALF})?{_AND_MINUTES})")


_UNIT = "|".join(p for p, _, _ in _UNITS)
_DUR = _lengths("mhxdo")
_DUR_SURE = rf"(?:{_lengths('mh', days=False)}|1 hora)"  # never a time of day, wherever it stands


def _amount(text: str) -> tuple[str, int]:
    """("m", minutes), ("d", days) or ("o", months) of a length in words."""
    w = " ".join(text.split())
    for table, kind in ((_FIXED, "m"), (_FIXED_DAYS, "d")):
        for pattern, n in table.items():
            if re.fullmatch(pattern, w):
                return kind, n
    if w in ("شهر", "شهرين"):
        return "o", 2 if w == "شهرين" else 1
    m = re.fullmatch(rf"(\d{{1,3}}(?:[.,]\d+)?|half an?|\w+?)[ -]?({_HALF} )?({_UNIT})( {_HALF})?{_AND_MINUTES}", w)
    if m is None:
        return "m", 0
    said = m.group(1)
    count = float(said.replace(",", ".")) if said[0].isdigit() else 0.5 if said.startswith("half") else 1.0
    count += 0.5 if m.group(2) or m.group(4) else 0
    for pattern, kind, size in _UNITS:
        if re.fullmatch(pattern, m.group(3)):
            total = count * size + (int(m.group(5) or 0) if size in (1, 60) and kind in "mhx" else 0)
            return ("m" if kind in "mhx" else kind), int(total) if kind != "o" or count == int(count) else 0
    return "m", 0


def _span_token(name: str, text: str, tail: str = "") -> str:
    kind, n = _amount(text)
    if not n:
        return " {unread} "
    return f" {{{name}{'' if kind == 'm' else kind}{n}}} {tail}"


_NOT_COUNTED = r"(?<!\d )(?<!kwart )(?<!half )"  # Dutch "10 over 4", "kwart voor 5" are times, not "in 4 hours"
_IN = rf"in|within|dentro de|de aqui a|dans|d'ici|{_NOT_COUNTED}(?:over|en)|بعد|كمان|خلال"
_FOR = rf"for|lasting|lasts|during|durante|por|pendant|durant|pour|{_NOT_COUNTED}voor|gedurende|لمده|مدته|مدتها"
_SPANS = (
    (re.compile(rf"{_W}({_DUR}) (?:from now|a partir de ahora|vanaf nu|من الان|من دلوقتي){_E}"), "in"),
    (re.compile(rf"{_W}(?:{_IN})\s+(?:about |unos |environ |ongeveer |حوالي )?({_DUR}){_E}"
                r"(?! (?:from|of|after|na|vanaf|apres|despues|من) )"), "in"),
    (re.compile(rf"{_W}(?:{_FOR})\s+(?:about |unos |environ |ongeveer )?({_DUR}){_E}"), "len"),
    (re.compile(rf"{_W}({_DUR})[ -](?:long|lang|de long|de large|de duracion|de duree){_E}"), "len"))
# "2 weeks from Friday", "3 days after tomorrow": moves the day that follows.
_SHIFT = re.compile(rf"{_W}({_DUR}) (?:from|after|on|na|vanaf|apres|a partir de|a partir du|despues de|despues "
                    rf"del|من|بعد){_BASE}")
_BARE_SPAN = re.compile(rf"{_W}(?<!الا )(?<!و )({_DUR_SURE}){_E}(?! \d)(?! (?:before|after|earlier|later|ago|prior|to|past|"
                        r"antes|despues|avant|apres|plus|voor|na|eerder|later|geleden|قبل|بعد))")

# --- times of day: every written form to "{cH:MM:f}". f: "a" 12-hour, am/pm not said; "z" a 24-hour form; "x" exact;
# "s" may also be a length ("de 2 heures"); "n" the word midnight.
_AT = (r"(?:at|around|by|a las|a la|las|sobre las|vers|om|rond|omstreeks|tegen|(?:علي |ع |عند )?الساعه|للساعه|"
       r"بالساعه|عند|ساعه)")
_H = r"(?<![\w:./{-])(\d{1,2})"
_C = r"\{c(\d{1,2}):(\d\d):([axzsn])\}"
_PARTS = r"am|pm|morning|dawn|noon|afternoon|evening|evear|night|snachts"
_PART = rf"\{{({_PARTS})\}}"


def _c(h: int, m: int, flag: str = "") -> str:
    if h > 24 or m > 59 or (h == 24 and m and flag != "n"):
        raise WhenError(f"{h}:{m:02} is not a time of day.")
    return f" {{c{h}:{m:02}:{flag or ('a' if 1 <= h <= 12 else 'x')}}} "


def _to(h: str, minutes: int, flag: str = "") -> str:
    """``minutes`` before the hour ("quarter to 5")."""
    n = int(h) - 1
    return _c(12 if n == 0 else n, 60 - minutes, flag)


def _numbers(s: str) -> str:
    """Hours, minutes, counts and dates written as words, to digits."""
    s = re.sub(r"(?<![\w'])sept\.?(?= \d)|(?<=\d )sept\.?(?![\w'])(?! h)", "september", s)
    s = re.sub(rf"{_W}half ({_any(w for w in _NUMBER_WORDS if w in _DUTCH_HOURS)}){_E}",
               lambda m: f"halfnl {_NUMBER_WORDS[m.group(1)]}", s)
    ordinal = _any(_ORDINALS).replace("\\-", "[- ]")
    fix = lambda m: f"{_ORDINALS[m.group(1).replace(' ', '-')]}th"  # noqa: E731
    s = re.sub(rf"{_W}({ordinal})(?= (?:of )?(?:{_MO}){_E})", fix, s)
    s = re.sub(rf"({_W}(?:{_MO}) (?:the )?)({ordinal}){_E}",
               lambda m: f"{m.group(1)}{_ORDINALS[m.group(2).replace(' ', '-')]}th", s)
    s = re.sub(rf"((?:on )?the )({ordinal})(?=\s*(?:$|[,.]|at |from |of (?:next|this) month))",
               lambda m: f"{m.group(1)}{_ORDINALS[m.group(2).replace(' ', '-')]}th", s)
    s = re.sub(rf"{_W}(?:premier|primero|eerste|اول)(?= (?:de )?(?:{_MO}){_E})", "1", s)
    s = re.sub(rf"{_W}((?:(?:علي |ع )?الساعه|للساعه|من|الي|حتي|لغايه|ل) )({_any(_ARABIC_HOURS)}){_E}",
               lambda m: f"{m.group(1)}{_ARABIC_HOURS[m.group(2)]}", s)
    clock_end = r"(?=\s*(?:$|[,.]|\{|(?:y|menos|uur|hasta|a las|tot|van|op|de la|del) ?))"
    for word, n in _BY_LENGTH:
        w = word.replace("-", "[- ]")
        if word not in _GUARDED:
            s = re.sub(rf"{_W}{w}{_E}", str(n), s)
            continue
        s = re.sub(rf"{_W}{w}(?=(?: {_HALF})?[ -](?:{_UNIT}){_E})", str(n), s)
        before = (r"(?:ا?لساعه|الساعه|للساعه|بين|من|الي) " if word in ("ست", "سبع", "وحده", "اثنين", "عشر") else
                  r"(?:a la|las?|hasta la) " if word in ("una", "uno") else
                  r"(?:a|de|hasta|entre|y|a las|las|hasta las|entre las|de las) " if word == "once" else
                  r"(?:om|tot|van|voor|over|tussen|en|rond|half|half(?:nl)) ")
        if word in ("un", "une"):
            continue
        s = re.sub(rf"({_W}{before}){w}(?![\w']){clock_end if word in ('een', 'una', 'uno') else ''}", rf"\g<1>{n}", s)
    return s


_DUTCH_HOURS = {"een", "twee", "drie", "vier", "vijf", "zes", "zeven", "acht", "negen", "tien", "elf", "twaalf"}
_BY_LENGTH = sorted(_NUMBER_WORDS.items(), key=lambda kv: -len(kv[0]))


def _language(s: str) -> str:
    words = re.findall(r"[a-z'][a-z'-]*", s)
    if re.search(r"dag(?:ochtend|morgen|middag|avond|nacht)|morgen(?:ochtend|middag|avond|vroeg)|"
                 r"half (?:een|twee|drie|vier|vijf|zes|zeven|acht|negen|tien|elf|twaalf)(?!\w)", s):
        return "nl"
    if re.search("[\u0621-\u064a]", s) and (not words or re.search(
            rf"{_W}(?:{_any(w for w in (*_WEEKDAYS, *_MONTHS) if not w.isascii())}|الساعه|بكره|بكرا|غدا|اليوم|النهارده|"
            rf"الليله|بعد|باكر|الصبح|العصر|الظهر|المغرب|بالليل|مساء|صباحا){_E}", s)):
        return "ar"
    score = {lang: sum((1 if w in _SHARED else 2) for w in words if w in hints) for lang, hints in _HINTS.items()}
    return max(score, key=lambda lang: score[lang])  # English first on a tie


def _date_tokens(s: str) -> str:
    """ISO dates, "22 December 2026", "22/12", "on the 25th", "le 25" to "{y20261222}", "{md1222}", "{dom25}"."""
    def iso(m: re.Match) -> str:
        day = _date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        clock = _c(int(m.group(4)), int(m.group(5)), "x") if m.group(4) else ""
        return f" {{y{day:%Y%m%d}}} {clock} "

    s = re.sub(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?:(?:t|,? (?:at )?)(\d{1,2}):(\d{2})(?!\d| ?[ap]m)(?::\d{2}(?:\.\d+)?)?"
               r"(?:z|[+-]\d{2}:?\d{2})?)?(?!\d)", iso, s)

    def named(day_n: int, month: str, year: str | None) -> str:
        n = _MONTHS[month]
        if year:
            return f" {{y{_date(int(year), n, day_n):%Y%m%d}}} "
        _date(2028, n, day_n)  # a leap year: 29 February may exist
        return f" {{md{n:02}{day_n:02}}} "

    s = re.sub(rf"(?<!at )(?<!om )(?<!las )(?<![\w'.:/{{])(\d{{1,2}})(?:st|nd|rd|th|er|e|ste|de)?\s*-?(?:of |de |van )?"
               rf"({_MO}){_E}\.?(?:,?\s+(?:de[l]? )?(\d{{4}})(?![\d:]))?",
               lambda m: named(int(m.group(1)), m.group(2), m.group(3)), s)
    s = re.sub(rf"{_W}({_MO}){_E}\.?\s+(?:the )?(\d{{1,2}})(?:st|nd|rd|th)?(?![\w:/]|\.\d)(?:,?\s+(\d{{4}})(?![\d:]))?",
               lambda m: named(int(m.group(2)), m.group(1), m.group(3)), s)

    def slash(m: re.Match) -> str:
        a, b, year = int(m.group(1)), int(m.group(2)), m.group(3)
        if a != b and a <= 12 and b <= 12:
            raise WhenError(f"{m.group(0).strip()} could be day/month or month/day: ask the user for the month's name.")
        day_n, month = (a, b) if a > 12 or a == b else (b, a)
        if not 1 <= month <= 12:
            raise WhenError(f"{m.group(0).strip()} is not a date: ask the user for the day and the month's name.")
        return named(day_n, MONTHS_EN[month - 1].casefold(), str(int(year) + (2000 if len(year) == 2 else 0)) if year
                     else None)

    s = re.sub(r"(?<![\d:/])(\d{1,2})/(\d{1,2})(?:/(\d{4}|\d{2}))?(?![\d/:])", slash, s)
    s = re.sub(r"(?<![\d:/.-])(\d{1,2})[-.](\d{1,2})[-.](\d{4})(?![\d:])", slash, s)
    s = re.sub(r"(?<![\d:/.-])(2[4-9]|3[01])-(0?[1-9]|1[0-2])()(?![\d/:.-])", slash, s)
    s = re.sub(rf"{_W}(\d{{1,2}}) شهر (\d{{1,2}})(?!\d)", lambda m: named(
        int(m.group(1)), MONTHS_EN[max(1, min(12, int(m.group(2)))) - 1].casefold(), None), s)
    ends = r"(?=\s*(?:$|[,.;!?]|\{|\d|at |in |from |on |of |for |to |a |de |del |du |van |om |vers |من |الساعه |pour |por ))"
    s = re.sub(rf"{_W}(?:(?:on |by )?the |on )?(\d{{1,2}})(?:st|nd|rd|th){ends}", r" {dom\1} ", s)
    s = re.sub(rf"{_W}(?:op )?(?:de )?(\d{{1,2}})(?:e|ste|de){ends}", r" {dom\1} ", s)
    s = re.sub(rf"{_W}(?:(?:le|el)(?: dia| jour)?|dia)\s+(\d{{1,2}})(?:er)?(?![\w:.]|\s*(?:h|uur|heures?|horas?|y|menos)"
               r"(?![\w]))", r" {dom\1} ", s)
    return re.sub(r"(?<![\w'])(?:[بفي]*يوم|بتاريخ|تاريخ)\s+(\d{1,2})(?![\w:])", r" {dom\1} ", s)


def _clock_tokens(s: str, lang: str) -> str:
    """Halves and quarters, "4:30", "16h30", "4 o'clock", "4 pm", "16 uur" to "{cH:MM:f}"."""
    uur = r"(?: ?(?:uur|h|heures?|horas?|o'clock))?"
    rows: list[tuple[str, object]] = [
        (r"\{noon\} (?:et|y) (?:demie?|media)", _c(12, 30, "x")), (r"\{mid\} (?:et|y) (?:demie?|media)", _c(24, 30, "n")),
        (r"half past \{noon\}", _c(12, 30, "x")), (r"half past \{mid\}", _c(24, 30, "n")),
        # Dutch: "half vijf" is 4:30, "5 voor half 5" 4:25
        (rf"(\d{{1,2}})(?: minuten)? voor half(?:nl)? (\d{{1,2}}){uur}", lambda m: _to(m[2], 30 + int(m[1]))),
        (rf"(\d{{1,2}})(?: minuten)? over half(?:nl)? (\d{{1,2}}){uur}", lambda m: _to(m[2], 30 - int(m[1]))),
        (rf"halfnl (\d{{1,2}}){uur}", lambda m: _to(m[1], 30)),
        *([(rf"(5|10|20|25)(?: minuten)? over (\d{{1,2}}){uur}(?! ?(?:weken|dagen|uren|minuten|maanden))",
            lambda m: _c(int(m[2]), int(m[1]))),
           (rf"(5|10|20|25)(?: minuten)? voor (\d{{1,2}}){uur}", lambda m: _to(m[2], int(m[1])))] if lang == "nl" else []),
        (rf"kwart over (\d{{1,2}}){uur}", lambda m: _c(int(m[1]), 15)),
        (rf"kwart voor (\d{{1,2}}){uur}", lambda m: _to(m[1], 15)),
        # English
        (r"half past (\d{1,2})", lambda m: _c(int(m[1]), 30)),
        (r"(?:a )?quarter (?:past|after) (\d{1,2})", lambda m: _c(int(m[1]), 15)),
        (r"(?:a )?quarter (?:to|of|till|before) (\d{1,2})", lambda m: _to(m[1], 15)),
        (r"(\d{1,2})(?: minutes?| mins?)? past (\d{1,2})", lambda m: _c(int(m[2]), int(m[1]))),
        (r"(\d{1,2}) (?:minutes?|mins?) (?:to|before) (\d{1,2})", lambda m: _to(m[2], int(m[1]))),
        # Spanish
        (r"(\d{1,2}) y media", lambda m: _c(int(m[1]), 30)), (r"(\d{1,2}) y cuarto", lambda m: _c(int(m[1]), 15)),
        (r"(\d{1,2}) menos cuarto", lambda m: _to(m[1], 15)),
        (r"(\d{1,2}) menos (5|10|20|25)", lambda m: _to(m[1], int(m[2]))),
        (r"(?:un )?cuarto para las? (\d{1,2})", lambda m: _to(m[1], 15)),
        (r"(5|10|20|25) para las? (\d{1,2})", lambda m: _to(m[2], int(m[1]))),
        (r"(?<!entre )(?<!entre las )(?<!entre la )(\d{1,2}) y (5|10|15|20|25|30|35|40|45|50|55)(?! de)",
         lambda m: _c(int(m[1]), int(m[2]))),
        # French
        (r"(\d{1,2}) ?(?:h|heures?) et (?:demie?)", lambda m: _c(int(m[1]), 30)),
        (r"(\d{1,2}) ?(?:h|heures?) et quart", lambda m: _c(int(m[1]), 15)),
        (r"(\d{1,2}) ?(?:h|heures?) moins (?:le )?quart", lambda m: _to(m[1], 15)),
        (r"(\d{1,2}) ?(?:h|heures?) moins (\d{1,2})", lambda m: _to(m[1], int(m[2]))),
        (r"(\d{1,2}) (?:heures?|horas?|uur) (?:y |en )?([0-5]\d)", lambda m: _c(int(m[1]), int(m[2]), _suffix(m[1]))),
        # Arabic
        (r"(\d{1,2}) ?(?:و ?نصف?|والنصف?|و النصف?) ?و ?(?:خمسه|خمس|5)", lambda m: _c(int(m[1]), 35)),
        (r"(\d{1,2}) ?(?:و ?نصف?|والنصف?|و النصف?) الا (?:خمسه|خمس|5)", lambda m: _c(int(m[1]), 25)),
        (r"(\d{1,2}) ?(?:و ?نصف?|والنصف?|و النصف?)", lambda m: _c(int(m[1]), 30)),
        (r"(\d{1,2}) ?(?:و ?ربع|والربع|و الربع)", lambda m: _c(int(m[1]), 15)),
        (r"(\d{1,2}) ?(?:و ?(?:ثلث|تلت)|والثلث|والتلت)", lambda m: _c(int(m[1]), 20)),
        (r"(\d{1,2}) ?الا (?:ال)?ربعا?", lambda m: _to(m[1], 15)),
        (r"(\d{1,2}) ?الا (?:ال)?(?:ثلث|تلت)", lambda m: _to(m[1], 20)),
        (r"(\d{1,2}) ?الا (?:خمسه|خمس|5)(?: دقايق| دقائق)?", lambda m: _to(m[1], 5)),
        (r"(\d{1,2}) ?الا (?:عشره|عشر|10)(?: دقايق| دقائق)?", lambda m: _to(m[1], 10)),
        (r"(\d{1,2}) و(?:خمسه|خمس|5)(?: دقايق| دقائق)?", lambda m: _c(int(m[1]), 5)),
        (r"(\d{1,2}) و(?:عشره|عشر|10)(?: دقايق| دقائق)?", lambda m: _c(int(m[1]), 10)),
    ]
    s = re.sub(r"(?<=[\dmh])-(?=\d{1,2}(?!\d))", " - ", s)
    s = re.sub(r"(بين (?:الساعه )?\d{1,2}) و ?(?=\d)", r"\1 و ", s)
    for pattern, out in rows:
        s = re.sub(rf"(?<![\w':./{{-]){pattern}{_E}", out, s)
    if m := re.search(rf"{_W}half (\d{{1,2}}){_E}", s):  # Dutch "half 5" 4:30; British "half 5" 5:30
        h = int(m[1])
        s = s[:m.start()] + (_to(m[1], 30) if lang == "nl" else f"{_c(h, 30)} {{half}}") + s[m.end():]
    s = _BARE_SPAN.sub(lambda m: _span_token("len", m[1]), s)
    ap = r"\{?(am|pm)\}?"
    s = re.sub(rf"\{{c(\d{{1,2}}):(\d\d):a\}} *{ap}(?![\w'])", lambda m: _c12(m[1], m[2], m[3]), s)  # "ten past 4 pm"
    s = re.sub(rf"{_H} ([0-5]\d) ?{ap}(?![\w'])", lambda m: _c12(m[1], m[2], m[3]), s)  # "4 30 pm"
    s = re.sub(rf"{_H}[:.](\d{{2}}) ?{ap}(?![\w'])", lambda m: _c12(m[1], m[2], m[3]), s)
    s = re.sub(rf"{_H} ?{ap}(?![\w'])", lambda m: _c12(m[1], "00", m[2]), s)
    s = re.sub(rf"{_H} ?h ?([0-5]\d)(?!\w)", lambda m: _c(int(m[1]), int(m[2]), _suffix(m[1])), s)
    s = re.sub(rf"{_H} ?: ?(\d{{2}})(?::\d{{2}})?{uur}(?![\w:])", lambda m: _c(
        int(m[1]), int(m[2]), "z" if m[1].startswith("0") else ""), s)
    s = re.sub(rf"{_H}\.([0-5]\d){uur}(?![\w:.]|%)", lambda m: _c(
        int(m[1]), int(m[2]), "z" if m[1].startswith("0") else "") if int(m[1]) <= 24 else m[0], s)
    s = re.sub(rf"({_W}(?:{_AT}|a|from|de|tot|hasta|jusqu'a|tussen|entre) )?{_H} ?(h|uur|heures?|horas?|hs|o'clock)"
               rf"{_E}", lambda m: _hour_word(m, lang), s)
    s = re.sub(rf"({_AT} \d{{1,2}}) ([0-5]\d)(?![\w:/])(?! (?:people|personas|personnes|mensen))",
               lambda m: re.sub(r"(\d+)$", lambda h: _c(int(h[1]), int(m[2])), m[1]), s)  # "at 4 30"
    s = re.sub(rf"{_H}(?= ?{_PART})", lambda m: _c(int(m[1]), 0), s)
    return s


def _suffix(hour: str) -> str:
    """"9h" and "09h" are 24-hour times; "4h" is 4 in the afternoon as often as at night: not said."""
    return "z" if hour.startswith("0") or not 1 <= int(hour) <= 6 else "a"


def _c12(h: str, m: str, half: str) -> str:
    n = int(h)
    if not 1 <= n <= 12:  # "16:00 pm"
        return _c(n, int(m), "x")
    return _c(n % 12 + (12 if half == "pm" else 0), int(m), "x")


def _hour_word(m: re.Match, lang: str) -> str:
    lead, h, word = m.group(1) or "", m.group(2), m.group(3)
    if not int(h) or int(h) > 24:
        return m.group(0) if int(h) > 24 else lead + _c(0, 0, "x")
    if word == "o'clock" or word == "uur":
        flag = "a"
    else:
        flag = _suffix(h)
    if int(h) > 12:
        flag = "x"
    elif word != "o'clock" and lead.strip() in (("", "de", "a") if lang == "en" else ("", "de")) and int(h) <= 8:
        flag = "s"  # "une réunion de 2 heures": a length when another time is said
    return lead + _c(int(h), 0, flag)


def _prepare(text: str) -> tuple[str, str]:
    """(the words with every understood phrase as a token, the language)."""
    s = normalize(text)
    lang = _language(s)
    s = re.sub(r"(?<=[a-z])'s(?![\w'])", "", s) if lang == "en" else s  # "tomorrow's", "Friday's"
    s = _apply(s, _GREETINGS)
    s = _apply(s, _EVERY)
    s = re.sub(rf"({_W}(?:maan|dins|woens|donder|vrij|zater|zon)dag) ?(ochtend|morgen|middag|avond|nacht){_E}",
               lambda m: f"{m[1]} {'ochtend' if m[2] == 'morgen' else m[2]}", s)
    s = re.sub(r"(\d)\s*(?:ص)(?!\w)", r"\1 {am} ", s)
    s = re.sub(r"(\d)\s*(?:م)(?!\w)", r"\1 {pm} ", s)
    s = re.sub(r"(?<!\w)ل(?=\d)", "ل ", s)
    s = re.sub(rf"{_W}للساعه{_E}", "ل الساعه", s)
    s = re.sub(rf"{_W}({_WD}|tomorrow) (am|pm){_E}", lambda m: f"{m[1]} {'{morning}' if m[2] == 'am' else '{pm}'}", s)
    for name in (lang, *(k for k in _DAYS if k != lang)):
        s = _apply(s, _DAYS[name])
    if lang == "fr":
        s = _apply(s, _YESTERDAY_FR)
    s = _apply(s, _PERIODS)
    # Weekdays, then "next", "coming", "this", "last" beside them.
    s = re.sub(rf"{_W}يوم (اثنين|اتنين|تلات|اربع|احد){_E}", lambda m: "يوم ال" + m[1], s)
    s = re.sub(rf"{_W}ليله ({_WD}){_E}", lambda m: f" {{eve}} {{wd{_WEEKDAYS[m[1]]}}} ", s)
    s = re.sub(rf"{_W}(?:يوم )?({_WD}){_E}\.?", lambda m: f" {{wd{_WEEKDAYS[m[1]]}}} ", s)
    if lang == "en":
        short = _any(_SHORT_DAYS)
        s = re.sub(rf"(?:(?<=next )|(?<=this )|(?<=on )|(?<![\w'{{.-]))({short})\.?(?=,? *(?:\d|\{{|at |next |the \d|"
                   rf"(?:{_MO}){_E}))|(?:(?<=next )|(?<=this )|(?<=on ))({short})\.?{_E}",
                   lambda m: f" {{wd{_SHORT_DAYS[m[1] or m[2]]}}} ", s)
    s = re.sub(r"(\{wd\d\})\s+(tarde|noche)(?!\w)", lambda m: f"{m[1]} {{{'afternoon' if m[2] == 'tarde' else 'night'}}}",
               s)
    s = re.sub(r"(\{d1\})\s+(tarde|noche)(?!\w)", lambda m: f"{m[1]} {{{'afternoon' if m[2] == 'tarde' else 'night'}}}",
               s)
    s = _apply(s, _AFTER_NEXT) if "{wd" in s else s
    weekend = r"(?:this weekend|este fin de semana|ce week-?end|dit weekend)"
    s = re.sub(rf"{_W}{weekend}(?=,? *(?:(?:on|el|le|op) )?\{{wd[456]\}})|(?<=\{{wd[456]\}}) +{weekend}{_E}", " ", s)
    for name, words in _BEFORE.items():
        s = re.sub(rf"{_W}(?:{words})\s+(?=\{{wd)", f" {{{'near' if name == 'coming' and lang == 'es' else name}}} ", s)
    for name, words in _AFTER.items():
        s = re.sub(rf"(\{{wd\d\}}(?: \{{(?:{_PARTS})\}})?)\s+(?:{words})(?!\w)", rf"\1 {{{name}}} ", s)
    s = _numbers(" ".join(s.split()))
    s = _date_tokens(s)
    s = " ".join(s.split())
    # "Friday week", "vendredi en huit", "vrijdag over een week", "a week from Friday".
    s = re.sub(r"(\{(?:wd|d)-?\d\}) (?:week|en 8)(?!\w)", r"\1 {s7}", s)
    s = re.sub(r"(\{(?:wd|d)-?\d\}) (?:fortnight|en 15)(?!\w)", r"\1 {s14}", s)
    s = re.sub(rf"(\{{wd\d\}}) over ({_DUR}){_E}", lambda m: m[1] + _shift_token(m[2]), s)
    s = re.sub(rf"{_W}(?:1 week|a week|1 fortnight|a fortnight) (?=\{{d[01]\}})",
               lambda m: " {s14} " if "fortnight" in m[0] else " {s7} ", s)
    s = _SHIFT.sub(lambda m: _shift_token(m[1]) if _amount(m[1])[0] == "d" else m[0], s)
    s = re.sub(rf"{_W}(?:dans|pendant|pour|durant) (\d{{1,2}}) ?h ?([0-5]\d){_E}", lambda m: (
        f" {{{'in' if m[0].strip().startswith('dans') else 'len'}{int(m[1]) * 60 + int(m[2])}}} "), s)
    for pattern, name in _SPANS:
        s = pattern.sub(lambda m, name=name: _span_token(name, m[1]), s)
    s = _apply(_clock_tokens(" ".join(s.split()), lang), _NOW)
    return " ".join(s.split()), lang


def _shift_token(text: str) -> str:
    kind, n = _amount(text)
    return f" {{s{n}}} " if kind == "d" and n else " {unread} "


# --------------------------------------------------------------------------- step 2: the day


def _date(year: int, month: int, day: int) -> date:
    try:
        return date(year, month, day)
    except ValueError:
        name = MONTHS_EN[month - 1] if 1 <= month <= 12 else str(month)
        raise WhenError(f"There is no {day} {name} {year}: ask the user for the date.") from None


def long_day(d: date) -> str:
    return f"{WEEKDAYS_EN[d.weekday()]} {d.day} {MONTHS_EN[d.month - 1]} {d.year}"


def spoken(w: When) -> str:
    """"Tuesday 22 December 2026, 16:00 to 17:00": the exact day and times, for the model to repeat."""
    end = f"{w.end:%H:%M}" if w.end.date() == w.start.date() else f"{long_day(w.end.date())} {w.end:%H:%M}"
    return f"{long_day(w.start.date())}, {w.start:%H:%M} to {end}"


def shown(moment: datetime) -> str:
    """"Friday 1 January 2027, 15:00", in the interface's language where it is shown."""
    # tr: a full date and time, such as "Friday 1 January 2027, 15:00"
    return fmt("{weekday} {day} {month} {year}, {time}", weekday=marked(WEEKDAYS_EN[moment.weekday()]), day=moment.day,
               month=marked(MONTHS_EN[moment.month - 1]), year=moment.year, time=f"{moment:%H:%M}")


def question(ask: WhenAsk) -> str:
    """The one short question for the user."""
    if ask.kind == "two" and len(ask.options) == 2:
        return fmt("Which do you mean: {first} or {second}?", first=shown(ask.options[0]), second=shown(ask.options[1]))
    if ask.kind == "past" and ask.options:
        return fmt("{when} has already passed. Which day and time do you mean?", when=shown(ask.options[0]))
    if ask.kind == "check" and ask.options:
        return fmt("Is {when} right?", when=shown(ask.options[0]))
    return WHICH_TIME


def _next_date(today: date, month: int, day_n: int) -> date:
    if (month, day_n) == (2, 29):
        year = next(y for y in range(today.year, today.year + 9) if y % 4 == 0 and (y % 100 or y % 400 == 0)
                    and date(y, 2, 29) >= today)
        return date(year, 2, 29)
    found = _date(today.year, month, day_n)
    return found if found >= today else _date(today.year + 1, month, day_n)


def _month_later(d: date, months: int) -> date:
    total = d.year * 12 + d.month - 1 + months
    return _date(total // 12, total % 12 + 1, d.day)


def _in_week(around: date, weekday: int, start: int) -> date:
    """The ``weekday`` in the calendar week (beginning on ``start``) that holds ``around``."""
    first = around - timedelta(days=(around.weekday() - start) % 7)
    return first + timedelta(days=(weekday - start) % 7)


class _Tokens:
    """The prepared words; each token is taken once, and what stays was not understood."""

    def __init__(self, s: str) -> None:
        self.s = f" {s} "

    def take(self, pattern: str) -> re.Match | None:
        m = re.search(pattern, self.s)
        if m:
            self.s = self.s[:m.start()] + " " * (m.end() - m.start()) + self.s[m.end():]
        return m

    def all(self, pattern: str) -> list[re.Match]:
        found = []
        while m := self.take(pattern):
            found.append(m)
        return found


@dataclass
class _Day:
    options: list[date]  # none said: []; more than one: the words have two common meanings
    why: str = ""  # what made them more than simple
    exact_date: bool = False  # a date with its year
    relative: bool = False  # today, tonight


def _read_day(t: _Tokens, today: date, lang: str) -> _Day:
    fixed: list[date] = []  # days that are one date
    day = _Day([])
    why: list[str] = []
    for m in t.all(r"\{y(\d{4})(\d\d)(\d\d)\}"):
        fixed.append(date(int(m[1]), int(m[2]), int(m[3])))
        day.exact_date = True
    for m in t.all(r"\{md(\d\d)(\d\d)\}"):
        fixed.append(_next_date(today, int(m[1]), int(m[2])))
        if (fixed[-1] - today).days > 180:
            why.append("a date without its year")
    month = t.take(r"\{(mo\d)\}") if "{dom" in t.s else None  # "the 5th of next month"
    for m in t.all(r"\{dom(\d{1,2})\}"):
        n = int(m[1])
        first = today.replace(day=1)
        if month and month[1] == "mo1":
            fixed.append(_date(*(_month_later(first, 1).timetuple()[:2]), n))
            why.append("next month")
            continue
        try:
            found = first.replace(day=n)
        except ValueError:
            found = None
        if found is None or (found < today and not month):
            found = _date(*(_month_later(first, 1).timetuple()[:2]), n)
        fixed.append(found)
    shifts = [int(m[1]) for m in t.all(r"\{s(\d+)\}")]
    for m in t.all(r"\{d(-?\d)\}"):
        fixed.append(today + timedelta(days=int(m[1])))
        day.relative = day.relative or m[1] == "0"
    ahead = [int(m[1]) for m in t.all(r"\{ind(\d+)\}")]
    for m in t.all(r"\{ino(\d+)\}"):
        fixed.append(_month_later(today, int(m[1])))
        why.append("months from now")
    names = {int(m[1]) for m in re.finditer(r"\{wd(\d)\}", t.s)}
    if len(names) > 1:
        listed = " or ".join(long_day(today + timedelta(days=(n - today.weekday()) % 7 or 7)) for n in sorted(names))
        raise WhenError(f"The words name two different days ({listed}): ask the user which one.")
    eve = t.take(r"\{eve\}")
    if ahead and names and not fixed:  # "in 3 weeks on Friday": the Friday of that week
        n = names.pop()
        t.all(r"\{wd\d\}")
        target = today + timedelta(days=ahead[0])
        options = sorted({_in_week(target, n, start) for start in _WEEK_STARTS[lang]})
        return _Day(options, "weeks from now")
    for n in ahead:
        fixed.append(today + timedelta(days=n))
        why.append("counted from today")
    if fixed:
        found = set(fixed)
        for n in names:
            if len(found) == 1 and next(iter(found)).weekday() != n:
                named_day = today + timedelta(days=(n - today.weekday()) % 7 or 7)
                raise WhenError(f"The words name two different days ({long_day(next(iter(found)))} or "
                                f"{long_day(named_day)}): ask the user which one.")
        if len(found) > 1:
            listed = " or ".join(long_day(d) for d in sorted(found))
            raise WhenError(f"The words name two different days ({listed}): ask the user which one.")
        t.all(r"\{(?:wd\d|next|near|coming|this|often)\}")
        if m := re.search(r"\{w([012])\}", t.s):  # "next week, Tuesday the 29th"
            weeks = {_in_week(today, 0, start) + timedelta(days=7 * int(m[1])) for start in _WEEK_STARTS[lang]}
            if any(_in_week(next(iter(found)), 0, start) in weeks for start in _WEEK_STARTS[lang]):
                t.all(r"\{w\d\}")
        day.options = [next(iter(found)) + timedelta(days=sum(shifts))]
        if shifts:
            why.append("counted from another day")
            day.relative = False
        if len(ahead) == 1 and lang in ("fr", "es") and ahead[0] in (8, 15) and not shifts:
            # "Dans huit jours" and "quinze jours" usually mean one and two weeks.
            day.options = [day.options[0] - timedelta(days=1), day.options[0]]
        day.why = ", ".join(why)
        return day
    if not names:
        if shifts:
            t.s += " {unread} "
        return day
    n = names.pop()
    t.all(r"\{wd\d\}")
    near = today + timedelta(days=(n - today.weekday()) % 7 or 7)
    week = t.take(r"\{w(-?\d)\}")
    starts = _WEEK_STARTS[lang]
    if week:
        t.all(r"\{(?:next|near|this|coming|last)\}")
        k = int(week[1])
        why.append({0: "this week", 1: "next week", 2: "the week after next", 9: "the coming week"}.get(k, "last week"))
        options = {_in_week(today, n, start) + timedelta(days=7 * (1 if k == 9 else k)) for start in starts}
        if k == 9:
            options.add(near)
    elif t.take(r"\{next\}"):
        options = {near}
        for start in starts:
            options.add(_in_week(today, n, start) + timedelta(days=7))
        if (near - today).days == 1:
            options.add(near + timedelta(days=7))
        options = {d for d in options if d > today}
        if shifts:
            options = {near}
        if len(options) > 1:
            why.append("next")
    elif t.take(r"\{last\}"):
        options = {near - timedelta(days=7) if near - timedelta(days=7) < today else near - timedelta(days=14)}
        why.append("last")
    elif t.take(r"\{near\}"):
        options = {near}
        if (near - today).days == 1 or any(_in_week(today, n, start) == near for start in starts):
            why.append("the coming one")  # some mean the one in the next week
    elif t.take(r"\{this\}"):
        if n == today.weekday():
            options = {today, near}
        else:
            options = {near}
            if n < today.weekday():
                why.append("this")
        t.take(r"\{near\}|\{coming\}")
    else:
        t.take(r"\{coming\}")
        options = {near}
        if n == today.weekday():
            why.append("today is the same weekday")
    if shifts:
        options = {d + timedelta(days=sum(shifts)) for d in options}
        why.append("counted from another day")
    if eve:  # "ليلة الجمعة": the night before Friday, or Friday night
        options |= {d - timedelta(days=1) for d in options}
        t.s += " {night} "
        why.append("the eve of a day")
    day.options, day.why = sorted(options), ", ".join(why)
    return day


# --------------------------------------------------------------------------- step 2: the time


def _guess_note(guessed: bool, minutes: int) -> str:
    if not guessed:
        return ""
    h, m = minutes // 60 % 24, minutes % 60
    part = "in the afternoon" if h >= 12 else "in the morning"
    return f"No am/pm was said: read as {h:02}:{m:02} ({part}). Say so; change it if the user meant the other."


def _placed(h: int, part: str) -> int | None:
    """The hour (24 and up: after midnight) of ``h`` on a 12-hour clock in a part of the day; None: it does not fit."""
    if part in ("am", "dawn"):
        return h % 12 if part == "am" or h <= 8 or h == 12 else None
    if part == "pm":
        return h % 12 + 12
    if part == "morning":
        return h if h < 12 else None
    if part == "noon":
        return h if h >= 10 else h + 12 if h <= 4 else None
    if part == "afternoon":
        return 12 if h == 12 else h + 12 if h <= 9 else None
    if part == "evening":
        return 24 if h == 12 else h + 24 if h <= 3 else h + 12
    if part == "evear":  # "12 مساءً" is noon to some and midnight to others
        return None if h == 12 else h + 12
    if part == "snachts":
        return 24 if h == 12 else h if h <= 6 else h + 12 if h >= 9 else None
    return 24 if h == 12 else h + 24 if h <= 4 else None if h == 5 else h + 12  # night


def _fits(h: int, part: str) -> int | None:
    """The same for an hour on a 24-hour clock."""
    if part in ("evening", "night") and h <= 4:
        return h + 24
    low, high = {"am": (0, 11), "morning": (3, 12), "dawn": (0, 8), "noon": (10, 15), "afternoon": (12, 21),
                 "evening": (15, 24), "evear": (12, 23), "pm": (12, 23), "night": (17, 24)}.get(part, (0, 24))
    return h if low <= h <= high else None


def _minutes(h: int, m: int, flag: str, parts: list[str]) -> tuple[int, bool]:
    """(minutes after the day's midnight, guessed) of one clock time with the parts of the day said for it."""
    if flag in "xn" or not 1 <= h <= 12:
        got = [_fits(h, p) for p in parts]
    else:
        got = [_placed(h, p) for p in parts]
    if None in got or len({g % 24 for g in got if g is not None}) > 1:
        raise WhenAsk(f"{h}:{m:02} does not fit the part of the day in the words: ask the user for the exact time.", "time")
    if got:
        return max(g for g in got if g is not None) * 60 + m, False
    if flag in "as" and h <= 6:
        return (h + 12) * 60 + m, True
    return h * 60 + m, flag in "as" and h != 12


def _later(h: int, m: int, flag: str, after: int) -> int:
    """The first time after ``after`` that an end with no am/pm can be."""
    options = [h % 24 * 60 + m] if flag in "xzn" else [h % 12 * 60 + m, (h % 12 + 12) * 60 + m]
    return min((o for o in options if o > after), default=min(options) + 24 * 60)


_BARE = r"(?<![\w:./{-])(\d{1,2})(?![\w:/]|\.\d)"
_SIDE = rf"(?:{_C}|{_BARE}|(\{{noon\}})|(\{{mid\}}))(?: ?{_PART})?"  # groups: h, mm, flag, bare, noon, midnight, part
_TO = (r"(to|till|until|til|-|and|a|al|hasta|y|e|jusqu'a|et|tot|tot en met|t/m|en|الي|لغايه|لحد|لين|حتي|و|ل|ending at|"
       r"finishing at)")
_LEAD = r"(from|between|de|desde|entre|van|tussen|من|بين)"


def _side(m: re.Match, base: int) -> tuple[int, int, str, list[str]]:
    part = [m.group(base + 6)] if m.group(base + 6) else []
    if m.group(base + 4):
        return 12, 0, "x", []
    if m.group(base + 5):
        return 24, 0, "n", []
    if m.group(base + 3):
        h = int(m.group(base + 3))
        if h > 24:
            raise WhenError(f"{h} is not a time of day.")
        return h, 0, "a" if 1 <= h <= 12 else "x", part
    return int(m.group(base)), int(m.group(base + 1)), m.group(base + 2), part


@dataclass
class _Time:
    start: int  # minutes after the day's midnight; 1440 and up: after the midnight that ends it
    end: int | None = None
    guessed: bool = False
    midnight: bool = False  # the word midnight: which side of the day?


def _read_time(t: _Tokens, lang: str) -> _Time | None:
    connect = _TO if lang != "en" else _TO.replace("|a|al|", "|").replace("|y|e|", "|").replace("|en|", "|")
    pattern = (rf"(?:{_W}{_LEAD} )?(?:{_AT} )?{_SIDE} ?,? ?(?<!\w){connect}(?!\w) ?(?:{_AT} |la |the )?(?:\{{y\d+\}} ?)?"
               rf"{_SIDE}")
    for m in re.finditer(pattern, t.s):
        lead, link = m.group(1), m.group(9)
        if link in ("and", "y", "e", "et", "en", "و") and lead not in ("between", "entre", "tussen", "بين"):
            continue
        t.take(re.escape(m.group(0)))
        first, second = _side(m, 2), _side(m, 10)
        parts = [p[1] for p in t.all(_PART)]
        if first[2] == "s" or second[2] == "s":
            first, second = (*first[:2], first[2].replace("s", "a"), first[3]), (*second[:2], second[2].replace(
                "s", "a"), second[3])
        return _read_range(first, second, parts)
    end = t.take(rf"{_W}(?:until|till|til|up to|ending at|ends at|finishing at|hasta|jusqu'a|tot|لغايه|لحد|حتي|لين) "
                 rf"(?:{_AT} |la )?{_SIDE}")
    clocks = [(int(m[1]), int(m[2]), m[3]) for m in t.all(_C)]
    soft = [c for c in clocks if c[2] == "s"]
    if soft and len(soft) == len(clocks):
        clocks = [(h, m, "z" if h > 6 and lang != "nl" else "a") for h, m, _ in clocks]
    elif soft:  # "une réunion de 2 heures demain à 15h"
        clocks = [c for c in clocks if c[2] != "s"]
        t.s += f" {{len{soft[0][0] * 60}}} "
    parts = [m[1] for m in t.all(_PART)]
    midnight = bool(t.all(r"\{mid\}"))
    if midnight and not clocks:
        clocks = [(24, 0, "n")]
    elif midnight and any(c[0] not in (0, 12, 24) for c in clocks):
        t.s += " {unread} "
    elif midnight:  # "12 midnight"
        clocks, parts = [(24, 0, "n")], [p for p in parts if p not in ("am", "pm")]
    if not clocks:
        if m := t.take(rf"{_W}{_AT} (\d{{1,2}})(?![\w:/]|\.\d)"):
            clocks = [_hour_of(m[1])]
        elif lang == "fr" and (m := t.take(rf"{_W}a (\d{{1,2}})(?![\w:/]|\.\d)")):
            clocks = [_hour_of(m[1])]
        elif "noon" in parts:
            clocks, parts = [(12, 0, "x")], [p for p in parts if p != "noon"]
        else:
            # A lone number ("tomorrow 4") is an hour only when it is the only number left.
            bare = re.findall(_BARE, t.s)
            if len(bare) == 1 and int(bare[0]) <= 24 and (m := t.take(
                    rf"(?<!for )(?<!para )(?<!pour )(?<!voor )(?<!with ){_BARE}")):
                clocks = [_hour_of(m[1])]
    if not clocks:
        return None
    read = {_minutes(*c, parts) for c in clocks}
    if len({minutes % 1440 for minutes, _ in read}) > 1:
        listed = " or ".join(f"{n // 60 % 24:02}:{n % 60:02}" for n in sorted(n for n, _ in read))
        raise WhenError(f"The words name two different times ({listed}): ask the user which one.")
    start, guessed = max(read)
    guessed = guessed and all(g for _, g in read)
    out = _Time(start, None, guessed, clocks[0][2] == "n" and not parts)
    if end:
        h, m, flag, own = _side(end, 1)
        out.end = _minutes(h, m, flag, own)[0] if own else _later(h, m, flag, start)
    return out


def _hour_of(text: str) -> tuple[int, int, str]:
    h = int(text)
    if h > 24:
        raise WhenError(f"{h} is not a time of day.")
    return h, 0, "a" if 1 <= h <= 12 else "x"


def _read_range(first: tuple, second: tuple, parts: list[str]) -> _Time:
    """"h1 to h2": a part of the day or am/pm said once holds for both as far as it can ("11 to 1pm": 11:00)."""
    (h1, m1, f1, p1), (h2, m2, f2, p2) = first, second
    known1 = p1 or f1 in "xzn"
    known2 = p2 or f2 in "xzn"
    if known1 or not (known2 or parts):
        start, guessed = _minutes(h1, m1, f1, p1 or parts)
        end = _minutes(h2, m2, f2, p2)[0] if p2 else _later(h2, m2, f2, start)
    elif known2:
        end, guessed = _minutes(h2, m2, f2, p2)[0], False
        both = [o for o in (h1 % 12 * 60 + m1, (h1 % 12 + 12) * 60 + m1) if o < end]
        start = max(both, default=(h1 % 12 + 12) * 60 + m1)
        if parts and all(p != "noon" for p in parts):
            start = _minutes(h1, m1, f1, parts)[0]
    else:
        start, guessed = _minutes(h1, m1, f1, parts)
        end = _later(h2, m2, f2, start)
    if end <= start:
        if start % 1440 < 18 * 60 or end > 6 * 60:
            raise WhenError(f"The end ({end // 60 % 24:02}:{end % 60:02}) is not after the start ({start // 60 % 24:02}:"
                            f"{start % 60:02}): ask the user.")
        end += 1440
    elif start < 1440 and (end >= 1440 + 6 * 60 or (end > 1440 and start < 18 * 60)):
        raise WhenError(f"The end ({end // 60 % 24:02}:{end % 60:02}) is not after the start ({start // 60 % 24:02}:"
                        f"{start % 60:02}): ask the user.")
    return _Time(start, end, guessed, f1 == "n" and not parts)


# --------------------------------------------------------------------------- the parser

# Time words that no rule above used: something was said about the day or the time that is not understood.
_LEFT = re.compile(
    r"\{(?!len|now|half)[^}]*\}|"
    rf"{_W}(?:week-end|weeks?|months?|years?|weekends?|fortnights?|hours?|minutes?|mins?|hrs?|days|ago|later|earlier|sooner|"
    r"semanas?|mes|meses|anos?|fin de semana|horas?|minutos?|dias|hace|mas tarde|mas temprano|"
    r"semaines?|mois|annees?|heures?|jours|plus tard|plus tot|il y a|"
    r"weken|maand|maanden|jaar|uur|uren|minuten|dagen|geleden|straks|daarna|erna|daarop|eerder|"
    r"اسبوع|الاسبوع|اسابيع|اسبوعين|شهر|الشهر|شهور|اشهر|شهرين|سنه|السنه|ساعات|ساعتين|ساعه|دقيقه|دقائق|دقايق|ايام|"
    r"يومين|الويكند|نهايه|"
    r"christmas|xmas|easter|thanksgiving|halloween|ramadan|eid|new year(?:'?s)?(?: eve| day)?|navidad|nochebuena|"
    r"nochevieja|noel|paques|reveillon|kerst|kerstmis|kerstavond|pasen|oudejaarsavond|رمضان|العيد|عيد|"
    rf"january|february|april|june|july|august|september|october|november|december|(?:in|en|fi) (?:{_MO})){_E}")
# "After Friday", "before 5", "not at 3", "3 or 4": these words matter only beside a day or a time.
_BESIDE = re.compile(
    r"(?<!\w)(?:before|after|past|not|instead of|rather than|except|antes de|despues de|apres|avant|sauf|pas|na|niet|"
    r"بعد|قبل|مش|مو|ليس|بدل|غير)(?: (?:on|at|the|las?|el|le|a|om|de|لا|يوم|الساعه))* ?(?:\{(?!len)|\d{1,2}(?![\w:]))|"
    r"(?:\}|(?<!\w)\d{1,2}) (?:or|o|ou|of|او|ولا) (?:(?:on|at|a|las?|om|يوم) )*(?:\{|\d)")


def _elapsed(now: datetime, minutes: int) -> datetime:
    """``minutes`` from now on the wall clock, also across a clock change (``now`` may carry its zone)."""
    try:
        if now.tzinfo is not None:
            later = (now.astimezone(timezone.utc) + timedelta(minutes=minutes)).astimezone(now.tzinfo)
        else:
            later = datetime.fromtimestamp(now.timestamp() + minutes * 60)
    except (OSError, OverflowError, ValueError):
        later = now + timedelta(minutes=minutes)
    return later.replace(second=0, microsecond=0, tzinfo=None)


def _show(moment: datetime) -> str:
    return f"{long_day(moment.date())} at {moment:%H:%M}"


def _two(options: list[datetime]) -> WhenAsk:
    listed = " or ".join(_show(o) for o in options)
    return WhenAsk(f"The user's words can mean {listed}. Ask the user which one.", "two", tuple(options))


def parse_when(text: str, now: datetime, duration: int | None = None) -> When:
    """The start and end the words give, on the wall clock ``now`` is on. Raises ``WhenError``; ``WhenAsk`` when the
    words can be read but not surely."""
    s, lang = _prepare(text)
    if not s:
        raise WhenError("Say the day and the start time.")
    left = _BESIDE.search(s)
    t = _Tokens(s)
    soon = [int(m[1]) for m in t.all(r"\{in(\d+)\}")]
    clock_now, now = now, now.replace(tzinfo=None)
    today = now.date()
    day = _read_day(t, today, lang)
    time = _read_time(t, lang) if not soon else None
    why = [day.why] if day.why else []
    length = None
    for m in t.all(r"\{len([do]?)(\d+)\}"):
        minutes = int(m[2]) * {"": 1, "d": 1440, "o": 43200}.get(m[1], 1)
        if length not in (None, minutes):
            t.s += " {unread} "
        length = minutes
    if soon and time is None:
        begins = [_elapsed(clock_now, soon[0])]
        if len(soon) > 1 or day.options not in ([], [begins[0].date()]):
            raise WhenError("The words name two different times: ask the user which one.")
        time = _Time(0)
    elif time is None:
        if not day.options and re.search(r"\{now\}", s):
            begins, time = [now.replace(second=0, microsecond=0)], _Time(0)
        else:
            on = f" on {long_day(day.options[0])}" if len(day.options) == 1 else ""
            raise WhenError(f"No start time in the words{on}: ask the user what time.")
    else:
        begins = _begins(day, time, now, why)
    if t.take(r"\{half\}") and len(begins) == 1:  # "half five": 5:30 in Britain, 4:30 to a Dutch or German speaker
        begins = [begins[0] - timedelta(hours=1), begins[0]]
    end_of = lambda begin: _finish(begin, time, length, duration)  # noqa: E731
    guessed = _guess_note(time.guessed, begins[0].hour * 60 + begins[0].minute)
    said_day = bool(day.options) or bool(soon)
    if not said_day and begins[0].date() != today:
        why.append("no day was said")
    whens = [When(b, end_of(b), guessed, said_day and not time.guessed, time.end is not None or length is not None,
                  ", ".join(dict.fromkeys(why))) for b in begins]
    this_minute = now.replace(second=0, microsecond=0)
    ahead = [w for w in whens if w.start >= this_minute]
    if len(ahead) > 1:
        raise _two([w.start for w in ahead])
    if len(whens) > 1 and ahead:
        ahead[0].interpreted = ahead[0].interpreted or "the other meaning has passed"
    found = ahead[0] if ahead else whens[-1]
    left = left or _LEFT.search(t.s)
    if left:
        words = " ".join(re.sub(r"\{\S*|\S*\}", " ", left[0]).split())
        said = f" ({words!r})" if words else ""
        if "{every}" in s:
            raise WhenAsk("The words say that it repeats; Voxling makes single events only. Ask the user which one day "
                          "and time to use.", "left", reading=found)
        raise WhenAsk(f"Voxling did not understand everything that was said about the day or time{said}: ask the user "
                      "for the exact day and time.", "left", reading=found)
    if not ahead:
        if not day.exact_date:
            raise WhenAsk(f"{_show(found.start)} has already passed: ask the user which day and time they mean.", "past",
                          (found.start,), found)
        found.sure, found.interpreted = False, found.interpreted or "in the past"
    return found


def _begins(day: _Day, time: _Time, now: datetime, why: list[str]) -> list[datetime]:
    """The start, or two when the words have two common meanings."""
    today = now.date()
    at = lambda d, minutes: datetime.combine(d, datetime.min.time()) + timedelta(minutes=minutes)  # noqa: E731
    named = [d for d in day.options if not (day.relative and d == today)]
    if not day.options or not named:  # no day, or today
        begin = at(today, time.start)
        if day.options:
            if time.start >= 1440:
                early = begin - timedelta(days=1)
                if now.hour < 5 and early > now and time.start > 1440:  # "tonight at 2", said at 00:30
                    begin = early
                why.append("after midnight")
            elif time.guessed and begin < now and time.start < 720 and begin + timedelta(hours=12) > now:
                begin += timedelta(hours=12)  # "today at 9", said in the afternoon
                why.append("the morning hour has passed")
        else:
            if time.start >= 1440:
                begin -= timedelta(days=1)
                why.append("after midnight")
            if begin <= now:
                begin += timedelta(days=1)
        return [begin]
    if time.start >= 1440:
        if time.midnight or time.start > 1440:
            # "Friday at midnight", "Friday at 2 at night": the night before Friday, or the one after?
            return sorted(at(d, time.start - back) for d in named for back in (1440, 0))
        why.append("12 at night is the midnight that ends that day")
    elif time.start < 60 and not day.exact_date:
        why.append("just after midnight, at the start of that day")
    return [at(d, time.start) for d in named]


def _finish(begin: datetime, time: _Time, length: int | None, duration: int | None) -> datetime:
    if time.end is not None:
        if not 0 < time.end - time.start <= 1440:
            raise WhenError("The end is not after the start: ask the user for the start and the end.")
        return begin + timedelta(minutes=time.end - time.start)
    minutes = length or duration or DEFAULT_MINUTES
    if not 1 <= minutes <= 24 * 60:
        raise WhenError("Give a length between 1 minute and 24 hours.")
    return begin + timedelta(minutes=minutes)


def clock_said(text: str) -> str:
    """"20:00" for "tonight at 8": the one start time in the words with its part of the day, else ""."""
    try:
        s, lang = _prepare(text)
        time = _read_time(_Tokens(s), lang) if "{in" not in s else None
    except WhenError:
        return ""
    return f"{time.start // 60 % 24:02}:{time.start % 60:02}" if time is not None and time.end is None else ""
