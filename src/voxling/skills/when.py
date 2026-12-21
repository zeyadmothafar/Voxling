"""A day and time in the user's own words, on this PC's clock: "tomorrow at 4pm", "next Monday 10 to 11",
"in 2 hours", "غدا الساعة 4 العصر", "mañana a las 4 de la tarde", "demain à 16h", "morgen om 16 uur".

The calendar skill (``skills.events``) parses the words here, in code, so the model never works out a date: on
21 Dec it put "tomorrow Tuesday at 4 pm" on Monday. Everything is wall-clock time on the PC (naive ``datetime``);
the skill adds the zone's offset when it builds a link.

The rules, so the same words always give the same result:

* A weekday ("Monday", "next Monday", "يوم الاثنين") is the next one after today, 1 to 7 days ahead.
* No day: today if the time is still ahead, else tomorrow.
* A month day without a year: this year, or next year once that day has passed.
* "3/4" is refused (March 4 or 3 April?) unless one number is above 12. ISO dates (2026-12-22) always work.
* An hour without am/pm, a 24-hour form or a part of the day ("in the afternoon", "العصر") is read as office
  hours: 1 to 6 in the afternoon, 7 to 11 in the morning, 12 noon. The result says so (``guessed``).
* A range ("10 to 11") sets the end; "for 30 minutes" sets the length; else ``duration`` (default 60 minutes).
* Two different days in the words (tomorrow, but Wednesday) are refused, never settled by a guess.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta

DEFAULT_MINUTES = 60

WEEKDAYS_EN = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS_EN = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
             "November", "December")


class WhenError(ValueError):
    """The words give no single clear start: the message says what is missing, for the model to ask."""


@dataclass
class When:
    start: datetime  # wall clock on this PC, no zone
    end: datetime
    guessed: str = ""  # how an hour without am/pm was read ("" when nothing was guessed)
    sure: bool = True  # the day and the time were both said outright (no office-hours guess, no default day)
    said_length: bool = False  # an end ("10 to 11") or a length ("for 30 minutes") was in the words


# --------------------------------------------------------------------------- words (normalized spellings)


def _table(rows: tuple[tuple[str, ...], ...], first: int = 0) -> dict[str, int]:
    return {word: i for i, words in enumerate(rows, start=first) for word in words}


# Three-letter forms are left out: "mon" is French for "my", "sun" and "sat" are English words.
_WEEKDAYS = _table((
    ("monday", "lunes", "lundi", "maandag", "الاثنين"),
    ("tuesday", "martes", "mardi", "dinsdag", "الثلاثاء", "ثلاثاء"),
    ("wednesday", "miercoles", "mercredi", "woensdag", "الاربعاء", "اربعاء"),
    ("thursday", "jueves", "jeudi", "donderdag", "الخميس", "خميس"),
    ("friday", "viernes", "vendredi", "vrijdag", "الجمعه", "جمعه"),
    ("saturday", "sabado", "samedi", "zaterdag", "السبت", "سبت"),
    ("sunday", "domingo", "dimanche", "zondag", "الاحد")))
_MONTHS = _table((
    ("january", "jan", "enero", "janvier", "januari", "يناير", "كانون الثاني"),
    ("february", "feb", "febrero", "fevrier", "februari", "فبراير", "شباط"),
    ("march", "mar", "marzo", "mars", "maart", "مارس", "اذار"),
    ("april", "apr", "abril", "avril", "ابريل", "نيسان"),
    ("may", "mayo", "mai", "mei", "مايو", "ايار"),
    ("june", "jun", "junio", "juin", "juni", "يونيو", "حزيران"),
    ("july", "jul", "julio", "juillet", "juli", "يوليو", "تموز"),
    ("august", "aug", "agosto", "aout", "augustus", "اغسطس"),
    ("september", "sep", "septiembre", "septembre", "سبتمبر", "ايلول"),
    ("october", "oct", "octubre", "octobre", "oktober", "اكتوبر", "تشرين الاول"),
    ("november", "nov", "noviembre", "novembre", "نوفمبر", "تشرين الثاني"),
    ("december", "dec", "diciembre", "decembre", "ديسمبر", "كانون الاول")), first=1)
# Hours and lengths as words (a speech transcript sometimes spells them out).
_NUMBER_WORDS = _table((
    ("one", "uno", "una", "un", "une", "een", "واحد", "واحده"),
    ("two", "dos", "deux", "twee", "اتنين", "ثنتين"),
    ("three", "tres", "trois", "drie", "ثلاث", "ثلاثه", "تلاته", "تلات"),
    ("four", "cuatro", "quatre", "vier", "اربع", "اربعه"),
    ("five", "cinco", "cinq", "vijf", "خمس", "خمسه"),
    ("six", "seis", "zes", "ست", "سته"),
    ("seven", "siete", "sept", "zeven", "سبع", "سبعه"),
    ("eight", "ocho", "huit", "acht", "ثمان", "ثماني", "ثمانيه", "تمانيه", "تمنيه"),
    ("nine", "nueve", "neuf", "negen", "تسع", "تسعه"),
    ("ten", "diez", "dix", "tien", "عشره"),
    ("eleven", "once", "onze", "elf", "حداش", "احدعش", "احد عشر"),
    ("twelve", "doce", "douze", "twaalf", "اتناش", "اثناعش", "اثنا عشر")), first=1)
# Also words of their own ("a", "once", "elf"): a number only after "a las", "à", "om", "الساعه" or before a unit.
_GUARDED = {"un", "une", "een", "una", "uno", "once", "elf", "ست", "سبع"}

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_ARABIC_MARKS = re.compile("[\u064b-\u0652\u0640\u0670]")  # short vowels, tatweel
_LETTERS = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "’": "'", "–": "-", "—": "-", "،": ",",
                          "؟": "?", "à": "a"})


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
    return " ".join(t.split())


# --------------------------------------------------------------------------- patterns

_W = r"(?<![\w'])"  # a word starts here (Arabic letters are word characters too)
_E = r"(?![\w'])"
_PM = (r"pm|in the afternoon|in the evening|at night|tonight|this afternoon|this evening|de la tarde|de la noche|"
       r"por la tarde|por la noche|de l'apres-midi|de l'apres midi|du soir|'s middags|'s avonds|s middags|"
       r"s avonds|مساء|مساءا|المسا|المساء|بالليل|ليلا|العصر|عصرا|عصر|بعد الظهر|بعد الظهير|المغرب|م")
_AM = r"am|in the morning|this morning|du matin|'s ochtends|'s morgens|s ochtends|صباحا|صباح|الصبح|الصباح|ص"
# A part of the day said on its own ("tomorrow afternoon", "بكره العصر").
_PM_ALONE = (r"afternoon|evening|night|tarde|noche|apres-midi|soir|middag|avond|مساء|المساء|المسا|العصر|عصرا|"
             r"بالليل|ليلا|المغرب|بعد الظهر|pm")
_AM_ALONE = r"morning|matin|ochtend|صباحا|الصبح|الصباح|am"
_NOON = r"noon|midday|mediodia|midi|الظهر|ظهرا"
_MIDNIGHT = r"midnight|medianoche|minuit|middernacht|منتصف الليل"
_AT = r"(?:at|around|by|a las|a la|las|sobre las|vers|a|om|rond|الساعه|عند الساعه|عند|ساعه)"
_PART = rf"(?:\s*,?\s*({_PM}|{_AM}){_E})?"
# hour, minutes, 24-hour suffix ("16h", "16 uur"), part of the day: the four groups every clock pattern has.
_SUFFIX = r"(\s*h(?![\w])|\s*uur|\s*heures?|\s*horas?|\s*o'?clock)"
_CLOCKS = (
    rf"{_W}{_AT}\s+(\d{{1,2}})(?:\s*(?::|\.|h)\s*(\d{{2}}))?{_SUFFIX}?{_PART}(?![\w:])",  # at 4, a las 4, الساعه 4
    rf"{_W}(\d{{1,2}})\s*(?::|\.|h)\s*(\d{{2}}){_SUFFIX}?{_PART}(?![\w:])",  # 4:30, 16h30, 16.30 uur
    rf"{_W}(\d{{1,2}})(){_SUFFIX}{_PART}(?![\w:])",  # 16h, 16 uur, 4 o'clock
    rf"{_W}(\d{{1,2}})()()\s*({_PM}|{_AM}){_E}",  # 4pm, 4 العصر
)
_ONE_CLOCK = rf"(\d{{1,2}})(?:\s*(?::|\.|h)\s*(\d{{2}}))?{_SUFFIX}?{_PART}"
_UNIT = (r"(minutes?|mins?|minutos?|minuten|minuut|hours?|hrs?|horas?|heures?|uur|days?|dias?|jours?|dagen|dag|"
         r"weeks?|semanas?|semaines?|weken|دقيقه|دقائق|دقايق|ساعه|ساعات|يوم|ايام|اسبوع|اسابيع)")
_COUNT = r"(\d{1,3}|an?|one|half an?|un|une|een|una|uno)"


class _Text:
    """The words, each understood part blanked out so it is read only once."""

    def __init__(self, text: str) -> None:
        self.s = f" {text} "

    def take(self, pattern: str) -> re.Match | None:
        m = re.search(pattern, self.s)
        if m:
            self.s = self.s[:m.start()] + " " * (m.end() - m.start()) + self.s[m.end():]
        return m


def _unit_minutes(word: str) -> int:
    w = word.strip()
    if re.fullmatch(r"minutes?|mins?|minutos?|minuten|minuut|دقيقه|دقائق|دقايق", w):
        return 1
    if re.fullmatch(r"hours?|hrs?|horas?|heures?|uur|ساعه|ساعات", w):
        return 60
    if re.fullmatch(r"days?|dias?|jours?|dagen|dag|يوم|ايام", w):
        return 24 * 60
    return 7 * 24 * 60


def _span(t: _Text, lead: str) -> int | None:
    """Minutes of "<lead> 2 hours", "<lead> an hour and a half", "<lead> ساعتين"; None when not said."""
    m = t.take(rf"{_W}(?:{lead})\s+(?:an hour and a half|una hora y media|une heure et demie|anderhalf uur|"
               rf"ساعه ونص|ساعه و نص|ساعه ونصف){_E}")
    if m:
        return 90
    m = t.take(rf"{_W}(?:{lead})\s+{_COUNT}\s*{_UNIT}{_E}(\s+(?:and a half|y media|et demie|ونص|و نص))?")
    if m:
        w = m.group(1)
        count = float(w) if w.isdigit() else 0.5 if w.startswith("half") else 1.0
        minutes = count * _unit_minutes(m.group(2)) + (_unit_minutes(m.group(2)) / 2 if m.group(3) else 0)
        return int(minutes) if minutes > 0 else None
    m = t.take(rf"{_W}(?:{lead})\s+(ساعتين|دقيقتين|يومين|اسبوعين){_E}(\s*(?:ونص|و نص))?")
    if m:
        return {"ساعتين": 120, "دقيقتين": 2, "يومين": 2880, "اسبوعين": 20160}[m.group(1)] + (30 if m.group(2) else 0)
    m = t.take(rf"{_W}(?:{lead})\s+(half an hour|une demi-heure|media hora|een half uur|half uur|نص ساعه|نصف ساعه|"
               rf"ربع ساعه|a quarter of an hour|ساعه){_E}")
    if m:
        w = m.group(1)
        return 15 if ("ربع" in w or "quarter" in w) else 60 if w == "ساعه" else 30
    return None


def _hour(h: int, mins: int, part: str, twenty_four: bool) -> tuple[int, int, bool]:
    """(hour, minute, guessed) on a 24-hour clock."""
    if h > 23 or mins > 59:
        raise WhenError(f"{h}:{mins:02} is not a time of day.")
    if part and h <= 12:
        pm = bool(re.fullmatch(_PM, part))
        if pm and h < 12:
            h += 12
        elif not pm and h == 12:
            h = 0
        return h, mins, False
    if part or twenty_four or h == 0 or h >= 13:
        return h, mins, False
    if 1 <= h <= 6:
        return h + 12, mins, True
    return h, mins, h != 12


def _clock(m: re.Match, base: int = 1) -> tuple[int, int, str, bool]:
    """(hour, minute, part, written as a 24-hour time) of a clock match."""
    hour_text = m.group(base)
    mins = int(m.group(base + 1) or 0)
    suffix = (m.group(base + 2) or "").strip()
    part = (m.group(base + 3) or "").strip()
    twenty_four = bool(suffix and "clock" not in suffix) or (len(hour_text) == 2 and hour_text.startswith("0"))
    return int(hour_text), mins, part, twenty_four


def _guess_note(guessed: bool, h: int, m: int) -> str:
    if not guessed:
        return ""
    part = "in the afternoon" if h >= 12 else "in the morning"
    return f"No am/pm was said: read as {h:02}:{m:02} ({part}). Say so; change it if the user meant the other."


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


# --------------------------------------------------------------------------- the parser


def _prepare(text: str) -> str:
    s = normalize(text)
    # Words that are both a part of the day and "tomorrow" (Spanish "mañana", Dutch "morgen") first.
    s = re.sub(r"\b(?:de|por) la manana\b", " am ", s)
    s = re.sub(r"\b's (morgens|ochtends)\b|\bs (morgens|ochtends)\b", " am ", s)
    s = re.sub(r"(\d{1,2})\s*h\s*(\d{2})\b", r"\1:\2h", s)  # "9h30" is a 24-hour time, as "16h" is
    s = re.sub(r"\bmorgen(ochtend|vroeg)\b", "morgen morning", s)
    s = re.sub(r"\bmorgen(middag|avond)\b", "morgen evening", s)
    for word, n in sorted(_NUMBER_WORDS.items(), key=lambda kv: -len(kv[0])):
        if word in _GUARDED:
            s = re.sub(rf"(?<![\w'])((?:a las|a la|a|om|vers|الساعه) ){re.escape(word)}(?![\w'])", rf"\g<1>{n}", s)
            s = re.sub(rf"(?<![\w']){re.escape(word)}(\s+{_UNIT})(?![\w'])", rf"{n}\1", s)
        else:
            s = re.sub(rf"(?<![\w']){re.escape(word)}(?![\w'])", str(n), s)
    return s


def parse_when(text: str, now: datetime, duration: int | None = None) -> When:
    """The start and end the words give, on the wall clock ``now`` is on. Raises ``WhenError``."""
    t = _Text(_prepare(text))
    if not t.s.strip():
        raise WhenError("Say the day and the start time.")
    today = now.date()
    days: list[date] = []
    start: tuple[int, int] | None = None
    end: tuple[int, int] | None = None
    guessed = ""
    sure_time = False
    day_part = ""

    # An exact moment: "2026-12-22T16:00", "2026-12-22 16:00".
    m = t.take(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?:[t ](\d{1,2}):(\d{2})(?::\d{2})?)?(?!\d)")
    if m:
        days.append(_date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        if m.group(4):
            start = _hour(int(m.group(4)), int(m.group(5)), "", True)[:2]
            sure_time = True

    # "in 2 hours", "بعد ساعتين", "dans 2 heures", "over 2 uur": counted from now.
    ahead = _span(t, r"in|within|en|dentro de|dans|over|بعد|خلال")
    if ahead is not None and ahead < 24 * 60:
        moment = (now + timedelta(minutes=ahead)).replace(second=0, microsecond=0)
        days.append(moment.date())
        start, sure_time = (moment.hour, moment.minute), True
    elif ahead is not None:
        days.append(today + timedelta(minutes=ahead))

    length = _span(t, r"for|lasting|during|durante|por|pendant|voor|gedurende|لمده|مدته|مدتها")
    m = t.take(r"(?<![\w:])(\d{1,3})[- ](minute|min|hour|hr)s?(?:[- ]long)?(?![\w])")
    if m and length is None:
        length = int(m.group(1)) * (60 if m.group(2).startswith("h") else 1)

    # Month days: "December 22", "22 December 2026", "22 de diciembre", "le 22 decembre", "22 ديسمبر".
    names = "|".join(sorted((re.escape(k) for k in _MONTHS), key=len, reverse=True))
    m = (t.take(rf"{_W}(\d{{1,2}})(?:st|nd|rd|th|er|e)?\s+(?:of\s+|de\s+)?({names}){_E}\.?(?:,?\s+(?:de\s+)?"
                rf"(\d{{4}}))?")
         or t.take(rf"{_W}({names}){_E}\.?\s+(?:the\s+)?(\d{{1,2}})(?:st|nd|rd|th)?(?![\w:])(?:,?\s+(\d{{4}}))?"))
    if m:
        a, b = m.group(1), m.group(2)
        day_n, month = (int(a), _MONTHS[b]) if a.isdigit() else (int(b), _MONTHS[a])
        days.append(_next_date(today, m.group(3), month, day_n))
    # "22/12", "12/22/2026": only when the order is clear.
    m = t.take(r"(?<![\d:/])(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?(?![\d/:])")
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if a != b and a <= 12 and b <= 12:
            raise WhenError(f"{m.group(0).strip()} could be day/month or month/day: ask the user for the month's name.")
        day_n, month = (a, b) if a > 12 or a == b else (b, a)
        year = m.group(3) and str(int(m.group(3)) + (2000 if len(m.group(3)) == 2 else 0))
        days.append(_next_date(today, year, month, day_n))
    # "on the 22nd", "le 22", "el 22": this month, or the next once it has passed.
    m = t.take(r"(?<![\w'])(?:on the|the)\s+(\d{1,2})(?:st|nd|rd|th)(?![\w])|(?<![\w'])(?:le|el)\s+(\d{1,2})(?:er)?"
               r"(?![\w:.]|\s*(?:h|uur|heures?|horas?)(?![\w]))")
    if m:
        n = int(m.group(1) or m.group(2))
        try:
            found = date(today.year, today.month, n)
        except ValueError:
            found = None
        if found is None or found < today:
            nxt = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
            found = _date(nxt.year, nxt.month, n)
        days.append(found)

    # Day words; "the day after tomorrow" before "tomorrow".
    for pattern, offset in (
            (r"(?:the )?day after tomorrow|pasado manana|apres-demain|apres demain|overmorgen|بعد غد|بعد الغد|"
             r"بعد بكره|بعد بكرا", 2),
            (r"tomorrow|manana|demain|morgen|غدا|الغد|غد|بكره|بكرا", 1),
            (r"today|tonight|this (?:morning|afternoon|evening)|hoy|esta (?:tarde|noche|manana)|aujourd'hui|"
             r"ce (?:soir|matin)|cet apres-midi|vandaag|vanavond|vanmiddag|vanochtend|اليوم|الليله", 0)):
        m = t.take(rf"{_W}(?:{pattern}){_E}")
        if m:
            days.append(today + timedelta(days=offset))
            word = m.group(0)
            if re.search(r"tonight|evening|afternoon|tarde|noche|soir|apres-midi|vanavond|vanmiddag|الليله", word):
                day_part = "pm"
            elif re.search(r"morning|manana|matin|vanochtend", word) and offset == 0:
                day_part = "am"
    # Weekdays: the next one after today ("next", "this", "on", "القادم" change nothing).
    weekdays = "|".join(sorted((re.escape(k) for k in _WEEKDAYS), key=len, reverse=True))
    while m := t.take(rf"{_W}(?:next |this |on |coming |el |le |volgende |يوم )?({weekdays})(?:\s+(?:next|prochain|"
                      rf"que viene|القادم|الجاي|الجايه|القادمه))?{_E}\.?"):
        days.append(today + timedelta(days=(_WEEKDAYS[m.group(1)] - today.weekday()) % 7 or 7))

    if len(set(days)) > 1:
        shown = " or ".join(long_day(d) for d in sorted(set(days)))
        raise WhenError(f"The words name two different days ({shown}): ask the user which one.")
    day = days[0] if days else None

    # Half past, quarter to, "4 ونص", "5 الا ربع".
    if start is None and (m := t.take(rf"{_W}(half|quarter) (past|to) (\d{{1,2}}){_PART}")):
        mins = 30 if m.group(1) == "half" else 15
        h = int(m.group(3)) if m.group(2) == "past" else int(m.group(3)) - 1
        mins = mins if m.group(2) == "past" else 60 - mins
        a, b, g = _hour(h % 24, mins, (m.group(4) or "").strip() or day_part, False)
        start, sure_time, guessed = (a, b), not g, _guess_note(g, a, b)
    if start is None and (m := t.take(rf"{_W}(?:{_AT}\s+)?(\d{{1,2}})\s*(ونص|و نص|والنص|ونصف|وربع|و ربع|"
                                      rf"الا ربع|الا ثلث|وثلث){_PART}")):
        h, extra = int(m.group(1)), m.group(2)
        mins = 30 if "نص" in extra else 20 if "ثلث" in extra else 15
        if extra.startswith("الا"):
            h, mins = h - 1, 60 - mins
        a, b, g = _hour(h % 24, mins, (m.group(3) or "").strip() or day_part, False)
        start, sure_time, guessed = (a, b), not g, _guess_note(g, a, b)

    # A range: "10 to 11", "from 10am to 11:30am", "between 2 and 3pm", "من 10 الى 11", "de 10h a 11h", "van 10 tot 11".
    if start is None and (m := t.take(rf"{_W}(?:from |between |de |entre |van |من |{_AT}\s+)?{_ONE_CLOCK}\s*"
                                      rf"(?:to|till|until|-|and|a|al|hasta|y|jusqu'a|tot|الي|لغايه|لين|حتى|ل)\s*"
                                      rf"(?:{_AT}\s+)?{_ONE_CLOCK}(?![\w:])")):
        start, end, sure_time, guessed = _range(_clock(m, 1), _clock(m, 5), day_part)
    # One time.
    if start is None:
        for pattern in _CLOCKS:
            if m := t.take(pattern):
                break
        else:
            # A lone number ("tomorrow 4") is an hour only when it is the only number left.
            bare = re.findall(r"(?<![\w:.])\d{1,2}(?![\w:.])", t.s)
            m = t.take(r"(?<![\w:.])(\d{1,2})()()()(?![\w:.])") if len(bare) == 1 else None
        if m:
            h, mins, part, twenty_four = _clock(m)
            if not part and not twenty_four:
                part = day_part or _part_alone(t)
            a, b, g = _hour(h, mins, part, twenty_four)
            start, sure_time, guessed = (a, b), not g, _guess_note(g, a, b)
    if start is None and t.take(rf"{_W}(?:at |a |om |a las |vers )?(?:{_MIDNIGHT}){_E}"):
        start, sure_time = (0, 0), True
    if start is None and t.take(rf"{_W}(?:at |a |om |a las |vers )?(?:{_NOON}){_E}"):
        start, sure_time = (12, 0), True

    if start is None:
        on = f" on {long_day(day)}" if day else ""
        raise WhenError(f"No start time in the words{on}: ask the user what time.")
    begin = datetime.combine(day or today, datetime.min.time()).replace(hour=start[0], minute=start[1])
    if day is None and begin <= now:
        begin += timedelta(days=1)
    if end is not None:
        finish = begin.replace(hour=end[0], minute=end[1])
        if finish <= begin:
            if begin.hour < 18 or end[0] >= 6:
                raise WhenError(f"The end ({end[0]:02}:{end[1]:02}) is not after the start ({start[0]:02}:"
                                f"{start[1]:02}): ask the user.")
            finish += timedelta(days=1)
    else:
        minutes = length or duration or DEFAULT_MINUTES
        if not 1 <= minutes <= 24 * 60:
            raise WhenError("Give a length between 1 minute and 24 hours.")
        finish = begin + timedelta(minutes=minutes)
    return When(begin, finish, guessed, day is not None and sure_time, end is not None or length is not None)


def _next_date(today: date, year: str | None, month: int, day_n: int) -> date:
    found = _date(int(year) if year else today.year, month, day_n)
    if not year and found < today:
        found = _date(today.year + 1, month, day_n)
    return found


def _part_alone(t: _Text) -> str:
    """"pm"/"am" from a part of the day said on its own ("tomorrow afternoon at 4"), else ""."""
    if t.take(rf"{_W}(?:in the |this |de la |por la |'s |s )?(?:{_PM_ALONE}){_E}"):
        return "pm"
    if t.take(rf"{_W}(?:in the |this |de la |por la |'s |s )?(?:{_AM_ALONE}){_E}"):
        return "am"
    return ""


def _range(first: tuple[int, int, str, bool], second: tuple[int, int, str, bool],
           day_part: str) -> tuple[tuple[int, int], tuple[int, int], bool, str]:
    """(start, end, sure, guessed note) of "h1 to h2"; a part of the day said once holds for both."""
    h1, m1, p1, f1 = first
    h2, m2, p2, f2 = second
    p2 = p2 or ("" if f2 else day_part)
    if not p1 and p2 and not f1 and h1 <= 12:
        a2, b2, _ = _hour(h2, m2, p2, f2)
        a1, b1, _ = _hour(h1, m1, p2, False)
        if (a1, b1) >= (a2, b2):  # "11 to 1pm": 11 in the morning
            a1, b1, _ = _hour(h1, m1, "am" if re.fullmatch(_PM, p2) else "pm", False)
        return (a1, b1), (a2, b2), True, ""
    if p1 and not p2 and not f2 and h2 <= 12:
        a1, b1, _ = _hour(h1, m1, p1, f1)
        a2, b2, _ = _hour(h2, m2, p1, False)
        if (a2, b2) <= (a1, b1) and a2 < 12:  # "11am to 1": 13:00
            a2 += 12
        return (a1, b1), (a2, b2), True, ""
    a1, b1, g1 = _hour(h1, m1, p1, f1)
    a2, b2, g2 = _hour(h2, m2, p2, f2)
    if g2 and (a2, b2) <= (a1, b1) and a2 < 12:  # "10 to 1": 13:00; "5 to 7": 19:00
        a2 += 12
    return (a1, b1), (a2, b2), not g1, _guess_note(g1, a1, b1)
