"""The date reader (``skills.when``) in five languages: one table each, with a fixed clock.

A wrong day that is saved is worse than a question, so each phrase either gives the day and hour people mean by it, or
asks. The clocks: an ordinary Tuesday and Monday, a weekend, and the ends of a month, February and a year.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from voxling.skills.when import WhenAsk, WhenError, clock_said, parse_when, question

TUE = datetime(2026, 12, 22, 14, 30)
MON = datetime(2026, 12, 21, 9, 0)
SUN = datetime(2026, 12, 20, 9, 0)
SAT = datetime(2026, 12, 26, 10, 0)
NIGHT = datetime(2026, 12, 23, 0, 30)
NEW_YEARS_EVE = datetime(2026, 12, 31, 23, 30)  # a Thursday
JAN_END = datetime(2027, 1, 31, 8, 0)
FEB_END = datetime(2027, 2, 28, 20, 0)  # a Sunday


def read(words: str, now: datetime) -> str:
    """"Tue 29 Dec 15:00", with the end when it is not an hour later; "two: ... | ..." and "past", "left", "time"
    when it asks; "error" when the time or a clear day is missing."""
    try:
        w = parse_when(words, now)
    except WhenAsk as ask:
        return ask.kind + (": " + " | ".join(f"{o:%a %d %b %H:%M}" for o in ask.options) if ask.kind == "two" else "")
    except WhenError:
        return "error"
    end = "" if w.end - w.start == timedelta(hours=1) else f"-{w.end:%H:%M}"
    return f"{w.start:%a %d %b %H:%M}{end}"


ENGLISH = [
    # next, this and coming week, after next
    (MON, "next week Tuesday at 3pm", "Tue 29 Dec 15:00"),
    (MON, "Tuesday next week at 3pm", "Tue 29 Dec 15:00"),
    (TUE, "next Monday at 3pm", "Mon 28 Dec 15:00"),
    (TUE, "next Friday at 3pm", "two: Fri 25 Dec 15:00 | Fri 01 Jan 15:00"),
    (MON, "next Tuesday at 3pm", "two: Tue 22 Dec 15:00 | Tue 29 Dec 15:00"),
    (SUN, "next week Tuesday at 3pm", "two: Tue 22 Dec 15:00 | Tue 29 Dec 15:00"),
    (TUE, "next week Sunday at 10am", "two: Sun 27 Dec 10:00 | Sun 03 Jan 10:00"),
    (SAT, "next Monday at 3pm", "Mon 28 Dec 15:00"),
    (TUE, "this Friday at 3pm", "Fri 25 Dec 15:00"),
    (TUE, "this coming Friday at 3pm", "Fri 25 Dec 15:00"),
    (TUE, "this week Thursday at 11am", "Thu 24 Dec 11:00"),
    (TUE, "this weekend, Saturday at 10am", "Sat 26 Dec 10:00"),
    (TUE, "the Friday after next at 3pm", "Fri 01 Jan 15:00"),
    (TUE, "the week after next on Monday at 9am", "Mon 04 Jan 09:00"),
    (TUE, "Friday week at 1:00 pm", "Fri 01 Jan 13:00"),
    (TUE, "a week from Friday at 3pm", "Fri 01 Jan 15:00"),
    (TUE, "two weeks from tomorrow at 3pm", "Wed 06 Jan 15:00"),
    (TUE, "three days after tomorrow at 3pm", "Sat 26 Dec 15:00"),
    (TUE, "in two weeks at 3pm", "Tue 05 Jan 15:00"),
    (TUE, "in 3 weeks on Friday at 3pm", "Fri 15 Jan 15:00"),
    (TUE, "next week at 3pm", "left"),
    # parts of the day, noon and midnight
    (TUE, "tonight at 8", "Tue 22 Dec 20:00"),
    (TUE, "tonight at 7:30", "Tue 22 Dec 19:30"),
    (TUE, "tonight at 12", "Wed 23 Dec 00:00"),
    (TUE, "tonight at 12 am", "Wed 23 Dec 00:00"),
    (TUE, "midnight tonight", "Wed 23 Dec 00:00"),
    (TUE, "tonight at 1", "Wed 23 Dec 01:00"),
    (NIGHT, "tonight at 2", "Wed 23 Dec 02:00"),
    (TUE, "tomorrow night at 12", "Thu 24 Dec 00:00"),
    (TUE, "Friday at midnight", "two: Fri 25 Dec 00:00 | Sat 26 Dec 00:00"),
    (TUE, "tomorrow at 2 at night", "two: Wed 23 Dec 02:00 | Thu 24 Dec 02:00"),
    (TUE, "tomorrow at 12am", "Wed 23 Dec 00:00"),
    (TUE, "tomorrow at 12pm", "Wed 23 Dec 12:00"),
    (TUE, "midday on Thursday", "Thu 24 Dec 12:00"),
    (TUE, "tomorrow morning at 4pm", "time"),
    (TUE, "Monday morning at 9", "Mon 28 Dec 09:00"),
    (TUE, "Friday evening 7 to 9", "Fri 25 Dec 19:00-21:00"),
    # halves and quarters
    (TUE, "half past 4 tomorrow", "Wed 23 Dec 16:30"),
    (TUE, "quarter to 5 tomorrow afternoon", "Wed 23 Dec 16:45"),
    (TUE, "tomorrow at quarter past nine in the morning", "Wed 23 Dec 09:15"),
    (TUE, "ten past 4 pm tomorrow", "Wed 23 Dec 16:10"),
    (TUE, "tomorrow at four thirty pm", "Wed 23 Dec 16:30"),
    (TUE, "tomorrow at half five", "two: Wed 23 Dec 16:30 | Wed 23 Dec 17:30"),
    # ranges and lengths
    (TUE, "tomorrow from 9 to 5", "Wed 23 Dec 09:00-17:00"),
    (TUE, "tomorrow 11am to 1", "Wed 23 Dec 11:00-13:00"),
    (TUE, "tomorrow from half past 3 to quarter to 5", "Wed 23 Dec 15:30-16:45"),
    (TUE, "tomorrow 9am-10:30am", "Wed 23 Dec 09:00-10:30"),
    (TUE, "tonight 10 to 2", "Tue 22 Dec 22:00-02:00"),
    (TUE, "tomorrow 10pm to midnight", "Wed 23 Dec 22:00-00:00"),
    (TUE, "tomorrow at 3pm until 5pm", "Wed 23 Dec 15:00-17:00"),
    (TUE, "between 2 and 4pm on Thursday", "Thu 24 Dec 14:00-16:00"),
    (TUE, "tomorrow at 3pm for an hour and a half", "Wed 23 Dec 15:00-16:30"),
    (TUE, "tomorrow at 3 for 2 hours", "Wed 23 Dec 15:00-17:00"),
    (TUE, "2h meeting tomorrow at 3pm", "Wed 23 Dec 15:00-17:00"),
    (TUE, "in 2 hours and 15 minutes", "Tue 22 Dec 16:45"),
    (TUE, "2 hours from now", "Tue 22 Dec 16:30"),
    # dates
    (TUE, "Friday January 1 at 3pm", "Fri 01 Jan 15:00"),
    (TUE, "Thursday January 1 at 3pm", "error"),
    (TUE, "Tuesday 22 December at 5pm", "Tue 22 Dec 17:00"),
    (TUE, "on the twenty fifth at 3pm", "Fri 25 Dec 15:00"),
    (TUE, "Monday the 4th at 3pm", "Mon 04 Jan 15:00"),
    (TUE, "the 5th of next month at 9am", "Tue 05 Jan 09:00"),
    (TUE, "2026-12-29T15:00:00+03:00", "Tue 29 Dec 15:00"),
    (TUE, "2026-12-29 15:00 to 16:30", "Tue 29 Dec 15:00-16:30"),
    (TUE, "tue 29 dec 3pm", "Tue 29 Dec 15:00"),
    (TUE, "today, Tuesday, at 4pm", "Tue 22 Dec 16:00"),
    (TUE, "Tuesday at 4pm", "Tue 29 Dec 16:00"),
    # already past, repeats, and words it does not know
    (TUE, "today at 9am", "past"), (TUE, "this morning at 9", "past"), (TUE, "yesterday at 4pm", "past"),
    (TUE, "last Friday at 3pm", "past"), (TUE, "today at 9", "Tue 22 Dec 21:00"),
    (TUE, "every Monday at 9am", "left"), (TUE, "weekly sync tomorrow at 9am", "Wed 23 Dec 09:00"),
    (TUE, "Christmas at 3pm", "left"), (TUE, "end of the month at 3pm", "left"),
    (TUE, "an hour before noon tomorrow", "left"), (TUE, "tomorrow after 3pm", "left"),
    (TUE, "tomorrow at 3 or 4pm", "left"), (TUE, "tomorrow afternoon", "error"),
    (TUE, "tomorrow at 3pm, or maybe at 5pm", "error"), (TUE, "dinner for 4 tomorrow", "error"),
    # numbers that are no time
    (TUE, "a 5 person dinner tomorrow at 7pm", "Wed 23 Dec 19:00"),
    (TUE, "at 10 Downing Street tomorrow at 3pm", "Wed 23 Dec 15:00"),
    (TUE, "schedule a one-on-one with Kim on Monday at 11 a.m.", "Mon 28 Dec 11:00"),
    (TUE, "Good morning, I need a meeting tomorrow at 4 p.m. about the second quarter", "Wed 23 Dec 16:00"),
    (TUE, "tomorrow at 10 p m.", "Wed 23 Dec 22:00"),  # as gemini-4-neon wrote it in a replay
    (TUE, "tomorrow at 10:30 a m", "Wed 23 Dec 10:30"),
    # the ends of a month and a year
    (NEW_YEARS_EVE, "tomorrow at 3pm", "Fri 01 Jan 15:00"), (NEW_YEARS_EVE, "in 2 hours", "Fri 01 Jan 01:30"),
    (NEW_YEARS_EVE, "tonight at 12", "Fri 01 Jan 00:00"), (NEW_YEARS_EVE, "at 9am", "Fri 01 Jan 09:00"),
    (NEW_YEARS_EVE, "next month on the 31st at 9am", "Sun 31 Jan 09:00"), (NEW_YEARS_EVE, "tonight at 8", "past"),
    (FEB_END, "tomorrow at 3pm", "Mon 01 Mar 15:00"), (FEB_END, "the 30th at 3pm", "Tue 30 Mar 15:00"),
    (FEB_END, "February 29 at 3pm", "Tue 29 Feb 15:00"), (JAN_END, "in a month at 3pm", "error"),
]

ARABIC = [
    # Modern Standard
    (TUE, "غداً الساعة الرابعة عصراً", "Wed 23 Dec 16:00"),
    (TUE, "غدا الساعة الخامسة والنصف مساء", "Wed 23 Dec 17:30"),
    (TUE, "غدا الساعة الثانية عشرة ظهرا", "Wed 23 Dec 12:00"),
    (TUE, "غدا الساعة 12 مساء", "time"),
    (TUE, "الأسبوع القادم الساعة 3 العصر", "left"),
    (TUE, "الجمعة القادمة الساعة 3 مساء", "Fri 25 Dec 15:00"),
    (TUE, "غدا منتصف الليل", "two: Wed 23 Dec 00:00 | Thu 24 Dec 00:00"),
    (TUE, "بعد أسبوعين الساعة 3 العصر", "Tue 05 Jan 15:00"),
    (TUE, "بعد 3 أيام الساعة 10 الصبح", "Fri 25 Dec 10:00"),
    (TUE, "يوم ٢٥ ديسمبر الساعة ٣ العصر", "Fri 25 Dec 15:00"),
    (TUE, "الجمعة الماضية الساعة 3 العصر", "past"),
    # Egyptian
    (TUE, "بكرة الساعة 12 بالليل", "Thu 24 Dec 00:00"),
    (TUE, "الليلة الساعة 12", "Wed 23 Dec 00:00"),
    (TUE, "بكرة الساعة 2 بالليل", "two: Wed 23 Dec 02:00 | Thu 24 Dec 02:00"),
    (TUE, "بكرة الساعة 2 الفجر", "Wed 23 Dec 02:00"),
    (TUE, "النهاردة الساعة 5 العصر", "Tue 22 Dec 17:00"),
    (TUE, "بكرة الضهر", "Wed 23 Dec 12:00"),
    (TUE, "بكرة الساعة 1 الظهر", "Wed 23 Dec 13:00"),
    (TUE, "بكرة الساعة 5 إلا ربع العصر", "Wed 23 Dec 16:45"),
    (TUE, "بكرة الساعة 4 وثلث العصر", "Wed 23 Dec 16:20"),
    (TUE, "بكرة الساعة 4 ونص وخمسة العصر", "Wed 23 Dec 16:35"),
    (TUE, "يوم الاتنين الساعة 10 الصبح", "Mon 28 Dec 10:00"),
    (TUE, "الجمعة اللي بعد الجاية الساعة 3 العصر", "Fri 01 Jan 15:00"),
    (MON, "الثلاثاء الأسبوع الجاي الساعة 3:00 م", "Tue 29 Dec 15:00"),
    (TUE, "امبارح الساعة 3 العصر", "past"),
    (TUE, "كل يوم اثنين الساعة 9 الصبح", "left"),
    # Gulf
    (TUE, "باكر الساعة ٤ العصر", "Wed 23 Dec 16:00"),
    (TUE, "عقب باكر الساعة 4 العصر", "Thu 24 Dec 16:00"),
    (TUE, "25 شهر 12 الساعة 3 العصر", "Fri 25 Dec 15:00"),
    (TUE, "الشهر الجاي يوم 5 الساعة 10 الصبح", "Tue 05 Jan 10:00"),
    (TUE, "بكرة بعد المغرب الساعة 7", "Wed 23 Dec 19:00"),
    (TUE, "ليلة الجمعة الساعة 9", "two: Thu 24 Dec 21:00 | Fri 25 Dec 21:00"),
    (SUN, "الثلاثاء الأسبوع الجاي الساعة 3 العصر", "Tue 29 Dec 15:00"),
    (SAT, "الثلاثاء الأسبوع الجاي الساعة 3 العصر", "two: Tue 29 Dec 15:00 | Tue 05 Jan 15:00"),
    # Levantine
    (TUE, "بعد بكرا الساعة 10 الصبح", "Thu 24 Dec 10:00"),
    (TUE, "الخميس هذا الساعة 4 العصر", "Thu 24 Dec 16:00"),
    (TUE, "كمان ساعتين", "Tue 22 Dec 16:30"),
    # ranges and lengths
    (TUE, "من 3 لـ 5 العصر بكرة", "Wed 23 Dec 15:00-17:00"),
    (TUE, "بكرة من الساعة 10 الصبح للساعة 12 الظهر", "Wed 23 Dec 10:00-12:00"),
    (TUE, "بين 4 و 5 بكرة", "Wed 23 Dec 16:00"),
    (TUE, "بكرة الساعة 3 العصر لحد 5", "Wed 23 Dec 15:00-17:00"),
    (TUE, "بكرة الساعة 3 العصر لمدة ساعتين", "Wed 23 Dec 15:00-17:00"),
    (TUE, "بعد نص ساعة", "Tue 22 Dec 15:00"),
    (TUE, "العيد الساعة 5 العصر", "left"),
    (TUE, "بكرة قبل الساعة 5 العصر", "left"),
    (NEW_YEARS_EVE, "بكرة الساعة 3 العصر", "Fri 01 Jan 15:00"),
]

SPANISH = [
    (TUE, "mañana por la tarde a las 5 menos cuarto", "Wed 23 Dec 16:45"),
    (TUE, "mañana a las cinco y media de la tarde", "Wed 23 Dec 17:30"),
    (TUE, "mañana a las 9 y diez de la mañana", "Wed 23 Dec 09:10"),
    (TUE, "pasado mañana a las 10 de la mañana", "Thu 24 Dec 10:00"),
    (TUE, "un cuarto para las 5 mañana", "Wed 23 Dec 16:45"),
    (TUE, "esta noche a las 9", "Tue 22 Dec 21:00"),
    (TUE, "esta noche a las 12", "Wed 23 Dec 00:00"),
    (TUE, "mañana a las 12 de la noche", "Thu 24 Dec 00:00"),
    (TUE, "mañana a las 12 de la mañana", "time"),
    (TUE, "mañana a las 2 de la madrugada", "Wed 23 Dec 02:00"),
    (TUE, "mañana al mediodía", "Wed 23 Dec 12:00"),
    (TUE, "mañana a medianoche", "two: Wed 23 Dec 00:00 | Thu 24 Dec 00:00"),
    (TUE, "el viernes que viene a las 3 de la tarde", "Fri 25 Dec 15:00"),
    (TUE, "el próximo viernes a las 15:00", "Fri 25 Dec 15:00"),
    (TUE, "el viernes de la semana que viene a las 3:00 pm", "Fri 01 Jan 15:00"),
    (MON, "el martes de la próxima semana a las 15:00", "Tue 29 Dec 15:00"),
    (TUE, "dentro de dos semanas a las 10 de la mañana", "Tue 05 Jan 10:00"),
    (TUE, "dentro de quince días a las 4 de la tarde", "two: Tue 05 Jan 16:00 | Wed 06 Jan 16:00"),
    (TUE, "en una hora y media", "Tue 22 Dec 16:00"),
    (TUE, "mañana a la una de la tarde", "Wed 23 Dec 13:00"),
    (TUE, "mañana de 3 a 5 de la tarde", "Wed 23 Dec 15:00-17:00"),
    (TUE, "mañana de once a doce", "Wed 23 Dec 11:00"),
    (TUE, "entre las 4 y las 5 de la tarde del jueves", "Thu 24 Dec 16:00"),
    (TUE, "una reunión de 2 horas mañana a las 15:00", "Wed 23 Dec 15:00-17:00"),
    (TUE, "mañana a las 3 durante 2 horas", "Wed 23 Dec 15:00-17:00"),
    (TUE, "el 25 de diciembre a las 15:00", "Fri 25 Dec 15:00"),
    (TUE, "el 5 del próximo mes a las 10:00", "Tue 05 Jan 10:00"),
    (TUE, "ayer a las 15:00", "past"), (TUE, "los lunes a las 9:00", "left"),
    (TUE, "el fin de semana a las 10:00", "left"), (TUE, "en navidad a las 15:00", "left"),
    (NEW_YEARS_EVE, "mañana a las 10 de la mañana", "Fri 01 Jan 10:00"),
]

FRENCH = [
    (TUE, "ce soir à 8h", "Tue 22 Dec 20:00"),
    (TUE, "ce soir à 20h", "Tue 22 Dec 20:00"),
    (TUE, "demain après-midi à 4h", "Wed 23 Dec 16:00"),
    (TUE, "demain à 4h", "Wed 23 Dec 16:00"),
    (TUE, "demain matin à 9h", "Wed 23 Dec 09:00"),
    (TUE, "demain à 5 heures moins le quart de l'après-midi", "Wed 23 Dec 16:45"),
    (TUE, "demain à 5 heures et demie du soir", "Wed 23 Dec 17:30"),
    (TUE, "demain à dix-huit heures", "Wed 23 Dec 18:00"),
    (TUE, "demain à seize heures trente", "Wed 23 Dec 16:30"),
    (TUE, "demain à midi et demi", "Wed 23 Dec 12:30"),
    (TUE, "ce soir à minuit", "Wed 23 Dec 00:00"),
    (TUE, "vendredi à minuit", "two: Fri 25 Dec 00:00 | Sat 26 Dec 00:00"),
    (TUE, "cette nuit à 2h", "Wed 23 Dec 02:00"),
    (TUE, "vendredi prochain à 15h", "Fri 25 Dec 15:00"),
    (TUE, "vendredi en huit à 15:00", "Fri 01 Jan 15:00"),
    (MON, "mardi de la semaine prochaine à 15h", "Tue 29 Dec 15:00"),
    (TUE, "dans deux semaines à 10h", "Tue 05 Jan 10:00"),
    (TUE, "dans huit jours à 10h", "two: Tue 29 Dec 10:00 | Wed 30 Dec 10:00"),
    (TUE, "dans 1h30", "Tue 22 Dec 16:00"),
    (TUE, "dans un quart d'heure", "Tue 22 Dec 14:45"),
    (TUE, "demain de 10h à 11h30", "Wed 23 Dec 10:00-11:30"),
    (TUE, "demain entre 14h et 16h", "Wed 23 Dec 14:00-16:00"),
    (TUE, "une réunion de 2 heures demain à 15h", "Wed 23 Dec 15:00-17:00"),
    (TUE, "demain à 15h pour 2h", "Wed 23 Dec 15:00-17:00"),
    (TUE, "le 1er janvier à 10h", "Fri 01 Jan 10:00"),
    (TUE, "le 5 du mois prochain à 10h", "Tue 05 Jan 10:00"),
    (TUE, "hier à 15h", "past"), (TUE, "tous les lundis à 9h", "left"), (TUE, "noël à 15h", "left"),
    (TUE, "le week-end à 10h", "left"), (NEW_YEARS_EVE, "demain à 10h", "Fri 01 Jan 10:00"),
]

DUTCH = [
    (TUE, "vanavond om 8 uur", "Tue 22 Dec 20:00"),
    (TUE, "morgenmiddag om 4 uur", "Wed 23 Dec 16:00"),
    (TUE, "morgenavond om 8 uur", "Wed 23 Dec 20:00"),
    (TUE, "morgen om 4 uur", "Wed 23 Dec 16:00"),
    (TUE, "morgen om half vijf", "Wed 23 Dec 16:30"),
    (TUE, "morgen om half 5", "Wed 23 Dec 16:30"),
    (TUE, "vrijdagmiddag half 4", "Fri 25 Dec 15:30"),
    (TUE, "morgen om kwart voor 5", "Wed 23 Dec 16:45"),
    (TUE, "morgen om kwart over 4", "Wed 23 Dec 16:15"),
    (TUE, "morgen om vijf voor half vijf", "Wed 23 Dec 16:25"),
    (TUE, "morgen om 10 over 4", "Wed 23 Dec 16:10"),
    (TUE, "morgen om tien voor vijf", "Wed 23 Dec 16:50"),
    (TUE, "morgen om 16.30 uur", "Wed 23 Dec 16:30"),
    (TUE, "maandag morgen om 9 uur", "Mon 28 Dec 09:00"),
    (TUE, "dinsdagavond om 8 uur", "Tue 29 Dec 20:00"),
    (TUE, "vannacht om 2 uur", "Wed 23 Dec 02:00"),
    (TUE, "morgen om 12 uur 's nachts", "Thu 24 Dec 00:00"),
    (TUE, "vrijdag om middernacht", "two: Fri 25 Dec 00:00 | Sat 26 Dec 00:00"),
    (TUE, "volgende vrijdag om 15:00", "two: Fri 25 Dec 15:00 | Fri 01 Jan 15:00"),
    (TUE, "komende vrijdag om 15:00", "Fri 25 Dec 15:00"),
    (MON, "volgende week dinsdag om 15:00", "Tue 29 Dec 15:00"),
    (MON, "komende week dinsdag om 15:00", "two: Tue 22 Dec 15:00 | Tue 29 Dec 15:00"),
    (TUE, "vrijdag over een week om 15:00", "Fri 01 Jan 15:00"),
    (TUE, "over twee weken om 10:00", "Tue 05 Jan 10:00"),
    (TUE, "over 2 uur", "Tue 22 Dec 16:30"),
    (TUE, "over anderhalf uur", "Tue 22 Dec 16:00"),
    (TUE, "van 3 tot 5 morgenmiddag", "Wed 23 Dec 15:00-17:00"),
    (TUE, "morgen van 10 tot half 12", "Wed 23 Dec 10:00-11:30"),
    (TUE, "morgen tussen 2 en 4 uur", "Wed 23 Dec 14:00-16:00"),
    (TUE, "morgen om 3 uur voor 2 uur", "Wed 23 Dec 15:00-17:00"),
    (TUE, "een vergadering van 2 uur morgen om 15:00", "Wed 23 Dec 15:00-17:00"),
    (TUE, "op 25 december om 15:00", "Fri 25 Dec 15:00"),
    (TUE, "25-12-2026 om 15:00", "Fri 25 Dec 15:00"),
    (TUE, "vergadering hier morgen om 15:00", "Wed 23 Dec 15:00"),  # "hier" is "here", not French "yesterday"
    (TUE, "gisteren om 15:00", "past"), (TUE, "elke maandag om 9 uur", "left"),
    (TUE, "in het weekend om 10:00", "left"), (TUE, "morgen na 15:00", "left"),
    (FEB_END, "morgen om 15:00", "Mon 01 Mar 15:00"),
]


@pytest.mark.parametrize("now,words,expected", ENGLISH + ARABIC + SPANISH + FRENCH + DUTCH)
def test_each_phrase_gives_the_day_and_hour_people_mean_or_asks(now, words, expected):
    assert read(words, now) == expected


def test_the_years_are_right_across_a_year_end():
    assert parse_when("the Friday after next at 3pm", TUE).start == datetime(2027, 1, 1, 15, 0)
    assert parse_when("December 20 at 9am", TUE).start.year == 2027
    assert parse_when("February 29 at 3pm", FEB_END).start == datetime(2028, 2, 29, 15, 0)


@pytest.mark.parametrize("words,sure,interpreted", [
    ("tomorrow at 4pm", True, False), ("Friday at 3pm", True, False), ("next Monday at 3pm", True, False),
    ("tonight at 8", True, False), ("in 2 hours", True, False), ("2026-12-29 15:00", True, False),
    ("the 25th at 3pm", True, False), ("tomorrow at 4", False, False), ("at 5pm", False, False),
    ("next week Friday at 3pm", True, True), ("the Friday after next at 3pm", True, True),
    ("in two weeks at 3pm", True, True), ("tonight at 12", True, True), ("Tuesday at 4pm", True, True),
    ("el viernes que viene a las 15:00", True, True), ("at 9am", False, True), ("today at 9", False, True),
    ("2026-12-22 09:00", False, True),  # a full date in the past: only after the user confirmed it
])
def test_the_reader_tells_when_the_words_were_more_than_simple(words, sure, interpreted):
    w = parse_when(words, TUE)
    assert (w.sure, bool(w.interpreted)) == (sure, interpreted)


def test_the_exact_day_and_time_in_words_and_the_question():
    assert parse_when("the Friday after next at 3pm", TUE).exact == "Friday 1 January 2027, 15:00 to 16:00"
    with pytest.raises(WhenAsk) as two:
        parse_when("next Friday at 3pm", TUE)
    assert question(two.value) == ("Which do you mean: Friday 25 December 2026, 15:00 or Friday 1 January 2027, "
                                   "15:00?")
    with pytest.raises(WhenAsk) as past:
        parse_when("today at 9am", TUE)
    assert question(past.value) == ("Tuesday 22 December 2026, 09:00 has already passed. Which day and time do you "
                                    "mean?")
    with pytest.raises(WhenAsk, match="repeats") as left:
        parse_when("every Monday at 9am", TUE)
    assert question(left.value) == "Which day and time do you mean?"


def test_the_question_is_translated_with_its_dates():
    from voxling.ui import i18n

    with pytest.raises(WhenAsk) as two:
        parse_when("next Friday at 3pm", TUE)
    before = i18n.current() if hasattr(i18n, "current") else "en"
    try:
        for lang, day in (("ar", "الجمعة"), ("es", "viernes"), ("fr", "vendredi"), ("nl", "vrijdag")):
            i18n.set_language(lang)
            text = i18n.tr(question(two.value))
            assert day in text.casefold() and "Friday" not in text and "2027" in text, text
    finally:
        i18n.set_language(before)


class _Zone(tzinfo):
    """Amsterdam in 2027: summer time from 28 March 01:00 UTC to 31 October 01:00 UTC."""

    START, STOP = datetime(2027, 3, 28, 1), datetime(2027, 10, 31, 1)

    def utcoffset(self, dt):
        wall = dt.replace(tzinfo=None)
        return timedelta(hours=2 if self.START + timedelta(hours=2) <= wall < self.STOP + timedelta(hours=2) else 1)

    def dst(self, dt):
        return self.utcoffset(dt) - timedelta(hours=1)

    def fromutc(self, dt):
        utc = dt.replace(tzinfo=None)
        return (utc + timedelta(hours=2 if self.START <= utc < self.STOP else 1)).replace(tzinfo=self)


def test_in_two_hours_is_two_hours_across_a_clock_change_and_days_keep_their_hour():
    now = datetime(2027, 3, 28, 1, 30, tzinfo=_Zone())  # at 02:00 the clock goes to 03:00
    assert now.astimezone(timezone.utc).hour == 0
    assert parse_when("in 2 hours", now).start == datetime(2027, 3, 28, 4, 30)
    evening = datetime(2027, 3, 27, 20, 0, tzinfo=_Zone())
    assert parse_when("tomorrow at 9am", evening).start == datetime(2027, 3, 28, 9, 0)
    assert parse_when("over twee weken om 9:00", evening).start == datetime(2027, 4, 10, 9, 0)
    assert parse_when("in 3 hours", datetime(2027, 10, 31, 0, 30, tzinfo=_Zone())).start == datetime(2027, 10, 31, 2, 30)


@pytest.mark.parametrize("words,clock", [
    ("tonight at 8:00", "20:00"), ("tomorrow at 4:30 in the afternoon", "16:30"), ("ce soir à 8h", "20:00"),
    ("tomorrow at 10 am", "10:00"), ("from 9 AM to 10 AM", ""), ("no time here", ""), ("3pm or 5pm", ""),
])
def test_the_one_clock_time_in_the_words(words, clock):
    assert clock_said(words) == clock


def test_a_long_request_is_read_quickly():
    import time

    text = "write about our plans, the team, and 3 ideas for the second quarter of the year. " * 60 + "tomorrow at 4pm"
    began = time.perf_counter()
    try:
        parse_when(text, TUE)
    except WhenError:
        pass
    assert time.perf_counter() - began < 2
