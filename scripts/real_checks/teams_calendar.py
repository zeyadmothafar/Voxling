"""Real-app check: a new Teams event, in the Teams app and in Teams in a browser, on the user's own PC.

    python scripts/real_checks/teams_calendar.py                      # prints what it would do; touches nothing
    python scripts/real_checks/teams_calendar.py --real               # runs it against the Teams that is open
    python scripts/real_checks/teams_calendar.py --real --only app    # one part: pick, app or web (comma-separated)
    python scripts/real_checks/teams_calendar.py --real --only web --browser chrome
    python scripts/real_checks/teams_calendar.py --real --out result.json
    python scripts/real_checks/teams_calendar.py --real --only app --clean-title "Voxling test 1A2B3C" --day 2027-01-07
    python scripts/real_checks/teams_calendar.py --real --only app --probe    # reads the Calendar view; makes nothing
    python scripts/real_checks/teams_calendar.py --real --only app --watch    # the app part, its first look only reading
    python scripts/real_checks/teams_calendar.py --real --only app --guest    # a made-up guest in its own event's form, never saved
    python scripts/real_checks/teams_calendar.py --real --only app --move     # its own event moved twice, then deleted
    python scripts/real_checks/teams_calendar.py --real --only app --hour 17:00    # one event at that hour: which hour does it get?
    python scripts/real_checks/teams_calendar.py --real --only app --probe --probe-event   # lists the open event page's controls

It calls the calendar skills themselves (``office.calendar_event``, ``office.calendar_check``) through the skill runner:
no voice, no Gemini Live, no screen job. What it does, in this order:

1. **pick**: which Teams ``events.pick`` chooses with a Teams page in a browser in front, and with the Teams app in front.
2. **app**: shows the Calendar view (``app_calendar``: when that can't be done, nothing is made, because an event made
   then could not be looked up or deleted), makes one event in the Teams app, asks the check right after (it must not
   look again), shows today and then the event's day, looks the event up on its day, deletes it, and looks whether it
   is gone.
3. **web**: the same in Teams in a browser (in the Teams tab that is open; through Teams' link when there is none).

Without ``--clean-title`` a run looks for, opens and deletes no event but the one it made itself: what an earlier run
left is not its business. The mode below is off unless it is given, and needs the user's yes each time it is used.

``--clean-title`` with ``--day`` makes nothing: it deletes one event an earlier run left behind. The title must be one of
the check's own ("Voxling test" and six characters of 0-9 and A-F), given exactly. It looks at that day; with exactly one
event of that title there it deletes that one and looks whether it is gone; with none, or more than one, it changes
nothing. ``--only app`` (the default) or ``--only web`` says in which Teams.

``--probe`` makes nothing and presses nothing but the Calendar button, when another view than the calendar shows
(once, the way the skill does). It reads the Calendar view as it is found, then at the stops a look scrolls its day
through (the hours are scrolled as a look scrolls them, and put back where they were), and writes what is there in
kinds and counts (``*_probe``): every name that says events are hidden ("+2 more"): what kind of control it is, how
big, where it lies against the hour scale, the day headings and the events, what form its text has, and what kinds of
things it is inside of where the app tells; the hour scale and what scrolls; and which of a fixed list of words the
controls of the calendar's toolbar are made of ("week", "switch calendar view"). Of a name only words of those lists
are ever written, a word that is not in them as "?".

``--probe-new`` (with ``--probe --only web``) adds one step, ``web_probe_new``: in the Teams tab the check opened itself
in this run, and never in one that was open before, it presses the calendar's own New event button once and writes what
showed (how many controls are new and of what roles, how many fields, what they are inside of (a dialog, a pane, the
page), whether the address, the tab or the window changed, whether the skill reads it as a form). Then it presses the
one new button whose whole name is Close, Cancel or Discard, once, and reads whether the form went. It types nothing,
presses no Save, and answers no question: a form that stays, asks something, has no such button or has two is left
open and named in ``left_open``. On 24 Dec 2026 the skill pressed New event in the real Teams in Chrome and could read
no form there; this says what is there instead.

Every step in a browser also writes ``tab``: the place, from 0, of the tab in front in the window's own tab strip, and
how many tabs it has (a look reads the tab in front). A look step writes ``own_at``: for each event of the check's
own title on the page, its day, its start, how its day was told ("name": a date in its own name, "column": the date
heading above it, "view", "none") and how many days the headings above it name.

``--watch`` runs a part as always, but the skill's first look after Save only reads for ``WATCH_S`` seconds: it goes to
the event's week and presses nothing more. The log line "calendar watch:" of that step then says, second by second,
whether the event was on the page: an event that shows there came by itself, with time; one that shows only in the
looks after it needed the calendar drawn anew.

``--hour 17:00`` (27 Dec 2026) makes one event at that hour, reads which hour the calendar shows for it (``app_hour``: ``asked``,
``shown``, ``minutes_off``) and deletes it, also when it stands at another hour. The Calendar view is not opened by the check first:
that is the skill's to do, and what went wrong in a Teams that had just started. So quit Teams before it (``app_start`` then says
``started``). With ``--no-calendar-first`` the skill leaves that out for this one event, as it did when an event came out three hours
late: when that run is late and the plain one is not, that was the reason. ``put_right_from``: the hour the event had at first, when the skill itself moved it to the one asked for.

``--as-asked`` (27 Dec 2026) does what the user did when an event asked for at 17:00 was told to be at 20:00: Teams is not running, the skill
starts it itself (the check's own start hands it another link), and the event is for TOMORROW (``--hour``, else 17:00), not 14 days
ahead. The event's title is the run's own, so an older event can't be taken for it: ``app_hour`` says which hour Teams gave it.
``links`` has the start and the end that Teams' link carried. Once it is deleted, ``app_named`` reads (nothing is pressed) at which hours that day shows
events called just "Voxling test" or "Voxling", and how many "+2 more" lines can hide others. Only when the event was late, every way of
``--start-ways`` is tried on that same day. Should that day fold the event away, it can't be deleted: it is then named in ``left_behind``.

``--start-ways`` (27 Dec 2026) settles what makes a new event keep its hour: for each way of ``START_WAYS`` one event of its own, each on
another day from 14 days ahead on, at the same hour (``--hour``, else 17:00), is made, looked up at any hour of its day, and deleted.
``start_ways`` has a line for each: the hour ``asked``, what the form showed at first (``form_first``) and right before Save (``form``),
what the ``calendar`` shows, ``minutes_off``, ``deleted``, the time zones named in the form (offsets alone: ``zones``) and how long Teams
had been open. The first event that comes out wrong is also opened once, its form is listed as ``--guest`` lists it (``*_edit``), and shut
unchanged. A form that can't be shut ends the run. Quit Teams first.

``--guest`` (25 Dec 2026, for ``skills.teams_guests``) puts one step, ``app_guest``, between seeing the check's own event
and deleting it: the event is opened, the controls of its page are listed (``page``), one made-up address at example.com
that carries the run's own code is put in the attendees field by the skill's own code, what Teams shows for it is written
in kinds (``shows``), the guest is taken out again, and the form is shut without saving. ``opened`` says which control was
pressed on the way there (the event, Open, Edit) and what kinds of things showed after each, and when. A form that the skill
does not accept (25 Dec 2026: its name showed, and no day and no time could be read) is listed too, before it is shut
(``skill_said``, ``census``, ``page``). The guest is then tried only when its title is exactly the check's own, with the run's
code, the calendar has shown one event of it, and nothing in the form reads as another day or time (``by_run_code``); such a
step is never "ok", because the skill itself stops there. ``box`` is the group called like the attendees field with all that is
in it: as found, with the address typed, with the guest in it, and emptied again. ``button_with_a_guest`` and
``sends_with_a_guest`` name what would send the form then; it is never pressed. While that step runs the check
refuses every Save and Send, whatever they are called, every key but the ones for that very address in that very field,
and every press but the few the step is made of. A form that does not shut is named in ``left_open``.

A dialog that is open in the Teams app before anything was done is written down in kinds and known words (``app_dialog``,
``found``). Only the app's question about unsaved changes, a dialog with a button that discards and one that goes on editing, is
answered: first with the one that goes on, to read whose form it is about, and then, only when the form's title is one of the
check's own, by its Close and the question's Discard. The run then goes on. Anything else ends the run with nothing pressed, and so
does a form of the user's. ``--shut-left-form`` (26 Dec 2026) also takes what the run of 25 Dec at 23:55 left: the box with the day
and the times of an event's form, which hides whose form it is. It gets Escape in one of its own fields, and the form behind it is
shut in the same way, only when its title is one of the check's own. No event is looked for, saved or deleted in that step.

``app_time_ways`` (26 Dec 2026, part of ``--move``, before the moves): how does the box with the day and the times keep what is put in
it? The second real run showed that Escape throws it away. In the form of the check's own event, which is never saved in that step,
each way of ``TIME_WAYS`` is tried once, from the box opened anew and with a time of its own: Enter, or Tab, in the field after the time is
typed; the time picked in the field's own list, by the entry's own action; and the box shut by the focus on the form's title, on the
Calendar button, or by the button that opened it (``MORE_WAYS``: only when none of the first three keeps it; in the fourth real run all three did).
A box counts as one when it hides the form's title or the window says that a dialog is open, also when that comes a moment after
its fields (the third real run ended this step there, with no way tried). ``keeps`` holds only ways whose row read the new time.
``ways`` has a row for each: whether the box shut, the button's pattern, whether the form then shows the new start, the old one or
another, whether its length stayed, what would save it, and for a list what it is made of (how many entries, the minutes between
two, roles, actions, the first names as patterns). The first way that keeps a typed time is then tried with a time that is on no
half hour. Then the day: ``DAY_TRIES``, Tab after it is typed, the day picked in the small month, and Enter, which opened that month in the
fourth real run and left it open; ``month_shut`` says what shut it. ``keeps`` and ``keeps_days`` are the ways that did. The form is shut without saving (``question``: what the
app asks then). The moves after it use those ways, in that order, and are not made when there is none; the second move needs a way for the day.
A step that leaves the form or its box open is followed by ``app_shut``: that is shut without saving, only when the form's title is this run's own. In that step the keys go to
the box's own time and day fields only, and only while they hold that way's time; no suggested time, "all day" or "recurring" is ever pressed.

``--move`` (25 Dec 2026, for ``skills.teams_move``) puts two moves between seeing the check's own event and deleting it, each
by the skill itself, asked as a user asks it: ``app_move`` (another time on its day), and, when that was seen on the calendar,
``app_move_day`` (the next day, another time and another length). After each the check looks for the event itself
(``app_move_look``). The event has no guests, so Save tells nobody. Every step writes what the form is made of in kinds and known
words: ``page`` before anything is pressed, ``opened`` what showed when the button with the day and the times was opened,
``fields`` what the skill can fill in there (what they hold only as a pattern, "9/9/9999", "9:99 aa"), ``filled`` what the form
read like then and whether keys were needed, ``button`` what would save it. While a move is on, the check lets through only the
check's own event, its Open or Edit, that button, a day of the small month and its turns, what shuts the form, and what a look at
the calendar presses; text only for the day and the times, and only the new ones. Save is let through once in each move, and only
after the check has read for itself that the form has the check's own title and the new start, and the skill saw nobody else in
it. A button called Send is refused always, and the skill's question before telling others is answered with no.

``--probe-event`` (with ``--probe``) reads only: the controls of the event page the user has open in Teams, as they are:
kind, name (known words only, any other as "?"; an address as "<address>"), what its actions are, and whether a field
holds something. Nothing is pressed, typed, opened or shut, and no other step runs.

The user's limits, and how they are kept:

* Nothing is sent to anyone: no call ever has attendees, and a press on a control named like Send or Cancel meeting is
  refused here, whatever the skill wanted (``refused`` in the result counts them).
* ``--move`` changes and saves the check's own event only, which has no guests.
* No event that was there before is opened, changed, moved or deleted: each event of the check has a title of its own,
  "Voxling test" and a random code made in this run, on a day two weeks ahead. A press on a calendar entry that does not
  carry that title is refused here, and so is filling in any field while the check is not making its own event. Delete
  is asked for only after the calendar showed exactly one event of that title, and the yes to the skill's question is
  given only for that title, for the plain question (no other people, no series).
* Nothing the user has open and not saved is lost: before a part presses anything, every Teams window of it is read,
  and when one shows an event form or a draft the check did not make, the part is not run (``blocked``), and nothing
  in that Teams is pressed.
* The check stands between the skills and their hands (``Guard``): what a skill presses or fills in after its step was
  ended (it took too long, or the check stopped it) is refused, so nothing happens behind the steps that follow. No
  mouse click is sent into a window, whatever asks for one and whatever for: the skills send none (a decision after
  three reviews of the sent click, ``calendar_check.SENT_CLICKS``), and the check refuses every one all the same and
  counts it (``refused``). The pointer is never moved.
* What it made it deletes, and looks whether it is gone. Whether something was made is decided from what was pressed
  and filled in, not from what the skill answered: a skill that pressed Save and then failed has its event looked for
  all the same. What it could not see gone is named in ``left_behind``, by its own title, day and time only.
* Without ``--real`` nothing is touched. It stops within three minutes (no step starts after 170 s; the process ends at
  178 s whatever it is doing). pytest never collects it (``testpaths`` is ``tests``), and it refuses to run under pytest.
* The result is JSON: each step's state and seconds, counts and kinds of controls, which step failed and why, and the
  calendar skills' own log lines (structure only). No text of the calendar or the screen is written: no window title, no
  address, no name of an event or a control other than the check's own, and nothing a form that was open before reads.

Voxling's own data is not used either: ``VOXLING_HOME`` is a temporary folder for the run.

What it starts itself, and what it never does:

* **app**: when the Teams app is not running, it starts it (Teams' own ``msteams:`` address through the opener the skill
  uses, which opens no form) and waits up to 45 s for a window it can read (``app_start``). ``--no-start``: it does not.
* **web**: when no browser window has a Teams tab in front, it opens Teams' own address in a tab of its own, in the
  browser of ``--browser`` (else one that has a window open, else the default one), and waits for it (``web_start``).
  It works in that tab only. A Teams tab that was open before the run is not used: the part ends ``blocked``, unless
  ``--use-open-tab`` says that tab is the check's own from an earlier run. ``--via-link``: the event is made through
  Teams' link, which opens one more tab, instead of with the New event button of the tab.
* **pick** starts nothing: it is skipped for a Teams that is not open. Run it after the other parts.
* It closes no tab, reloads none and goes to no other address in a tab, its own included. In a browser window whose
  tab in front is the one that was there when the part began, nothing is pressed, filled in or scrolled (``Guard``). The
  only addresses it opens are Teams' own (``left_open`` counts the tabs).
* A sign-in ends the part at once (``sign_in``): nothing is typed anywhere, ever. The only fields that are filled in at
  all are the title, the day and the times of the check's own event form, and never a password field.

Before a run: nothing is needed, but a Teams that is signed in. The part the fix of 24 Dec 2026 is about, opening the
Calendar view from another view, is only tried when Teams shows another view (its chat, say); ``view`` in the
``*_controls`` step says which it was.

It uses a few private helpers of the calendar skills (``calendar_check._windows``, ``events._front_calendar``): when
they are renamed, this file is changed with them (``tests/test_real_check_teams_calendar.py`` runs it on the tests' Teams).
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import contextvars
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]

BUDGET_S = 170.0  # no step starts after this
HARD_S = 178.0  # the process ends here, whatever it is doing
WAYS_BUDGET_S, WAYS_HARD_S = 345.0, 355.0  # the same for --start-ways, which makes one event after another
# --start-ways: how a new event gets its start. "now": as the skill does it, Teams' link with the time and its offset (+03:00). "utc": the
# link with the same moment in UTC (Z). "no_offset": the link with the time alone. "typed", "list", "write": the link has one hour later,
# and the hour is then put in the form's field, by keys and Tab, picked in its list, or as the field's value. "wait": as now, and
# Save five seconds later. "bare": the link has the name alone, and the day and the hour are put in. "now" comes once more at the
# end: when it is right then and was not at first, how long Teams has been running decides, and not the way.
START_WAYS = ("now", "utc", "no_offset", "typed", "list", "write", "wait", "bare", "now_again")
WAIT_S = 5.0
_ZONES = re.compile(r"(?<![A-Za-z])(?:UTC|GMT)(?![A-Za-z])\s*(?:([+\-\u2212\u2013])\s*(\d{1,2})(?::?(\d\d))?)?")
DAYS_AHEAD = 14
PREFIX = "Voxling test"
AT = {"app": "19:00", "web": "21:00"}  # two times, should the first event still be there when the second is made
PARTS = ("pick", "app", "web")
# The most a step may take. The skills have their own, shorter, limits; these only stop a step that hangs.
START_S = 45.0  # Teams starting, or its page loading in a new tab
SETTLE_S = 15.0  # a Teams that has just opened is still loading: so long is waited for its page to stay as it is
LIMITS = {"pick": 8.0, "start": START_S + 5.0, "controls": 14.0, "calendar": 13.0, "make": 45.0, "facts": 14.0,
          "check_again": 13.0, "show": 9.0, "look": 13.0, "delete": 40.0, "gone": 13.0, "probe": 30.0, "away": 14.0,
          "ways": 125.0, "holds": 12.0, "guest": 52.0, "move": 48.0, "time_ways": 64.0, "event_page": 25.0, "dialog": 25.0}
HOLDS_GAP_S = 0.7  # --probe: so long between the two readings of what holds a look
CLEANUP_S = LIMITS["look"] + LIMITS["delete"] + LIMITS["gone"]  # kept for deleting what a part made
FORM = "a new event's form that may be open, not saved"
def what_holds(looker: Any, reader: Any, hwnd: int) -> dict[str, Any]:
    """One reading of what could hold a look on the page ``looker`` has just read: each kind with what was taken for it,
    in kinds, sizes and counts. ``would_hold`` is what the look itself says ("" when nothing holds it). No names."""
    from voxling.skills import calendar_check as cc
    from voxling.skills import events

    page = looker.page
    seen = [i for i in page.items if i.n not in page.offscreen and i.screen_rect[2] > 0 and i.screen_rect[3] > 0]
    bounds = cc._around_all(seen) if seen else (0, 0, 1, 1)

    def at(rect: Any) -> list[int]:  # where in the page, in hundredths of its width and height
        return [round(100 * (rect[0] - bounds[0]) / max(1, bounds[2])), round(100 * (rect[1] - bounds[1]) / max(1, bounds[3]))]

    out: dict[str, Any] = {"items": len(page.items), "in_view": len(seen)}
    tell = getattr(reader, "dialogs", None)
    try:
        told = tell(hwnd, looker.page_only) if callable(tell) else None
    except Exception:  # noqa: BLE001
        told = None
    out["dialog"] = {"told": told is not None, "count": len(told or []),
                     "each": [{"w": int(r[2]), "h": int(r[3]), "at": at(r)} for r in list(told or [])[:4]],
                     "windows_in_the_page": sum(1 for i in seen if i.role == "window")}
    try:
        others = list(cc.APP_WINDOWS(hwnd))
    except Exception:  # noqa: BLE001
        others = []
    out["window"] = {"others": len(others), "owned": sum(1 for _h, owned in others if owned),
                     "new": sum(1 for h, _owned in others if h not in looker.windows_were)}
    fields = [i for i in page.items if i.role in ("field", "combobox")]
    out["form"] = {"open": bool(cc.form_open(page)), "fields": len(fields),
                   "title_like": sum(1 for i in fields if cc._FORM_TITLE.search(i.name)),
                   "start_like": sum(1 for i in fields if cc._FORM_START.search(i.name)),
                   "save_like": sum(1 for i in page.items if i.role in ("button", "menuitem", "text")
                                    and events.plain_name(i.name) in cc._FORM_BUTTONS)}
    asked = [(i, *cc._asks(i)) for i in seen if i.role in ("button", "menuitem") and i.enabled and not cc.is_entry(i)]
    found = cc.question_found(page, getattr(reader, "parents", None))
    out["question"] = {"by_names_alone": bool(cc.question_open(page)), "say_no": sum(1 for _i, no, _yes in asked if no),
                       "say_yes": sum(1 for _i, _no, yes in asked if yes), **found}
    out["box"] = dict(cc.box_found(page, looker.today))
    out["would_hold"] = looker.modal()
    return out


OWN_TITLE = re.compile(r"Voxling test [0-9A-F]{6}")  # a title the check makes: the only kind --clean-title takes
WATCH_S = 12.0  # --watch: so long the first look after Save only reads
STOPS = 4  # --probe: places in the day's hours that are read, at most, besides the one found
# --from-another-view: the Teams app is first asked, by a link of its own, for a view that is not its Calendar, so that
# the Calendar's own link can be tried from there. Only views that show no conversation: a chat that is opened can
# tell the person who wrote it that it was read, and the Activity view opens the newest message. The ids are those of
# Teams' own Calls and Files (OneDrive) apps; the last part of each link is a guess, and so is whether Teams takes
# them: the probe believes only a reading that shows no calendar.
OTHER_VIEWS = (("calls", "msteams:/l/entity/20c3440d-c67e-4420-9f80-0e50c39693df/calls"),
               ("files", "msteams:/l/entity/5af6a76b-40fc-4ba1-af29-8f49b08e44fd/files"))
VIEW_LINKS = frozenset(uri for _name, uri in OTHER_VIEWS)
AWAY_S = 4.0  # so long a view link is given to take the calendar off the window
# --calendar-ways: every way there is to open the Calendar view from another view with no click, each tried once from
# that other view and believed only when the readings after it show a calendar. After the Calendar's own link the page
# is read at these seconds (the app's first drawing of its calendar took about ten on 24 Dec 2026); after one of the
# button's own actions, or a key, at the shorter ones.
LINK_MARKS = (1.0, 2.0, 4.0, 8.0, 12.0)
FORM_MARKS = (1.0, 2.0, 4.0, 8.0)
OWN_MARKS = (1.0, 2.0, 4.0)
VIEW_LINKS_MOST = 24  # so often at most a view link is handed in one run of --calendar-ways (once before each way)
NO_KEYS = "the keyboard (the focus put on a control, a key), outside the probe's own trial of it (--keys)"
NOT_THE_BUTTON = "what wraps a control, or the keyboard, for anything but the app's own Calendar button"
_PATTERN_WAYS = (("toggle", "Toggle"), ("select", "SelectionItem"), ("open", "ExpandCollapse"))
PROBE_ONLY = "anything but a press on the Calendar button, in a run that only reads"
OTHER_VIEW = ("a link of Teams' own for anything but its start, a new event's form and its Calendar (or, in the "
              "probe's own step for it, another view)")
NO_CALENDAR = ("the Calendar view could not be shown, so an event made now could not be looked up or deleted: "
               "nothing was made")
NOT_CALENDAR = "a click on a control that is not the Calendar button, next, previous or one of the calendar's views"
# Since the third review of the look (25 Dec 2026) no mouse click is sent into Teams or a browser, by decision: the
# skills send none, and the check refuses every one that something asks its hands for all the same.
NO_CLICKS_AT_ALL = True
NO_CLICK = "a click sent into the window (none is sent, whatever for)"
SAVE_PRESSED = "an event that Save was pressed for (the skill did not say how it ended)"
# The step a thread was started in (``asyncio.to_thread`` carries it along): 0 = none.
STEP: contextvars.ContextVar[int] = contextvars.ContextVar("voxling_real_check_step", default=0)
AFTER = "after its step ended"
OLD_TAB = "in a tab that was open before"
NOT_FORM = "a field that is not the event form's"
NOT_TEAMS = "an address that is not Teams' own"
# What a page that asks for a sign-in calls it (the whole name of a control), in the languages Voxling speaks.
SIGN_IN = frozenset(("sign in", "sign-in", "sign in to microsoft teams", "sign in to your account", "pick an account",
                     "use another account", "sign-in options", "enter password", "iniciar sesión", "iniciar sesion",
                     "elegir una cuenta", "se connecter", "connexion", "choisir un compte", "aanmelden",
                     "een account kiezen", "تسجيل الدخول", "اختيار حساب"))

GUEST = "voxling-test-<code>@example.com"  # --guest: the made-up address, with the code of the run's own event
GUEST_PRESS = "a press that is no part of trying a guest (--guest)"
GUEST_SAVE = "a Save or a Send while a guest may be in the form (--guest)"
GUEST_KEYS = "keys for anything but the made-up address in the attendees field (--guest)"
GUEST_LEFT = ("the form of the check's own event, open and NOT saved, with a made-up guest that may still be in it: shut it "
              "without saving (nobody was told anything)")
MOVE_AT = ("8 pm", "20:00"), ("15:30", "16:15")  # --move: the new time on its day; the start and end on the next one
TIME_WAYS = ("enter+escape", "tab+escape", "list+escape")  # (``calendar_change.WAYS``)
MORE_WAYS = ("+title", "+away", "+button")  # when none of those keeps a time
DAY_TRIES = ("tab", "list", "enter")  # (``calendar_change.DAY_WAYS``)
MOVE_LIST_END = "16:00"  # the end of the second move when only a pick in the list keeps a time: 16:15 may not be in it
MOVE_PRESS = "a press that is no part of moving the check's own event (--move)"
MOVE_SAVE = "a Send, or a Save of a form that does not read as the check's own event at its new time (--move)"
MOVE_TEXT = "text for anything but the new day and times of the check's own event (--move)"
LEFT_PRESS = "a press that is no part of shutting the check's own form (the dialog that was open)"
LEFT_KEYS = "a key outside the box with the day and the times of the check's own form"
QUESTION_S = 1.0  # so long the question about unsaved changes may take to be read beside its OK
A_DIALOG = "a dialog is open in the window"
CLOSE_FORM = frozenset({"close", "\u0625\u063a\u0644\u0627\u0642", "\u0627\u063a\u0644\u0627\u0642", "cerrar", "fermer", "sluiten"})  # never "Back": the app has one of its own
KEEP_FORM = frozenset({"keep editing", "continue editing", "go back", "cancel", "no", "don't discard", "don\u2019t discard", "keep"})
MOVE_LEFT = ("the form of the check's own event, open and NOT saved, with another time in it: shut it without saving (it has no "
             "guests: nobody was told anything)")
PLAN = f"""Without --real nothing is touched. With --real, against the Teams that is open, within three minutes:

  pick   bring a browser window that shows Teams to the front and ask events.pick which Teams it takes; the same with
         the Teams app in front. Nothing is made.
  app    start the Teams app when it is not running; show its Calendar view (when that can't be done, nothing is made);
         make one event "{PREFIX} <code>" on the day {DAYS_AHEAD} days ahead at {AT['app']} in it, no attendees; ask the
         check right after (a look only after a make that did not see the event); show today, then that day;
         look the event up on its day; delete it (only when exactly one event has that title); look whether it is
         gone.
  web    the same at {AT['web']} in Teams in a browser, in a tab of its own that it opens with Teams' address
         (--browser). A Teams tab that was open before is not used (--use-open-tab: it is the check's own).
         --via-link: through Teams' link, in one more tab.

It closes, reloads and redirects no tab, and presses nothing in a tab that was in front before the part began. A
sign-in ends the part: nothing is typed.

It never has attendees, never presses Send, never opens an event without the check's own title, and names in
"left_behind" what it could not see gone, a form that Teams' link opened and that was not saved included. Before a
part presses anything it reads its Teams windows, and does not run when an event form or a draft is open there that
it did not make. After a make that did not end saved it writes what the window shows of a form, in kinds
("*_form_facts", reads only). The result is a JSON file (--out), with no text of the calendar or the screen.

  --clean-title "{PREFIX} <code>" --day <yyyy-mm-dd>   makes nothing: looks at that day in the Teams of --only (app,
         or web) and deletes the one event with exactly that title; with none or more than one it changes nothing.
         Off unless given: a run without it touches only the event it made itself. Ask the user before each use.

  --probe   makes nothing and deletes nothing: shows the Calendar view (its Calendar button only, when another view
         shows), reads it as it is and at the stops a look scrolls its day through (the scroll is put back), and
         writes what kinds of controls say "+N more", where they lie, the hour scale, and which known words the
         toolbar's controls are made of. Parts: app, web.
  --probe-new   with --probe --only web: also presses New event once, in a Teams tab the check opened itself in this
         run, writes what showed (kinds and counts), and presses the one button that shuts it (Close, Cancel or
         Discard). Nothing is typed, saved or answered; a form that does not shut is left open and named.
  --calendar-address   with --probe --only web: the check's own tab is opened at the Calendar's address, not at
         Teams' home (no click is sent, and the Calendar button does nothing for a press: a tab that opens on another
         view never shows its calendar otherwise). Writes whether the address alone showed it. Never with a tab that
         was open before, and never in a run that makes an event.
  --from-another-view   with --probe --only app: the Teams app is first handed its own link for a view that is not the
         Calendar (its Calls, then its Files: views that open no conversation), then the Calendar's own link, as
         --calendar-link does. Writes whether each took, after how long, and whether Teams showed a message.
  --calendar-ways   with --probe --only app --from-another-view: instead of the one look, every way to open the
         Calendar view with no click, each tried once and each from the other view (Teams is handed its Calls link
         before each): the Calendar's own link, with the page read 1, 2, 4, 8 and 12 s after it; each own action the
         Calendar button lists (Invoke or its default action, Toggle, Select, Expand), and each that what wraps it at
         its place lists; the other forms of the link that Microsoft documents. Writes for each whether a calendar
         showed and after how long, and what the button is made of. Ends at the first thing Teams opens.
  --keys   with --calendar-ways: the keyboard too, once: the focus put on the Calendar button by UI Automation, and
         Space posted to its window when two readings say the focus is on that very button and nothing is open.
         Never Enter (in a chat's box it sends what is written), never a shortcut (a posted key can carry no Ctrl).
         What can not be ruled out: Teams moving its focus between that reading and the key.
  --calendar-back   with --calendar-ways: when the Calendar view does not show at the end, it is opened once more
         by the first way that worked.
  --guest   with --only app: the event it made itself is opened once more before it is deleted. One made-up address
         ({GUEST}) is typed in its attendees field, what Teams shows for it is written in kinds, it is taken out
         again, and the form is shut WITHOUT saving. No Save and no Send can be pressed in that step (the check refuses
         them), so nobody is told anything. Then the event is deleted as always. A form that does not shut stays open,
         unsaved, and is named: shut it without saving.
  --move    with --only app: in the form of the event it made itself, each way to make the box with the times keep a time is tried and
         written down, with nothing saved; then, by the ways that did, that event is moved to 8 pm by the skill, and then to {MOVE_AT[1][0]} to {MOVE_AT[1][1]} on the next day,
         each looked up on the calendar; then it is deleted as always. Its form is saved for that (at most once for each
         move): it has no guests, so nobody is told anything. A button called Send is never pressed, and no other event
         can be. What the opened day and time controls are made of is written in kinds.
  --probe-event   with --probe: lists the controls of the event page that is open in Teams now (kinds, known words of
         their names, their actions). Open an event's page first. It presses, types, opens and shuts nothing.
  --watch   a part as above, but the first look after Save only reads for {WATCH_S:.0f} s (nothing pressed once the
         event's week shows), and the step's log says each second whether the event was on the page.
"""

# What a skill's summary says, as marks of the check's own: the summary itself is not written (it can quote a form).
MARKS = ("NOT made", "NOT saved", "NOT sent", "Not done", "Not shown", "Not known", "left it as it is", "sign in",
         "found the event there", "read it there a moment ago", "would end the same way", "could not look at the calendar",
         "in the Teams tab that is open", "in a new tab", "shows", "Deleted", "is gone", "Ask the user", "another day",
         "could not read", "reads differently", "screen", "NOT known", "too slowly", "blank form may be open",
         "Nothing was pressed")
DATA_KEYS = ("app", "saved", "opened", "date", "start", "teams", "shown", "deleted", "sent", "ask_user", "instead", "reason",
             "unconfirmed", "browser", "why", "state")
# Of a calendar look's own facts (``calendar_check.Look.facts``): counts, kinds and states, never a name.
LOOK_KEYS = ("step", "reads", "read_s", "items", "out_of_view", "view", "dated", "cut", "form_in_controls", "calendar_button",
             "calendar_tries", "calendar_by", "calendar_role", "calendar_in_view", "calendar_press", "press_via",
             "calendar_ways", "calendar_way", "click_to", "changed_after_press", "nav_like", "nav", "date_names", "typed",
             "moves", "moves_lost", "moves_refused", "moves_way", "out_of_time", "reloads", "more", "folded", "day_view",
             "collapsed", "scrollers", "stops", "click_held", "view_held", "view_back", "view_kept", "put_back",
             "list_left_open", "drifted", "steps_away", "calendar_link", "clicks", "held", "press_held", "box", "question",
             "calendar_lists", "calendar_kin", "calendar_late_wait", "calendar_late_s", "key_held", "keys")
KEEP = ("calendar look:", "calendar view:", "calendar watch:", "after Save", "before Save", "before the form", "the form reads", "teams in the browser",
        "the window's controls", "the form was put right", "not on its day", "its own day once more",
        "teams guests:", "teams move:", "office.calendar_event", "office.calendar_check", "skill office.calendar")
# Names a button for a new event may have: which of them the page has is reported, never a name that is not in this list.
PROBES = ("new", "new event", "new meeting", "new item", "add event", "create", "create event", "meet now",
          "schedule a meeting", "schedule meeting", "+ new", "nuevo", "nuevo evento", "nueva reunión", "nouveau",
          "nouvel événement", "nouvelle réunion", "nieuw", "nieuwe gebeurtenis", "nieuwe vergadering", "جديد", "حدث جديد",
          "اجتماع جديد")
# A button that throws away what a form holds: one of the signs of a form or draft that is open.
DISCARD = frozenset(("discard", "discard changes", "discard draft", "descartar", "descartar cambios", "ignorer",
                     "ignorer les modifications", "annuler les modifications", "negeren", "wijzigingen negeren",
                     "تجاهل", "تجاهل التغييرات"))
_SENDS = re.compile(r"\b(?:send|cancel meeting|cancel event|cancel the meeting|cancellation|forward|reply|invite)\b|"
                    r"إرسال|ارسال|enviar|envoyer|verzenden|versturen", re.I)

# --probe. Of a control's name only these words are ever written, each as it is here; any other word is "?", a number
# "<n>", a weekday "<weekday>". What a name that says "more are not shown" may go on with, what a calendar calls its
# views and the control that switches them, and what the parts of a calendar are called.
WORDS = frozenset("""
more mas autres autre meer اخري المزيد event events evento eventos evenement evenements gebeurtenis gebeurtenissen حدث احداث
meeting meetings reunion reuniones reunions vergadering vergaderingen اجتماع اجتماعات item items elemento elementos
element elements appointment appointments cita citas afspraak afspraken others other otros otras andere
above below earlier later before after up down top bottom arriba abajo antes despues haut bas avant apres boven onder
eerder later اعلي اسفل قبل بعد hidden not shown show shows showing visible view views vista vistas vue vues weergave
weergaven عرض switch change select choose options option menu calendar calendario calendrier agenda kalender التقويم تقويم
day dia jour dag يوم اليوم week semana semaine اسبوع الاسبوع work working laboral travail werkweek العمل month mes mois
maand شهر الشهر today hoy aujourd'hui vandaag list lista liste lijst schedule board split layout display filter filters
filtro filtre current selected is your the this that these those of in on for to a an and all whole full time scale
hours hour grid table row column cell header toolbar region section panel pane group timeline surface main content
navigation picker date range el la los las de del le les du des het een en van op voor naar في من الي على هذا
saved save time days number selected expanded collapsed pressed button dropdown drop selector tab settings customize
print share new now meet multi density compact arrow open close with by
""".split())
# The new Teams' calendar has Day (with a number of days), Work week, Week, Month and Agenda, a "Saved views" menu, a
# time scale and a filter (Microsoft's own help pages, read 24 Dec 2026): a control with one of these words is told.
VIEW_KEYS = frozenset("""view views vista vistas vue vues weergave weergaven عرض switch day days dia jour dag يوم week semana
semaine اسبوع الاسبوع werkweek month mes mois maand شهر agenda today hoy vandaag اليوم show filter filters filtro filtre
layout schedule list lista liste lijst display split board saved scale selector density""".split())
TOOL_ROLES = ("button", "combobox", "menuitem", "tab", "radio", "checkbox", "splitbutton", "list", "toolbar", "group")


def _tokens(name: Any) -> list[str]:
    from voxling.skills import calendar_check as cc

    return [t for t in re.split(r"[^\w+']+", cc._flat(str(name or ""))) if t]


def _spelled(tokens: list[str], limit: int = 8) -> str:
    """A name as the words of ``WORDS`` it is made of; whatever else it has shows as a kind, never as itself."""
    from voxling.skills import calendar_check as cc

    out = []
    for token in tokens[:limit]:
        bare = token.strip("+")
        out.append("<n>" if bare.isdigit() else token if token in WORDS else
                   "<weekday>" if re.fullmatch(cc._WEEKDAY, token) else "?")
    return " ".join(out) + (" ..." if len(tokens) > limit else "")


def name_kind(role: str, name: Any, today: date) -> str:
    """What kind of name a control has: never the name."""
    from types import SimpleNamespace

    from voxling.skills import calendar_check as cc

    text = str(name or "")
    if not text.strip():
        return "unnamed"
    item = SimpleNamespace(role=role, name=text, enabled=True)
    try:
        if cc.is_entry(item):
            return "event"
        if cc.only_dates(item, today):
            return "date"
        if cc._hour_mark(item):
            return "hour"
        if cc._MORE.match(cc._flat(text)):
            return "more"
    except Exception:  # noqa: BLE001 - a name that can't be judged is told by its length alone
        pass
    tokens = _tokens(text)
    if tokens and len(tokens) <= 8 and all(t in WORDS for t in tokens):
        return "words: " + " ".join(tokens)
    return f"{len(tokens)} word(s)" + (", with a date" if cc.dates_of(text, today)[0] else "")


def is_calendar_button(item: Any) -> bool:
    """The app's own Calendar button: the one control a run that only reads may press."""
    from types import SimpleNamespace

    from voxling.skills import calendar_check as cc

    try:
        found = cc.calendar_buttons(SimpleNamespace(items=[item], offscreen=set()))
        return bool(found) and (found[0][1] == "id" or getattr(item, "role", "") in ("button", "tab", "radio"))
    except Exception:  # noqa: BLE001
        return False


def _where(rect: tuple, heads: list[tuple], area: Any) -> str:
    """Where a control lies against the calendar's days (their headings) or, without headings, what scrolls its hours."""
    x, y, w, h = rect
    if w <= 0 or h <= 0:
        return "no place"
    if heads:
        left, top = min(r[0] for r in heads), min(r[1] for r in heads)
        right = max(r[0] + r[2] for r in heads)
        return "above the days" if y + h <= top + 2 else "left of the days" if x + w <= left + 2 else \
            "right of the days" if x >= right - 2 else "in the days"
    if area is not None:
        ax, ay, aw, ah = area.screen_rect
        return "above the hours" if y + h <= ay + 2 else "below the hours" if y >= ay + ah - 2 else \
            "left of the hours" if x + w <= ax + 2 else "right of the hours" if x >= ax + aw - 2 else "in the hours"
    return "not known"


def fold_facts(page: Any, hands: Any, today: date) -> list[dict[str, Any]]:
    """Every name on the page that says events are hidden ("+2 more"), in kinds and counts."""
    from voxling.skills import calendar_check as cc

    hidden = set(getattr(page, "offscreen", ()) or ())
    scale = cc.hour_scale(page)
    area = cc._hours(page)
    heads = sorted((i.screen_rect for i in page.items if i.n not in hidden and i.screen_rect[2] > 0
                    and len(cc.only_dates(i, today)) == 1), key=lambda r: r[0])
    boxes = [i.screen_rect for i in page.items if cc.is_entry(i) and len(cc.clocks_of(i.name)) > 1]
    marks_in_view = [m for _t, m in scale if m.n not in hidden]
    tell = getattr(hands, "parents", None)
    out: list[dict[str, Any]] = []
    for item in page.items:
        flat = cc._flat(item.name)
        hit = cc._MORE.match(flat)
        if hit is None:
            continue
        x, y, w, h = item.screen_rect
        mid_x, mid_y = x + w / 2, y + h / 2
        tokens = _tokens(flat[hit.end():])
        number = re.search(r"\d+", hit.group(0))
        fact: dict[str, Any] = {
            "role": str(item.role), "w": int(w), "h": int(h), "in_view": item.n not in hidden,
            "enabled": bool(getattr(item, "enabled", True)),
            "form": "+N word" if flat.startswith("+") else "N word" if flat[:1].isdigit() else "word N",
            "n": int(number.group(0)) if number else 0, "text": _spelled(_tokens(hit.group(0))),
            "goes_on": _spelled(tokens), "words_after": len(tokens),
            "has_date": bool(cc.dates_of(item.name, today)[0]), "has_clock": bool(cc.clocks_of(item.name)),
            "where": _where(item.screen_rect, heads, area),
            "column": next((n for n, r in enumerate(heads) if r[0] <= mid_x < r[0] + r[2]), -1),
            "in_an_event_box": any(b[0] <= mid_x < b[0] + b[2] and b[1] <= mid_y < b[1] + b[3] for b in boxes),
            "above_hours_proven": bool(cc.above_hours(page, item.screen_rect))}
        if marks_in_view and w > 0:
            first, last = marks_in_view[0].screen_rect, marks_in_view[-1].screen_rect
            fact["against_scale"] = "above its first line in view" if y + h <= first[1] + 2 else \
                "below its last line in view" if y >= last[1] + last[3] - 2 else "among its lines"
        if area is not None and w > 0:
            ax, ay, aw, ah = area.screen_rect
            inside = ax <= mid_x < ax + aw and ay <= mid_y < ay + ah
            fact["in_what_scrolls"] = inside
            if inside:  # at the upper or lower edge of what shows of the hours: a sign of "more above / below"
                fact["edge"] = "top" if mid_y - ay <= 32 else "bottom" if ay + ah - mid_y <= 32 else ""
        if callable(tell):
            try:
                fact["inside_of"] = [f"{role}: {name_kind(role, name, today)}" for role, name in list(tell(item, 5))[:5]]
            except Exception:  # noqa: BLE001 - the app does not tell
                fact["inside_of"] = []
        out.append(fact)
        if len(out) >= 12:
            break
    return out


def day_facts(page: Any, hands: Any, today: date) -> dict[str, Any]:
    """What one reading of the Calendar view has: its events, its hour scale and its "+N more", in kinds and counts."""
    from voxling.skills import calendar_check as cc

    hidden = set(getattr(page, "offscreen", ()) or ())
    facts: dict[str, Any] = {"error": bool(getattr(page, "error", "")), "cut": bool(getattr(page, "cut", False)),
                             "items": len(getattr(page, "items", ()) or ()), "out_of_view": len(hidden)}
    if facts["error"] or not facts["items"]:
        return facts
    entries = [i for i in page.items if cc.is_entry(i)]
    marks = [i for i in page.items if cc._hour_mark(i)]
    scale = cc.hour_scale(page)
    facts["events"] = {"n": len(entries), "in_view": sum(1 for i in entries if i.n not in hidden),
                       "out_of_view": sum(1 for i in entries if i.n in hidden),
                       "with_start_and_end": sum(1 for i in entries if len(cc.clocks_of(i.name)) > 1),
                       "roles": dict(Counter(str(i.role) for i in entries).most_common(4))}
    facts["hours"] = {"lines": len(marks), "in_view": sum(1 for i in marks if i.n not in hidden),
                      "out_of_view": sum(1 for i in marks if i.n in hidden),
                      "roles": dict(Counter(str(i.role) for i in marks).most_common(4)),
                      "scale": len(scale), "first": f"{scale[0][0] // 60:02}:00" if scale else "",
                      "last": f"{scale[-1][0] // 60:02}:00" if scale else "",
                      "midnight_in_view": bool(scale and scale[0][0] == 0 and scale[0][1].n not in hidden)}
    facts["more"] = fold_facts(page, hands, today)
    return facts


def tool_facts(page: Any, today: date) -> list[dict[str, Any]]:
    """The controls whose name has a word a calendar uses for its views ("week", "view", "today"): what kind each is,
    where it lies, and which words of ``WORDS`` its name is made of. A name with any other word in it is not spelled
    out: only how many words it has, and which of ``VIEW_KEYS``."""
    from types import SimpleNamespace

    from voxling.skills import calendar_check as cc

    hidden = set(getattr(page, "offscreen", ()) or ())
    area = cc._hours(page)
    heads = sorted((i.screen_rect for i in page.items if i.n not in hidden and i.screen_rect[2] > 0
                    and len(cc.only_dates(i, today)) == 1), key=lambda r: r[0])
    out: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for item in page.items:
        role = str(item.role)
        if role not in TOOL_ROLES and not (role == "text" and cc.view_control(
                SimpleNamespace(n=0, role="button", name=item.name, enabled=True))):
            continue  # a bare text only when it is the whole name of a view ("Week"): what a button may show inside it
        try:
            if cc.is_entry(item) or cc.only_dates(item, today) or cc._nav(item, today) is not None:
                continue
        except Exception:  # noqa: BLE001
            continue
        tokens = _tokens(item.name)
        keys = [t for t in tokens if t in VIEW_KEYS]
        if not tokens or not keys or len(tokens) > 12:
            continue
        whole = all(t in WORDS for t in tokens) and len(tokens) <= 8
        fact = {"role": role, "name": " ".join(tokens) if whole else "has: " + " ".join(dict.fromkeys(keys)),
                "words": len(tokens), "in_view": item.n not in hidden, "enabled": bool(getattr(item, "enabled", True)),
                "w": int(item.screen_rect[2]), "h": int(item.screen_rect[3]), "where": _where(item.screen_rect, heads, area),
                "taken_as_a_view": bool(cc.view_control(item))}
        key = (fact["role"], fact["name"], fact["where"], fact["in_view"])
        if key not in seen:
            seen.add(key)
            out.append(fact)
        if len(out) >= 40:
            break
    return out


# --probe-new. A button that shuts a form nothing was typed in, by its whole name. Never one that sends or saves.
SHUTS = frozenset(("close", "cancel", "discard", "cerrar", "cancelar", "descartar", "fermer", "annuler", "ignorer",
                   "sluiten", "annuleren", "negeren", "إغلاق", "اغلاق", "إلغاء", "الغاء", "تجاهل"))
NEW_WAIT_S = 6.0  # what New event opened is read for this long, until two readings are the same
SHUT_S = 4.0  # ... and what its Close did
NEW_FORM_LEFT = "a new-event form in the check's own Teams tab (the probe pressed New event once and typed nothing): "


def new_form_facts(hands: Any, hwnd: int, today: date, passes: list[Any], stop: Callable[[], bool]) -> tuple[str, dict[str, Any]]:
    """``--probe-new``: one press of the calendar's own New event button, what showed after it (kinds, roles, counts,
    and whether its fields are in a dialog, a pane or a new page), and one press of the one button that shuts it.
    Nothing is typed, nothing is saved, and no second button is pressed: a form that does not shut, or that asks
    something, is left and named. ``passes``: the controls the check lets through, once each."""
    from voxling.skills import calendar_change as ch
    from voxling.skills import calendar_check as cc
    from voxling.skills import event_form as ef
    from voxling.skills import events

    def keyed(page: Any) -> Counter:
        return Counter((str(i.role), str(i.name)) for i in page.items)

    def tabs() -> list[int] | None:
        front = getattr(getattr(hands, "uia", None), "browser_tab_front", None)
        try:
            return list(front(hwnd)) if callable(front) else None
        except Exception:  # noqa: BLE001 - not known
            return None

    def open_dialogs(page: Any) -> int | None:
        tell = getattr(hands, "dialogs", None)
        told = tell(hwnd, True) if callable(tell) else None
        return None if told is None else len(told)

    def inside(item: Any) -> str:
        """What a field is in, by the roles of what it is inside of: never a name."""
        tell = getattr(getattr(hands, "uia", None), "parents", None)
        try:
            roles = [str(role).casefold() for role, _name in (tell(item, 8) if callable(tell) else [])]
        except Exception:  # noqa: BLE001
            roles = []
        if not roles:
            return "?"
        return next((kind for kind in ("dialog", "alertdialog", "window", "form", "pane", "group") if kind in roles), "page")

    def read_form(page: Any) -> dict[str, int] | None:
        form = ef.read([i for i in page.items], today)
        return None if form is None else {"titles": len(form.titles), "days": len(form.days), "starts": len(form.starts)}

    before = hands.page(hwnd, True)
    facts: dict[str, Any] = {"pressed": False}
    if before.error or not before.items:
        return "failed", {**facts, "why": "the tab could not be read"}
    if cc.view_of(before, today) is None:
        return "skipped", {**facts, "why": "the tab shows no calendar"}
    if cc.form_open(before) or cc.question_open(before) or open_dialogs(before):
        return "skipped", {**facts, "why": "a form, a question or a dialog is open in the tab already"}
    new = ch._pick(before.items, ef.NEW_EVENT)
    facts["new_event_known"] = new is not None
    if new is None:
        return "skipped", {**facts, "why": "the calendar shows no New event button the skill knows"}
    had, address, strip = keyed(before), str(getattr(before, "url", "") or ""), tabs()
    windows = len(ef._browsers())
    facts["before"] = {"items": len(before.items), "tab": strip, "windows": windows}
    passes.append(new)
    began = time.monotonic()
    facts["pressed"] = hands.press(new) is not False
    if not facts["pressed"]:
        return "failed", {**facts, "why": "New event did not take the press"}
    page, last, same, reads = before, -1, 0, 0
    while time.monotonic() - began < NEW_WAIT_S and not stop():
        time.sleep(0.4)
        now = hands.page(hwnd, True)
        reads += 1
        if now.error or not now.items:
            continue
        page = now
        same = same + 1 if len(now.items) == last else 0
        last = len(now.items)
        if same >= 2 and time.monotonic() - began >= 1.2:
            break
    fresh = [i for i in page.items if (str(i.role), str(i.name)) not in had]
    kept = sum((keyed(page) & had).values())
    fields = [i for i in fresh if i.role in ("field", "combobox")]
    buttons = [i for i in fresh if i.role in ("button", "menuitem")]
    shut = [i for i in buttons if cc._flat(i.name) in SHUTS and not _SENDS.search(str(i.name))]
    strip_now, dialogs = tabs(), open_dialogs(page)
    homes = Counter(inside(i) for i in fields[:12])
    moved = str(getattr(page, "url", "") or "") != address
    where = ("new window" if len(ef._browsers()) != windows else "new tab" if strip_now != strip else
             "nothing new" if not fresh else "dialog" if dialogs or any(h in homes for h in ("dialog", "alertdialog", "window"))
             else "new page" if moved or kept * 2 < len(before.items) else "pane")
    facts["after"] = {
        "seconds": round(time.monotonic() - began, 1), "reads": reads, "settled": same >= 2, "items": len(page.items),
        "kept": kept, "new": len(fresh), "new_roles": dict(Counter(str(i.role) for i in fresh).most_common(10)),
        "fields": len(fields), "fields_in": dict(homes), "fields_in_view": sum(1 for i in fields if i.n not in page.offscreen),
        "field_kinds": dict(Counter(name_kind(str(i.role), i.name, today) for i in fields).most_common(8)),
        "buttons": len(buttons), "save_like": sum(1 for i in buttons if events.save_like(i.name)), "shut_like": len(shut),
        "dialogs": dialogs, "windows_named": sum(1 for i in fresh if i.role == "window"), "form_open": bool(cc.form_open(page)),
        "question_open": bool(cc.question_open(page)), "read_as_form": read_form(page), "address_changed": moved,
        "address": ef._kind(getattr(page, "url", "")) or "none", "tab": strip_now, "windows": len(ef._browsers()),
        "calendar_shows": cc.view_of(page, today) is not None, "where": where}
    if where == "nothing new":
        return "ok", {**facts, "shut": "nothing opened"}
    # Shut it: the one button of what opened that is called Close, Cancel or Discard. Nothing was typed, so nothing is
    # lost; a form that asks about it all the same is left with its question, and so is one with no such button or two.
    if where in ("new window", "new tab") or len(shut) != 1 or stop():
        facts["shut"] = "not tried: " + ("it opened in another tab or window" if where in ("new window", "new tab") else
                                         f"{len(shut)} buttons that would shut it")
        return "left_open", {**facts, "left": NEW_FORM_LEFT + "it was left open, since no one button that shuts it was found"}
    passes.append(shut[0])
    took = hands.press(shut[0]) is not False
    end, gone, asks = time.monotonic() + SHUT_S, False, False
    while took and time.monotonic() < end and not stop():
        time.sleep(0.4)
        now = hands.page(hwnd, True)
        if now.error or not now.items:
            continue
        left = [i for i in now.items if i.role in ("field", "combobox") and (str(i.role), str(i.name)) not in had]
        asks = bool(cc.question_open(now)) or bool(open_dialogs(now)) and where != "dialog"
        if not left and not cc.form_open(now) and not asks:
            gone = True
            break
    facts["shut"] = "shut" if gone else "asked something" if asks else "pressed, and it stayed" if took else "its button did not take the press"
    if gone:
        return "ok", facts
    return "left_open", {**facts, "left": NEW_FORM_LEFT + (
        "its button for shutting it was pressed, and it asked something, which was not answered" if asks else
        "its button for shutting it was pressed, and it stayed open")}


def tail_facts(page: Any, today: date, n: int = 10) -> list[dict[str, Any]]:
    """What the page lists last, in view (a page lists what it draws over itself last): for each of the last ``n`` its
    role, how many words its name has, its size, where it is, and what the look takes it for. No name."""
    from voxling.skills import calendar_check as cc

    hidden = set(page.offscreen)
    seen = [i for i in page.items if i.n not in hidden and i.screen_rect[2] > 0 and i.screen_rect[3] > 0]
    heads = [i.screen_rect for i in seen if len(cc.only_dates(i, today)) == 1]
    area = cc._hours(page)
    out = []
    for item in seen[-n:]:
        try:
            kind = ("event" if cc.is_entry(item) else "fold" if cc._MORE.match(cc._flat(item.name)) else
                    "next or previous" if cc._nav(item, today) is not None else "view" if cc.view_control(item) else "")
        except Exception:  # noqa: BLE001
            kind = "?"
        out.append({"role": str(item.role), "words": len(_tokens(item.name)), "w": int(item.screen_rect[2]),
                    "h": int(item.screen_rect[3]), "where": _where(item.screen_rect, heads, area), "taken_as": kind,
                    "enabled": bool(getattr(item, "enabled", True))})
    return out


def probe_facts(hands: Any, hwnd: int, page_only: bool, today: date, stop: Callable[[], bool]) -> dict[str, Any]:
    """The Calendar view as it is found, and at the stops a look scrolls its day through. Reads, and scrolls what
    scrolls the hours the way a look does (it is put back where it was). Nothing is pressed."""
    from voxling.skills import calendar_check as cc

    page = hands.page(hwnd, page_only)
    facts: dict[str, Any] = {"as_found": day_facts(page, hands, today)}
    if page.error or not page.items:
        return facts
    view = cc.view_of(page, today)
    hidden = set(page.offscreen)
    facts["view"] = {"unit": "none" if view is None else (view.unit or "?"), "dated": bool(view is not None and view.first),
                     "shows_today": bool(view is not None and view.covers(today)),
                     "next": view is not None and view.next is not None, "previous": view is not None and view.prev is not None}
    heads = [i for i in page.items if i.n not in hidden and i.screen_rect[2] > 0 and len(cc.only_dates(i, today)) == 1]
    day = today if view is None or view.first is None or view.covers(today) else view.first
    facts["day_headings"] = {"n": len(heads), "roles": dict(Counter(str(i.role) for i in heads).most_common(4)),
                             "in_one_row": len(cc.day_heads(page, day)),
                             "tops": len({i.screen_rect[1] // 8 for i in heads})}
    facts["views_the_skill_takes"] = {unit: len(cc.unit_controls(page, unit)) for unit, _words in cc._UNITS}
    facts["toolbar"] = tool_facts(page, today)
    # What would hold a look, or a click of it (the second review of the click): counts and kinds only.
    tell = getattr(hands, "dialogs", None)
    told = tell(hwnd, page_only) if callable(tell) else None
    facts["dialogs"] = None if told is None else len(told)  # a dialog open in the page: every press is held for one
    facts["windows_named"] = sum(1 for i in page.items if i.role == "window" and i.n not in hidden)
    facts["question_open"] = bool(cc.question_open(page))
    # A message or a list that says nothing of what it is and lies over something of the page: a look that has to press
    # something is held for it. On 25 Dec 2026 the shape alone held, and the real Teams' Calendar view with nothing
    # open was held for every look. ``box`` says WHAT has the shape and why it holds or does not (its size, its parts
    # by role, what it covers, where it is against the days and the toolbar, and whether the rule of that day would
    # have held for it); ``page_ends_with`` is what the page lists last, whatever shape that has. Kinds, sizes and
    # counts only. ``box_open`` true on a calendar with nothing open would hold every look that has to press.
    box = cc.box_found(page, today)
    facts["box_open"] = bool(box.get("held"))
    facts["box"] = box
    facts["page_ends_with"] = tail_facts(page, today)
    if box and not stop():
        # Is it part of the page as it stands? The same shape, in the same place, on a second reading a moment later.
        time.sleep(0.3)
        same = cc.box_found(hands.page(hwnd, page_only), today) == box
        facts["box"] = {**box, "same_on_a_second_reading": same}
    place = getattr(hands, "place", None)
    spots: dict[str, str] = {}
    found = cc.calendar_button(page)
    for what, item in (("calendar", found), ("next", getattr(view, "next", None)), ("previous", getattr(view, "prev", None))):
        if item is None or not callable(place) or stop():
            continue
        x, y, w, h = item.screen_rect
        at = place(item)  # asks the page what is at a point; nothing is moved or pressed
        if at is False:
            continue  # hands that can't tell
        spots[what] = ("nowhere" if at is None else "middle" if tuple(at) == (int(x + w // 2), int(y + h // 2)) else "edge") \
            + ("" if cc.click_place(page, item, today, first_only=False) else ", not a place the skill presses")
    facts["click_place"] = spots
    marks = [i for i in page.items if cc._hour_mark(i)]
    area = cc._hours(page)
    scrollers = []
    for a in list(page.scrollers)[:6]:
        ax, ay, aw, ah = a.screen_rect
        at = hands.scroll(a)
        scrollers.append({"role": str(a.role), "w": int(aw), "h": int(ah), "is_the_hours": a is area,
                          "hour_lines_inside": sum(1 for m in marks if ax <= m.screen_rect[0] < ax + aw
                                                   and ay <= m.screen_rect[1] < ay + ah),
                          "events_inside": sum(1 for i in page.items if cc.is_entry(i) and ax <= i.screen_rect[0] < ax + aw
                                               and ay <= i.screen_rect[1] < ay + ah),
                          "scrolled_to": None if at is None else round(at[0], 1),
                          "shows_percent": None if at is None else round(at[1], 1)})
    facts["scrollers"] = scrollers
    facts["stops"] = []
    start = hands.scroll(area) if area is not None else None
    if start is None or start[1] >= 99.5:
        facts["scrolled"] = "nothing scrolls the hours" if area is None else "what scrolls shows all of it, or does not say"
        return facts
    size, top = start[1], 0.0

    def listed(of: Any) -> Counter:
        return Counter((str(i.role), str(i.name)) for i in getattr(of, "items", ()) or () if cc.is_entry(i))

    found = listed(page)  # kept here only: what is written is how many a stop lists that were not listed before it
    try:
        for _ in range(STOPS):
            if stop():
                break
            want = min(100.0, top / (100.0 - size) * 100.0)
            hands.scroll(area, want)
            now = None
            for _ in range(5):  # a smooth scroll is on its way for a moment: read once it is there
                time.sleep(0.25)
                now = hands.scroll(area)
                if now is None or abs(now[0] - want) <= 5.0:
                    break
            read = hands.page(hwnd, page_only)
            there, now_listed = day_facts(read, hands, today), listed(read)
            # A page that lists an event only once its hours are in view needs the look's scroll; one that lists the
            # same events wherever it is scrolled does not.
            facts["stops"].append({"asked_percent": round(want, 1), "at_percent": None if now is None else round(now[0], 1),
                                   "events_not_listed_before": sum((now_listed - found).values()),
                                   "events_no_longer_listed": sum((found - now_listed).values()), **there})
            if top >= 100.0 - size:
                break
            top = min(100.0 - size, top + size * 0.8)
    finally:
        back = None
        for n in range(8):  # back where the user had it: asked for twice at most, and seen to be there
            if n % 4 == 0:
                hands.scroll(area, start[0])
            time.sleep(0.25)
            back = hands.scroll(area)
            if back is not None and abs(back[0] - start[0]) <= 5.0:
                break
        facts["scrolled"] = "put back" if back is not None and abs(back[0] - start[0]) <= 5.0 else "NOT put back"
    return facts


def view_control(item: Any) -> bool:
    """One of the calendar's own views by its whole name: the button named for the view that shows ("Week"), or Day."""
    from voxling.skills import calendar_check as cc

    try:
        name = cc._flat(str(getattr(item, "name", "") or ""))
        return getattr(item, "role", "") in ("button", "combobox", "menuitem", "tab", "radio") and bool(name) and (
            name in cc._DAY_VIEW or any(re.fullmatch(words, name) for unit, words in cc._UNITS if unit != "day"))
    except Exception:  # noqa: BLE001
        return False


def calendar_control(item: Any, today: date) -> bool:
    """The Calendar button, the calendar's next or previous, or one of its views: the only controls a look presses."""
    from types import SimpleNamespace

    from voxling.skills import calendar_check as cc

    try:
        return bool(cc.calendar_buttons(SimpleNamespace(items=[item], offscreen=set()))) or cc._nav(item, today) is not None \
            or view_control(item)
    except Exception:  # noqa: BLE001 - a control that can't be judged is not one of them
        return False


def kind_of(item: Any, titles: list[str], today: date) -> str:
    """What kind of control a press went to, for the trail of a step: never its name."""
    from voxling.skills import calendar_change as ch
    from voxling.skills import calendar_check as cc
    from voxling.skills import events

    name, role = str(getattr(item, "name", "") or ""), str(getattr(item, "role", "") or "control")
    try:
        if cc.is_entry(item):
            return "own event" if any(cc.title_in(name, t) for t in titles) else "event"
        if view_control(item):
            return "day view" if cc._flat(name) in cc._DAY_VIEW else "views"
        if calendar_control(item, today):
            nav = cc._nav(item, today)
            return "calendar" if nav is None else nav[0]
        if events.save_like(name):
            return "save"
        pick = getattr(ch, "_pick", None)
        for kind in ("delete", "cancel", "edit", "more", "open"):
            words = getattr(ch, "_" + kind.upper(), None)
            if pick is not None and words and pick([item], words) is not None:
                return kind
    except Exception:  # noqa: BLE001 - a control that can't be judged is told by its role alone
        pass
    return role


def allowed_press(item: Any, titles: list[str], is_entry: Callable[[Any], bool]) -> str:
    """"" when the check lets this control be pressed, else why not: one that would send something, or a calendar entry
    that is not the check's own event."""
    name = " ".join(str(getattr(item, "name", "") or "").split())
    if _SENDS.search(name) and not any(t.casefold() in name.casefold() for t in titles):
        return "would send"
    try:
        entry = is_entry(item)
    except Exception:  # noqa: BLE001 - a control that can't be judged is not an entry
        entry = False
    if entry and not any(t.casefold() in name.casefold() for t in titles):
        return "another event"
    return ""


def guest_press(item: Any, check: "Check") -> str:
    """"" when the step that tries a guest (``--guest``) may press this, else why not. Only what the step is made of: the
    check's own event, its Open or Edit, the list's entry for the made-up address, that guest's own Remove, and what shuts
    the form without saving. Never a Save or a Send, whatever the page calls it."""
    from voxling.skills import calendar_change as ch
    from voxling.skills import calendar_check as cc
    from voxling.skills import events
    from voxling.skills import google_calendar as gc
    from voxling.skills import teams_guests as tg

    name = " ".join(str(getattr(item, "name", "") or "").split())
    flat = ch._flat(name)
    if gc.addresses_in(name) == {str(check.guest_open).casefold()}:
        return ""  # its entry in the list, or its own Remove
    if flat in tg._SEND or events.save_like(name) or _SENDS.search(name):
        return GUEST_SAVE
    if flat in ch._OPEN | ch._EDIT | ch._MORE | tg._SHUT | tg._DISCARD:
        return ""
    if cc.is_entry(item) and any(t.casefold() in name.casefold() for t in check.titles()):
        return ""
    return GUEST_PRESS


def check_day(check: "Check") -> date:
    return check.move_open["start"].date() if check.move_open else check.today


def left_press(item: Any, check: "Check") -> str:
    """"" when the first step, for a dialog that was open already, may press this: the button that goes on editing, while the
    question is there and it is not known whose form it is about; and Close and Discard once its title is the check's own."""
    from voxling.skills import calendar_change as ch
    from voxling.skills import teams_guests as tg

    flat, left = ch._flat(str(getattr(item, "name", "") or "")), check.left_form
    if left.get("times") and getattr(item, "role", "") in ("combobox", "button") and ch.field_key(item) == "start date":
        return ""  # what opened the small month over the box with the times shuts it
    if getattr(item, "role", "") != "button":
        return LEFT_PRESS
    return "" if (flat in CLOSE_FORM | tg._DISCARD if left.get("own") else left.get("asks") and flat in KEEP_FORM) else LEFT_PRESS


def move_press(item: Any, check: "Check") -> str:
    """"" when a move (``--move``) may press this, else why not: the check's own event, its Open or Edit, the button with its
    day and times (as they are, or as they are to be), the new day in a small month and what turns that, what shuts the form
    without saving, what a look at the calendar presses, and Save where ``move_save`` lets it (``Guard`` reads the form first)."""
    from voxling.skills import calendar_change as ch
    from voxling.skills import calendar_check as cc
    from voxling.skills import event_form as ef
    from voxling.skills import events
    from voxling.skills import teams_guests as tg

    name, plan = " ".join(str(getattr(item, "name", "") or "").split()), check.move_open
    flat, role = ch._flat(name), str(getattr(item, "role", ""))
    if cc.is_entry(item) and plan["title"].casefold() in name.casefold():
        return ""
    if events.save_like(name) and check.move_save:
        return ""
    if flat in tg._SEND or events.save_like(name) or _SENDS.search(name):
        return MOVE_SAVE
    if flat in ch._OPEN | ch._EDIT | tg._SHUT | tg._DISCARD or calendar_control(item, check.today):
        return ""
    start = plan["start"].date()
    days, times = ef._only_when(name, start)
    if role == "button" and len(times) == 2 and days & {start, plan["old"].date()}:
        return ""
    if role in ("combobox", "button") and ch.field_key(item) in ("start date", "start time", "end time") and not times:
        return ""  # what opens a field's own list, or its small month
    if ch.time_entry(item):  # an entry of that list: the new start, or the new end, and no other
        return "" if ch.time_entry(item) in {f"{m:%H:%M}" for m in (plan["start"], plan["end"]) if m is not None} else MOVE_PRESS
    if role in ch._DAY_ROLES and cc.only_dates(item, start) == [start]:
        return ""
    if ch._month_turn([item], True) is item or ch._month_turn([item], False) is item:
        return ""
    return MOVE_PRESS


def move_text(item: Any, text: str, check: "Check") -> bool:
    """May a move put ``text`` in this field? The new day or the new time, in the form's own field for it."""
    from voxling.skills import calendar_change as ch
    from voxling.skills import calendar_check as cc
    from voxling.skills import event_form as ef

    key, plan = ch.field_key(item), check.move_open
    moment = plan["end"] if key.startswith("end") else plan["start"]
    if moment is None:
        return False  # how long the event is has not been read yet
    if getattr(item, "secure", False) or getattr(item, "role", "") not in ("field", "combobox") or key in ("", "title"):
        return False
    if key.endswith("time"):
        return cc.clocks_of(text) == [f"{moment:%H:%M}"]
    return moment.date() in ef.days_meant(text, moment.date())


def list_facts(entries: list[Any], hands: Any) -> dict[str, Any]:
    """What a list of times is made of: counts, kinds, and the first and last names as patterns."""
    from voxling.skills import calendar_change as ch

    at = [int(t[:2]) * 60 + int(t[3:]) for t in map(ch.time_entry, entries)]
    tell = getattr(hands, "patterns", None)
    return {"entries": len(entries), "roles": dict(Counter(str(i.role) for i in entries)),
            "names": [pattern_of(i.name) for i in [*entries[:2], *entries[-1:]]], "minutes_between": sorted({b - a for a, b in zip(at, at[1:])})[:6],
            "acts": list(tell(entries[0]))[:8] if entries and callable(tell) else []}


def pattern_of(text: Any) -> str:
    """What a field for a day or a time holds, as a pattern: "9/9/9999", "9:99 aa"."""
    return re.sub(r"[^\W\d_]", "a", re.sub(r"\d", "9", " ".join(str(text or "").split())))[:40]


def by_run_code(form: Any, title: str, start: datetime) -> bool:
    """The check's own proof that this is the form of its own event, for one whose day or time can't be read: its title is
    exactly the check's own, with the code this run made up (the caller has seen exactly one event of that title). A form
    that shows another day or another time is never it. The skill has no such proof: a user's event has no code."""
    return (form is not None and bool(OWN_TITLE.fullmatch(title)) and form.title_right(title) is True
            and form.day_right(start.date()) is not False and form.start_right(f"{start:%H:%M}") is not False)


def press_trail(event: Any, titles: list[str], today: date) -> list[dict[str, Any]]:
    """What each press of the skill in the event's card and page led to, in kinds: filled in while ``event`` works, from
    the readings it makes anyway. ``first``: seconds after the press at which each kind of thing first showed."""
    from voxling.skills import calendar_change as ch

    trail: list[dict[str, Any]] = []
    state: dict[str, Any] = {}
    press, read = event.press, event.read

    def pressed(item: Any, what: str) -> Any:
        state.update(at=time.monotonic(), was=Counter((i.role, i.name) for i in (event.page.items if event.page else ())))
        trail.append({"pressed": kind_of(item, titles, today), "for": what, "role": str(item.role), "first": {}})
        return press(item, what)

    def seen() -> Any:
        items = read()
        if trail:
            row, was, fresh = trail[-1], Counter(state["was"]), []
            for i in items:
                if was[(i.role, i.name)] > 0:
                    was[(i.role, i.name)] -= 1
                else:
                    fresh.append(i)
            after = round(time.monotonic() - state["at"], 2)
            for i in fresh:
                key = ch.field_key(i)
                kind = f"{key} ({i.role})" if key else kind_of(i, titles, today) if i.role in ("button", "menuitem", "link") else ""
                if kind and kind != i.role:
                    row["first"].setdefault(kind, after)
            row.update(new=len(fresh), roles=dict(Counter(str(i.role) for i in fresh).most_common(8)), last_read=after)
        return items

    event.press, event.read = pressed, seen
    return trail


def known_name(name: Any, known: frozenset[str], address: str = "") -> str:
    """A control's name in known words: any other word is "?", a number "<n>", an address "<address>", the made-up one "<guest>"."""
    from voxling.core import guest_field

    text = guest_field.ADDRESS.sub(lambda m: " <guest> " if address and m[0].casefold() == address.casefold() else " <address> ",
                                   str(name or ""))
    return " ".join([one for w in text.split() for one in ([w] if w in ("<guest>", "<address>") else [
        "<n>" if t.isdigit() else t if t in known else "?" for t in _tokens(w)])][:12])


def box_facts(event: Any, known: frozenset[str], address: str) -> list[dict[str, Any]]:
    """The group called like the attendees field and all that is in it, unnamed things too, each with the row it is in
    (``up``), whether it says that it takes text, whether it has the focus, and what it lists. [] when there is no such group.
    Reads only."""
    look = getattr(event.hands, "inside", None)
    group = event.group or event._named_group()
    return [] if look is None or group is None else [
        {"up": r["up"], "role": str(r["element"].role), "name": known_name(r["element"].name, known, address), "takes": r["takes"],
         "focusable": r["focusable"], "focused": r["focused"], "kinds": list(r["kinds"])} for r in look(group)[:40]]


def event_page_facts(hands: Any, hwnd: int, page_only: bool, known: frozenset[str], before: Any = (), address: str = "",
                     most: int = 90) -> dict[str, Any]:
    """The controls of an event's page: kind, name in known words (``known``; any other word is "?", an address
    "<address>", the made-up one "<guest>"), in view or not, what part of an event's form it is for the skill (``is``), whether
    its name or what it holds reads as a day or a time, whether a field holds something, and the actions each lists.
    ``before``: the ones that were there already are left out. Reads only."""
    from voxling.core import guest_field
    from voxling.skills import calendar_change as ch
    from voxling.skills import calendar_check as cc

    at = time.monotonic()
    page = hands.page(hwnd, page_only)
    if page.error:
        return {"error": True}
    was, rows = Counter(before), []
    for item in page.items:
        key = (item.role, item.name)
        if was[key] > 0:
            was[key] -= 1
            continue
        rows.append(item)
    # The fields first: a long page is cut, and they are what the form is known by.
    rows.sort(key=lambda i: i.role not in ("field", "combobox"))
    tell, value, out = getattr(hands, "patterns", None), getattr(hands, "value", None), []
    for item in rows[:most]:
        row: dict[str, Any] = {"role": str(item.role), "name": known_name(item.name, known, address), "in_view": item.n not in page.offscreen,
                               "enabled": bool(item.enabled)}
        held = ""
        if item.role in ("field", "combobox") and not getattr(item, "secure", False) and value is not None:
            held = str(value(item) or "")
            row["holds"] = bool(guest_field.typed_in(SimpleNamespace(name=item.name, value=held)))
        if ch.field_key(item):
            row["is"] = ch.field_key(item)
        for text, key in ((str(item.name or ""), "name_reads"), (held, "holds_reads")):
            kinds = [k for k, got in (("day", cc.dates_of(text, date.today())[0]), ("time", cc.clocks_of(text))) if got]
            if kinds:
                row[key] = kinds
        if tell is not None and item.role != "text":
            row["acts"] = list(tell(item))[:8]
        out.append(row)
    return {"items": len(page.items), "new": len(rows), "cut": bool(getattr(page, "cut", False)),
            "seconds": round(time.monotonic() - at, 2), "controls": out}


def page_words() -> frozenset[str]:
    """The words of names an event's page may have that are written as they are: captions Voxling itself knows, in its five
    languages, and what a calendar's controls are called (``WORDS``). None of them is a person's name or an event's."""
    from voxling.core import guest_field
    from voxling.skills import calendar_change as ch
    from voxling.skills import teams_guests as tg

    sets = [getattr(ch, n) for n in dir(ch) if isinstance(getattr(ch, n), frozenset)]
    names = [*guest_field.NAMES, *guest_field.HEADINGS, *tg._SEND, *tg._SHUT, *tg._DISCARD, *(w for one in sets for w in one if isinstance(w, str))]
    extra = """title details description notes location room channel reminder remind category busy free tentative private
    repeat repeats recurring recurrence occurs every daily weekly monthly yearly online required optional attendee attendees
    participant participants people person organizer organiser response responses request allow forward forwarding hide
    register registration lobby bypass record options suggested times timezone scheduling assistant tracking chat join copy
    link invitation invite invited accept decline accepted declined follow propose attach attachment file files format bold
    italic underline paragraph text editor search suggestions suggestion result results available unknown outside external
    discard keep editing continue unsaved changes leave lose want your are you sure cancel yes no not
    organization guest guests email address name enter type duration minutes start end starts ends"""
    return frozenset(t for n in [*names, *extra.split()] for t in _tokens(n)) | WORDS


class Tap(logging.Handler):
    """The calendar skills' own log lines (they carry counts, kinds, states and times only)."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.lines: list[tuple[float, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if record.name.startswith("voxling.skills"):
                text = record.getMessage()
                if text.startswith(KEEP):
                    self.lines.append((time.monotonic(), self.own(text)))
        except Exception:  # noqa: BLE001 - a log line never stops the check
            pass


    @staticmethod
    def own(text: str) -> str:
        """The line without what a form that was open before reads (its day and time are the user's, not the check's)."""
        if text.startswith("before the form"):
            return re.sub(r"\s*\[[^\]]*\]", "", text)
        if text.startswith("the form reads") and text.rstrip().endswith("(open before)"):
            return "the form reads: (open before) what it reads is not written"
        return text


def draft_signs(page: Any, fields: list[Any], today: date) -> list[str]:
    """Signs that a window shows an event form or a draft, whether or not the skills could read it: kinds only. Wider
    than what the skills go by, on purpose: one sign too many only means that the check does not run."""
    from voxling.skills import calendar_check as cc
    from voxling.skills import event_form as ef

    items = [*(getattr(page, "items", ()) or ()), *fields]
    signs: list[str] = []
    try:
        if cc.form_open(page):
            signs.append("the page shows an event form")
        if ef.read(fields, today) is not None:
            signs.append("a form's title or start time field can be read")
        if any(i.role in ("field", "combobox") and cc._FORM_TITLE.search(str(i.name or "")) for i in items):
            signs.append("a field named like a title or a subject")
        if any(i.role == "button" and " ".join(str(i.name or "").casefold().split()) in DISCARD for i in items):
            signs.append("a button that discards")
    except Exception:  # noqa: BLE001 - a window that can't be judged counts as one with something open
        signs.append("the window could not be judged")
    return signs


def sign_in_signs(page: Any, fields: list[Any], today: date, web: bool) -> list[str]:
    """Signs that a window asks for a sign-in (kinds only). A window that shows anything of Teams' own, its Calendar
    button or a calendar, is signed in whatever else it says."""
    from voxling.skills import calendar_check as cc
    from voxling.skills import event_form as ef

    signs: list[str] = []
    if web and ef._kind(getattr(page, "url", "")) == "sign_in":
        signs.append("the address of a sign-in page")
    items = [*(getattr(page, "items", ()) or ()), *fields]
    if getattr(page, "error", "") or not items:
        return signs
    try:
        if cc.calendar_buttons(page) or cc.view_of(page, today) is not None:
            return signs
    except Exception:  # noqa: BLE001
        pass
    if any(getattr(i, "secure", False) for i in items):
        signs.append("a password field")
    if any(" ".join(str(getattr(i, "name", "") or "").casefold().split()) in SIGN_IN for i in items):
        signs.append("a control named like signing in")
    return signs


class Guard:
    """The skills' hands (``calendar_change.HANDS``, ``calendar_check.READER``) with the check in front of them. Reading
    goes through and is timed. What acts (a press, a fill, leaving a field, a scroll, bringing a window forward) goes
    through only while the step it was started in is open, so a thread that outlives its step can change nothing; a
    press only on a control the check allows; a fill only while the check's own event is being made."""

    def __init__(self, check: "Check", inner: Any) -> None:
        self._check, self._inner = check, inner
        self._window: dict[int, int] = {}  # the window each control was read from, by the control's id
        self._read: list[Any] = []  # the readings themselves, so that those ids stay theirs
        self._kin: set[int] = set()  # what wraps the Calendar button, and what it wraps: by id, as the guard gave them

    def _from(self, hwnd: Any, things: Any) -> None:
        try:
            self._read.append(things)
            for item in things:
                self._window[id(item)] = int(hwnd)
        except Exception:  # noqa: BLE001 - a reading that can't be walked: its controls count as of no known window
            pass

    def _old_tab(self, item: Any) -> bool:
        """The control is in a browser window whose tab in front is the one that was there when the part began: a tab
        of the user's, in which the check does nothing."""
        from voxling.skills import events

        check = self._check
        hwnd = self._window.get(id(item))
        if hwnd is None or hwnd not in check.tabs_before:
            return False
        try:
            now = next((str(getattr(w, "title", "") or "") for w in events.browsers.WINDOWS() if w.hwnd == hwnd), None)
        except Exception:  # noqa: BLE001 - not known: then nothing is done there
            now = check.tabs_before[hwnd]
        if now is None or now != check.tabs_before[hwnd]:
            return False
        check.refused[OLD_TAB] += 1
        return True

    def __getattr__(self, name: str) -> Any:  # ``uia``, ``close`` and whatever else the skills ask of their hands
        return getattr(self._inner, name)

    def _late(self) -> bool:
        if STEP.get() and STEP.get() == self._check.step_open:
            return False
        self._check.refused[AFTER] += 1
        return True

    def _timed(self, name: str, call: Callable[[], Any]) -> Any:
        check, at, out = self._check, time.perf_counter(), None
        try:
            out = call()
            return out
        finally:
            used = check.spent.setdefault(name, [0, 0.0])
            used[0], used[1] = used[0] + 1, round(used[1] + time.perf_counter() - at, 2)
            if name == "fields":
                stats = getattr(getattr(self._inner, "uia", None), "last_stats", None) or {}
                if stats.get("partial") or stats.get("error"):
                    check.spent.setdefault("fields_in_part", [0, 0.0])[0] += 1
            elif name == "page" and out is not None:
                if getattr(out, "error", ""):
                    check.spent.setdefault("page_errors", [0, 0.0])[0] += 1
                elif getattr(out, "cut", False):
                    check.spent.setdefault("pages_cut", [0, 0.0])[0] += 1
            elif name == "press":
                kind = "press_ok" if out is True else "press_raised" if out is None else "press_refused"
                check.spent.setdefault(kind, [0, 0.0])[0] += 1
            elif name == "click":
                check.spent.setdefault("click_sent" if out else "click_not_sent", [0, 0.0])[0] += 1

    def _trail(self, way: str, item: Any, at: float, out: Any) -> None:
        """One line of the step's trail: when a press was made (seconds into the step), how long it took, what kind of
        control it went to and how it ended. Where a step's seconds go shows between these lines."""
        check = self._check
        if len(check.trail) < 60:
            how = "ok" if out is True else "raised" if out is None else "refused" if way == "press" else "not sent"
            check.trail.append([round(at - check.step_began, 2), round(time.perf_counter() - at, 2), way,
                                kind_of(item, check.titles(), check.today), how])

    def page(self, hwnd: Any = 0, *a: Any, **k: Any) -> Any:
        out = self._timed("page", lambda: self._inner.page(hwnd, *a, **k))
        self._from(hwnd, [*(getattr(out, "items", ()) or ()), *(getattr(out, "scrollers", ()) or ())])
        return out

    def fields(self, hwnd: Any = 0, *a: Any, **k: Any) -> Any:
        out = self._timed("fields", lambda: self._inner.fields(hwnd, *a, **k))
        self._from(hwnd, out)
        return out

    def value(self, item: Any) -> Any:
        if getattr(item, "secure", False):
            return None  # nothing of a password field is ever read
        return self._timed("value", lambda: self._inner.value(item))

    def press(self, item: Any) -> Any:
        return self._press(item, "press")

    def expand(self, item: Any) -> Any:
        """A control's own "open" (UI Automation's ExpandCollapse): a press by another of the control's own actions,
        and let through for what a press is let through for, no more."""
        return self._press(item, "expand")

    def toggle(self, item: Any) -> Any:
        """A control's own Toggle: a press by another of its own actions, let through for what a press is."""
        return self._press(item, "toggle")

    def select(self, item: Any) -> Any:
        """A control's own Select: likewise."""
        return self._press(item, "select")

    def kin(self, item: Any) -> list[Any]:
        """What wraps the app's own Calendar button at its place, and what it wraps there (reads only). Of no other
        control: what comes back may be pressed as that button may."""
        tell = getattr(self._inner, "kin", None)
        if not callable(tell):
            return []
        if not is_calendar_button(item):
            self._check.refused[NOT_THE_BUTTON] += 1
            return []
        out = list(self._timed("kin", lambda: tell(item)) or [])
        self._read.append(out)
        hwnd = self._window.get(id(item))
        for one in out:
            self._kin.add(id(one))
            if hwnd is not None:
                self._window[id(one)] = hwnd
        return out

    def patterns(self, item: Any) -> list[str]:
        """Which of its own actions a control lists (reads only)."""
        tell = getattr(self._inner, "patterns", None)
        return list(self._timed("patterns", lambda: tell(item)) or []) if callable(tell) else []

    def key_names(self, item: Any) -> dict[str, str]:
        """The keys a control says it takes (reads only)."""
        tell = getattr(self._inner, "key_names", None)
        return dict(self._timed("key_names", lambda: tell(item)) or {}) if callable(tell) else {}

    def focused(self, item: Any) -> Any:
        """Is the keyboard focus on this very control (reads only)?"""
        tell = getattr(self._inner, "focused", None)
        return self._timed("focused", lambda: tell(item)) if callable(tell) else None

    def _keyboard(self, item: Any) -> bool:
        """The keyboard is for the probe's one trial of it (``--keys``), for the app's own Calendar button, in the
        step that is open, and never in a tab that was open before."""
        check = self._check
        if self._late() or self._old_tab(item):
            return False
        if not (check.keys and check.keys_open):
            check.refused[NO_KEYS] += 1
            return False
        if not is_calendar_button(item):
            check.refused[NOT_THE_BUTTON] += 1
            return False
        return True

    def focus(self, item: Any) -> Any:
        """The keyboard focus put on the Calendar button by UI Automation: no click, no key."""
        act = getattr(self._inner, "focus", None)
        if not callable(act) or not self._keyboard(item):
            return False
        self._check.acts["focus"] = self._check.acts.get("focus", 0) + 1
        return self._timed("focus", lambda: act(item))

    def key(self, item: Any, key: str = "space") -> Any:
        """Space, to the window of the Calendar button that has the focus. No other key."""
        act = getattr(self._inner, "key", None)
        if not callable(act) or not self._keyboard(item):
            return False
        if key != "space":
            self._check.refused[NO_KEYS] += 1
            return False
        out = bool(self._timed("key", lambda: act(item, key)))
        self._check.acts["key" if out else "key_not_sent"] = self._check.acts.get("key" if out else "key_not_sent", 0) + 1
        return out

    def _ends(self, item: Any, way: str) -> bool:
        """Enter or Tab in a field of the box with the day and the times, while it holds what this move puts there."""
        check, held = self._check, SimpleNamespace(name=item.name, role=item.role, secure=getattr(item, "secure", False))
        if self._late() or self._old_tab(item) or not check.move_open or not move_text(held, str(self.value(item) or item.value or ""), check):
            check.refused[MOVE_TEXT] += 1
            return False
        check.acts[way] = check.acts.get(way, 0) + 1
        return bool(self._timed(f"{way}_in", lambda: getattr(self._inner, f"{way}_in")(item)))

    def tab_in(self, item: Any) -> bool:
        return self._ends(item, "tab")

    def escape_in(self, item: Any) -> bool:
        """Escape in a field for the day or a time (the box that hides an event's form): in a move, or for the form that an
        earlier run left. Never anywhere else."""
        from voxling.skills import calendar_change as ch

        check = self._check
        from voxling.skills import calendar_check as cc

        # ... or on a day of the small month that stands over that box
        its = ch.field_key(item) in ("start date", "start time", "end date", "end time") if getattr(item, "role", "") in ("field", "combobox") \
            else getattr(item, "role", "") in ch._DAY_ROLES and len(cc.only_dates(item, check_day(self._check))) == 1
        if self._late() or self._old_tab(item) or not its or not (check.move_open or check.left_form.get("times")):
            check.refused[LEFT_KEYS] += 1
            return False
        check.acts["escape"] = check.acts.get("escape", 0) + 1
        return bool(self._timed("escape_in", lambda: self._inner.escape_in(item)))

    def _reads_moved(self) -> bool:
        """The form that is open, read by the check itself before Save is let through: its own title, and the new start."""
        from voxling.skills import event_form as ef

        plan = self._check.move_open
        form = ef.read(ef._controls(self._inner, plan["hwnd"])[0], plan["start"].date())
        return form is not None and form.judge(plan["title"], plan["start"])[0] is True

    def _attendees(self, item: Any) -> bool:
        """The attendees field of the check's own event, in the step that tries a guest, and in no tab of the user's."""
        from voxling.core import guest_field

        check = self._check
        if self._late() or self._old_tab(item):
            return False
        name = guest_field.flat(getattr(item, "name", ""))
        known = name in guest_field.NAMES or any(name.startswith(n + " ") for n in guest_field.NAMES if " " in n)
        return bool(check.guest_open) and known and getattr(item, "role", "") in ("field", "combobox")

    def write_in(self, item: Any, text: str, over: bool) -> bool:
        """The made-up address typed key by key in the attendees field (``--guest``); no other text, in no other field.
        "" over what is there: that very field emptied again, once the address was typed in it (nobody else is in the check's
        own event)."""
        if self._check.move_open:
            if self._late() or self._old_tab(item) or not over or not move_text(item, text, self._check):
                self._check.refused[MOVE_TEXT] += 1
                return False
            self._check.acts["keys"] = self._check.acts.get("keys", 0) + 1
            return bool(self._timed("write_in", lambda: self._inner.write_in(item, text, over)))
        typed = self._check.acts.get("keys", 0) or self._check.acts.get("fill", 0)
        if not self._attendees(item) or text != self._check.guest_open and not (text == "" and over and typed):
            self._check.refused[GUEST_KEYS] += 1
            return False
        self._check.acts["keys"] = self._check.acts.get("keys", 0) + 1
        return bool(self._timed("write_in", lambda: self._inner.write_in(item, text, over)))

    def enter_in(self, item: Any) -> bool:
        """Enter in the attendees field that holds the made-up address and nothing else (``--guest``)."""
        from voxling.core import guest_field

        if self._check.move_open:
            return self._ends(item, "enter")
        text = getattr(item, "value", None)
        if text is None:
            text = self.value(item) if hasattr(self._inner, "value") else ""
        held = guest_field.typed_in(SimpleNamespace(name=getattr(item, "name", ""), value=text))
        if not self._attendees(item) or held.casefold() != str(self._check.guest_open).casefold():
            self._check.refused[GUEST_KEYS] += 1
            return False
        self._check.acts["enter"] = self._check.acts.get("enter", 0) + 1
        return bool(self._timed("enter_in", lambda: self._inner.enter_in(item)))

    def enter(self, *_a: Any, **_k: Any) -> bool:
        """A key to a whole window: never."""
        self._check.refused[GUEST_KEYS] += 1
        return False

    write = enter

    def _throws_away(self, item: Any) -> bool:
        """The OK of Teams' question about unsaved changes, read by the check itself right now: over the form of this run's own event
        in a move, or over one whose title was read to be the check's own. An OK of anything else is never pressed. The question is known by its words and
        its one OK in that window, not by the OK's place: it still moves when it has just opened (the sixth real run, 26 Dec 2026). It is
        given a moment to be there. ``ok_refused`` says what was missing."""
        from voxling.skills import calendar_change as ch
        from voxling.skills import teams_guests as tg

        check, left = self._check, self._check.left_form
        hwnd = left.get("hwnd") if left.get("own") else check.move_open.get("hwnd") if check.move_open and not left else None
        if not hwnd or getattr(item, "role", "") != "button" or ch._flat(str(getattr(item, "name", "") or "")) not in tg.OK:
            return False
        tell, page_only, end = getattr(self._inner, "dialogs", None), left.get("page_only", False), time.monotonic() + QUESTION_S
        if self._window.get(id(item)) != int(hwnd) or not callable(tell):
            check.ok_refused = "it was not read in that window"
            return False
        while True:
            question = tg.discard_question(self._inner.page(hwnd, page_only).items)
            if question is not None and question[0].name == item.name and tell(hwnd, page_only):
                return True
            check.ok_refused = "no such question is there" if question is None else "the window tells of no dialog"
            if time.monotonic() >= end:
                return False
            time.sleep(0.1)

    def _press(self, item: Any, how: str) -> Any:
        from voxling.skills import calendar_check as cc
        from voxling.skills import events

        check = self._check
        if self._late() or self._old_tab(item):
            return False
        why = left_press(item, check) if check.left_form else guest_press(item, check) if check.guest_open else move_press(item, check) if check.move_open else \
            allowed_press(item, check.titles(), cc.is_entry)
        if why and self._throws_away(item):
            why = ""
        if not why and check.move_open and events.save_like(getattr(item, "name", "")):
            check.move_save = False  # once
            why = "" if self._reads_moved() else MOVE_SAVE
        if not why and check.probe and not is_calendar_button(item) and id(item) not in self._kin:
            why = PROBE_ONLY
            if any(item is one for one in check.probe_pass) and not events.save_like(getattr(item, "name", "")):
                check.probe_pass[:] = [one for one in check.probe_pass if one is not item]  # once
                why = ""
        if why:
            check.refused[why] += 1
            return False
        act = getattr(self._inner, how, None)
        if not callable(act):
            return False  # hands that do not know this action: nothing was done, and nothing is counted
        check.acts["press"] = check.acts.get("press", 0) + 1  # counted before it is made: one that raises was made too
        if how != "press":  # by another of the control's own actions: "press_by_open", "press_by_toggle", "press_by_select"
            key = "press_by_" + ("open" if how == "expand" else how)
            check.acts[key] = check.acts.get(key, 0) + 1
        if events.save_like(getattr(item, "name", "")):
            check.acts["save"] = check.acts.get("save", 0) + 1
        at, out = time.perf_counter(), False
        try:
            out = self._timed("press", lambda: act(item))
            return out
        finally:
            self._trail("press", item, at, out)

    def click(self, hwnd: Any, item: Any) -> Any:
        """A click sent to the window at a control's place: the check lets none through, whatever asks for one and
        whatever it is for (the skills send none either: ``calendar_check.SENT_CLICKS``). Counted in ``refused``."""
        check = self._check
        if NO_CLICKS_AT_ALL:
            check.refused[NO_CLICK] += 1
            return False
        if self._late() or self._old_tab(item):
            return False
        if not calendar_control(item, check.today):
            check.refused[NOT_CALENDAR] += 1
            return False
        if check.probe and not is_calendar_button(item):
            check.refused[PROBE_ONLY] += 1
            return False
        at, out = time.perf_counter(), False
        try:
            out = self._timed("click", lambda: self._inner.click(hwnd, item))
            return out
        finally:
            # A click that was held back sent the pointer there at most, and no button: counted by why (a kind).
            key = "click" if out else "click_held:" + (str(getattr(self._inner, "last_why", "") or "?"))
            check.acts[key] = check.acts.get(key, 0) + 1
            self._trail("click", item, at, True if out else False)

    @property
    def last_to(self) -> str:
        return str(getattr(self._inner, "last_to", "") or "")

    @property
    def last_why(self) -> str:
        return str(getattr(self._inner, "last_why", "") or "")

    @property
    def last_via(self) -> str:
        return str(getattr(self._inner, "last_via", "") or "")

    def place(self, item: Any) -> Any:
        """Where in a control a click would go, as the page itself answers; None when it says the control is on top
        nowhere, False where the hands can't tell (asks what is at a point: reads only, the pointer is not moved)."""
        tell = getattr(self._inner, "place", None)
        return self._timed("place", lambda: tell(item)) if callable(tell) else False

    def dialogs(self, hwnd: Any, page_only: bool = False) -> Any:
        """Where a dialog is open in the window; None where the hands can't tell (reads only, and no name)."""
        tell = getattr(self._inner, "dialogs", None)
        return self._timed("dialogs", lambda: tell(hwnd, page_only)) if callable(tell) else None

    def fill(self, item: Any, text: str) -> Any:
        from voxling.skills import calendar_change as ch

        check = self._check
        if self._late() or self._old_tab(item):
            return None
        if check.guest_open:
            if not self._attendees(item) or text not in (check.guest_open, ""):
                check.refused[NOT_FORM] += 1  # the step that tries a guest types that one address, in that one field
                return None
            check.acts["fill"] = check.acts.get("fill", 0) + 1
            return self._timed("fill", lambda: self._inner.fill(item, text))
        if check.move_open:
            if not move_text(item, text, check):
                check.refused[MOVE_TEXT] += 1
                return None
            check.acts["fill"] = check.acts.get("fill", 0) + 1
            return self._timed("fill", lambda: self._inner.fill(item, text))
        if not check.may_fill or check.probe:
            check.refused[PROBE_ONLY if check.probe else "a fill outside making the event"] += 1
            return None
        if getattr(item, "secure", False) or not ch.field_key(item):
            check.refused[NOT_FORM] += 1  # only an event form's title, day and times are ever typed into
            return None
        check.acts["fill"] = check.acts.get("fill", 0) + 1
        return self._timed("fill", lambda: self._inner.fill(item, text))

    def parents(self, item: Any, limit: int = 6) -> Any:
        """What a control is inside of, where the hands tell (reads only)."""
        tell = getattr(self._inner, "parents", None)
        return self._timed("parents", lambda: list(tell(item, limit))) if callable(tell) else []

    def leave(self, *a: Any, **k: Any) -> Any:
        if self._late() or self._check.probe or any(self._old_tab(x) for x in a[-1:]):
            return None
        return self._timed("leave", lambda: self._inner.leave(*a, **k))

    def show(self, *a: Any, **k: Any) -> Any:
        if self._late() or any(self._old_tab(x) for x in a[:1]):
            return False
        return self._timed("show", lambda: self._inner.show(*a, **k))

    def front(self, *a: Any, **k: Any) -> Any:
        return False if self._late() else self._timed("front", lambda: self._inner.front(*a, **k))

    def scroll(self, area: Any, percent: float | None = None) -> Any:
        if percent is not None and (self._late() or self._old_tab(area)):  # without a place to go to it only asks
            return None
        return self._timed("scroll", lambda: self._inner.scroll(area, percent))


class Check:
    """One run: its clock, its steps, its events, and the result as it stands."""

    def __init__(self, out: Path, parts: tuple[str, ...], browser: str = "", today: date | None = None, *,
                 use_open_tab: bool = False, via_link: bool = False, no_start: bool = False,
                 clean: dict[str, str] | None = None, probe: bool = False, watch: bool = False,
                 calendar_link: bool = False, probe_new: bool = False, from_another_view: bool = False,
                 calendar_address: bool = False, calendar_ways: bool = False, keys: bool = False,
                 calendar_back: bool = False, guest: bool = False, probe_event: bool = False, move: bool = False, shut_left: bool = False,
                 hour: str = "", calendar_first: bool = True, start_ways: bool = False,
                 as_asked: bool = False) -> None:
        if as_asked and (tuple(parts) != ("app",) or not hour or not calendar_first or start_ways or no_start):
            raise ValueError("as_asked: with an hour, in the Teams app only, and not with start_ways or no_start")
        self.as_asked = as_asked
        if start_ways and (tuple(parts) != ("app",) or not hour or not calendar_first):
            raise ValueError("start_ways: with an hour, in the Teams app only")
        self.start_ways = start_ways
        self.budget_s, self.hard_s = (WAYS_BUDGET_S, WAYS_HARD_S) if start_ways or as_asked else (BUDGET_S, HARD_S)
        if hour and (tuple(parts) != ("app",) or probe or clean is not None or guest or move or watch
                     or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", hour)):
            raise ValueError("hour: hh:mm, in the Teams app only, in a run that makes its own event and does nothing else with it")
        if not calendar_first and not hour:
            raise ValueError("calendar_first: only a run with an hour leaves it out")
        if shut_left and (tuple(parts) != ("app",) or probe or clean is not None):
            raise ValueError("shut_left: in the Teams app only, in a run that makes its own event")
        if move and (tuple(parts) != ("app",) or probe or watch or guest or clean is not None):
            raise ValueError("move: in the Teams app only, in a run that makes its own event, and without a guest")
        if guest and (tuple(parts) != ("app",) or probe or watch or clean is not None):
            raise ValueError("guest: in the Teams app only, in a run that makes its own event")
        if probe_event and not (probe and len(parts) == 1 and not (probe_new or from_another_view or calendar_address)):
            raise ValueError("probe_event: with probe, one of app and web, and nothing else")
        if probe_new and not (probe and tuple(parts) == ("web",)):
            raise ValueError("probe_new: with probe, and in the browser only")
        if from_another_view and not (probe and tuple(parts) == ("app",)):
            raise ValueError("from_another_view: with probe, and in the Teams app only")
        if calendar_address and not (probe and tuple(parts) == ("web",) and not use_open_tab):
            raise ValueError("calendar_address: with probe, in the browser only, and in a tab the check opens itself")
        if calendar_ways and not from_another_view:
            raise ValueError("calendar_ways: with from_another_view")
        if (keys or calendar_back) and not calendar_ways:
            raise ValueError("keys, calendar_back: with calendar_ways")
        if clean is not None and (not OWN_TITLE.fullmatch(str(clean.get("title") or ""))
                                  or len([p for p in parts if p in ("app", "web")]) != 1):
            raise ValueError("clean: a title of the check's own, and one of app and web")
        if probe and (clean is not None or watch):
            raise ValueError("probe: it only reads, so it goes with neither clean nor watch")
        if watch and clean is not None:
            raise ValueError("watch: for a run that makes its own event")
        self.clean = clean  # {"title", "day", "at"}: delete that one event of an earlier run, and make nothing
        self.probe = probe  # read the Calendar view and write what is there: nothing is made, nothing pressed but its button
        self.watch = watch  # the first look after Save only reads, for ``WATCH_S``
        # a run that only reads may hand Teams the Calendar's own link as well
        self.calendar_link = calendar_link or from_another_view
        self.from_another_view = from_another_view  # ... after a link for a view that is not the Calendar (``OTHER_VIEWS``)
        # ... and, in a browser, open its own tab at the Calendar's address instead of Teams' home (``calendar_address``):
        # no click is sent, and the real Teams' Calendar button does nothing for a press, so a tab that opens on
        # another view never shows its calendar otherwise. Never a tab that was open before, and never a run that makes.
        self.calendar_address = calendar_address
        self.calendar_ways = calendar_ways  # ... and then every way to open the Calendar view, each once (``ways``)
        self.keys = keys  # ... the keyboard among them: the focus put on the Calendar button, and Space
        self.calendar_back = calendar_back  # ... and at the end the Calendar view once more, by the way that worked
        self.ways_open = False  # only while that step is at it
        self.keys_open = False  # only while its one trial of the keyboard is at it
        self.form_links: Counter = Counter()  # the other forms of the Calendar's link that were handed, by form
        self.away_open = False  # only while the step that hands those links is at it
        self.view_links: set[str] = set()  # those handed in this run: each once at most
        self.guest = guest  # a made-up guest is tried in the form of the check's own event, which is never saved with it
        self.guest_open = ""  # that address, only while its step is at it: the check then lets only that step's acts through
        self.hour, self.calendar_first = hour, calendar_first
        self.shut_left = shut_left  # the box with the times of a form that an earlier run left open is shut too
        self.left_form: dict[str, Any] = {}  # the step for a dialog that was open already is on (``left_press``)
        self.move = move  # the check's own event is moved twice before it is deleted
        self.move_open: dict[str, Any] = {}  # the move that is on: then only what it is made of is let through (``move_press``)
        self.time_ways: tuple[str, ...] = ()  # the ways that kept a time in this run (``app_time_ways``)
        self.ok_refused = ""  # why the OK of a question was not let through last
        self.day_ways: tuple[str, ...] = ()  # ... and a day
        self.before_form: set | None = None  # the window before the check's own event was opened to be moved (``app_shut``)
        self.no_box = False  # ... and there was no box that needs one
        self.move_save = False  # its one Save may be pressed now: the skill read the form as asked and saw nobody else in it
        self.probe_event = probe_event  # read the event page that is open, and do nothing else
        self.probe_new = probe_new  # ... and press New event once in a tab it opened itself, and shut what opens
        self.probe_pass: list[Any] = []  # the controls ``--probe-new`` may press, once each: New event, and what shuts its form
        self.tab_now: Callable[[], Any] | None = None  # in a browser: which tab is in front, written after every step
        self.out, self.parts, self.browser = out, parts, browser
        self.use_open_tab, self.via_link, self.no_start = use_open_tab, via_link, no_start
        self.tabs_before: dict[int, str] = {}  # browser windows in which nothing is done while they show this title; never written
        self.opened = 0  # tabs the check opened, with Teams' own address
        self.began = time.monotonic()
        self.today = today or date.today()
        self.day = date.fromisoformat(clean["day"]) if clean else self.today + timedelta(days=1 if as_asked else DAYS_AHEAD)
        self.tap = Tap()
        self.spent: dict[str, list] = {}  # what the skills' hands did in the step: [how often, seconds]
        self.acts: dict[str, int] = {}  # what went through to the app in the step: press, save (a press on Save), fill
        self.trail: list[list[Any]] = []  # the step's presses: [seconds in, seconds it took, way, kind of control, how it ended]
        self.step_began = time.perf_counter()
        self.steps_begun = 0
        self.step_open = 0  # the step whose threads may act; 0: none
        self.refused: Counter = Counter()  # presses the check itself refused
        self.asked: list[dict[str, Any]] = []  # the skills' questions, and the check's answers
        self.may_delete = ""  # the one title a yes is given for, while its deletion runs
        self.may_fill = False  # a field is only ever filled in while the check's own event is being made
        self.events: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()
        self.result: dict[str, Any] = {
            "check": "teams_calendar", "version": 28, "real": True, "commit": "", "parts": list(parts),
            "started": datetime.now().isoformat(timespec="seconds"), "day": self.day.isoformat(), "seconds": 0.0,
            "stopped": "", "windows": {}, "steps": [], "asked": self.asked, "refused": {}, "left_behind": [], "verdict": {}}
        if probe:
            self.result["probe"] = True
        if probe_new:
            self.result["probe_new"] = True
        if guest:
            self.result["guest"] = True
        if move:
            self.result["move"] = True
        if watch:
            self.result["watch"] = {"seconds": WATCH_S}

    # -- the clock

    def left(self) -> float:
        return self.budget_s - (time.monotonic() - self.began)

    # -- text that may be written

    def titles(self) -> list[str]:
        return [e["title"] for e in self.events.values()]

    def scrub(self, text: Any, limit: int = 300) -> str:
        out = " ".join(str(text).split())
        for n, title in enumerate(self.titles(), 1):
            out = re.sub(re.escape(title), f"<event {n}>", out, flags=re.I)
        return out[:limit]

    def told(self, out: dict[str, Any]) -> dict[str, Any]:
        """What a skill answered, as facts: never its summary."""
        data = out.get("data") if isinstance(out.get("data"), dict) else {}
        facts: dict[str, Any] = {"ok": bool(out.get("ok")), "verified": out.get("verified")}
        for key in ("status", "risk"):
            if out.get(key):
                facts[key] = self.scrub(out[key], 40)
        for key in DATA_KEYS:
            value = data.get(key)
            if isinstance(value, (bool, int, float)) or value is None:
                if key in data:
                    facts[key] = value
            elif isinstance(value, str):
                facts[key] = bool(value) if key == "unconfirmed" else self.scrub(value, 160)  # that one is a note for the model
        if out.get("error"):
            facts["error"] = self.scrub(out["error"], 160)
        summary = str(out.get("summary") or "").casefold()
        facts["marks"] = [m for m in MARKS if m.casefold() in summary]
        return facts

    # -- the result

    def left_behind(self) -> list[dict[str, str]]:
        return [{"title": e["title"], "day": e["day"], "at": e["at"], "where": e["where"], "what": e["status"]}
                for e in self.events.values() if e["status"] not in ("not made", "gone", "not there")]

    def write(self, stopped: str = "") -> None:
        with self.lock:
            self.result["seconds"] = round(time.monotonic() - self.began, 1)
            self.result["stopped"] = stopped or self.result["stopped"]
            self.result["refused"] = dict(self.refused)
            self.result["left_behind"] = self.left_behind()
            text = json.dumps(self.result, ensure_ascii=False, indent=1, default=str)
        try:
            self.out.parent.mkdir(parents=True, exist_ok=True)
            part = self.out.with_suffix(self.out.suffix + ".part")
            part.write_text(text, encoding="utf-8")
            os.replace(part, self.out)
        except OSError:
            pass

    def may_open(self, url: str) -> bool:
        """Only Teams' own address and its "new meeting" link are ever opened, and only while a step is open."""
        from voxling.skills import events

        home = events.TEAMS_WEB.split("#")[0]
        return bool(STEP.get()) and STEP.get() == self.step_open and (
            url == home or url.startswith(events.TEAMS_WEB) or (self.calendar_address and url == calendar_address()))

    # -- one step

    @contextlib.contextmanager
    def open_step(self) -> Any:
        """While this is open, what was started inside it may act. Afterwards nothing of it can: its presses and fills
        are refused (``Guard``), however long its thread goes on."""
        self.steps_begun += 1
        token = STEP.set(self.steps_begun)
        self.step_open = self.steps_begun
        self.spent.clear()
        self.acts = {}
        self.trail = []
        self.step_began = time.perf_counter()
        try:
            yield
        finally:
            self.step_open = 0
            STEP.reset(token)

    async def step(self, name: str, limit: float, work: Callable[[], Any], *, keep: float = 0.0,
                   whole: bool = False) -> dict[str, Any]:
        """Run one step and note its state, its seconds, its facts and the skills' log lines. ``keep``: seconds that must
        stay for deleting what was made; a step that would use them is not started. ``whole``: nor is one that would not
        have all of its time (making an event is never cut short for lack of time)."""
        entry: dict[str, Any] = {"step": name, "state": "skipped", "seconds": 0.0, "facts": {}}
        with self.lock:
            self.result["steps"].append(entry)
        most = min(limit, self.left() - keep)
        if most < (limit if whole else min(limit, 5.0)):
            entry["facts"] = {"why": "no time left for it in this run"}
            return entry
        mark, started = len(self.tap.lines), time.monotonic()
        with self.open_step():
            try:
                state, facts = await asyncio.wait_for(work(), most)
            except asyncio.TimeoutError:
                state, facts = "stopped", {"why": f"took longer than {most:.1f} s", "said": False}
            except Exception as exc:  # noqa: BLE001 - told in the result; the next step still runs
                state, facts = "failed", {"why": f"the check itself raised {type(exc).__name__}", "said": False}
        # The step is over: from here on its threads can press and fill in nothing.
        entry.update(state=state, seconds=round(time.monotonic() - started, 2), facts=facts)
        if self.tab_now is not None:
            # In a browser: the place of the tab in front in the window's own strip, and how many tabs it has. A look
            # reads the tab in front; the first real run could not say which one that had been.
            try:
                entry["tab"] = await asyncio.wait_for(asyncio.to_thread(self.tab_now), 5.0)
            except Exception:  # noqa: BLE001 - not known
                entry["tab"] = None
        if self.spent:
            entry["hands"] = {k: list(v) for k, v in self.spent.items()}
        if self.acts:
            entry["acts"] = dict(self.acts)
        if self.trail:
            entry["presses"] = [list(row) for row in self.trail]
        lines = [(at, text) for at, text in self.tap.lines[mark:]]
        entry["looks"] = sum(text.startswith("calendar look:") for _at, text in lines)
        entry["log"] = [f"{at - started:6.1f} s  {self.scrub(text, 700)}" for at, text in lines]  # a look's line is that long
        self.write()
        return entry

    async def confirm(self, request: dict[str, Any]) -> bool:
        """The skill asks for a yes: only for deleting the check's own event, and only the plain question."""
        from voxling.skills import calendar_change as ch
        from voxling.skills import events

        title, detail = str(request.get("title") or ""), str(request.get("detail") or "")
        plain = " ".join(detail.split()) == " ".join(str(ch.OFF_CALENDAR).split())
        yes = bool(self.may_delete) and request.get("skill") == events.NAME and request.get("kind") == "delete" \
            and f'"{self.may_delete}"' in title and plain
        self.asked.append({"kind": self.scrub(request.get("kind") or "", 20), "plain": plain, "own_event": bool(
            self.may_delete) and self.may_delete in title, "answered": "yes" if yes else "no"})
        return yes


def calendar_forms() -> tuple[tuple[str, str], ...]:
    """The other forms of the Calendar's own link that ``--calendar-ways`` tries, each once, after the one the look
    hands (``calendar_check.CALENDAR_LINK``, "msteams:/l/entity/<the Calendar app's id>/calendar"). Only what
    Microsoft's documentation of Teams deep links gives: the entity link, of which it says that one without the last
    part "still goes to the tab", in the two forms it names for the app itself ("msteams:/l/..." and
    "msteams://teams.microsoft.com/l/..."). The documentation has no "l/calendar" link, and none that is said to open
    the Calendar view, so none is made up here; and never its "l/app/<id>" form, which opens an app's install dialog."""
    from voxling.skills import calendar_check as cc

    base = cc.CALENDAR_LINK
    path = base.split(":", 1)[1]
    host = "msteams://teams.microsoft.com" + path
    return (("entity, no last part", base.rsplit("/", 1)[0]), ("host", host), ("host, no last part", host.rsplit("/", 1)[0]))


def acts_of(patterns: Any) -> list[str]:
    """The look's ways for a control that lists these actions of UI Automation: "press" for Invoke or the default
    action, and one for each of Toggle, SelectionItem and ExpandCollapse."""
    listed = [str(name) for name in (patterns or ())]
    out = ["press"] if "Invoke" in listed or "LegacyIAccessible" in listed else []
    return out + [way for way, name in _PATTERN_WAYS if name in listed]


def bar_place(page: Any, button: Any) -> dict[str, int]:
    """Where the Calendar button stands in the app's bar: its place among the buttons of its own column and size, from
    the top, and how many there are. Teams' own shortcut for an app is Ctrl and that number; it is written, never sent
    (a key that is posted to a window can carry no Ctrl: the window reads Ctrl from the keyboard itself)."""
    try:
        x, y, w, h = button.screen_rect
        column = sorted((i.screen_rect[1] for i in page.items if i.role == button.role and i.n not in page.offscreen
                         and abs(i.screen_rect[0] - x) <= 6 and abs(i.screen_rect[2] - w) <= 8
                         and abs(i.screen_rect[3] - h) <= 8))
        return {"bar_place": column.index(y) + 1, "bar_count": len(column)} if y in column else {}
    except Exception:  # noqa: BLE001
        return {}


def calendar_address() -> str:
    """Teams' Calendar as an address of its page in a browser: its own link (the one the app is handed) behind the
    page's "#", as the link of a new event's form is, which the real Teams in Chrome took on 25 Dec 2026. Whether it
    takes this one is not known: the probe says."""
    from voxling.skills import calendar_check as cc
    from voxling.skills import events

    return events.TEAMS_WEB.split("#")[0] + "#" + cc.CALENDAR_LINK.split(":", 1)[1]


def _guard_and_time(check: Check) -> Callable[[], None]:
    """Put the check between the skills and their hands, whichever they are (the real ones, or a test's): presses and
    fills it does not allow are refused, and what the hands do is counted and timed. Returns the undo."""
    from voxling.skills import calendar_change as ch
    from voxling.skills import calendar_check as cc

    from voxling.skills import events, teams_guests, web

    reader, hands, launch, opener = cc.READER, ch.HANDS, events.browsers.LAUNCH, web.OPENER
    cc.READER = lambda: Guard(check, reader())
    ch.HANDS = lambda: Guard(check, hands())
    guest_hands = teams_guests.HANDS
    teams_guests.HANDS = lambda: Guard(check, guest_hands())

    def no_form(uri: Any) -> bool:
        """A run that only reads opens no form, by a link either."""
        if check.probe and "/l/meeting/new" in str(uri):
            check.refused[PROBE_ONLY] += 1
            return True
        return False

    def calendar_link(uri: Any) -> bool | None:
        """The Calendar's own link, which the look hands the Teams app before it presses anything (it opens a view,
        and makes nothing): True when the check lets it through, False when it refuses it, None for another link.
        A run that only reads hands it only when it was asked to (``--calendar-link``)."""
        if not cc.CALENDAR_LINK or str(uri) != cc.CALENDAR_LINK:
            return None
        if not STEP.get() or (check.probe and not check.calendar_link):
            check.refused[PROBE_ONLY if check.probe and STEP.get() else AFTER] += 1
            return False
        check.acts["calendar_link"] = check.acts.get("calendar_link", 0) + 1
        return True

    FORMS = frozenset(uri for _name, uri in calendar_forms())

    def other_view(uri: Any) -> bool | None:
        """A link for a view that is not the Calendar (``OTHER_VIEWS``): True when the check lets it through, False when
        it refuses it, None for another link. Only a probe that was asked to (``--from-another-view``), only in its
        own step, and each link once."""
        uri = str(uri)
        if uri in FORMS:
            # Another form of the Calendar's own link: only in the step of ``--calendar-ways``, each once, and once
            # more for putting the Calendar view back at that step's end.
            if not (check.ways_open and STEP.get() and STEP.get() == check.step_open) or check.form_links[uri] >= 2:
                check.refused[OTHER_VIEW] += 1
                return False
            check.form_links[uri] += 1
            check.acts["calendar_form_link"] = check.acts.get("calendar_form_link", 0) + 1
            return True
        if uri not in VIEW_LINKS:
            # Of Teams' own links the skills hand three: the bare one that starts it, a new event's form and the
            # Calendar. Any other (a chat, a call, a channel, another app's view) is never let through.
            known = uri == "msteams:" or "/l/meeting/new" in uri or uri == cc.CALENDAR_LINK
            if uri.startswith("msteams:") and not known:
                check.refused[OTHER_VIEW] += 1
                return False
            return None
        again = check.ways_open and check.acts.get("view_link", 0) < VIEW_LINKS_MOST  # once before each way it tries
        if not (check.from_another_view and check.away_open and STEP.get() and STEP.get() == check.step_open) \
                or (uri in check.view_links and not again):
            check.refused[OTHER_VIEW] += 1
            return False
        check.view_links.add(uri)
        check.acts["view_link"] = check.acts.get("view_link", 0) + 1
        return True

    def guarded_launch(browser: Any, url: str) -> tuple[bool, str]:
        if no_form(url):
            return False, "refused by the check"
        if str(url) in VIEW_LINKS or str(url) in FORMS:  # never in a browser
            check.refused[OTHER_VIEW] += 1
            return False, "refused by the check"
        if not check.may_open(url):
            check.refused[NOT_TEAMS if STEP.get() == check.step_open and STEP.get() else AFTER] += 1
            return False, "refused by the check"
        check.opened += 1
        if "/l/meeting/new" in str(url):
            check.acts["form_link"] = check.acts.get("form_link", 0) + 1
        return launch(browser, url)

    def guarded_opener(uri: str) -> tuple[bool, str]:
        if no_form(uri):
            return False, "refused by the check"
        if str(uri) in VIEW_LINKS or str(uri) in FORMS:  # only ever handed to the new Teams itself (``guarded_in_teams``)
            check.refused[OTHER_VIEW] += 1
            return False, "refused by the check"
        if other_view(uri) is False:
            return False, "refused by the check"
        if str(uri).startswith("msteams:") and STEP.get() and STEP.get() == check.step_open:
            return opener(uri)  # the Teams app's own link
        if not check.may_open(uri):
            check.refused[NOT_TEAMS if STEP.get() == check.step_open and STEP.get() else AFTER] += 1
            return False, "refused by the check"
        check.opened += 1
        return opener(uri)

    in_teams = events.OPEN_IN_TEAMS

    def guarded_in_teams(uri: str, progid: str) -> tuple[bool, str]:
        if no_form(uri):
            return False, "refused by the check"
        ours = other_view(uri)
        if ours is None:
            ours = calendar_link(uri)
        if ours is not None:
            return in_teams(uri, progid) if ours else (False, "refused by the check")
        if not (STEP.get() and STEP.get() == check.step_open):
            check.refused[AFTER] += 1
            return False, "refused by the check"
        if "/l/meeting/new" in str(uri):
            said = parse_qs(urlsplit(str(uri).replace("msteams:", "https://teams.microsoft.com", 1)).query)
            check.result.setdefault("links", []).append([(said.get(key) or [""])[0][:32] for key in ("startTime", "endTime")])
            check.acts["form_link"] = check.acts.get("form_link", 0) + 1  # the app opens a form for it, with nothing pressed
        return in_teams(uri, progid)

    events.browsers.LAUNCH, web.OPENER, events.OPEN_IN_TEAMS = guarded_launch, guarded_opener, guarded_in_teams

    def back() -> None:
        cc.READER, ch.HANDS, events.browsers.LAUNCH, web.OPENER = reader, hands, launch, opener
        events.OPEN_IN_TEAMS, teams_guests.HANDS = in_teams, guest_hands

    return back


def census(page: Any, today: date, web: bool) -> dict[str, Any]:
    """Counts and kinds of what a Teams window shows. No names, except which of ``PROBES`` the page has."""
    from voxling.skills import calendar_change as ch
    from voxling.skills import calendar_check as cc
    from voxling.skills import event_form as ef

    items = list(getattr(page, "items", ()) or ())
    hidden = set(getattr(page, "offscreen", ()) or ())
    facts: dict[str, Any] = {"error": bool(getattr(page, "error", "")), "cut": bool(getattr(page, "cut", False)),
                             "items": len(items), "out_of_view": len(hidden)}
    if facts["error"] or not items:
        return facts
    view = cc.view_of(page, today)
    facts["view"] = "none" if view is None else (view.unit or "calendar")
    facts["dated"] = bool(view is not None and view.first is not None)
    facts["entries"] = sum(1 for i in items if cc.is_entry(i))
    facts["roles"] = dict(Counter(str(i.role) for i in items).most_common(12))
    facts.update(cc.page_kinds(page, today))
    facts["calendar_buttons"] = [
        {"by": by, "role": str(i.role), "in_view": i.n not in hidden, "acts": sorted(str(a) for a in i.actions),
         "w": int(i.screen_rect[2]), "h": int(i.screen_rect[3]), "has_id": bool(i.automation_id)}
        for i, by in cc.calendar_buttons(page)[:4]]
    if web:
        facts["address"] = ef._kind(getattr(page, "url", "")) or "none"  # teams | sign_in | other | none: never the address
        new = ch._pick(items, ef.NEW_EVENT)
        facts["new_event_known"] = new is not None
        if new is not None:
            facts["new_event"] = {"role": str(new.role), "in_view": new.n not in hidden, "acts": sorted(str(a) for a in new.actions)}
        flat = {(" ".join(str(i.name or "").casefold().split()), str(i.role)) for i in items
                if i.role in ("button", "menuitem", "link", "tab", "splitbutton") and i.n not in hidden}
        facts["probes"] = sorted({f"{name} ({role})" for name, role in flat if name in PROBES})
    return facts


def form_census(hands: Any, hwnd: int, page_only: bool, today: date) -> dict[str, Any]:
    """What a window shows of an event form, both ways the skill reads it: counts, kinds and seconds. Never a name, a
    title or what a field holds. Reads only."""
    from voxling.skills import calendar_change as ch
    from voxling.skills import calendar_check as cc
    from voxling.skills import event_form as ef
    from voxling.skills import events

    def form_kinds(form: Any) -> Any:
        if form is None:
            return None
        return {"titles": len(form.titles), "title_filled": bool(form.title), "day_controls": len(form.days),
                "day_readings": [len(d) for d in form.days][:4], "starts": len(form.starts), "ends": len(form.ends),
                "shown_as": form.kind or "none"}

    def like(items: list[Any], hidden: Any, words: Any) -> list[dict[str, Any]]:
        out = []
        for i in items:
            name = events.plain_name(getattr(i, "name", ""))
            raw = " ".join(str(getattr(i, "name", "") or "").casefold().split())
            if i.role in ("field", "combobox") or not any(w in name.split() or name == w for w in words):
                continue
            out.append({"role": str(i.role), "enabled": bool(getattr(i, "enabled", True)), "in_view": i.n not in hidden,
                        "name": "exact" if raw in words else "with a shortcut" if name in words else f"{len(name.split())} words"})
        return out[:8]

    facts: dict[str, Any] = {}
    at = time.monotonic()
    snap = ef._fields(hands, hwnd)
    whole = ef._whole(hands)
    facts["controls"] = {"n": len(snap), "whole": whole, "seconds": round(time.monotonic() - at, 2),
                         "roles": dict(Counter(str(i.role) for i in snap).most_common(8)),
                         "form": form_kinds(ef.read(snap, today)), "save_like": like(snap, (), events.SAVE_NAMES)}
    at = time.monotonic()
    page = hands.page(hwnd, page_only)
    items, hidden = list(getattr(page, "items", ()) or ()), set(getattr(page, "offscreen", ()) or ())
    on_page: dict[str, Any] = {"error": bool(getattr(page, "error", "")), "cut": bool(getattr(page, "cut", False)),
                               "items": len(items), "out_of_view": len(hidden), "seconds": round(time.monotonic() - at, 2)}
    facts["page"] = on_page
    if not on_page["error"] and items:
        view = cc.view_of(page, today)
        keyed: dict[str, dict[str, int]] = {}
        loose = 0
        for i in items:
            if i.role not in ("field", "combobox"):
                continue
            key = ch.field_key(i)
            if not key:
                loose += i.n not in hidden
                continue
            spot = keyed.setdefault(key, {"n": 0, "in_view": 0})
            spot["n"] += 1
            spot["in_view"] += i.n not in hidden
        sends = ("send", "ارسال", "إرسال", "enviar", "envoyer", "verzenden")
        on_page.update(roles=dict(Counter(str(i.role) for i in items).most_common(12)), form_open=cc.form_open(page),
                       view="none" if view is None else (view.unit or "calendar"), **cc.page_kinds(page, today),
                       fields=keyed, fields_not_known=loose, save_like=like(items, hidden, events.SAVE_NAMES),
                       send_like=like(items, hidden, sends),
                       discard_like=sum(1 for i in items if " ".join(str(i.name or "").casefold().split()) in DISCARD))
        if page_only:
            on_page["address"] = ef._kind(getattr(page, "url", "")) or "none"
    at = time.monotonic()
    paged = ef._from_page(hands, hwnd, page_only)
    facts["from_page"] = None if paged is None else {"whole": paged[1], "seconds": round(time.monotonic() - at, 2),
                                                     "form": form_kinds(ef.read(paged[0], today))}
    best = paged[0] if (paged is not None and not whole) else snap
    button, seen = ef._save_control(hands, hwnd, best, ef.Place(hwnd) if page_only else ef.APP)
    facts["save_control"] = {"found": button is not None, "role": str(getattr(button, "role", "")), "seen": seen.strip(", ")[:200]}
    return facts


async def run(check: Check) -> dict[str, Any]:
    """The whole check. The skills' seams (``calendar_change.HANDS`` and the like) are the real ones unless a test
    replaced them."""
    from voxling.core.config import Settings
    from voxling.skills import calendar_change as ch
    from voxling.skills import calendar_check as cc
    from voxling.skills import event_form as ef
    from voxling.skills import events
    from voxling.skills.base import load_all
    from voxling.skills.runner import DraftTracker, SkillRunner

    load_all()
    logger = logging.getLogger("voxling")
    level = logger.level
    logger.addHandler(check.tap)
    logger.setLevel(logging.INFO)
    back = _guard_and_time(check)
    kept = cc.KEEP_S
    waits = cc.FRESH_TURN, cc.FRESH_S, ef.LOOK_S, events.TOTAL_S
    if check.watch:
        # The first look after Save goes to the event's week and then only reads, for WATCH_S: no turn away and back.
        # "calendar watch:" in the step's log says when the event was on the page. The job has that much more time, so
        # that the looks after it (another day, its own day once more) are made as in any other run.
        cc.FRESH_TURN, cc.FRESH_S, ef.LOOK_S, events.TOTAL_S = False, 2 * WATCH_S, WATCH_S + 2.5, events.TOTAL_S + WATCH_S
    runner, shower = SkillRunner(Settings()), SkillRunner(Settings())  # the second one knows of no event that was made

    async def call(with_: Any, name: str, words: str, args: dict[str, Any]) -> dict[str, Any]:
        changes = args.get("action") == "change" and bool(check.move_open) and args["title"] == check.move_open["title"] \
            and set(args) == {"title", "when", "action", "app", "new_when"}
        if "attendees" in args or not (changes or args.get("action") in (None, "make", "delete")):
            raise RuntimeError("not a call of this check")  # never attendees; a change only of its own event's time (--move)
        with_.drafts = DraftTracker(words)
        return await with_.call(name, args, mode="background", confirm=check.confirm)

    def app_windows() -> list[Any]:
        return [w for w in events.new_teams_windows() if cc._allowed(w)]

    def web_windows() -> list[Any]:
        return [w for w in cc._windows("teams_web") if cc._allowed(w)]

    def app_window() -> Any:
        return next(iter(app_windows()), None)

    def web_window() -> Any:
        return next(iter(web_windows()), None)

    def to_front(window: Any) -> bool:
        reader = cc.READER()
        try:
            reader.front(window.hwnd)
        except Exception:  # noqa: BLE001
            pass
        finally:
            try:
                reader.close()
            except Exception:  # noqa: BLE001
                pass
        end = time.monotonic() + 2.0
        while True:
            try:
                now = events.FRONT()
            except Exception:  # noqa: BLE001
                now = None
            if now is not None and getattr(now, "hwnd", None) == window.hwnd:
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(0.2)

    def front_kind() -> str:
        try:
            return events._front_calendar(events.FRONT())[0] or "another window"
        except Exception:  # noqa: BLE001
            return "not known"

    # ------------------------------------------------------------------ which Teams

    async def pick(place: str, find: Callable[[], Any], cases: list[tuple[str, str, str, str]]) -> None:
        async def work() -> tuple[str, dict[str, Any]]:
            window = await asyncio.to_thread(find)
            if window is None:
                return "skipped", {"why": "no window of Teams " + ("in a browser" if place == "web" else "(the app)") + " is open"}
            fronted = await asyncio.to_thread(to_front, window)
            facts: dict[str, Any] = {"fronted": fronted, "in_front": await asyncio.to_thread(front_kind), "picked": {},
                                     "expected": {}}
            right = True
            for label, asked, words, want in cases:
                got = (await asyncio.to_thread(events.pick, asked, words))[0]
                facts["picked"][label], facts["expected"][label] = got, want
                right = right and got == want
            if not fronted:
                return "skipped", {**facts, "why": "the window could not be brought to the front"}
            return ("ok" if right else "failed"), facts

        await check.step(f"pick_{place}_in_front", LIMITS["pick"], work)

    # ------------------------------------------------------------------ one event, made and deleted again

    async def part(place: str) -> None:
        app = "teams" if place == "app" else "teams_web"
        said = "in the Teams app" if place == "app" else "in the browser"
        find = app_window if place == "app" else web_window
        every = app_windows if place == "app" else web_windows
        page_only = place == "web"
        clean = check.clean
        title = clean["title"] if clean else f"{PREFIX} {secrets.token_hex(3).upper()}"
        ev = {"title": title, "day": check.day.isoformat(), "at": check.hour or AT[place], "where": app, "status": "not made"}
        if clean:  # an event an earlier run left: named until it is seen gone, or seen not to be on that day
            ev.update(day=clean["day"], at=clean.get("at") or "", status="an event that may be on the calendar")
            check.result["clean"] = {"title": title, "day": ev["day"], "state": "not looked at"}
        check.events[place] = ev
        more: dict[str, Any] = {"browser": check.browser} if check.browser and place == "web" else {}
        if check.via_link and place == "web":
            more["details"] = PREFIX  # an event with a description goes through Teams' link, not the tab's New event
        check.tabs_before = {} if place == "app" else {
            w.hwnd: str(getattr(w, "title", "") or "") for w in ef._browsers()
            if not (check.use_open_tab and events._front_calendar(w)[0] == "teams_web")}

        def tab_now() -> dict[str, Any] | None:
            window = find()
            if window is None:
                return None
            hands = ch.HANDS()
            try:
                front = getattr(getattr(hands, "uia", None), "browser_tab_front", None)
                if not callable(front):
                    return None
                at, count = front(window.hwnd)
                return {"front": at, "count": count}
            finally:
                hands.close()

        check.tab_now = tab_now if place == "web" else None

        def when() -> str:
            return f"{ev['day']} {ev['at']}".strip()

        def read_once(window: Any) -> Any:
            reader = cc.READER()
            try:
                return reader.page(window.hwnd, page_only)
            finally:
                reader.close()

        def shows_teams(page: Any) -> bool:
            return not page.error and len(page.items) >= 3 and (
                bool(cc.calendar_buttons(page)) or cc.view_of(page, check.today) is not None)

        def wait_for(began: float, facts: dict[str, Any], candidates: Callable[[], list[Any]]) -> tuple[str, dict[str, Any]]:
            """Until a window of this Teams can be read as Teams, or as a sign-in page. Reads only."""
            while time.monotonic() - began < START_S:
                for window in candidates()[:3]:
                    facts.setdefault("window_s", round(time.monotonic() - began, 1))
                    page = read_once(window)
                    signs = sign_in_signs(page, [], check.today, place == "web")
                    if signs:
                        return "sign_in", {**facts, "signs": signs, "why": "Teams asks for a sign-in: nothing was typed or pressed"}
                    if shows_teams(page) and (place == "app" or ef._kind(getattr(page, "url", "")) in ("teams", "")):
                        facts.update(ready_s=round(time.monotonic() - began, 1), items=len(page.items))
                        # It shows, and is still loading: the first real run made its event 10 s after the app started,
                        # and every reading of the window was cut off. Reads only, until two in a row show the same.
                        shape, settle = cc._shape(page), time.monotonic()
                        while time.monotonic() - settle < SETTLE_S and time.monotonic() - began < START_S:
                            time.sleep(1.5)
                            at = time.monotonic()
                            page = read_once(window)
                            facts["page_s"] = round(time.monotonic() - at, 2)
                            now = cc._shape(page)
                            if not page.error and page.items and not cc._changed(shape, now):
                                facts["settled"] = True
                                break
                            shape = now
                        facts.update(settled_s=round(time.monotonic() - settle, 1), items_settled=len(page.items))
                        return "ok", facts
                time.sleep(1.0)
            return "failed", {**facts, "why": "Teams did not show a window that could be read as Teams in time"}

        async def start() -> tuple[str, dict[str, Any]]:
            """The Teams of this part, started when it is not there: the app itself, or Teams' address in a tab of the
            check's own. Nothing is made, pressed or typed here."""
            def app_start() -> tuple[str, dict[str, Any]]:
                if app_windows():
                    return "ok", {"was_running": True, "started": False}
                if check.no_start:
                    return "skipped", {"why": "the Teams app is not running, and --no-start was given"}
                route, _which, apps = events._teams_app()
                facts: dict[str, Any] = {"was_running": False, "started": True, "route": route or "none"}
                if not route:
                    return "failed", {**facts, "started": False, "why": "no Teams app that the skill can open"}
                began = time.monotonic()
                if route == "new":
                    ok, _detail = events.OPEN_IN_TEAMS("msteams:", apps.new_progid)
                else:
                    try:
                        events._open_uri("msteams:")
                        ok = True
                    except Exception:  # noqa: BLE001
                        ok = False
                if not ok:
                    return "failed", {**facts, "started": False, "why": "Windows did not start Teams"}
                return wait_for(began, facts, app_windows)

            def web_start() -> tuple[str, dict[str, Any]]:
                if web_windows():
                    if not check.use_open_tab:
                        return "blocked", {"was_open": True, "why": "a Teams tab was open in front before the run, and the "
                                           "check only works in a tab it opened itself (--use-open-tab: that tab is its own)"}
                    return "ok", {"was_open": True, "opened": False}
                if check.no_start:
                    return "skipped", {"why": "no Teams tab is in front in a browser, and --no-start was given"}
                found = events.browsers.installed()
                running = {str(getattr(w, "app", "")).lower() for w in ef._browsers()}
                wanted = check.browser or next((b.key for b in found if b.key in running), "") or events.browsers.default_key()
                browser = next((b for b in found if b.key == wanted), None)
                facts: dict[str, Any] = {"was_open": False, "opened": True, "browser_running": wanted in running,
                                         "address": "calendar" if check.calendar_address else "home"}
                if browser is None:
                    return "failed", {**facts, "opened": False, "why": "the browser to open Teams in is not installed (--browser)"}
                more["browser"] = browser.key  # Teams' link, should the skill use it, goes to the same browser
                began = time.monotonic()
                ok, _detail = events.browsers.LAUNCH(
                    browser, calendar_address() if check.calendar_address else events.TEAMS_WEB.split("#")[0])
                if not ok:
                    return "failed", {**facts, "opened": False, "why": "the browser did not open Teams' address"}

                def fresh() -> list[Any]:  # a window that is new, or whose tab in front is another one now
                    return [w for w in ef._browsers() if check.tabs_before.get(w.hwnd) != str(getattr(w, "title", "") or "")]

                return wait_for(began, facts, fresh)

            return await asyncio.to_thread(app_start if place == "app" else web_start)

        async def holds() -> tuple[str, dict[str, Any]]:
            """What holds a look on the view the window shows now: for a dialog, another window, a form, a question
            and a box, what was taken for it, in kinds, sizes and counts, on two readings. Reads only; no name of
            anything on the page is written."""
            def read() -> tuple[str, dict[str, Any]]:
                window = find()
                if window is None:
                    return "skipped", {"why": "no window of it is open"}
                reader = ch.HANDS()
                try:
                    looker = cc._Looker(reader, window.hwnd, "", check.today, "", page_only=page_only,
                                        seconds=LIMITS["holds"] - 2.0, fresh=False, today=check.today, stop=None, show_only=True)
                    readings: list[dict[str, Any]] = []
                    for n in range(2):
                        if n:
                            time.sleep(HOLDS_GAP_S)
                        if not looker.read():
                            return "failed", {"readings": readings, "why": "the window could not be read"}
                        readings.append(what_holds(looker, reader, window.hwnd))
                    kinds = [r["would_hold"] for r in readings]
                    return "ok", {"would_hold": kinds[-1], "the_same_on_both": kinds[0] == kinds[1], "readings": readings}
                finally:
                    reader.close()

            return await asyncio.to_thread(read)

        async def controls() -> tuple[str, dict[str, Any]]:
            """What the window shows, in counts and kinds; and, before anything is pressed in it, whether any window
            of this Teams shows an event form or a draft. The check has made nothing yet: such a form is the user's."""
            def read() -> tuple[str, dict[str, Any]]:
                windows = every()[:3]
                if not windows:
                    return "skipped", {"why": "no window of it is open"}
                fronted = to_front(windows[0])
                hands = ch.HANDS()
                signs: list[str] = []
                try:
                    first = hands.page(windows[0].hwnd, page_only)
                    for w in windows:
                        page = first if w is windows[0] else hands.page(w.hwnd, page_only)
                        fields, whole = list(hands.fields(w.hwnd)), ef._whole(hands)
                        if not whole:  # too big to read in its time: the page's names, and what its fields hold
                            paged = ef._from_page(hands, w.hwnd, page_only)
                            if paged is None or not paged[1]:
                                signs.append("the window's controls could only be read in part")
                            else:
                                fields = paged[0]
                        signs += draft_signs(page, fields, check.today)
                        tell = getattr(hands, "dialogs", None)
                        signs += [A_DIALOG] if not check.probe and callable(tell) and tell(w.hwnd, page_only) else []
                finally:
                    hands.close()
                facts = {"fronted": fronted, "windows_read": len(windows), "draft_open": bool(signs),
                         **census(first, check.today, place == "web")}
                asks = sign_in_signs(first, [], check.today, place == "web")
                if asks:
                    return "sign_in", {**facts, "signs": asks, "why": "Teams asks for a sign-in: nothing was typed or pressed"}
                if signs:
                    return "blocked", {**facts, "signs": sorted(set(signs)),
                                       "why": "an event form or a draft is open that the check did not make: nothing was pressed"}
                return "ok", facts

            return await asyncio.to_thread(read)

        async def dialog(mine: str = "") -> tuple[str, dict[str, Any]]:
            """What is open in the Teams app already, written down; and shut, when it is the check's own form and nothing else.
            ``mine``: the title of this run's event, whose form a step of this run left open: shut without a flag, and no other."""
            from voxling.skills import teams_guests as tg

            stop = threading.Event()

            def go() -> tuple[str, dict[str, Any]]:
                window = find()
                if window is None:
                    return "skipped", {"why": "no window of it is open"}
                hands = tg.HANDS()
                event = tg.Event(hands, window.hwnd, {"title": "", "day": check.today.isoformat(), "at": "00:00"}, page_only, stop,
                                 seconds=LIMITS["dialog"] - 5.0)
                facts: dict[str, Any] = {"found": event_page_facts(hands, window.hwnd, page_only, page_words()), "did": []}
                left = check.left_form = {"on": True, "hwnd": window.hwnd, "page_only": page_only}
                check.ok_refused = ""
                shuts = bool(mine) or check.shut_left
                kept, first = False, check.before_form if mine and check.before_form is not None else event.keys(event.read())  # what is there with the dialog open: not the form's, which it hides

                def shows() -> tuple:
                    return tuple(sorted((i.role, i.name) for i in event.read()))

                def act(what: str, item: Any) -> bool:
                    was = shows()
                    facts["did"].append(what)

                    def answered(now: list[Any]) -> bool:
                        """The page has changed. After Close: the form is gone, or a question is there. After an answer: the question is
                        gone, and after its OK the form behind it too."""
                        if shows() == was or what != "close" and tg.discard_question(now) is not None:
                            return False
                        form, asks = "title" in ch._form_fields(hands.fields(window.hwnd)), event.dialog_open()
                        return not form or asks if what == "close" else what != "discard" or not form and not asks

                    return hands.press(item) is not False and bool(event.until(answered, 3.0))

                try:
                    for _ in range(8):
                        items = event.read()
                        fields, asks = ch._form_fields(hands.fields(window.hwnd)), event.dialog_open()
                        buttons = [i for i in items if i.role == "button" and i.enabled]
                        drop = [i for i in buttons if ch._flat(i.name) in tg._DISCARD]
                        keep = [i for i in buttons if ch._flat(i.name) in KEEP_FORM]
                        real = tg.discard_question(items) if asks else None  # with an OK and a Cancel
                        if real is not None:
                            drop, keep = [real[0]], [real[1]]
                        left["asks"] = bool(asks and len(drop) == 1 and keep)
                        if left["asks"]:
                            if left.get("own"):
                                done = act("discard", drop[0])
                            elif not kept:
                                kept = done = act("keep editing", keep[0])
                            else:
                                done = False
                            if not done:
                                return "failed", {**facts, "why": "the question about unsaved changes stays", "ok_refused": check.ok_refused}
                        elif "title" in fields:
                            if not (kept or shuts):
                                return "blocked", {**facts, "why": "an event's form is open: nothing was pressed"}
                            reads = " ".join(str(fields["title"].value or "").split())
                            if reads.casefold() != mine.casefold() if mine else not OWN_TITLE.fullmatch(reads):
                                left.pop("own", None)
                                return "blocked", {**facts, "why": "the form that is open is not one of the check's own: it is left as it is"}
                            left["own"] = True
                            # The window has a Close too, in its title bar: the form's own came when the dialog went.
                            close = [i for i in event.new(buttons, first) if ch._flat(i.name) in CLOSE_FORM]
                            if len(close) != 1 or "close" in facts["did"] or not act("close", close[0]):
                                return "failed", {**facts, "why": "the check's own form does not shut"}
                        elif "start time" in fields:
                            if not shuts:
                                return "blocked", {**facts, "why": "the box with the day and the times of an event's form is open "
                                                   "(--shut-left-form shuts it when the form is the check's own): nothing was pressed"}
                            left["times"] = True
                            facts["did"].append("escape")
                            if not event.fold():
                                return "failed", {**facts, "why": "the box with the day and the times does not shut",
                                                  "left_showing": event_page_facts(hands, window.hwnd, page_only, page_words())}
                            facts["month_shut"] = event.month_shut
                            left.pop("times")
                        elif asks:
                            return "blocked", {**facts, "why": "a dialog is open that the check does not know: nothing was pressed in it"}
                        elif facts["did"] or not cc.form_open(event.page):
                            return "ok", facts
                        else:
                            return "blocked", {**facts, "why": "something is open that the check does not know: nothing was pressed"}
                    return "failed", {**facts, "why": "it does not come to an end"}
                except ch.Stuck as exc:
                    return "failed", {**facts, "why": check.scrub(exc, 200)}
                finally:
                    check.left_form = {}
                    hands.close()

            try:
                return await asyncio.to_thread(go)
            except asyncio.CancelledError:
                stop.set()
                raise

        async def calendar() -> tuple[str, dict[str, Any]]:
            """Before anything is made: can the Calendar view be shown? On 24 Dec 2026 an event was made in the real
            Teams, its Calendar view would not open, and the event stayed on the user's calendar. Hands Teams its
            Calendar's own link, and presses the Calendar button and next or previous by their own action; nothing is
            clicked."""
            stop = threading.Event()

            def show() -> tuple[str, dict[str, Any]]:
                window = find()
                if window is None:
                    return "failed", {"why": "no window of it is open"}
                fronted = to_front(window)
                reader = cc.READER()
                try:
                    if check.probe:  # the Calendar view as it is: its button when another view shows, and no other day
                        seen: dict[str, Any] = {}
                        began = time.monotonic()
                        page, why = cc.show_calendar(reader, window.hwnd, page_only=page_only, facts=seen,
                                                     seconds=LIMITS["calendar"] - 3.0, today=check.today, stop=stop)
                        # how it came to show (by Teams' own link, by its button's own action), and after how long
                        how = {"fronted": fronted, "show_s": round(time.monotonic() - began, 2),
                               **{k: seen[k] for k in LOOK_KEYS if k in seen}}
                        if check.calendar_address:  # did the address alone show it, with nothing pressed?
                            how["by_address"] = page is not None and "calendar_button" not in seen
                        if page is None:
                            return "failed", {**how, "state": "not shown", "why": check.scrub(why, 200)}
                        return "ok", {**how, "state": "shown"}
                    got = cc.look(reader, window.hwnd, "", check.today, page_only=page_only, show_only=True,
                                  seconds=LIMITS["calendar"] - 3.0, today=check.today, stop=stop)
                finally:
                    reader.close()
                facts = {"fronted": fronted, "state": got.state, **{k: got.facts[k] for k in LOOK_KEYS if k in got.facts}}
                if got.state != "shown":
                    return "failed", {**facts, "why": check.scrub(got.why, 200)}
                return "ok", facts

            try:
                return await asyncio.to_thread(show)
            except asyncio.CancelledError:
                stop.set()
                raise

        async def away() -> tuple[str, dict[str, Any]]:
            """``--from-another-view``: the Teams app is asked, by a link of its own, for a view that is not its Calendar
            (``OTHER_VIEWS``), so that the Calendar's own link can be tried from there. Nothing is pressed, clicked or
            made. A view is believed only when two readings in a row show no calendar; a message that Teams shows for
            a link is told and left as it is, and nothing more is handed."""
            stop = threading.Event()

            def go() -> tuple[str, dict[str, Any]]:
                window = find()
                if window is None:
                    return "failed", {"why": "no window of it is open"}
                facts: dict[str, Any] = {"fronted": to_front(window), "links": [], "left_the_calendar": False}
                reader = cc.READER()
                check.away_open = True
                try:
                    looker = cc._Looker(reader, window.hwnd, "", check.today, "", page_only=False,
                                        seconds=LIMITS["away"] - 3.0, fresh=False, today=check.today, stop=stop,
                                        show_only=True)
                    if not looker.read():
                        return "failed", {**facts, "why": "the window could not be read"}
                    held = looker.modal()  # a dialog, a question, a form, a box; or another window of Teams (a meeting, a call)
                    if held:
                        return "failed", {**facts, "held": held, "why": "something is open over the window, or Teams has "
                                          "another window open: no link was handed"}
                    if looker.view is None:
                        return "ok", {**facts, "left_the_calendar": True, "was": "another view already",
                                      "calendar_button": bool(cc.calendar_buttons(looker.page))}
                    facts["was"] = "calendar"
                    progid = str(events.TEAMS_APPS().new_progid or "")
                    if not progid:
                        return "failed", {**facts, "why": "no new Teams that takes a link"}
                    for name, uri in OTHER_VIEWS:
                        began = time.monotonic()
                        try:
                            sent = bool(events.OPEN_IN_TEAMS(uri, progid)[0])
                        except Exception:  # noqa: BLE001
                            sent = False
                        one: dict[str, Any] = {"view": name, "sent": sent}
                        facts["links"].append(one)
                        if not sent:
                            continue
                        looker.until(lambda: looker.view is None or bool(looker.modal()), AWAY_S)
                        one["s"] = round(time.monotonic() - began, 2)
                        held = looker.modal()
                        if held:
                            one["message"] = held
                            return "failed", {**facts, "held": held, "left": f"a message of Teams, shown after its link for "
                                              f"the {name} view: it is still open, and nothing was pressed in it",
                                              "why": "Teams showed a message for the link: nothing more was handed"}
                        gone = looker.view is None and not looker.page.error
                        if gone:  # once more: a page that is being drawn anew has no calendar for a moment
                            looker.wait(0.3)
                            gone = looker.read() and looker.view is None and not looker.page.error
                        one["calendar_gone"] = gone
                        if gone:
                            page = looker.page
                            return "ok", {**facts, "left_the_calendar": True, "by": name,
                                          "calendar_button": bool(cc.calendar_buttons(page)),
                                          "items": len(page.items), **cc.page_kinds(page, check.today)}
                    return "failed", {**facts, "why": "the Teams app stayed on its Calendar view for every link: the "
                                      "Calendar's own link can not be tried from another view"}
                except (cc._Stopped, cc._Late):
                    return "failed", {**facts, "why": "there was no time left"}
                finally:
                    check.away_open = False
                    reader.close()

            try:
                return await asyncio.to_thread(go)
            except asyncio.CancelledError:
                stop.set()
                raise

        async def ways() -> tuple[str, dict[str, Any]]:
            """``--calendar-ways``: every way there is to open the Teams app's Calendar view from another view with no
            click, each tried once and each from that other view (Teams is handed the link of its Calls view before
            each): the Calendar's own link, with the page read at 1, 2, 4, 8 and 12 s after it; each own action that
            the Calendar button lists, and each that what wraps it at its place lists (``calendar_check.WindowReader.
            kin``); with ``--keys`` the keyboard (the focus put on the button, and Space when two readings say it is
            there); then the other documented forms of the link (``calendar_forms``). A way is believed only when a
            reading after it shows a calendar, and the next one too. Everything goes through the look's own gate
            (``_Looker.hit``): nothing is pressed while a dialog, a form, a question or a box is open, and the step
            ends at the first thing Teams opens. Nothing is clicked, typed or made. With ``--calendar-back`` the
            Calendar view is opened once more at the end, by the first way that worked."""
            stop = threading.Event()

            def go() -> tuple[str, dict[str, Any]]:
                window = find()
                if window is None:
                    return "failed", {"why": "no window of it is open"}
                facts: dict[str, Any] = {"fronted": to_front(window), "trials": [], "worked": [], "not_tried": [],
                                         "ends_on": "?"}
                reader = cc.READER()
                check.away_open = check.ways_open = True
                end = time.monotonic() + LIMITS["ways"] - 10.0
                keys_were = cc.SENT_KEYS
                state = {"stopped": ""}
                try:
                    looker = cc._Looker(reader, window.hwnd, "", check.today, "", page_only=False,
                                        seconds=LIMITS["ways"] - 6.0, fresh=False, today=check.today, stop=stop,
                                        show_only=True)
                    if not looker.read():
                        return "failed", {**facts, "why": "the window could not be read"}
                    progid = str(events.TEAMS_APPS().new_progid or "")
                    if not progid:
                        return "failed", {**facts, "why": "no new Teams that takes a link"}

                    def hand(uri: str) -> bool:
                        try:
                            return bool(events.OPEN_IN_TEAMS(uri, progid)[0])
                        except Exception:  # noqa: BLE001
                            return False

                    def unit() -> str:
                        return (looker.view.unit or "?") if looker.view is not None else "none"

                    def off() -> str:
                        """The Teams app on a view that is not its Calendar: "" when it is on one, else why not."""
                        looker.read()
                        kind = looker.modal()
                        if kind:
                            return "held: " + kind
                        if looker.view is None:
                            return ""
                        for _name, uri in OTHER_VIEWS:
                            if not hand(uri):
                                continue
                            facts["away_links"] = facts.get("away_links", 0) + 1
                            looker.until(lambda: looker.view is None or bool(looker.modal()), AWAY_S)
                            kind = looker.modal()
                            if kind:
                                return "held: " + kind
                            if looker.view is None:  # once more: a page that is drawn anew has no calendar for a moment
                                looker.wait(0.3)
                                if looker.read() and looker.view is None and not looker.page.error:
                                    return ""
                        return "the calendar stayed for every view link"

                    def settle(seconds: float = 3.0) -> None:
                        """The other view drawn to its end: a way's "the window changed" must be the way's doing."""
                        until, was = time.monotonic() + seconds, cc._shape(looker.page)
                        while time.monotonic() < until:
                            looker.wait(0.5)
                            looker.read()
                            now = cc._shape(looker.page)
                            if not cc._changed(was, now):
                                return
                            was = now

                    def watch(marks: tuple[float, ...], began: float, was: Any) -> tuple[list[dict[str, Any]], Any, str]:
                        """The page at each of ``marks`` seconds after a way, until a calendar shows or something
                        opens: (the readings, the seconds after which a calendar showed, what opened)."""
                        readings: list[dict[str, Any]] = []
                        for mark in marks:
                            looker.until(lambda: looker.view is not None or bool(looker.modal()),
                                         max(0.0, began + mark - time.monotonic()))
                            page = looker.page
                            one: dict[str, Any] = {"s": round(time.monotonic() - began, 1), "items": len(page.items),
                                                   "view": unit(), "changed": cc._changed(was, cc._shape(page))}
                            readings.append(one)
                            kind = looker.modal()
                            if kind:
                                one["held"] = kind
                                return readings, None, kind
                            if looker.view is not None:
                                looker.wait(0.3)
                                if looker.read() and looker.view is not None:  # believed by the next reading too
                                    return readings, one["s"], ""
                                one["view"] = "none, a moment later"
                        if readings:
                            readings[-1].update(cc.page_kinds(looker.page, check.today))
                        return readings, None, ""

                    def link(uri: str) -> Callable[[], str]:
                        return lambda: "ok" if hand(uri) else "not sent"

                    def button_now() -> Any:
                        found = cc.calendar_buttons(looker.page)
                        return found[0][0] if found else None

                    def own(way: str, nth: int | None = None) -> Callable[[], str]:
                        """One of the Calendar button's own actions, or of the ``nth`` thing that wraps it."""
                        def act() -> str:
                            button = button_now()
                            if button is None:
                                return "no button"
                            target = None
                            if nth is not None:
                                kin = list(reader.kin(button))
                                if nth >= len(kin):
                                    return "refused"
                                target = kin[nth]
                            return {True: "ok", None: "raised", False: "refused"}[looker.hit(button, way, target)]
                        return act

                    def keyed() -> str:
                        button = button_now()
                        if button is None:
                            return "no button"
                        check.keys_open, cc.SENT_KEYS = True, True
                        try:
                            return {True: "ok", None: "raised", False: "refused"}[looker.hit(button, "key")]
                        finally:
                            check.keys_open, cc.SENT_KEYS = False, keys_were

                    acts: dict[str, tuple[Callable[[], str], tuple[float, ...]]] = {}

                    def trial(name: str, act: Callable[[], str], marks: tuple[float, ...], back: bool = False) -> dict[str, Any]:
                        one: dict[str, Any] = {"way": name}
                        acts.setdefault(name, (act, marks))
                        if state["stopped"] or time.monotonic() + marks[-1] + AWAY_S + 5.0 > end:
                            facts["not_tried"].append(name)
                            return one
                        why = "" if back else off()
                        if why:
                            state["stopped"] = why
                            facts["not_tried"].append(name)
                            return one
                        if not back:
                            settle()
                            facts["trials"].append(one)
                        for key in ("press_held", "key_held", "held"):
                            looker.facts.pop(key, None)
                        was, began = cc._shape(looker.page), time.monotonic()
                        one["items_before"] = len(looker.page.items)
                        try:
                            one["sent"] = act()
                        except cc._Held as held:
                            one.update(sent="held", held=held.kind)
                            state["stopped"] = "held: " + held.kind
                            return one
                        one.update({k: looker.facts[k] for k in ("press_held", "key_held", "keys") if k in looker.facts})
                        if one["sent"] not in ("ok", "raised"):
                            return one
                        one["readings"], seen, kind = watch(marks, began, was)
                        if seen is not None:
                            one["calendar_s"] = seen
                            if not back:
                                facts["worked"].append(name)
                        if kind:
                            one["held"] = kind
                            state["stopped"] = "held: " + kind
                        return one

                    # What the Calendar button is, read on the other view: which actions it lists, what wraps it.
                    why = off()
                    if why:
                        return "failed", {**facts, "stopped": why, "why": "the Teams app could not be put on another "
                                          "view first: no way was tried"}
                    settle()
                    button = button_now()
                    if button is None:
                        return "failed", {**facts, "ends_on": "another view", "why": "no Calendar button was found on "
                                          "the other view: no way was tried"}
                    listed = list(reader.patterns(button))
                    kin = list(reader.kin(button))
                    kin_listed = [list(reader.patterns(k)) for k in kin]
                    names = reader.key_names(button)
                    facts["button"] = {"role": str(button.role), "patterns": listed, "in_view": button.n not in looker.page.offscreen,
                                       "w": int(button.screen_rect[2]), "h": int(button.screen_rect[3]),
                                       "says_keys": sorted(names), **bar_place(looker.page, button)}
                    facts["kin"] = [{"role": str(k.role), "named": bool(k.name), "patterns": kin_listed[n]}
                                    for n, k in enumerate(kin)]
                    # The shortcut is written and never sent: a key posted to a window can carry no Ctrl.
                    facts["shortcut_sent"] = False

                    trial("link", link(cc.CALENDAR_LINK), LINK_MARKS)
                    for way in acts_of(listed) or ["press"]:
                        trial(way, own(way), OWN_MARKS)
                    for n in range(len(kin)):
                        for way in acts_of(kin_listed[n]):
                            trial(f"kin{n} {way}", own(f"kin{n} {way}", n), OWN_MARKS)
                    if check.keys:
                        trial("key", keyed, OWN_MARKS)
                    for name, uri in calendar_forms():
                        trial("link: " + name, link(uri), FORM_MARKS)

                    looker.read()
                    shows = looker.view is not None and not looker.modal()
                    if check.calendar_back and not shows and not state["stopped"]:
                        first = next(iter(facts["worked"]), "")
                        back: dict[str, Any] = {"way": first, "ok": False}
                        if first:
                            end = max(end, time.monotonic() + LINK_MARKS[-1] + AWAY_S + 6.0)  # its time is kept for it
                            got = trial(first, acts[first][0], LINK_MARKS, back=True)
                            back.update(sent=got.get("sent", "not tried"), ok="calendar_s" in got)
                            if "calendar_s" in got:
                                back["s"] = got["calendar_s"]
                        facts["back"] = back
                        looker.read()
                        shows = looker.view is not None and not looker.modal()
                    facts["ends_on"] = "calendar" if shows else "another view"
                    if state["stopped"]:
                        facts["stopped"] = state["stopped"]
                        if state["stopped"].startswith("held") and facts["trials"]:
                            facts["left"] = ("something that Teams opened while the ways to its Calendar view were tried "
                                             "(a message, a question, a form or a box): it is still open, and nothing "
                                             "was pressed in it")
                    if facts["worked"]:
                        return "ok", facts
                    return "failed", {**facts, "why": "no way opened the Calendar view from the other view"}
                except (cc._Stopped, cc._Late):
                    return "failed", {**facts, "why": "there was no time left"}
                finally:
                    check.away_open = check.ways_open = check.keys_open = False
                    cc.SENT_KEYS = keys_were
                    reader.close()

            try:
                return await asyncio.to_thread(go)
            except asyncio.CancelledError:
                stop.set()
                raise

        async def probe_new() -> tuple[str, dict[str, Any]]:
            """``--probe-new``: New event pressed once in the tab the check opened itself, what showed, and that shut
            again without anything typed or saved (``new_form_facts``)."""
            if began["facts"].get("opened") is not True:
                return "skipped", {"pressed": False, "why": "the Teams tab was open before the run: New event is only "
                                   "pressed in a tab the check opened itself"}
            stop = threading.Event()

            def work() -> tuple[str, dict[str, Any]]:
                window = find()
                if window is None:
                    return "failed", {"pressed": False, "why": "no window of it is open"}
                hands = ch.HANDS()
                try:
                    return new_form_facts(hands, window.hwnd, check.today, check.probe_pass, stop.is_set)
                finally:
                    del check.probe_pass[:]
                    hands.close()

            try:
                return await asyncio.to_thread(work)
            except asyncio.CancelledError:
                stop.set()
                raise

        async def probe() -> tuple[str, dict[str, Any]]:
            """``--probe``: what the Calendar view has, in kinds and counts. Reads, and scrolls the hours as a look
            does (put back afterwards). Nothing is pressed."""
            stop = threading.Event()

            def read() -> tuple[str, dict[str, Any]]:
                window = find()
                if window is None:
                    return "failed", {"why": "no window of it is open"}
                hands = ch.HANDS()
                try:
                    facts = probe_facts(hands, window.hwnd, page_only, check.today, stop.is_set)
                finally:
                    hands.close()
                if facts["as_found"].get("error") or not facts["as_found"].get("items"):
                    return "failed", {**facts, "why": "the window could not be read"}
                if facts.get("view", {}).get("unit") == "none":
                    return "failed", {**facts, "why": "the window shows no calendar"}
                return ("ok" if facts.get("scrolled") != "NOT put back" else "failed"), facts

            try:
                return await asyncio.to_thread(read)
            except asyncio.CancelledError:
                stop.set()
                raise

        async def make() -> tuple[str, dict[str, Any]]:
            ev["status"] = "an event that may be on the calendar"  # named from here on, until it is seen to be gone
            mark = len(check.tap.lines)
            check.may_fill = True
            first = ef._calendar_first
            if not check.calendar_first:
                ef._calendar_first = lambda _hands, _subject, _start, _place, was: was
            try:
                out = await call(runner, events.NAME, f"create an event called {title} on my Teams calendar {said}",
                                 {"title": title, "when": when(), "action": "make", "app": app, **more})
            finally:
                check.may_fill, ef._calendar_first = False, first
            facts, data = check.told(out), out.get("data") if isinstance(out.get("data"), dict) else {}
            # What went through to the app in this step. It decides what may be there now, whatever the skill answered.
            acts = {"presses": check.acts.get("press", 0), "fills": check.acts.get("fill", 0),
                    "save_presses": check.acts.get("save", 0), "form_links": check.acts.get("form_link", 0)}
            facts["acts"] = acts
            if "blank form may be open" in facts["marks"]:
                check.result.setdefault("left_open", []).append(
                    "a blank new-event form in the Teams tab (New event was pressed, and no form could be read)")
            state = next((text.rsplit(": ", 1)[1].split(",")[0] for _at, text in reversed(check.tap.lines[mark:])
                          if "Teams save:" in text or "Teams in a browser" in text), "")
            facts["save"] = ev["save"] = check.scrub(state, 30)
            if data.get("app") != app:
                facts["why"] = "the skill used another calendar than the one asked for"
            ev["moved_from"] = str(data.get("moved_from") or "")[-5:]  # its first hour, where the skill put it right
            # The skill's own word for how the save ended. "unseen" and "unconfirmed": Save was pressed and the form
            # closed, and the calendar did not show the event (the result's "saved" stays False then). "pressed": Save
            # was pressed and a form was still open.
            if data.get("saved") is True or state in ("saved", "elsewhere", "other_time", "unseen", "unconfirmed", "pressed"):
                if data.get("saved") is True and re.fullmatch(r"\d{4}-\d\d-\d\d", str(data.get("date") or "")) \
                        and re.fullmatch(r"\d\d:\d\d", str(data.get("start") or "")):
                    ev["day"], ev["at"] = data["date"], data["start"]  # where the calendar shows it
                seen = out.get("verified") is True
                ev["saved"] = True
                ev["status"] = "an event on the calendar" if seen else "an event that may be on the calendar"
                return ("ok" if seen else "unconfirmed"), facts
            ev["status"] = after(acts["save_presses"], acts["presses"], acts["fills"], state, acts["form_links"])
            return "failed", facts

        def after(saves: int, presses: int, fills: int, state: str = "", links: int = 0) -> str:
            """What may be there after a make that did not say "saved", from what was pressed, filled in and opened. An
            answer without data says nothing: a skill that raised after Save left an event all the same. Teams' "new
            meeting" link opens a filled form with nothing pressed: the first real run left one in the Teams app, and the
            result named nothing."""
            if saves:
                return SAVE_PRESSED
            if links and state not in ("sign_in", "left"):
                return FORM
            if not fills and (not presses or state in ("sign_in", "left", "slow")):
                return "not made"  # nothing was pressed, or only a view or a launcher page's button: nothing of ours
            return FORM

        async def form_facts() -> tuple[str, dict[str, Any]]:
            """After a make that did not end saved: what the window shows of a form, in counts and kinds. Reads only."""
            def read() -> tuple[str, dict[str, Any]]:
                window = find() or next(iter(ef._browsers()), None) if place == "web" else find()
                if window is None:
                    return "failed", {"why": "no window of it is open"}
                hands = ch.HANDS()
                try:
                    return "ok", form_census(hands, window.hwnd, page_only, check.today)
                finally:
                    hands.close()

            return await asyncio.to_thread(read)

        async def check_again() -> tuple[str, dict[str, Any]]:
            """"Is it there?" right after the make, as a user asks it. After a make that saw the event, or that could
            not get to the calendar, the skill answers from what was just seen and looks at nothing. After one that
            read the calendar without the event ("unconfirmed"), it has to look, once."""
            if ev["status"] == "not made":
                return "skipped", {"why": "nothing was made"}
            mark = len(check.tap.lines)
            out = await call(runner, cc.NAME, f"is {title} on my Teams calendar {said}?",
                             {"title": title, "when": when(), "app": app})
            looks = sum(text.startswith("calendar look:") for _at, text in check.tap.lines[mark:])
            facts = {**check.told(out), "looked_again": looks, "after": ev.get("save") or "?"}
            if ev.get("save") == "unconfirmed":
                # Save was pressed, the form closed, and the calendar was read without the event: a look is right now,
                # one of them, and its answer is the step's.
                found = out.get("verified") is True
                if found:
                    ev["status"] = "an event on the calendar"
                return ("ok" if found and looks == 1 else "unconfirmed" if looks else "failed"), facts
            # It was seen a moment ago, or the calendar could not be got to at all: looking again says nothing new.
            return ("ok" if looks == 0 else "failed"), facts

        def show(which: date) -> Callable[[], Any]:
            async def work() -> tuple[str, dict[str, Any]]:
                out = await call(shower, cc.NAME, f"open my Teams calendar {said} on that day, I want to see it",
                                 {"when": which.isoformat(), "app": app})
                facts = check.told(out)
                return ("ok" if facts.get("shown") is True else "failed"), facts

            return work

        before_delete: dict[str, Any] = {}  # the page around the check's own event as its look before Delete found it; never written

        def look(fresh: bool, want: str) -> Callable[[], Any]:
            """Look for the event on its day. The step is "ok" when the calendar says ``want`` (found, or absent after
            Delete), else it has the look's own state; ``facts["state"]`` always has it. A look that finds the event
            keeps the page around it (``calendar_check.Spot``), and the look after Delete is handed it, as the delete
            skill's own look is: on a week that folds events away ("+2 more") nothing else can say "not there" (the
            real Teams, 24 and 25 Dec 2026: the skill's look said "absent", the check's own "unknown")."""
            async def work() -> tuple[str, dict[str, Any]]:
                stop = threading.Event()

                def read() -> tuple[str, dict[str, Any]]:
                    window = find()
                    if window is None:
                        return "failed", {"why": "no window of it is open"}
                    day = date.fromisoformat(ev["day"])
                    reader = cc.READER()
                    try:
                        was = before_delete.pop("was", None) if want == "absent" else None
                        got = cc.look(reader, window.hwnd, title, day, ev["at"], page_only=page_only, was=was,
                                      seconds=LIMITS["look"] - 4.0, fresh=fresh, today=check.today, stop=stop)
                        facts: dict[str, Any] = {"state": got.state, "why": check.scrub(got.why, 200), "in_view": got.in_view,
                                                 "entries": got.entries, "by": str(got.facts.get("step") or ""),
                                                 "copies": got.match.copies if got.match is not None else 0}
                        if want == "absent":
                            facts["place_from_before"] = was is not None
                        if got.match is not None and re.fullmatch(r"\d\d:\d\d", str(got.match.time or "")):
                            facts["at"] = got.match.time  # the check's own event: when the calendar shows it
                        if got.state in ("found", "absent", "other_time"):
                            page = reader.page(window.hwnd, page_only)
                            view = None if page.error else cc.view_of(page, check.today)
                            if view is not None:
                                facts["own_title"] = len(cc.entries_of(page, view, title))
                                # Where the page has them, and how each day was told: days, times and kinds only.
                                facts["own_at"] = [[one["day"] or "?", one["at"], one["by"], one["heads"], one["role"]]
                                                   for one in cc.titled(page, view, title)[:6]]
                                facts["on_page"] = sum(1 for i in page.items if cc.is_entry(i))
                            if want == "found":
                                before_delete.pop("was", None)
                                if view is not None:  # None unless it is the one event of that title and start
                                    before_delete["was"] = cc.spot_on(reader, page, check.today, title, day, ev["at"])
                                facts["place_kept"] = before_delete.get("was") is not None
                        return ("ok" if got.state == want else got.state), facts
                    finally:
                        reader.close()

                try:
                    return await asyncio.to_thread(read)
                except asyncio.CancelledError:
                    stop.set()
                    raise

            return work

        async def event_page() -> tuple[str, dict[str, Any]]:
            """``--probe-event``: what the event page that is open now is made of. Reads only."""
            def read() -> tuple[str, dict[str, Any]]:
                window = find()
                if window is None:
                    return "skipped", {"why": "no window of it is open"}
                hands = ch.HANDS()
                try:
                    return "ok", event_page_facts(hands, window.hwnd, page_only, page_words())
                finally:
                    hands.close()

            return await asyncio.to_thread(read)

        async def guest() -> tuple[str, dict[str, Any]]:
            """``--guest``: one made-up address in the attendees field of the check's own event, what Teams shows for it,
            and out again. The form is never saved: while ``guest_open`` is set the check refuses every Save and Send."""
            from voxling.skills import teams_guests as tg

            address = GUEST.replace("<code>", title.rsplit(" ", 1)[1].lower())
            stop = threading.Event()

            def go() -> tuple[str, dict[str, Any]]:
                window = find()
                if window is None:
                    return "failed", {"why": "no window of it is open"}
                begins = datetime.fromisoformat(f"{ev['day']} {ev['at']}")
                plan = {"action": "change", "app": app, "title": title, "day": ev["day"], "at": ev["at"], "which": "",
                        "minutes": 30, "new_minutes": 0, "new_title": title, "new_start": begins.isoformat(),
                        "hwnd": window.hwnd, "page_only": page_only}
                facts: dict[str, Any] = {"fronted": to_front(window), "added": False, "taken_out": None, "form": "not opened"}
                hands, words = tg.HANDS(), page_words()
                event = tg.Event(hands, window.hwnd, plan, page_only, stop, seconds=26.0)
                check.guest_open = address
                facts["opened"] = press_trail(event, check.titles(), check.today)
                before: Counter = Counter()
                try:
                    before = Counter((i.role, i.name) for i in event.read())
                    try:
                        found, _fields = event.filled(begins, title)
                        facts["proof"] = "it reads as the skill asks"
                    except ch.Stuck as exc:
                        if event.form_before is None:
                            raise
                        # What opened, as it is: before anything else is done, and before it is shut.
                        facts["skill_said"] = check.scrub(exc, 200)
                        facts["census"] = form_census(hands, window.hwnd, page_only, check.today)
                        if not by_run_code(ef.read(event.hands.fields(window.hwnd), begins.date()), title, begins):
                            raise
                        facts["proof"] = "its title has this run's code, and the calendar shows one event of it"
                        found = event
                    finally:  # the form is open, or did not open: what is read from here on belongs to no press
                        for name in ("press", "read"):
                            vars(event).pop(name, None)
                    if found is None:
                        facts["why"] = "its card says that it repeats"
                        return "failed", facts
                    facts["form"] = "opened"
                    facts["page"] = event_page_facts(hands, window.hwnd, page_only, words, before)
                    facts["box"] = {"found": box_facts(event, words, address)}
                    box = event.wake()
                    facts["attendees_field"] = "none" if box is None else "a field" if event.group is None else "a group"
                    if box is None:
                        facts["box"]["with the focus"] = box_facts(event, words, address)
                        facts["why"] = "no attendees field that the skill knows"
                        return "failed", facts
                    facts["button"] = (lambda b: ch._flat(b.name) if b is not None else "none")(event.button(event.read()))
                    empty = Counter((i.role, i.name) for i in event.read())
                    event.form.opened_from = event.form_before
                    guest_in = event.becomes_guest

                    def becomes(*a: Any) -> bool:  # the address stands in the field, and is no guest yet
                        facts["box"]["typed"] = box_facts(event, words, address)
                        return guest_in(*a)

                    vars(event)["becomes_guest"] = becomes
                    try:
                        facts["added"] = event.add_guest(address)
                        event.form.added = [address]
                        event.until(event.button, tg.GUEST_S)
                    finally:  # also when it did not become one: the list under the field, and what is in the box then
                        facts["shows"] = event_page_facts(hands, window.hwnd, page_only, words, empty, address, 40)
                        facts["box"]["after"] = box_facts(event, words, address)
                    facts["button_with_a_guest"] = (lambda b: ch._flat(b.name) if b is not None else "none")(event.button(event.read()))
                    now = form_census(hands, window.hwnd, page_only, check.today)["page"]
                    facts["sends_with_a_guest"] = {k: now.get(k) for k in ("save_like", "send_like")}
                    facts["taken_out"] = event.take_out(address)
                    facts["box"]["taken out"] = box_facts(event, words, address)
                    # With the check's own proof only, the skill itself would have stopped before a guest: not "ok".
                    return ("ok" if facts["taken_out"] and "skill_said" not in facts else "failed"), facts
                except ch.Stuck as exc:
                    facts["why"] = check.scrub(exc, 200)
                    return "failed", facts
                finally:
                    try:
                        if "page" not in facts and event.form_before is not None:
                            facts["page"] = event_page_facts(hands, window.hwnd, page_only, words, before)
                    except Exception as exc:  # noqa: BLE001 - told; the form is shut all the same
                        facts["page"] = {"error": type(exc).__name__}
                    try:
                        event.end = time.monotonic() + tg.SHUT_S
                        if event.form_before is not None:
                            facts["form"] = "left open, not saved" if event.leave() else "shut, not saved"
                            if facts["form"].startswith("left"):  # what stands in the way: a question with other words?
                                facts["left_showing"] = event_page_facts(hands, window.hwnd, page_only, words, before, address)
                    except Exception as exc:  # noqa: BLE001 - told; the form may be open
                        facts["form"] = f"left open, not saved ({type(exc).__name__})"
                    finally:
                        check.guest_open = ""
                        hands.close()

            try:
                return await asyncio.to_thread(go)
            except asyncio.CancelledError:
                stop.set()
                raise

        def move(words: str, start: datetime, end: datetime | None) -> Callable[[], Any]:
            """``--move``: the check's own event moved by the skill, and what its form was made of on the way."""
            from voxling.skills import teams_move as tm

            async def work() -> tuple[str, dict[str, Any]]:
                window = await asyncio.to_thread(find)
                if window is None:
                    return "failed", {"why": "no window of it is open"}
                old = datetime.fromisoformat(f"{ev['day']} {ev['at']}")
                facts: dict[str, Any] = {"form": "not opened"}
                known = page_words()

                class Watched(tm.Move):
                    """The skill's own steps in the form, with what they saw written down in kinds."""

                    def unfold(self) -> list[Any]:
                        if "opened" in facts:
                            return super().unfold()  # once more, for the keys: the first time is what is written down
                        facts["form"], check.before_form = "opened", self.form_before
                        if check.move_open.get("end", start) is None:  # it keeps its own length, which its form has just told
                            long = self.aim()[1]
                            check.move_open["end"] = start + long if timedelta(0) < long <= timedelta(hours=2) else None
                        before = Counter((i.role, i.name) for i in self.read())
                        facts["page"] = event_page_facts(self.hands, self.hwnd, page_only, known, self.form_keys(), most=70)
                        try:
                            return super().unfold()
                        finally:
                            facts["opened"] = event_page_facts(self.hands, self.hwnd, page_only, known, before, most=60)
                            facts["fields"] = self.when_fields()

                    def form_keys(self) -> Counter:
                        return Counter((role, name) for role, name, *_at in self.form_before or ())

                    def when_fields(self) -> list[dict[str, Any]]:
                        return [{"is": key, "role": str(e.role), "holds": pattern_of(e.value),
                                 "acts": list(self.hands.patterns(e))[:8] if hasattr(self.hands, "patterns") else []}
                                for key, e in ch._form_fields(self.hands.fields(self.hwnd)).items() if key != "title"]

                    def fold(self, way: str = "+escape") -> bool:
                        """What came of the box with the times when it was shut, and what the form's button says then."""
                        was, hidden = check.acts.get("escape", 0), self.boxed()
                        out = super().fold(way)
                        if hidden:
                            read = self.hands.fields(self.hwnd)
                            form = ef.read(read, start.date())
                            facts.setdefault("shut", []).append({
                                "way": way, "shut": out, "escapes": check.acts.get("escape", 0) - was,
                                "button": pattern_of(getattr(ef.when_button(read, start.date()), "name", "")),
                                "reads": None if form is None else {"title": form.title_right(title), "start": form.start_right(f"{start:%H:%M}"),
                                                                    "days": [len(d) for d in form.days], "day": form.day_right(start.date())}})
                        return out

                    def _put(self, want: Any, at: Any, keys: bool, way: str = "+escape", day: str = "") -> str:
                        why = super()._put(want, at, keys, way, day)
                        facts.setdefault("filled", []).append({"way": way, "day": day, "by": "keys" if keys else "their own value", "why": check.scrub(why, 120),
                                                               "wanted": [w[0] for w in want], "fields": self.when_fields()})
                        return why

                    def refill(self, at: datetime, name: str) -> str:
                        out = super().refill(at, name)
                        if out == "ready":
                            facts["button"] = ch._flat(self.button(self.read()).name)
                            facts["others"] = {"seen": self.form.others, "named": len(self.form.names), "removes": len(self.form.people)}
                            check.move_save = not self.form.others
                        return out

                    def send(self, at: datetime, name: str) -> bool:
                        closed = super().send(at, name)
                        facts["form"] = "saved" if closed else "still open after Save"
                        if self.asked:
                            facts["asked_after_save"] = [known_name(one, known) for one in self.asked.split(" / ")][:12]
                        return closed

                    def leave(self) -> str:
                        was_open = self.form_before is not None
                        check.before_form = self.form_before or check.before_form
                        if was_open and not self.sent and "page" not in facts:
                            facts["page"] = event_page_facts(self.hands, self.hwnd, page_only, known, self.form_keys(), most=70)
                        out = super().leave()
                        if was_open:
                            facts["form"] = "left open, not saved" if out else "shut, not saved"
                        if out:  # what stands in the way
                            facts["left_showing"] = event_page_facts(self.hands, self.hwnd, page_only, known, most=70)
                        return out

                real, tm.Move = tm.Move, Watched
                ways, ch.WAYS, ch.DAY_WAYS = (ch.WAYS, ch.DAY_WAYS), check.time_ways or ch.WAYS, check.day_ways or ch.DAY_WAYS
                check.move_open = {"title": title, "old": old, "start": start, "end": end, "hwnd": window.hwnd}
                try:
                    out = await call(runner, events.NAME, f"move {title} on my Teams calendar {said} to {words}",
                                     {"title": title, "when": when(), "action": "change", "app": app, "new_when": words})
                    # Its words only where they are about this event and its form: what Teams shows after Save can name others.
                    text = str(out.get("summary") or "")
                    said_ = {"skill_said": check.scrub(text, 400)} if text.startswith(("Not changed", "Nothing was changed", "Saved the")) else {}
                    return ("ok" if out.get("verified") is True else "unconfirmed" if out.get("ok") else "failed"), {
                        **check.told(out), **said_, **facts}
                except asyncio.CancelledError:
                    moved_facts.update(facts)
                    raise
                finally:
                    tm.Move, check.move_open, check.move_save, (ch.WAYS, ch.DAY_WAYS) = real, {}, False, ways

            moved_facts: dict[str, Any] = {}
            work.facts = moved_facts  # type: ignore[attr-defined]  # what was written down when the clock ended the step
            return work

        ways_facts: dict[str, Any] = {}

        async def time_ways() -> tuple[str, dict[str, Any]]:
            """What makes the box with the day and the times keep a time: each way once, in the check's own form, never saved."""
            from voxling.skills import teams_move as tm

            stop = threading.Event()
            ways_facts.clear()

            def go() -> tuple[str, dict[str, Any]]:
                window = find()
                if window is None:
                    return "failed", {"why": "no window of it is open"}
                old, known = datetime.fromisoformat(f"{ev['day']} {ev['at']}"), page_words()
                plan = {"action": "change", "app": app, "title": title, "day": ev["day"], "at": ev["at"], "which": "", "minutes": 0,
                        "new_minutes": 0, "new_title": title, "new_start": old.isoformat(), "hwnd": window.hwnd, "page_only": page_only}
                facts = ways_facts  # (told also when the clock ends the step)
                facts.update(form="not opened", ways=[], keeps=[], keeps_days=[])
                rows, began = facts["ways"], time.monotonic()

                class Trying(tm.Move):
                    leaving = False

                    def read(self) -> list[Any]:  # what the app asks before it throws a change away, once
                        out = super().read()
                        if self.leaving and "question" not in facts and any(
                                i.role == "button" and ch._flat(i.name) in ch_discard | tg.OK for i in self.new(out, self.form_before or set())):
                            facts["question"] = event_page_facts(self.hands, self.hwnd, page_only, known, shell, most=25)
                        return out

                from voxling.skills import teams_guests as tg

                ch_discard = tg._DISCARD
                hands = tg.HANDS()
                hands.front(window.hwnd)
                event = Trying(hands, window.hwnd, plan, page_only, stop, seconds=LIMITS["time_ways"] - 4.0)
                shell = Counter((i.role, i.name) for i in event.read())
                check.move_open = {"title": title, "old": old, "start": old, "end": None, "hwnd": window.hwnd}
                now = [old]

                def reads() -> Any:
                    return ef.read(hands.fields(window.hwnd), now[0].date())

                def day_of(form: Any) -> date | None:
                    """Its one day. "Thu 7/1/2027" is a Thursday both ways: then by the order the form writes dates in."""
                    if form.day is not None or not form.days:
                        return form.day
                    read = hands.fields(window.hwnd)
                    told = [d for d in form.days[0] if event._told(read, d) is True]
                    return told[0] if len(told) == 1 else None

                def one(way: str, to: datetime, what: str, day: str = "") -> bool:
                    """One way with one new time, or one new day: is it in the form once the box is shut?"""
                    row: dict[str, Any] = {"way": f"{day}+escape" if day else way, "what": what, "kept": False}
                    rows.append(row)
                    check.move_open.update(start=to, old=now[0])  # the form's button says the day of the way before
                    at = time.monotonic()
                    box: Counter = Counter()
                    key = "start date" if to.date() != now[0].date() else "start time"
                    length = event.plan["minutes"]
                    event.times, event.month_shut = [], ""
                    try:
                        event.day = now[0].date()  # what the form's button says now
                        fields = ch._form_fields(event.unfold())
                        box = Counter((i.role, i.name) for i in event.read()) if "list" in (day, way.partition("+")[0]) else Counter()
                        text = ch._like(str(fields[key].value or ""), now[0], to, key == "start date", event.plan.get("day_first")) if key in fields else ""
                        row["why"] = check.scrub(event._put([(key, to, text)], to, True, way, day), 120)
                    except ch.Stuck as exc:
                        row["why"] = check.scrub(exc, 160)
                    if box:
                        if not day:
                            row["list"] = list_facts(event.times, hands)
                        if row.get("why") and "list_showing" not in facts:  # it is made of something else than the skill looks for
                            facts["list_showing"] = event_page_facts(hands, window.hwnd, page_only, known, box, most=25)
                    there = ch._form_fields(hands.fields(window.hwnd))
                    row["box"] = "shut itself" if "start time" not in there else "open over the form" if "title" in there else "open, hides the form"
                    escapes = check.acts.get("escape", 0)
                    row["shut"] = event.fold(way)
                    if day:
                        row["month_shut"] = event.month_shut  # "": it was not open, or shut itself
                    row["escapes"] = check.acts.get("escape", 0) - escapes
                    form = reads() if row["shut"] and "start time" not in ch._form_fields(hands.fields(window.hwnd)) else None
                    if form is not None:
                        event.until(lambda _now: (reads() or form).start_right(f"{to:%H:%M}") is True and (reads() or form).day_right(to.date()), 1.0)
                        form = reads() or form
                        row["button"] = pattern_of(getattr(ef.when_button(hands.fields(window.hwnd), to.date()), "name", ""))
                        row["start"] = "unread" if not form.start else "new" if form.start == f"{to:%H:%M}" else \
                            "old" if form.start == f"{now[0]:%H:%M}" else "another"
                        its = day_of(form)
                        row["day"] = None if its is None else (its - now[0].date()).days
                        row["title"] = form.title_right(title)
                        if form.start and form.ends:
                            a, b = (int(c[:2]) * 60 + int(c[3:]) for c in (form.start, form.ends[0]))
                            row["length_kept"] = (b - a) % 1440 == length
                        row["kept"] = row["title"] is True and form.start == f"{to:%H:%M}" and its == to.date()
                        if row["kept"]:
                            row["saves"] = (lambda b: ch._flat(b.name) if b is not None else "none")(event.until(event.button, 1.5))
                        if form.start and its is not None:  # what it shows now is what the next one starts from
                            now[0] = datetime.combine(its, datetime.strptime(form.start, "%H:%M").time())
                    row["seconds"] = round(time.monotonic() - at, 1)
                    return row["kept"]

                def left() -> bool:
                    return bool(rows[-1]["shut"]) and time.monotonic() - began < LIMITS["time_ways"] - 14.0 if rows else True

                try:
                    if event.opened() is None:
                        facts["why"] = "its card says that it repeats"
                        return "failed", facts
                    facts["form"], check.before_form = "opened", event.form_before
                    began_with = ch._form_fields(event.unfold())
                    facts["box"] = {"over_the_form": event.over_form, "title_read": "title" in began_with,
                                    "dialogs": len(tell(window.hwnd, page_only) or []) if callable(tell := getattr(hands, "dialogs", None)) else None}
                    if not event.over_form:  # its fields stand in the form itself: no box to shut, so no way to find
                        facts["why"] = "no box stands over the form, so no way was tried"
                        check.no_box = True
                        return "ok", facts
                    half = iter(range(1, 20))
                    for ways in (TIME_WAYS, MORE_WAYS):
                        for way in ways:
                            if left() and not (ways is MORE_WAYS and facts["keeps"]):
                                # half hours from 10:00 on: never the time the form has already
                                if one(way, now[0].replace(hour=9, minute=0) + timedelta(minutes=30 * (1 + next(half))), "a half hour"):
                                    facts["keeps"].append(way)
                    typed = next((w for w in facts["keeps"] if not w.startswith("list")), "")
                    if typed and left():
                        facts["keeps_odd_times"] = one(typed, now[0].replace(hour=20, minute=10), "no half hour")
                    for day in DAY_TRIES:
                        if left() and one("+escape", now[0] + timedelta(days=1), "the next day", day):
                            facts["keeps_days"].append(day)
                    return ("ok" if facts["keeps"] else "failed"), facts
                except ch.Stuck as exc:
                    facts["why"] = check.scrub(exc, 200)
                    return "failed", facts
                finally:
                    try:
                        event.end, event.leaving = time.monotonic() + tg.SHUT_S, True
                        if event.form_before is not None:
                            stays = event.leave()
                            facts["form"] = "left open, not saved" if stays else "shut, not saved"
                            if stays:
                                facts["left_showing"] = event_page_facts(hands, window.hwnd, page_only, known, most=70)
                    except Exception as exc:  # noqa: BLE001 - told; the form may be open
                        facts["form"] = f"left open, not saved ({type(exc).__name__})"
                    finally:
                        if not stop.is_set():  # ended by the clock: the next step may be on already
                            check.time_ways, check.day_ways = tuple(facts["keeps"]), tuple(facts["keeps_days"])
                            check.move_open = {}
                        hands.close()

            try:
                return await asyncio.to_thread(go)
            except asyncio.CancelledError:
                stop.set()
                raise

        async def shut_own() -> bool:
            """The form of this run's own event, which a step left open, shut without saving. False: it is still open, and that is told."""
            check.move_open = {}
            shut = await check.step(f"{place}_shut", LIMITS["dialog"], lambda: dialog(title), keep=LIMITS["delete"] + LIMITS["gone"])
            if shut["state"] != "ok":
                check.result.setdefault("left_open", []).append(MOVE_LEFT)
            return shut["state"] == "ok"

        def zones(items: list[Any]) -> list[str]:
            """The time zones that names on the page give, as offsets: never the names."""
            out = set()
            for text in (f"{getattr(i, 'name', '') or ''} {getattr(i, 'value', '') or ''}" for i in items):
                for sign, hours, minutes in _ZONES.findall(text):
                    out.add(f"{'+' if sign == '+' else '-'}{int(hours):02}:{minutes or '00'}" if hours else "+00:00")
            return sorted(out)

        async def way_make(way: str, line: dict[str, Any]) -> tuple[str, dict[str, Any]]:
            """One event made in one way of ``START_WAYS``: the form opened by a link, its start put in where the way says so, read, and
            saved only when its title is the check's own and it reads as asked."""
            from voxling.skills import teams_guests as tg

            stop = threading.Event()
            target = datetime.combine(date.fromisoformat(ev["day"]), datetime.strptime(check.hour, "%H:%M").time())
            linked = target + timedelta(hours=1 if way in ("typed", "list", "write") else 0)
            hour = timedelta(hours=1)

            def link() -> str:
                zoned = events._Zoned(SimpleNamespace(start=linked, end=linked + hour), events.ZONE())
                if way == "utc":
                    zoned.iso = lambda i: zoned.items[i].toUTC().toString("yyyy-MM-ddTHH:mm:ss") + "Z"
                elif way == "no_offset":
                    zoned.iso = lambda i: zoned.items[i].toString("yyyy-MM-ddTHH:mm:ss")
                elif way == "bare":
                    zoned.iso = lambda _i: ""
                return events.teams_link(title, zoned)

            def go() -> tuple[str, dict[str, Any]]:
                facts: dict[str, Any] = {"readings": []}
                progid = str(events.TEAMS_APPS().new_progid or "")
                was = ef.before(title, target)
                was.stop = stop
                if was.forms or not progid:
                    return "failed", {**facts, "why": "a form was open already" if was.forms else "no new Teams"}
                hands, began = tg.HANDS(), 0.0

                def read() -> Any:
                    """(window, its controls, the form with the check's own title), each new reading written down."""
                    for w in app_windows():
                        items = ef._controls(hands, w.hwnd, False, was)[0]
                        form = ef.read(items, target.date())
                        if form is not None and form.title_right(title) is True and form.starts:
                            now = [form.start, form.ends[0] if form.ends else ""]
                            if not facts["readings"] or facts["readings"][-1][1:] != now:
                                facts["readings"].append([round(time.monotonic() - began, 1), *now])
                            return w, items, form
                    return None

                def until(seconds: float, ready: Callable[[Any], bool]) -> Any:
                    end, got = time.monotonic() + seconds, None
                    while not stop.is_set():
                        got = read()
                        if (got is not None and ready(got)) or time.monotonic() >= end:
                            break
                        time.sleep(0.15)
                    return got

                try:
                    front = find()  # what is there before the form: its own Close is told from that (``shut_own``)
                    check.before_form = ch._Window.keys(hands.page(front.hwnd, page_only).items) if front is not None else None
                    began = time.monotonic()
                    ev["status"] = FORM
                    if not events.OPEN_IN_TEAMS(link(), progid)[0]:
                        ev["status"] = "not made"
                        return "failed", {**facts, "why": "Windows did not open the link"}
                    got = until(12.0, lambda _g: True)
                    if got is None:
                        return "failed", {**facts, "why": "no form with the check's title could be read"}
                    window, items, form = got
                    line["form_first"] = form.start
                    why = ""
                    if way == "wait":
                        until(WAIT_S, lambda _g: False)
                    elif way in ("typed", "list", "write", "bare"):
                        old = datetime.combine(form.day or target.date(), datetime.strptime(form.start or "00:00", "%H:%M").time())
                        check.move_open = {"title": title, "old": old, "start": target, "end": target + hour, "hwnd": window.hwnd}
                        setter = ch._Window(hands, window.hwnd, {"day": old.date().isoformat(), "title": title, "at": f"{old:%H:%M}",
                                                                 "minutes": 60}, False, stop=stop, seconds=14.0)
                        try:
                            if way == "bare":
                                setter.set_day(target.date())
                            clock = ch._form_fields(hands.fields(window.hwnd)).get("start time")
                            text = ch._like(str(clock.value or ""), old, target, False) if clock is not None else ""
                            if not text:
                                why = "the start time's field could not be read"
                            elif way == "write":
                                hands.fill(clock, text)
                                setter._leave(hands.fields(window.hwnd), clock)
                            else:
                                why = setter._put([("start time", target, text)], target, way != "list", "list+" if way == "list" else "tab+")
                        except ch.Stuck as exc:
                            why = str(exc)
                        finally:
                            check.move_open = {}
                    if stop.is_set():
                        return "stopped", {**facts, "why": "it was stopped"}
                    got = until(2.0, lambda g: g[2].judge(title, target)[0] is True)
                    if got is None:
                        return "failed", {**facts, "why": check.scrub(why, 160) or "the form can't be read any more"}
                    window, items, form = got
                    line["form"], line["zones"] = form.start, zones(items)
                    if form.judge(title, target)[0] is not True:
                        return "failed", {**facts, "why": check.scrub(why, 160) or "the form does not read as asked"}
                    if why:
                        facts["said"] = check.scrub(why, 160)
                    ready, no = ef._ready(hands, title, target, was, ef.APP)
                    if len(ready) != 1:
                        return "failed", {**facts, "why": f"no one form to save ({no or len(ready)})"}
                    if hands.press(ready[0][3]) is False:
                        return "failed", {**facts, "why": "Save could not be pressed"}
                    ev["status"], ev["saved"] = SAVE_PRESSED, True
                    closed = ef._closed(hands, window.hwnd, form, target.date(), 6.0, ef.APP, stop, was)
                    return ("ok" if closed else "failed"), {**facts, "closed": closed}
                finally:
                    hands.close()

            try:
                return await asyncio.to_thread(go)
            except asyncio.CancelledError:
                stop.set()
                raise

        async def way_edit() -> tuple[str, dict[str, Any]]:
            """The form of an event that came out at another hour, opened, listed in kinds and known words, and shut unchanged."""
            from voxling.skills import teams_guests as tg

            stop = threading.Event()

            def go() -> tuple[str, dict[str, Any]]:
                window = find()
                if window is None:
                    return "failed", {"why": "no window of it is open"}
                start = datetime.fromisoformat(f"{ev['day']}T{ev['at']}")
                hands = tg.HANDS()
                check.move_open = {"title": title, "old": start, "start": start, "end": None, "hwnd": window.hwnd}
                event = tg.Event(hands, window.hwnd, {"action": "change", "title": title, "day": ev["day"], "at": ev["at"], "which": "",
                                                      "minutes": 60}, page_only, stop, seconds=16.0)
                facts: dict[str, Any] = {}
                try:
                    try:
                        event.opened()
                    except ch.Stuck as exc:
                        facts["why"] = check.scrub(exc, 160)
                    facts["zones"] = zones(event.read() + list(hands.fields(window.hwnd)))
                    facts["page"] = event_page_facts(hands, window.hwnd, page_only, page_words())
                    check.before_form = event.form_before
                    facts["left"] = check.scrub(tg._shut(event), 160)
                    return "failed" if facts["left"] else "ok", facts
                finally:
                    check.move_open = {}
                    hands.close()

            try:
                return await asyncio.to_thread(go)
            except asyncio.CancelledError:
                stop.set()
                raise

        async def named() -> tuple[str, dict[str, Any]]:
            """At which hours the day shows events called just "Voxling test" or "Voxling", as an older run or a user's trial left
            them. Days and times only, and one reading: nothing is pressed."""
            def go() -> tuple[str, dict[str, Any]]:
                window = find()
                if window is None:
                    return "failed", {"why": "no window of it is open"}
                day, page = check.day, read_once(window)
                view = None if page.error else cc.view_of(page, check.today)
                if view is None:
                    return "failed", {"why": "the calendar could not be read"}
                return "ok", {"day": day.isoformat(), "entries": sum(1 for i in page.items if cc.is_entry(i)), "folds": cc.folds(page, day, True),
                              "at": {name: sorted(at for d, at in cc.entries_of(page, view, name) if d == day) for name in (PREFIX, PREFIX.split()[0])}}

            return await asyncio.to_thread(go)

        async def start_ways() -> None:
            nonlocal title, ev
            lines = check.result["start_ways"] = []
            listed, opened_at = False, time.monotonic()
            keep = LIMITS["delete"] + LIMITS["gone"]
            for n, way in enumerate(START_WAYS):
                n = 0 if check.as_asked else n  # that very day: it can be the day that decides
                title = f"{PREFIX} {secrets.token_hex(3).upper()}"
                ev = {"title": title, "day": (check.day + timedelta(days=n)).isoformat(), "at": check.hour, "where": app, "status": "not made"}
                line: dict[str, Any] = {"way": way, "asked": check.hour, "form_first": "", "form": "", "calendar": "", "minutes_off": None,
                                        "deleted": None, "teams_open_s": round(time.monotonic() - opened_at)}
                check.events[f"{place} {way}"] = ev
                lines.append(line)
                made = await check.step(f"{place}_{way}", 40.0, lambda: way_make(way, line), keep=CLEANUP_S, whole=True)
                if made["state"] == "skipped":
                    line["why"] = "no time left for it"
                    return
                if not ev.get("saved"):
                    line["why"] = made["facts"].get("why", "")
                    if ev["status"] != "not made":
                        if not await shut_own():
                            return  # its form is still open, and named: nothing more is opened over it
                        ev["status"] = "not made"
                    continue
                cc.KEEP_S = 0.0
                ev["at"] = ""  # at any hour of its day
                seen = (await check.step(f"{place}_{way}_look", LIMITS["look"], look(True, "found"), keep=keep))["facts"]
                if seen.get("state") != "found" or not seen.get("at"):
                    line["why"] = "the calendar did not show it" if seen.get("state") == "absent" else "the calendar could not be read"
                    ev["at"] = "?"
                    if made["state"] != "ok":
                        return  # its form may still be open
                    continue
                ev["at"] = line["calendar"] = seen["at"]
                a, b = (int(t[:2]) * 60 + int(t[3:]) for t in (check.hour, seen["at"]))
                line["minutes_off"] = b - a
                ev["status"] = "an event on the calendar"
                if seen.get("copies") != 1 or seen.get("own_title") != 1:
                    line["why"], line["deleted"] = "its title does not match exactly one event: nothing is deleted", False
                    continue
                if b != a and not listed:
                    listed = True
                    left = await check.step(f"{place}_{way}_edit", 24.0, way_edit, keep=keep)
                    if left["state"] != "skipped" and left["facts"].get("left", "?") and not await shut_own():
                        return
                gone = await check.step(f"{place}_{way}_delete", LIMITS["delete"], delete, keep=LIMITS["gone"])
                if gone["facts"].get("verified") is not True:
                    gone = await check.step(f"{place}_{way}_gone", LIMITS["gone"], look(False, "absent"))
                    line["deleted"] = gone["facts"].get("state") == "absent"
                else:
                    line["deleted"] = True
                if line["deleted"]:
                    ev["status"] = "gone"

        async def moves() -> bool:
            """Both moves, each with the check's own look after it. False when it is not known where the event is now."""
            began = date.fromisoformat(ev["day"])
            clock = lambda d, at: datetime.fromisoformat(f"{d.isoformat()} {at}")  # noqa: E731
            (words, first), (start, end) = MOVE_AT
            tried = await check.step(f"{place}_time_ways", LIMITS["time_ways"], time_ways, keep=LIMITS["delete"] + LIMITS["gone"], whole=True)
            check.move_open = {}
            if tried["state"] == "stopped":
                # The step's own reason stands: its thread, on the way out, writes one of its own ("it was stopped").
                tried["facts"] = {**ways_facts, **tried["facts"]}
                check.time_ways, check.day_ways = tuple(ways_facts.get("keeps", ())), tuple(ways_facts.get("keeps_days", ()))
            if tried["state"] != "skipped" and not str(tried["facts"].get("form", "")).startswith(("shut", "not opened")):
                if not await shut_own():  # also when the step was ended by the clock
                    return True
            if not check.time_ways and not check.no_box:
                return True  # no way keeps a time, so the skill would save nothing: the event is where it was
            if check.time_ways and all(w.startswith("list") for w in check.time_ways):
                end = MOVE_LIST_END  # only the times of a list can be had
            after = began + timedelta(days=1)
            for step, said_as, a, b in (
                    ("move", words, clock(began, first), None),
                    ("move_day", f"{after.isoformat()} {start} for {int((clock(after, end) - clock(after, start)).total_seconds() // 60)} minutes",
                     clock(after, start), clock(after, end))):
                if step == "move_day" and not (check.day_ways or check.no_box):
                    return True  # no way keeps a day, so the skill would save nothing
                old, work = (ev["day"], ev["at"]), move(said_as, a, b)
                tried = await check.step(f"{place}_{step}", LIMITS["move"], work, keep=LIMITS["delete"] + LIMITS["gone"], whole=True)
                if tried["state"] == "skipped":
                    return True
                if tried["state"] == "stopped":
                    tried["facts"].update(work.facts)
                saved = tried.get("acts", {}).get("save", 0)
                form = str(tried["facts"].get("form", ""))
                if form.startswith("left") or form == "opened" or (tried["state"] == "stopped" and not saved):
                    await shut_own()
                places = [(a.date().isoformat(), f"{a:%H:%M}"), old] if saved else [old]
                for ev["day"], ev["at"] in places:
                    ev["status"] = "an event that may be on the calendar (a move of it was saved)" if saved else "an event on the calendar"
                    seen = await check.step(f"{place}_{step}_look", LIMITS["look"], look(bool(saved), "found"),
                                            keep=LIMITS["delete"] + LIMITS["gone"])
                    if seen["facts"].get("state") == "found":
                        break
                else:
                    return False
                on_page[0] = seen["facts"].get("on_page")
                ev["status"] = "an event on the calendar"
                if seen["facts"].get("copies") != 1 or seen["facts"].get("own_title") != 1:
                    ev["status"] = "an event on the calendar (not deleted: its title did not match exactly one event)"
                    return False
                if tried["state"] != "ok" or (ev["day"], ev["at"]) == old:
                    return True
            return True

        on_page: list[Any] = [None]

        async def delete() -> tuple[str, dict[str, Any]]:
            check.may_delete = title
            try:
                out = await call(runner, events.NAME, f"delete {title} from my Teams calendar {said}",
                                 {"title": title, "when": when(), "action": "delete", "app": app})
            finally:
                check.may_delete = ""
            facts = check.told(out)
            return ("ok" if facts.get("deleted") is True else "unconfirmed" if facts.get("deleted") is None and facts["ok"]
                    else "failed"), facts

        async def cleaning(calendar_shows: bool) -> None:
            """``--clean-title``: the one event of that title on that day is deleted, and seen to be gone. None there, or
            more than one: nothing is changed. Nothing is made, and no field is typed into."""
            told = check.result["clean"]
            cc.KEEP_S = 0.0
            if not calendar_shows:
                told["state"] = "the Calendar view could not be shown: nothing was changed"
                return
            seen = await check.step(f"{place}_look", LIMITS["look"], look(False, "found"),
                                    keep=LIMITS["delete"] + LIMITS["gone"])
            facts = seen["facts"]
            if facts.get("state") == "absent":
                ev["status"], told["state"] = "not there", "none of that title on that day: nothing was changed"
                return
            if facts.get("state") != "found":
                told["state"] = "that day could not be read: nothing was changed"
                return
            if facts.get("copies") != 1 or facts.get("own_title") != 1:
                ev["status"] = "an event on the calendar (not deleted: its title did not match exactly one event)"
                told["state"] = "more than one of that title on that day: nothing was changed"
                return
            ev["status"] = "an event on the calendar"
            ev["at"] = facts.get("at") or ev["at"]
            before = facts.get("on_page")
            await check.step(f"{place}_delete", LIMITS["delete"], delete, keep=LIMITS["gone"])
            gone = await check.step(f"{place}_gone", LIMITS["gone"], look(False, "absent"))
            if gone["facts"].get("state") == "absent":
                ev["status"], told["state"] = "gone", "deleted"
                after = gone["facts"].get("on_page")
                if isinstance(before, int) and isinstance(after, int):
                    gone["facts"]["others_changed"] = after != before - 1
            elif gone["facts"].get("state") == "found":
                ev["status"], told["state"] = "an event on the calendar (Delete did not remove it)", "not deleted"
            else:
                ev["status"] = "an event that may still be on the calendar (it could not be looked at after Delete)"
                told["state"] = "Delete was asked for, and the day could not be read afterwards"

        window = await asyncio.to_thread(find)
        check.result["windows"][place] = 0 if window is None else 1
        cc.KEEP_S = kept
        if check.as_asked:
            async def closed() -> tuple[str, dict[str, Any]]:
                runs = bool(await asyncio.to_thread(app_windows))
                return ("failed", {"was_running": True, "why": "Teams is running: quit it first"}) if runs else ("ok", {"was_running": False})

            began = await check.step(f"{place}_closed", LIMITS["start"], closed)
        else:
            began = await check.step(f"{place}_start", LIMITS["start"], start)
        if began["state"] != "ok":
            if began["state"] in ("blocked", "sign_in"):
                check.result.setdefault("blocked", {})[place] = began["facts"].get("signs") or [began["state"]]
            return  # no Teams to work in: not there and not started, a tab of the user's, or a sign-in
        if check.probe_event:
            await check.step(f"{place}_event_page", LIMITS["event_page"], event_page)
            return  # nothing else is read, and nothing is pressed
        if check.as_asked:  # nothing of Teams is there to be read yet: the skill starts it
            shown: dict[str, Any] = {"state": "ok", "facts": {"calendar_buttons": True}}
        else:
            shown = await check.step(f"{place}_controls", LIMITS["controls"], controls)
        if place == "app" and shown["state"] == "blocked" and (check.shut_left or A_DIALOG in shown["facts"].get("signs", [])):
            if (await check.step(f"{place}_dialog", LIMITS["dialog"], dialog))["state"] == "ok":
                shown = await check.step(f"{place}_controls_again", LIMITS["controls"], controls)
        if shown["state"] in ("blocked", "sign_in"):
            check.result.setdefault("blocked", {})[place] = shown["facts"].get("signs", [])
            return  # something of the user's is open and not saved, or Teams asks for a sign-in: it is not touched
        if shown["state"] != "ok":
            return
        if check.probe:
            # What would hold a look on the view the window shows now, whatever view that is: read twice, nothing
            # pressed. Before the steps that a hold ends, so that a run that is held says what held it.
            await check.step(f"{place}_holds", LIMITS["holds"], holds)
        if check.from_another_view and place == "app":
            left = await check.step(f"{place}_away", LIMITS["away"], away)
            if left["facts"].get("left"):
                check.result.setdefault("left_open", []).append(left["facts"]["left"])
            if left["state"] != "ok":
                return  # the calendar still shows, or a message does: the Calendar's link has nothing to show from there
        if check.calendar_ways and place == "app":
            tried = await check.step(f"{place}_ways", LIMITS["ways"], ways)
            if tried["facts"].get("left"):
                check.result.setdefault("left_open", []).append(tried["facts"]["left"])
            if tried["facts"].get("ends_on") != "calendar":
                check.result.setdefault("left_as", []).append("the Teams app shows another view than its Calendar")
            return  # nothing is made, and nothing else is read
        if check.hour:  # the calendar is left to the skill; there has to be a way to it, to look the event up and delete it
            there = shown["facts"].get("calendar_buttons") or shown["facts"].get("view") not in (None, "", "none")
            opened = {"state": "ok" if there else "failed", "facts": {}}
            if check.start_ways and there:
                await start_ways()
                return
        else:
            opened = await check.step(f"{place}_calendar", LIMITS["calendar"], calendar,
                                      keep=0.0 if clean or check.probe else CLEANUP_S)
        if check.probe and opened["facts"].get("calendar_link") == "a message":
            check.result.setdefault("left_open", []).append(
                "a message of Teams, shown after its Calendar link: it is still open, and nothing was pressed in it")
        if check.from_another_view and opened["state"] != "ok":
            check.result.setdefault("left_as", []).append("the Teams app shows another view than the Calendar it showed before")
        if check.probe:
            if opened["state"] == "ok":
                await check.step(f"{place}_probe", LIMITS["probe"], probe)
                if check.probe_new and place == "web":
                    done = await check.step(f"{place}_probe_new", LIMITS["probe"], probe_new)
                    if done["facts"].get("left"):
                        check.result.setdefault("left_open", []).append(done["facts"]["left"])
            return  # nothing is made
        if clean:
            await cleaning(opened["state"] == "ok")
            return
        if opened["state"] != "ok":
            check.result.setdefault("blocked", {})[place] = [NO_CALENDAR]
            return  # nothing is made that could not be looked up and deleted afterwards
        made = await check.step(f"{place}_make", LIMITS["make"] + (START_S if check.as_asked else 0.0), make, keep=CLEANUP_S, whole=True)
        if made["facts"].get("said") is False:  # ended by the clock, or it raised: the acts say what may be there
            done = made.get("acts", {})
            ev["status"] = after(done.get("save", 0), done.get("press", 0), done.get("fill", 0), links=done.get("form_link", 0))
        if made["state"] == "skipped":
            return
        if not ev.get("saved"):  # why not: what the window shows of a form now
            await check.step(f"{place}_form_facts", LIMITS["facts"], form_facts, keep=CLEANUP_S)
        if ev["status"] == FORM and place == "app":
            check.result.setdefault("left_open", []).append(
                "a new event's form in the Teams app, with the check's own title, opened by Teams' link and not saved: "
                "close it without saving")
        if ev["status"] == "not made":
            return
        if ev.get("saved") and not (check.guest or check.move or check.hour):  # (their time goes to the guest's step, or the moves)
            await check.step(f"{place}_check_again", LIMITS["check_again"], check_again, keep=CLEANUP_S)
            cc.KEEP_S = 0.0  # from here on every look is a new one
            await check.step(f"{place}_show_today", LIMITS["show"], show(check.today), keep=CLEANUP_S)
            await check.step(f"{place}_show_day", LIMITS["show"], show(date.fromisoformat(ev["day"])), keep=CLEANUP_S)
        cc.KEEP_S = 0.0
        # Whatever the skill said: is it on its day? (A form that stayed open may have been saved all the same.)
        seen = await check.step(f"{place}_look", LIMITS["look"], look(True, "found"),
                                keep=LIMITS["delete"] + LIMITS["gone"])
        if seen["facts"].get("state") not in ("found", "absent", "other_time") and ev["status"] != FORM:
            # The calendar could not be read. Before the event is given up as left behind: the window to the front,
            # a moment for it, and every way of opening its Calendar view once more.
            window = await asyncio.to_thread(find)
            if window is not None:
                await asyncio.to_thread(to_front, window)
                await asyncio.sleep(2.0)
            seen = await check.step(f"{place}_look_again", LIMITS["look"], look(True, "found"),
                                    keep=LIMITS["delete"] + LIMITS["gone"])
        if check.hour:
            if seen["facts"].get("state") == "other_time" and seen["facts"].get("at"):
                ev["at"] = seen["facts"]["at"]  # where it stands: looked at again there, and deleted there
                seen = await check.step(f"{place}_look_there", LIMITS["look"], look(False, "found"),
                                        keep=LIMITS["delete"] + LIMITS["gone"])
            at = seen["facts"].get("at") if seen["facts"].get("state") == "found" else ""

            async def hour() -> tuple[str, dict[str, Any]]:
                if not at:
                    return "failed", {"asked": check.hour, "shown": "", "why": "the calendar did not show the event"}
                asked, got = (int(t[:2]) * 60 + int(t[3:]) for t in (check.hour, at))
                return "ok" if asked == got else "failed", {"asked": check.hour, "shown": at, "minutes_off": got - asked, "put_right_from": ev.get("moved_from", ""),
                                                            "calendar_first": check.calendar_first}

            told_hour = await check.step(f"{place}_hour", 2.0, hour, keep=LIMITS["delete"] + LIMITS["gone"])
        facts = seen["facts"]
        if facts.get("state") == "absent":
            if ev["status"] != FORM:
                ev["status"] = "an event that Save was pressed for, and that its day does not show"
            return
        if facts.get("state") != "found" and ev["status"] == FORM:
            return
        if facts.get("state") != "found":
            return  # it could not be looked at: nothing is deleted unseen
        ev["status"] = "an event on the calendar"
        if facts.get("copies") != 1 or facts.get("own_title") != 1:
            seen["facts"]["why"] = "its title does not match exactly one event: nothing is deleted"
            ev["status"] = "an event on the calendar (not deleted: its title did not match exactly one event)"
            return
        before = facts.get("on_page")
        if check.guest:
            ev["at"] = ev["at"] or facts.get("at") or ""
            tried = await check.step(f"{place}_guest", LIMITS["guest"], guest, keep=LIMITS["delete"] + LIMITS["gone"], whole=True)
            if tried["state"] != "skipped" and not str(tried["facts"].get("form", "")).startswith(("shut", "not opened")):
                check.result.setdefault("left_open", []).append(GUEST_LEFT)  # also when the step was ended by the clock
        if check.move:
            ev["at"] = ev["at"] or facts.get("at") or ""
            on_page[0] = before
            if not await moves():
                return  # where it is now is not known, or it is not the one event of its title: nothing is deleted unseen
            before = on_page[0]
        await check.step(f"{place}_delete", LIMITS["delete"], delete, keep=LIMITS["gone"])
        gone = await check.step(f"{place}_gone", LIMITS["gone"], look(False, "absent"))
        if gone["facts"].get("state") == "absent":
            ev["status"] = "gone"
            after = gone["facts"].get("on_page")
            if isinstance(before, int) and isinstance(after, int):
                gone["facts"]["others_changed"] = after != before - 1  # one event fewer on the page, and no other
            if check.as_asked:
                await check.step(f"{place}_named", LIMITS["look"], named)
                if told_hour["facts"].get("minutes_off") or told_hour["facts"].get("put_right_from"):
                    await start_ways()
        elif gone["facts"].get("state") == "found":
            ev["status"] = "an event on the calendar (Delete did not remove it)"
        else:
            ev["status"] = "an event that may still be on the calendar (it could not be looked at after Delete)"

    try:
        check.result["windows"]["teams_route"] = (await asyncio.to_thread(events._teams_app))[0] or "none"
        if "pick" in check.parts and not check.clean and not check.probe:
            await pick("web", web_window, [
                ("teams, no place said", "teams", "create an event on my Teams calendar", "teams_web"),
                ("teams, 'in the Teams app'", "teams", "create an event in the Teams app", "teams"),
                ("teams_web, no place said", "teams_web", "create an event on my Teams calendar", "teams_web")])
            await pick("app", app_window, [
                ("teams, no place said", "teams", "create an event on my Teams calendar", "teams"),
                ("teams_web, no place said", "teams_web", "create an event on my Teams calendar", "teams"),
                ("teams_web, 'on the web'", "teams_web", "create an event on my Teams calendar on the web", "teams_web")])
        for place in ("app", "web"):
            if place in check.parts:
                await part(place)
    finally:
        cc.KEEP_S = kept
        cc.FRESH_TURN, cc.FRESH_S, ef.LOOK_S, events.TOTAL_S = waits
        back()
        logger.removeHandler(check.tap)
        logger.setLevel(level)
        states = {s["step"]: s["state"] for s in check.result["steps"]}
        if check.opened:
            check.result.setdefault("left_open", []).append(
                f"{check.opened} browser tab(s) that the check opened with Teams' own address (it closes none)")
        check.result["verdict"] = {
            "steps_ok": sum(1 for v in states.values() if v == "ok"), "steps": len(states),
            "not_ok": {k: v for k, v in states.items() if v != "ok"},
            "left_behind": len(check.left_behind())}
        check.write()
    return check.result


def _commit() -> str:
    try:
        got = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=5)
        return got.stdout.strip()[:12]
    except Exception:  # noqa: BLE001
        return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Real-app check for Teams calendar events. Touches nothing without --real.")
    parser.add_argument("--real", action="store_true", help="run it against the Teams that is open on this PC")
    parser.add_argument("--only", default="", help="comma-separated parts: pick, app, web (default: all)")
    parser.add_argument("--browser", default="", help="the browser the check opens Teams in: chrome, msedge, brave ...")
    parser.add_argument("--use-open-tab", action="store_true",
                        help="web: work in the Teams tab that is in front already (it is the check's own, from an earlier run)")
    parser.add_argument("--via-link", action="store_true", help="web: make the event through Teams' link, in one more tab")
    parser.add_argument("--no-start", action="store_true", help="start nothing: a Teams that is not open is skipped")
    parser.add_argument("--clean-title", default="", help="make nothing: delete the one event with exactly this title, "
                        "one of the check's own from an earlier run (with --day; --only app or web, app when left out)")
    parser.add_argument("--day", default="", help="with --clean-title: the day that event is on, yyyy-mm-dd")
    parser.add_argument("--at", default="", help="with --clean-title: its start time, hh:mm (left out: any time)")
    parser.add_argument("--probe", action="store_true", help="make nothing: read the Calendar view and write what kinds of "
                        "controls it has (\"+N more\", the hour scale, the toolbar); presses its Calendar button at most")
    parser.add_argument("--watch", action="store_true", help=f"the first look after Save only reads, for {WATCH_S:.0f} s: "
                        "the step's log says each second whether the event was on the page")
    parser.add_argument("--calendar-link", action="store_true", help="with --probe: the Teams app is also handed the "
                        "Calendar's own link (it opens that view; nothing is made, pressed or clicked for it)")
    parser.add_argument("--from-another-view", action="store_true", help="with --probe --only app: first hand the Teams "
                        "app its own link for a view that is not the Calendar (Calls, then Files: views that open no "
                        "conversation), believe it only when a reading shows no calendar, then do what --calendar-link "
                        "does and write whether the calendar showed, after how long, and whether a message came up; "
                        "nothing is pressed, clicked or made")
    parser.add_argument("--calendar-ways", action="store_true", help="with --probe --only app --from-another-view: "
                        "instead of the one look, try every way to open the Calendar view with no click, each once "
                        "and each from the other view: its own link (the page read 1, 2, 4, 8 and 12 s after it), "
                        "each own action the Calendar button lists and each that what wraps it lists, and the other "
                        "documented forms of the link; nothing is clicked, typed or made")
    parser.add_argument("--keys", action="store_true", help="with --calendar-ways: the keyboard too, once: the focus "
                        "put on the Calendar button by UI Automation, and Space to its window when two readings say "
                        "the focus is on that very button and nothing is open; never Enter, never a shortcut")
    parser.add_argument("--calendar-back", action="store_true", help="with --calendar-ways: at the end, when the "
                        "Calendar view does not show, open it once more by the first way that worked")
    parser.add_argument("--calendar-address", action="store_true", help="with --probe --only web: the check opens its "
                        "own tab at the Calendar's address instead of Teams' home, and writes whether the calendar "
                        "showed with nothing pressed (no click is sent, and the Calendar button does nothing for a "
                        "press); never with --use-open-tab")
    parser.add_argument("--probe-new", action="store_true", help="with --probe --only web: also press the calendar's "
                        "New event button once, in a tab the check opened itself, write what showed (kinds and counts), "
                        "and shut it again with its one Close, Cancel or Discard button; nothing is typed or saved, and "
                        "a form that does not shut is left open and named")
    parser.add_argument("--guest", action="store_true", help="with --only app: before the check's own event is deleted, "
                        "type one made-up address at example.com in its attendees field, write what Teams shows for it (in "
                        "kinds), take it out again and shut the form without saving; no Save and no Send can be pressed then")
    parser.add_argument("--move", action="store_true", help="with --only app: before the check's own event is deleted, the "
                        "skill moves it to 8 pm, and then to another time and length on the next day; each is saved (it has no "
                        "guests) and looked up, and what the form's day and time controls are made of is written in kinds")
    parser.add_argument("--hour", default="", help="with --only app: make the check's own event at this hour (hh:mm), read which hour "
                        "the calendar shows for it, and delete it. Quit Teams first")
    parser.add_argument("--start-ways", action="store_true", help="with --only app: one event for each way a new event can get its start, "
                        "each looked up and deleted, at --hour (17:00). Up to six minutes. Quit Teams first")
    parser.add_argument("--as-asked", action="store_true", help="with --only app: the skill itself starts Teams and makes the check's own event for "
                        "TOMORROW at --hour (17:00); looked up and deleted; when it was late, --start-ways on that day. Quit Teams first")
    parser.add_argument("--no-calendar-first", action="store_true", help="with --hour: the skill does not show the calendar before "
                        "it opens the form, as before 27 Dec 2026")
    parser.add_argument("--shut-left-form", action="store_true", help="with --only app: when the box with the day and the times "
                        "of an event's form is open in Teams from an earlier run, shut it (Escape), and then the form, without saving, "
                        "only when its title is one of the check's own; no event is looked for or deleted for it")
    parser.add_argument("--probe-event", action="store_true", help="with --probe --only app or web: list the controls of the "
                        "event page that is open now (kinds, known words of their names, actions); presses, types, opens and "
                        "shuts nothing")
    parser.add_argument("--out", default="", help="where the JSON result goes")
    opts = parser.parse_args(argv)
    parts = tuple(p for p in PARTS if not opts.only or p in {x.strip() for x in opts.only.split(",")})
    if not parts:
        parser.error("--only takes pick, app and web")
    clean = None
    if opts.clean_title or opts.day or opts.at:
        title = " ".join(opts.clean_title.split())
        if not OWN_TITLE.fullmatch(title):
            parser.error(f'--clean-title takes only a title this check made: "{PREFIX}" and six of 0-9 and A-F')
        try:
            day = date.fromisoformat(opts.day).isoformat()
        except ValueError:
            parser.error("--clean-title needs --day as yyyy-mm-dd")
        if opts.at and not re.fullmatch(r"[0-2]\d:[0-5]\d", opts.at):
            parser.error("--at is hh:mm")
        parts = ("web",) if opts.only.strip() == "web" else ("app",)
        if opts.only.strip() not in ("", "app", "web"):
            parser.error("with --clean-title, --only is app or web")
        clean = {"title": title, "day": day, "at": opts.at}
    if opts.probe and (clean or opts.watch):
        parser.error("--probe only reads: it goes with neither --clean-title nor --watch")
    if opts.watch and clean:
        parser.error("--watch is for a run that makes its own event, not for --clean-title")
    if opts.probe:
        parts = tuple(p for p in parts if p != "pick")
        if not parts:
            parser.error("--probe reads the Calendar view of the app or of the browser: --only app or web")
    if opts.probe_new and not (opts.probe and parts == ("web",)):
        parser.error("--probe-new goes with --probe --only web")
    if opts.from_another_view and not (opts.probe and parts == ("app",)):
        parser.error("--from-another-view goes with --probe --only app")
    if opts.calendar_address and not (opts.probe and parts == ("web",) and not opts.use_open_tab):
        parser.error("--calendar-address goes with --probe --only web, and not with --use-open-tab")
    if opts.calendar_ways and not opts.from_another_view:
        parser.error("--calendar-ways goes with --probe --only app --from-another-view")
    if (opts.keys or opts.calendar_back) and not opts.calendar_ways:
        parser.error("--keys and --calendar-back go with --calendar-ways")
    if opts.guest and (parts != ("app",) or opts.probe or clean or opts.watch):
        parser.error("--guest goes with --only app, in a run that makes its own event")
    if opts.shut_left_form and (parts != ("app",) or opts.probe or clean):
        parser.error("--shut-left-form goes with --only app, in a run that makes its own event")
    if opts.as_asked and (opts.start_ways or opts.no_start):
        parser.error("--as-asked goes without --start-ways and --no-start")
    if opts.start_ways or opts.as_asked:
        if opts.no_calendar_first:
            parser.error("--start-ways and --as-asked go without --no-calendar-first")
        opts.hour = opts.hour or "17:00"
    if opts.hour and (parts != ("app",) or opts.probe or clean or opts.watch or opts.guest or opts.move):
        parser.error("--hour goes with --only app, in a run that makes its own event, and not with --watch, --guest or --move")
    if opts.hour and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", opts.hour):
        parser.error("--hour is hh:mm")
    if opts.no_calendar_first and not opts.hour:
        parser.error("--no-calendar-first goes with --hour")
    if opts.move and (parts != ("app",) or opts.probe or clean or opts.watch or opts.guest):
        parser.error("--move goes with --only app, in a run that makes its own event, and not with --guest")
    if opts.probe_event and not (opts.probe and len(parts) == 1 and not (opts.probe_new or opts.from_another_view or opts.calendar_address)):
        parser.error("--probe-event goes with --probe and --only app or web, and with nothing else")
    if not opts.real:
        print(PLAN)
        if opts.guest:
            print("This run also tries one made-up guest in the form of the event it made itself, takes it out again, and "
                  "shuts the form without saving: nothing is sent to anyone.")
        if opts.shut_left_form:
            print("This run first shuts, without saving, a form that an earlier run of the check left open in Teams: only one whose "
                  "title is the check's own.")
        if opts.start_ways:
            print(f"This run makes {len(START_WAYS)} events of its own, one after the other, each on another day at {opts.hour} and each with its "
                  "start set in another way, reads which hour the calendar shows, and deletes each. Quit Teams first: the check starts it.")
        elif opts.as_asked:
            print(f"This run makes its own event for TOMORROW at {opts.hour} in a Teams that the skill starts itself, reads which hour the calendar "
                  "shows for it, and deletes it. Only when it was late, it tries every way to set the start on that day. Quit Teams first.")
        elif opts.hour:
            print(f"This run makes its own event at {opts.hour}, reads which hour the calendar shows for it, and deletes it. Quit Teams "
                  "first: the check starts it.")
        if opts.move:
            print("This run also tries, in the form of the event it made itself and with nothing saved, what makes Teams keep a new time. "
                  "If something does, it moves that event twice, and saves that: it has no guests, so nobody is told "
                  "anything. Then it is deleted.")
        if opts.probe_event:
            print("This run only lists the controls of the event page that is open in Teams. Add --real to run it.")
            return 0
        if opts.probe:
            print("This run: read the Calendar view (" + ", ".join(parts) + "), make nothing, press nothing but the "
                  "Calendar button" + (", and then New event once in the tab it opened itself and the one button that "
                                       "shuts what opened (nothing typed, nothing saved)" if opts.probe_new else "")
                  + (". Before that the Teams app is handed its own link for another view (Calls, then Files), and then "
                     "the Calendar's own link" if opts.from_another_view else "")
                  + (". Then, instead of one look: every way to open the Calendar view with no click, each once and "
                     "each from the other view (the link, the button's own actions and those of what wraps it, the "
                     "other documented forms of the link)" if opts.calendar_ways else "")
                  + (", and the keyboard once (the focus put on the Calendar button, and Space)" if opts.keys else "")
                  + (", and at the end the Calendar view once more by the first way that worked" if opts.calendar_back else "")
                  + (". Its own tab is opened at the Calendar's address, not at Teams' home" if opts.calendar_address else "")
                  + ". Add --real to run it.")
        elif clean:
            print(f'This run: delete the one event "{clean["title"]}" on {clean["day"]} in Teams ({parts[0]}), and make '
                  "nothing. Add --real to run it.")
        else:
            print("Parts of this run: " + ", ".join(parts) + ". Add --real to run it.")
        return 0
    if "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules:
        print("This check does not run under pytest.")
        return 2
    out = Path(opts.out) if opts.out else Path(tempfile.gettempdir()) / "voxling-real-checks" / "teams_calendar.json"
    home = Path(tempfile.mkdtemp(prefix="voxling-realcheck-"))
    os.environ["VOXLING_HOME"] = str(home)  # none of Voxling's own data is read or written
    sys.path.insert(0, str(ROOT / "src"))
    check = Check(out.resolve(), parts, opts.browser.strip().lower(), use_open_tab=opts.use_open_tab,
                  via_link=opts.via_link, no_start=opts.no_start, clean=clean, probe=opts.probe, watch=opts.watch,
                  calendar_link=opts.calendar_link, probe_new=opts.probe_new, from_another_view=opts.from_another_view,
                  calendar_address=opts.calendar_address, calendar_ways=opts.calendar_ways, keys=opts.keys,
                  calendar_back=opts.calendar_back, guest=opts.guest, probe_event=opts.probe_event, move=opts.move,
                  shut_left=opts.shut_left_form, hour=opts.hour, calendar_first=not opts.no_calendar_first,
                  start_ways=opts.start_ways, as_asked=opts.as_asked)
    check.result["commit"] = _commit()

    def clock() -> None:  # the last word: three minutes, whatever a step is doing
        time.sleep(max(0.0, check.hard_s - (time.monotonic() - check.began)))
        check.write("the clock: the process was ended after its time")
        os._exit(3)

    threading.Thread(target=clock, daemon=True).start()
    code = 1
    try:
        result = asyncio.run(run(check))
        left = result["left_behind"]
        code = 2 if left else 0 if not result["verdict"]["not_ok"] else 1
        if clean and not left:  # none of that title on that day is an end of its own: nothing was to be done
            code = 0 if check.events[parts[0]]["status"] in ("gone", "not there") else 1
    except Exception as exc:  # noqa: BLE001 - the result says so, and what may be left
        check.write(f"the check itself raised {type(exc).__name__}")
        code = 2 if check.left_behind() else 1
    finally:
        shutil.rmtree(home, ignore_errors=True)
    check.write()
    print(f"result: {check.out}")
    for entry in check.result["steps"]:
        print(f"  {entry['step']:<24} {entry['state']:<12} {entry['seconds']:6.1f} s")
    for event in check.left_behind():
        print(f"  LEFT BEHIND: {event['what']}: \"{event['title']}\" on {event['day']} at {event['at']} ({event['where']})")
    for what in check.result.get("left_open", []):
        print(f"  LEFT OPEN: {what}")
    if clean:
        print(f"  CLEAN: {check.result.get('clean', {}).get('state', 'not run')}")
    for place, signs in check.result.get("blocked", {}).items():
        print(f"  NOT RUN ({place}): {'; '.join(signs)}")
    sys.stdout.flush()
    os._exit(code)  # worker threads of a step that was stopped do not keep the process alive


if __name__ == "__main__":
    sys.exit(main())
