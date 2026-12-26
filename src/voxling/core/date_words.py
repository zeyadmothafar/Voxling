"""A date, and a point in time, in words that ``voxling.ui.i18n.tr`` can translate (see ``core.text``)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, tzinfo

from .text import Message, N_, fmt, marked

MONTHS = (N_("January"), N_("February"), N_("March"), N_("April"), N_("May"), N_("June"),  # tr: a month's full name, as in "December 2026"
          N_("July"), N_("August"), N_("September"), N_("October"), N_("November"), N_("December"))  # tr: a month's full name


def date_words(d: date) -> Message:
    """ "29 December 2026"."""
    return fmt("{day} {month} {year}", day=d.day, month=marked(MONTHS[d.month - 1]),
               year=d.year)  # tr: an older date such as "3 Jan 2025": order it as your language does


def moment_words(at: datetime, tz: tzinfo | None = None) -> Message:
    """ "29 December 2026 at 15:05" on this PC's clock (or in ``tz``), never earlier than ``at``: a minute that has begun is
    told as the next one."""
    here = (at + timedelta(seconds=59, microseconds=999_999)).astimezone(tz)
    return fmt("{date} at {time}", date=date_words(here), time=f"{here:%H:%M}")  # tr: {date} is a date such as "29 December 2026", {time} such as "15:05"
