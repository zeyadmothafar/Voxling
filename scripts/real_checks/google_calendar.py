"""A check of Voxling's own calendar skill in the user's REAL Google Calendar: one event of its own, made and taken away.

    python scripts/real_checks/google_calendar.py                                         says what it would do, and touches nothing
    python scripts/real_checks/google_calendar.py --real --browser Chrome --out r.json    does it (about a minute, 3 at most)

Run it only when the user has said so and is away from the PC: it works in their own browser, signed in as them.
No voice and no Gemini Live: the skill's code is called as the app calls it (``SkillRunner.call``), step by step:

    make         a new event called "Voxling test <code>" (a random code made in this run), two weeks ahead at 2 pm
    look         the day is read with the skill's own reader: exactly one event has that title, at that time
    open         "show the event": its card opens
    rename       its title gets " B" at the end
    move         its start goes to 3:30 pm
    place        its location is set
    description  its description is set (typed with keys posted to the browser window)
    delete       it is deleted, with the skill's own question answered yes for THIS title only
    gone         the day is read again: it is not there
    bin          Google's bin is read (never changed): is it in there?

The user's limits, and how they are kept:
- Nothing is sent to anyone. The event has no guests, so Google has nobody to email. Every question the skill asks gets
  a no, except the one question that deletes the event of this run.
- No event that was there before is opened, changed, moved or deleted. Every call names the event by this run's own
  title, its day and its time. Before each change the day is read: when anything else than exactly one event carries a
  title of this run, the check stops and changes nothing more.
- No guest is typed anywhere, unless ``--guest-field`` is given (not used unless the user allows it): then a made-up
  address at example.com is typed in the guests field of the check's own event, read, removed again, and the page is
  left WITHOUT saving, so no invitation can be sent. Before the page is left, a made-up name is typed in that field, the
  list the calendar shows under it is counted (how many lines, how many with an address, of what kind: never a line's
  text), nothing in it is picked, Enter is not pressed, and the field is emptied again. When that page then asks whether
  to discard what was not saved, the check answers Discard (that step only, its own event's page only, and only a button
  of a question that came up with another answer beside it). In that step a press on Save is refused, whatever asks for
  it. The flag lets a guest be typed and taken out in that one step only: in every other step the guests field of an
  event is out of reach as without it.
- ``--guest-lookup`` (only with ``--guest-field``, and only when the user allows it too) also does what the skill does
  for a guest it has no address for (``skills.guests.lookup``), with the same made-up name, after the check's own event
  is deleted: it opens a blank new-event page in the same browser, types the name in its guests field, counts the lines
  under it, empties the field and closes the page with its own Close. No event is made, nothing is picked, Enter is not
  pressed and Save is never pressed. A blank page that does not close is left open, unsaved, and named in the result;
  no Discard is pressed there, as the skill presses none.
- ``--people`` (30 Dec 2026: saved people were asked about again, since their names were said in another writing than
  they were saved in): after the check's own event is deleted, two made-up people at example.com are saved in a people
  list of the check's own (a throwaway file: the people list of the profile is neither read nor written), and a new
  event is asked for with their first names, one in Arabic letters and one in another Latin spelling. The skill's own
  question about that event is read as counts (how many guests, how many with an address from the list) and answered
  NO, like every question but the one deletion. So no event is saved, no guest is typed in any field and nobody is
  invited. The day is then read: an event of this run on it would be named as left behind.
- A step that runs out of time or fails is named, and the deletion still comes. When the guests step ends that way, the
  page of its own event is closed without saving all the same.
- What is left behind on the calendar (its own title only) is named in the result, and so is a page of its own event
  that a step left open without saving.

The result is a JSON file: each step's state and seconds, and facts about the page as counts and kinds (roles of the
controls, which of the names Voxling knows were there, Google's own ``x...`` ids, the shapes of the page's addresses, and
of a field Voxling does not know its role, the length of its name and which of Voxling's own words that name holds). Never
a text of the calendar or the screen: no title but its own, no address of a page, no name of a control Voxling does not
know. A line of the skill's own goes into it only cleaned (``Book.clean``): what it quotes, a day or a time that is not
this run's own, and every word that is not a word of the skills' own source are cut, so that nothing of an event that
was there before can be in it, whatever page was in front.

It runs outside the app, in a folder of its own (``VOXLING_HOME`` is a throwaway one unless it is set): the app's settings,
logs and history are neither read nor written. So the app's rules for which windows Voxling may look at are not applied
here, and the check has a narrower one of its own: ``--browser`` is required, and the only windows the skill is given are
that browser's windows whose title says Google Calendar. No other window's page is read, and no titles of tabs are read
at all. The browser must be signed in to Google Calendar; the calendar need not be open. The check opens its own tabs by
their addresses (the new event's page, its day, the bin) and leaves them open. A tab that was open before is never read,
switched to, reloaded, navigated or closed: with another tab in front, its window is not one of the check's until the
check's own tab is in front of it, and that is waited for (``WINDOW_S``), never guessed.

Exit code: 0 all steps done and nothing left (the bin aside); 1 a step did not come out, and nothing is left on the
calendar; 2 something is, or may be, left on the calendar (its title and day are named); 3 it ran out of time. Never collected by pytest; ``tests/test_real_check_google.py``
runs it on the stand-in page.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT, ROOT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

LIMIT_S = 170.0  # all of it, the deletion included
HARD_S = 178.0  # the process ends here, whatever it is doing
RESERVE_S = 45.0  # kept for the deletion and the look after it
STEP_S = 40.0  # one step, at most
AHEAD_DAYS = 14
START, LATER = "14:00", "15:30"
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November",
          "December")
LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PLACE = "Voxling test room"
GUEST_NAME = "Zqxv Voxlingtest"  # a made-up name for the guests field (--guest-field): nobody is called that
# --people: two made-up people for a people list of the check's own, and how they are then said: the first in Arabic
# letters, the second in another Latin spelling. Nobody is called that, and example.com takes no mail.
PEOPLE = (("Sara Voxlingtest", "sara.voxlingtest@example.com"), ("Ahmed Voxlingtest", "ahmed.voxlingtest@example.com"))
PEOPLE_SAID = ("سارة", "Ahmad")
CHANGES = ("rename", "move", "place", "description")
BIN_GAP_S = 0.5
WINDOW_S = 10.0  # its own window is waited for so long: the window's title can come a moment after the page it names
CLOSE_S = 12.0  # closing the page of its own event after the guests step, when that step did not get to it
STEADY_S, STEADY_GAP_S = 2.0, 0.3  # how long Close waits for a page that still draws itself anew, and between two readings
LATE_CLOSE_S = 6.0  # a Close that asks nothing gets so long to bring the calendar back, beyond the skill's own wait
LET_GO_S = 6.0  # the hands of a step that was cut off are waited for so long before anything else touches the page
IN_BIN = "is in Google's bin (it empties itself after 30 days)"
_XID = re.compile(r"x[A-Za-z]{3,24}")  # Google Calendar's own ids of its controls (xSaveBu, xTiIn): no text of the user's
MEETING_ID = "xRemRtcBu"  # Google's own button that takes the video meeting off an event: it came with the first guest
# The answer that throws away what was not saved on a page, as its whole name. Only English is known; the others are the
# likely words, and one that is wrong only means the page is left open as it is.
DISCARD = "discard|discard changes", "تجاهل|تجاهل التغييرات", "descartar|descartar cambios", "ignorer", "negeren"
# What a line of the skill's can quote: a title, a place, a name. One of these that holds anything else than this run's own
# title is cut whole.
_QUOTED = re.compile(r'"[^"\n]{0,400}"|“[^”\n]{0,400}”|«[^»\n]{0,400}»|`[^`\n]{0,400}`|(?<!\w)\'(?:[^\'\n]|\'(?=\w)){0,400}\'(?!\w)')
_OWN = "\x00"  # stands for this run's own title while a line is cleaned
_PATH_WORDS = frozenset("calendar u b r day week month year agenda customday customweek eventedit trash search settings".split())
_SOURCES = ("calendar_change", "calendar_check", "google_calendar", "events", "event_form", "event_words", "spoken_address",
            "when", "web", "browsers", "runner", "base")
_vocabulary: frozenset[str] | None = None
# Google Calendar's own name, anywhere in a window's title. The app wants it at the start (``is_calendar_title``); whether
# the page of one event is titled so on the real calendar is not known, and the check must not fail on that alone.
_NAMED = re.compile(r"(?<!\w)(?:google (?:calendar|agenda)|تقويم google)(?!\w)")


def names_calendar(title: Any) -> bool:
    """Does a window's title carry Google Calendar's name, at its start or anywhere else in it?"""
    from voxling.skills import google_calendar as gc

    return gc.is_calendar_title(title) or bool(_NAMED.search(gc.normalize(str(title or ""))))


def vocabulary() -> frozenset[str]:
    """Every word of the skills' own source. A line of theirs is made of these words and of what the page said: a word that
    is in none of the source came from the page, so it is cut."""
    global _vocabulary
    if _vocabulary is None:
        import voxling.skills as skills

        words = {"title", "address", "link", "another", "day", "time"}
        for name in _SOURCES:
            text = (Path(skills.__file__).parent / f"{name}.py").read_text(encoding="utf-8")
            words.update(w.casefold() for w in re.findall(r"[^\W\d_]+", text))
        _vocabulary = frozenset(words)
    return _vocabulary


def shape(url: str) -> str:
    """How an address of the page is built, without anything it holds: "calendar/u/N/r/week/N/N/N", "calendar/u/N/r/eventedit/ID"."""
    from voxling.skills import google_calendar as gc

    m = re.match(r"https?://([^/?#]+)([^?#]*)(\?)?", str(url or ""))
    if not m:
        return "none"
    if m[1].casefold() != gc.HOST:
        return "another site"
    parts = [p for p in m[2].split("/") if p]
    out = ["N" if p.isdigit() else p if p in _PATH_WORDS else "ID" for p in parts]
    return "/".join(out) + ("?…" if m[3] else "")


def new_title() -> str:
    return "Voxling test " + "".join(secrets.choice(LETTERS) for _ in range(6))


def when_words(day: date, at: str) -> str:
    """A day and a time as a user says them, for the skill's own reading: "7 January 2027 at 3:30 pm"."""
    hour, minute = int(at[:2]), int(at[3:])
    clock = f"{hour % 12 or 12}{f':{minute:02d}' if minute else ''} {'am' if hour < 12 else 'pm'}"
    return f"{day.day} {MONTHS[day.month - 1]} {day.year} at {clock}"


def form_facts(page: Any, items: list[Any], address: str) -> dict[str, Any]:
    """The page's guest list as the skill reads it before Save on a new event's form, in counts: would it be saved with
    this one approved guest, how many lines it has, and how many of them hold no address."""
    from voxling.skills import google_calendar as gc
    from voxling.skills import guests

    rows = [str(i.name) for i in page.lines(items)]
    strange, missing, got = guests.form_read(items, rows, [address])
    return {"would_save": not strange and not missing, "lines": len(rows),
            "lines_without_an_address": sum(1 for row in rows if not gc.addresses_in(row)),
            "approved_by_address": len(got.listed), "approved_not_seen": len(got.missing), "other_addresses": len(got.others),
            "organiser_known": bool(got.organiser), "one_may_be_the_users_own": bool(got.may_be_own)}


def gate_facts(page: Any, address: str) -> dict[str, Any]:
    """What the safety gate's own reading makes of this page (``core.guest_field``), in kinds and counts: is it sure that
    this is Google Calendar's page (by the address its document reads as), does it find the guests field, does it take
    an empty field for empty, and whom does it read in the event's own guest list? Nothing is pressed, and no address
    is kept: the window is read once more, as a screen job's step reads it."""
    from voxling.core import guest_field as gf
    from voxling.core.types import WindowInfo

    controls = list(page.hands.fields(page.hwnd))
    here = gf.page_of(WindowInfo(hwnd=int(page.hwnd), app="browser"), controls)
    docs = [c for c in controls if c.role == "document"]
    boxes = here.fields
    listed = gf.guest_list(here)
    return {"page": here.kind or "not sure", "controls": len(controls), "documents": len(docs),
            "documents_with_an_address": sum(1 for d in docs if gf._address(d.value)), "inside_the_page": len(here.inside),
            "guests_fields": len(boxes), "fields_that_hold_text": sum(1 for b in boxes if gf.typed_in(b)),
            "addresses_in_the_guest_list": len(listed), "the_test_guest_is_one": address.casefold() in listed}


def would_do(day: date, guest_field: bool, bin_: bool, guest_lookup: bool = False, people: bool = False) -> list[str]:
    lines = [
        f'make one event called "Voxling test <code>" (a random code) on {when_words(day, START)}, with no guests',
        "read that day (exactly one event has that title?), and open its card (show the event)",
        f'change its title (" B" at the end), its start (to {when_words(day, LATER)}), its location and its description',
    ]
    if guest_field:
        lines.append("type a made-up address at example.com in its guests field, read whether it is listed, remove it "
                     "again, and leave the page WITHOUT saving (no invitation can be sent); Discard is pressed when the "
                     "page asks whether to keep what was not saved")
        lines.append(f'before that page is left: type the made-up name "{GUEST_NAME}" in that field, count the lines the '
                     "calendar suggests under it (counts and kinds only, never a line's text), pick nothing, press no Enter, "
                     "and empty the field again")
    lines.append("delete it (yes only to the question that names this title), and read the day again")
    if guest_field and guest_lookup:
        lines.append('after the deletion: look that made-up name up as the skill does for a guest without an address: open a '
                     "blank new-event page in the same browser, type the name in its guests field, count the lines under it "
                     "(counts and kinds only), empty the field and close the page; no event is made, nothing is picked, no "
                     "Enter and no Save are pressed, and a page that does not close is left open, unsaved, and named")
    if people:
        lines.append("after the deletion: save two made-up people at example.com in a people list of the check's own (a "
                     "throwaway file, never the profile's), ask for a new event with their first names in another writing "
                     f'("{PEOPLE_SAID[0]}", "{PEOPLE_SAID[1]}"), count on the question the skill asks how many of them got their '
                     "saved "
                     "address, and answer that question NO: no event is saved, no guest is typed and nobody is invited")
    lines += ["read Google's bin for its title (nothing is changed there)" if bin_ else "(the bin is not read)",
              "before each change: stop when anything else than exactly one event carries a title of this run",
              "read only the windows of the browser named with --browser whose title says Google Calendar: no other window, "
              "and no titles of tabs",
              "open its own Google Calendar tabs in that browser and leave them open; a tab that was open before is not "
              "read, switched to, reloaded or closed",
              f"end within {int(HARD_S)} seconds, and name what is left behind"]
    return lines


def suggestions(page: Any, name: str) -> dict[str, Any]:
    """What the list under the guests field is like for a made-up name, as ``skills.guests`` reads it: counts and kinds
    only, never the text of a line. Nothing in the list is picked, Enter is not pressed, and the field is emptied again."""
    from voxling.skills import guests

    before = page.keys(page.read())
    got = guests.offered(page, name)
    roles: dict[str, int] = {}
    for item in page.new(page.read(), before):
        roles[str(item.role)] = roles.get(str(item.role), 0) + 1
    return {"typed": got.typed or "no field", "held": bool(guests.field_holds(page)), "settled": bool(got.settled),
            "with_address": len(got.rows), "without_address": int(got.nameless), "new_roles": dict(sorted(roles.items())),
            "cleared": bool(guests.clear_field(page, got.typed))}


# --------------------------------------------------------------------------- what the page was like, in counts and kinds


def _script(text: str) -> str:
    return "arabic" if re.search(r"[\u0600-\u06ff]", text) else "latin" if re.search(r"[A-Za-z]", text) else "other"


def google_id(item: Any) -> str:
    aid = str(getattr(item, "automation_id", "") or "")
    return aid if _XID.fullmatch(aid) else ""


def whole(item: Any) -> bool:
    """Is the control's whole name a word for a guest's Remove?"""
    from voxling.skills import calendar_change as ch
    from voxling.skills import google_calendar as gc

    return ch._flat(item.name) in gc._REMOVE_GUEST


def removes(items: list[Any]) -> list[Any]:
    """The buttons whose name is, begins with or ends with a word for a guest's Remove."""
    from voxling.skills import calendar_change as ch
    from voxling.skills import google_calendar as gc

    return [i for i in items if i.role == "button" and i.enabled
            and any(flat == word or flat.startswith(word + " ") or flat.endswith(" " + word)
                    for flat in [ch._flat(i.name)] for word in gc._REMOVE_GUEST)]


def _middle(item: Any) -> tuple[float, float]:
    x, y, w, h = item.screen_rect
    return x + w / 2, y + h / 2


def _old_rule(items: list[Any], first: Any) -> Any:
    """The Remove the skill took until the second real run: the nearest at the height of whatever named the guest first."""
    x, y, w, h = first.screen_rect
    fits = [i for i in removes(items) if abs(_middle(i)[1] - y - h / 2) <= max(h, 12)]
    return min(fits, key=lambda i: abs(i.screen_rect[0] - x - w)) if fits else None


def _second_rule(items: list[Any], line: Any) -> Any:
    """The one it took after that run and until the review of it: any Remove without one of Google's ids at the line's
    height, inside the line or up to four line heights beyond one of its ends (the nearest)."""
    x, y, w, h = line.screen_rect
    fits = []
    for i in removes(items):
        mx, my = _middle(i)
        away = max(x - mx, mx - (x + w), 0)
        if not google_id(i) and y <= my <= y + h and away <= max(4 * h, 96):
            fits.append((away, len(fits), i))
    return min(fits)[2] if fits else None


def steady(page: Any) -> tuple[list[Any], float | None]:
    """The page as it reads once it draws itself no more: three readings in a row with the same things at the same
    places, ``STEADY_GAP_S`` apart, within ``STEADY_S``. (What it read last, and after how many seconds it was steady:
    None when it never was.) A page goes on drawing itself anew for a while after a guest's line went."""
    begun = time.monotonic()
    items = page.read()
    keys, same = page.keys(items), 0
    while same < 2 and time.monotonic() - begun < STEADY_S:
        time.sleep(STEADY_GAP_S)
        items = page.read()
        now = page.keys(items)
        same, keys = (same + 1 if now == keys else 0), now
    return items, (round(time.monotonic() - begun, 1) if same >= 2 else None)


def question_answers(now: list[Any], fresh: list[Any], known: frozenset = frozenset()) -> tuple[list[Any], str]:
    """The buttons of the question that came up among what is new on the page (``fresh``, of the reading ``now``), and
    how they were told. A question of the real page is a window of its own on it, which the page gives before what is
    inside it: its answers are the new buttons after that window and inside its place. A window that has no size has
    them after it. Only a page that shows no such window has every new button for an answer, as until the fifth real run
    (24 Dec 2026): there the page had drawn itself anew, and 19 of its own buttons counted as answers.
    ``known``: (role, name) of everything that was on the page before. When there are still more buttons than a question
    has answers (a window as large as the page), the ones the page had before under the same name are left out: what a
    page draws anew it had before, and a question's answers it had not."""
    from voxling.skills import google_calendar as gc

    buttons = [i for i in fresh if i.role == "button" and i.enabled]
    boxes = [i for i in fresh if i.role == "window"]
    found, how = buttons, "every new button"
    if boxes:
        box = boxes[-1]  # the last one the page gives: a question that came up over another
        after = {id(i) for i in now[next(n for n, i in enumerate(now) if i is box) + 1:]}
        behind = [i for i in buttons if id(i) in after]
        _x, _y, w, h = box.screen_rect
        inside = [i for i in behind if w > 0 and h > 0 and gc._within(i, box.screen_rect)]
        if inside:
            found, how = inside, "inside the new window"
        elif behind:
            found, how = behind, "after the new window"
    if len(found) > 4 and known:
        named_new = [i for i in found if (i.role, i.name) not in known]
        if named_new:
            return named_new, how + ", new by its name"
    return found, how


def rows_facts(page: Any, items: list[Any], top: float | None = None) -> list[dict[str, Any]]:
    """The page's rows that have a name, as sizes and counts (never a name): how many words name each, whether it carries
    an address, whether it can be a guest's line (it is outside the page's boxes), its id of Google's if it has one, and
    how far below the guest's own line it stands. The third real run read one such row on a page with no guest, and two
    more than the guest's own once a guest was there: what they are, the next run tells."""
    from voxling.skills import google_calendar as gc

    lines = page.lines(items)
    out = []
    for i in [i for i in items if i.role == "row" and i.name.strip()][:8]:
        fact = {"width": int(i.screen_rect[2]), "height": int(i.screen_rect[3]), "words": len(i.name.split()),
                "with_an_address": bool(gc.addresses_in(i.name)), "can_be_a_guests": any(i is line for line in lines),
                "google_id": google_id(i)}
        if top is not None:
            fact["below_the_guests_line_px"] = int(i.screen_rect[1] - top)
        out.append(fact)
    return out


def line_facts(page: Any, items: list[Any], address: str) -> dict[str, Any]:
    """A listed guest's line, as counts, kinds and sizes: what names the guest, in the page's order; the line itself; and
    of every button that could be a Remove, where it is, how it is named (never the name; ``kind``: "named" = for this
    guest and nobody else, "bare" = the word alone), which one the skill takes and which ones its two first rules took."""
    from voxling.skills import google_calendar as gc

    named = page.naming(items, address)
    rows = [i for i in items if i.role == "row" and i.name.strip()]
    out: dict[str, Any] = {"named_by": [i.role for i in named][:8], "rows_on_the_page": len(rows),
                           "rows_that_can_be_a_guests": len(page.lines(items)),
                           "rows_with_an_address": sum(1 for i in rows if gc.addresses_in(i.name)),
                           "meeting_button": any(google_id(i) == MEETING_ID for i in items)}
    line = page.line_of(items, address)
    if line is None:
        return out
    x, y, w, h = line.screen_rect
    also = page.shown.get(address.casefold(), "")
    out["rows"] = rows_facts(page, items, y)

    def where(item: Any) -> list[Any]:
        mx, my = _middle(item)
        away = int(max(x - mx, mx - (x + w), 0))
        if not y <= my <= y + h:
            return ["not at its height", int(min(abs(my - y), abs(my - y - h)))]
        return ["inside the line", 0] if away == 0 else ["at its height, beyond an end", away]

    found = removes(items)[:8]
    takes, old, second = page.remove_of(items, address), _old_rule(items, named[0]), _second_rule(items, line)
    out.update(line={"role": line.role, "width": int(w), "height": int(h)},
               named_inside_the_line=sum(1 for i in named if i is not line and where(i)[0] == "inside the line"),
               removes=[{"where": where(i)[0], "px": where(i)[1], "whole_name": whole(i), "words": len(i.name.split()),
                         "names_the_guest": gc.names_guest(i.name, address, also),
                         "counts_as_theirs": gc.removes_guest(i.name, address, also),
                         "kind": gc.remove_kind(i.name, address, also), "google_id": google_id(i)} for i in found],
               takes=next((n for n, i in enumerate(found) if i is takes), None),
               the_rule_before_took=next((n for n, i in enumerate(found) if i is old), None),
               the_second_rule_took=next((n for n, i in enumerate(found) if i is second), None))
    return out


def after_facts(page: Any, items: list[Any], address: str, before: set[tuple]) -> dict[str, Any]:
    """After the guest's Remove: what still names the guest, whether a line still lists them, and the kinds of what is new
    on the page since (a note that says who was taken out would be a text, its Undo a button)."""
    fresh: dict[str, int] = {}
    for i in page.new(items, before):
        fresh[i.role] = fresh.get(i.role, 0) + 1
    return {"still_named_by": [i.role for i in page.naming(items, address)][:8], "still_listed": bool(page.listed(items, address)),
            "rows_on_the_page": sum(1 for i in items if i.role == "row" and i.name.strip()),
            "new_on_the_page": dict(sorted(fresh.items())), "meeting_button": any(google_id(i) == MEETING_ID for i in items),
            "removes": len(removes(items))}


class Seen:
    """What one step read of the page: counts and kinds, and which of the names Voxling knows were there."""

    def __init__(self) -> None:
        self.reads = {"page": 0, "controls": 0}
        self.roles: dict[str, int] = {}
        self.known: dict[str, bool] = {}
        self.ids: dict[str, str] = {}
        self.id_names: dict[str, list[Any]] = {}
        self.removes: dict[str, int] = {}
        self.roles_of: dict[str, dict[str, int]] = {}
        self.views: list[str] = []
        self.shapes: list[str] = []
        self.fields: dict[str, dict[str, Any]] = {}
        self.unknown: list[list[Any]] = []

    def page(self, got: Any) -> None:
        from voxling.skills import calendar_change as ch
        from voxling.skills import events
        from voxling.skills import google_calendar as gc

        items = list(getattr(got, "items", None) or ())
        self.reads["page"] += 1
        if not items:
            return
        sets = (("edit", gc._EDIT), ("delete", gc._DELETE | gc._REMOVE), ("close", gc._CLOSE), ("options", gc._MORE),
                ("send", gc._SEND), ("dont_send", gc._DONT_SEND), ("back", gc._BACK), ("ok", gc._OK),
                ("remove_guest", gc._REMOVE_GUEST))
        self.roles = {}
        for i in items:
            self.roles[i.role] = self.roles.get(i.role, 0) + 1
            aid = str(getattr(i, "automation_id", "") or "")
            if _XID.fullmatch(aid) and (aid in self.ids or len(self.ids) < 60):
                self.ids[aid] = i.role
                # Of a control with one of Google's ids: which of Voxling's names for a control its name is (none: ""), and
                # how long that name is. The Close of an event's own page (xCancelBu) was not found by name on 24 Dec 2026.
                flat = ch._flat(i.name)
                self.id_names[aid] = [next((key for key, names in sets if flat in names),
                                           "save" if events.save_button([i]) is not None else ""), len(flat), len(flat.split())]
        for key, names in sets:
            self.known[key] = self.known.get(key, False) or ch._pick(items, names) is not None
        self.known["save"] = self.known.get("save", False) or events.save_button(items) is not None
        # Buttons whose name is, or begins with, a word for a guest's Remove: the most that one read of the page had. The
        # skill pressed one that was not the guest's (24 Dec 2026), so how many there are, and whose, is worth knowing.
        found = removes(items)
        for key, n in (("named_so", sum(1 for i in found if whole(i))), ("begin_so", sum(1 for i in found if not whole(i))),
                       ("with_a_google_id", sum(1 for i in found if google_id(i)))):
            self.removes[key] = max(self.removes.get(key, 0), n)
        place = gc.place_of(str(getattr(got, "url", "") or ""))
        view = "not the calendar" if place is None else place.kind or "calendar"
        self.roles_of[view] = dict(self.roles)  # the last read of each kind of page (one ``roles`` hid the others)
        if not self.views or self.views[-1] != view:
            self.views.append(view)
        built = shape(str(getattr(got, "url", "") or ""))
        if built not in self.shapes and len(self.shapes) < 8:
            self.shapes.append(built)

    def controls(self, got: list[Any]) -> None:
        from voxling.skills import calendar_change as ch
        from voxling.skills import google_calendar as gc

        self.reads["controls"] += 1
        form = ch._form_fields(got)
        mine = {id(e): key for key, e in form.items()}
        for key, names in (("guests", gc._GUEST_FIELD), ("place", gc._PLACE_FIELD), ("description", gc._NOTES_FIELD)):
            e = next((e for e in got if e.role in gc._FIELD_ROLES and ch._flat(e.name) in names), None)
            if e is not None:
                mine[id(e)] = key
        for e in got:
            key = mine.get(id(e))
            if key is not None:
                value, name = " ".join(str(e.value or "").split()), " ".join(str(e.name or "").split())
                fact = self.fields.setdefault(key, {"role": e.role, "had_focus": False})
                fact["had_focus"] = fact["had_focus"] or bool(getattr(e, "focused", False))
                # "its state": a combo box that opens a list reads, empty, as "collapsed" (``google_calendar.text_in``). The
                # real guests and place boxes read so on 24 Dec 2026, when this still said "a text" of them.
                fact["reads"] = "nothing" if not value else "its own name" if value == name else \
                    "its state" if not gc.text_in(e) else "a text"
            elif e.role in gc._FIELD_ROLES:
                # Not its name: how long it is, in which script, and which of Voxling's own words for a field it holds
                flat = ch._flat(e.name)
                has = [key for key, names in (("guests", gc._GUEST_FIELD), ("place", gc._PLACE_FIELD),
                                              ("description", gc._NOTES_FIELD)) if any(word in flat for word in names)]
                what = [e.role, len(str(e.name or "")), _script(str(e.name or "")), has]
                if what not in self.unknown and len(self.unknown) < 12:
                    self.unknown.append(what)

    def told(self) -> dict[str, Any]:
        return {"reads": self.reads, "views": self.views[-8:], "addresses": self.shapes, "roles": dict(sorted(self.roles.items())),
                "known": {k: v for k, v in sorted(self.known.items()) if v}, "ids": dict(sorted(self.ids.items())),
                "id_names": dict(sorted(self.id_names.items())), "removes": self.removes,
                "roles_of": {view: dict(sorted(roles.items())) for view, roles in sorted(self.roles_of.items())},
                "fields": self.fields, "other_fields": self.unknown}


class Watch:
    """The skill's own hands, with every reading of the page counted for the result. They read and touch only the
    windows the check may use (``allowed``: the named browser's windows whose title says Google Calendar), and never
    the titles of a window's tabs."""

    def __init__(self, inner: Any, book: "Book", allowed: Any = None, guests: bool = False) -> None:
        self._inner, self._book, self._allowed, self._guests = inner, book, allowed, guests
        self._kind = ""  # the kind of page that was read last ("eventedit": an event's own page)

    def _in_guest_step(self) -> bool:
        """Is a step that may reach the guests field running? Its name begins with "guest": the guests step, and any
        further one of that kind."""
        return str(self._book.step.get("step") or "").startswith("guest ") and self._book.step.get("state") == "running"

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def _mine(self, hwnd: int) -> bool:
        ok = self._allowed is None or hwnd in self._allowed()
        if not ok:
            self._book.data["refused_windows"] = self._book.data.get("refused_windows", 0) + 1
        return ok

    def tabs(self, hwnd: int) -> list[str]:
        return []  # no titles of tabs, of any window

    def to_tab(self, hwnd: int, fits: Any) -> bool:
        return False  # the calendar is in front in its window, or the check does not use that window

    def front(self, hwnd: int) -> Any:
        return self._inner.front(hwnd) if self._mine(hwnd) else False

    # Without ``--guest-field`` nothing reaches the guests field, whatever a step asks for: no text is put in it, the
    # focus is not put on it, Enter (which the skill presses for a guest only) is not pressed, and no address is typed.
    # With it, that holds for every step but the guests step itself (until the review of 24 Dec 2026 the flag took the
    # guard off the whole run).

    def _no_guest(self, what: str) -> bool:
        if self._guests and self._in_guest_step():
            return False
        self._book.data["guest_steps_refused"] = self._book.data.get("guest_steps_refused", 0) + 1
        self._book.data.setdefault("notes", []).append(f"a step for a guest was refused ({what}): --guest-field was not given")
        return True

    def _guest_field(self, item: Any) -> bool:
        from voxling.skills import calendar_change as ch
        from voxling.skills import google_calendar as gc

        return ch._flat(str(getattr(item, "name", "") or "")) in gc._GUEST_FIELD

    def fill(self, item: Any, text: str) -> Any:
        if (self._guest_field(item) or "@" in str(text)) and self._no_guest("fill"):
            return None
        return self._inner.fill(item, text)

    def leave(self, item: Any) -> Any:
        if self._guest_field(item) and self._no_guest("focus"):
            return None
        return self._inner.leave(item)

    def press(self, item: Any, *args: Any, **kw: Any) -> Any:
        from voxling.skills import calendar_change as ch
        from voxling.skills import google_calendar as gc

        from voxling.skills import events

        flat = ch._flat(str(getattr(item, "name", "") or ""))
        # A guest's own Remove is a button of an event's own page. The card's Delete, on the calendar, is called by the
        # same word in Spanish, French and Arabic: refused as a guest's Remove, it left the check's event behind there.
        if self._kind == "eventedit" and getattr(item, "role", "") == "button" \
                and any(flat == word or flat.startswith(word + " ") or flat.endswith(" " + word) for word in gc._REMOVE_GUEST) \
                and self._no_guest("Remove"):
            return False  # the check takes nobody out of an event
        if self._in_guest_step() and events.save_button([item]) is not None:
            self._book.step["save_tried"] = True  # nothing of the guests step is ever saved, whatever asks for it
            return False
        return self._inner.press(item, *args, **kw)

    def enter(self, hwnd: int) -> bool:
        if self._no_guest("Enter"):
            return False
        if not self._mine(hwnd):
            return False
        # Enter goes to whatever has the focus. On a Save it would save the guests step's page: the focus is read first.
        from voxling.skills import events

        try:
            on_save = any(getattr(e, "focused", False) and events.save_button([e]) is not None for e in self._inner.fields(hwnd))
        except Exception:  # noqa: BLE001 - not known where the focus is: no key
            on_save = True
        if on_save:
            self._book.step["save_tried"] = True
            return False
        return bool(self._inner.enter(hwnd))

    def write(self, hwnd: int, text: str, *args: Any, **kw: Any) -> bool:
        if "@" in str(text) and self._no_guest("keys"):
            return False
        return bool(self._mine(hwnd) and self._inner.write(hwnd, text, *args, **kw))

    def page(self, hwnd: int, page_only: bool = False) -> Any:
        if not self._mine(hwnd):
            from voxling.win.uia import PageItems

            return PageItems(error="not a window of this check")
        got = self._inner.page(hwnd, page_only)
        try:
            from voxling.skills import google_calendar as gc

            place = gc.place_of(str(getattr(got, "url", "") or ""))
            self._kind = "" if place is None else place.kind or "calendar"
            self._book.seen.page(got)
        except Exception:  # noqa: BLE001 - the count never gets in the skill's way
            pass
        return got

    def fields(self, hwnd: int) -> list[Any]:
        if not self._mine(hwnd):
            return []
        got = self._inner.fields(hwnd)
        try:
            self._book.seen.controls(list(got))
        except Exception:  # noqa: BLE001
            pass
        return got


class Book:
    """The result: written after every step, so that a run that is cut off still says how far it came."""

    def __init__(self, out: Path, title: str, day: date, real: bool) -> None:
        self.out, self.names, self.begun = out, [title, title + " B"], time.monotonic()
        self.day = day
        self.seen = Seen()
        self.step: dict[str, Any] = {}
        self.data: dict[str, Any] = {
            "check": "google_calendar", "format": 2, "real": real, "started": datetime.now().isoformat(timespec="seconds"),
            "title": title, "day": day.isoformat(), "outcome": "running", "seconds": 0.0, "browser": "", "tabs_opened": 0,
            "steps": [], "left_behind": [], "open_pages": [], "log": []}
        self._lock = threading.Lock()

    def begin(self, name: str) -> None:
        self.seen, self._t = Seen(), time.monotonic()
        self.step = {"step": name, "state": "running", "seconds": 0.0}
        self.data["steps"].append(self.step)
        self.write()

    def end(self, state: str, **more: Any) -> None:
        self.step.update(state=state, seconds=round(time.monotonic() - self._t, 1), **more)
        self.step["page"] = self.seen.told()
        print(f"  {self.step['step']:12} {state:14} {self.step['seconds']:5.1f} s", flush=True)
        self.write()

    def skip(self, name: str, why: str) -> None:
        self.data["steps"].append({"step": name, "state": "skipped", "seconds": 0.0, "why": why})
        print(f"  {name:12} skipped        ({why})", flush=True)
        self.write()

    def clean(self, text: Any) -> str:
        """A line of the skill's own for the result, with nothing in it that an event which was there before could have
        given: this run's title as <title>; nothing of an event's card; nothing that the line quotes (in any kind of
        quotes) but this run's own title; no address and no link; no day and no time but this run's own; and no word
        that is not a word of the skills' own source (``vocabulary``)."""
        from voxling.skills.when import long_day

        text = str(text or "").split(" It says:")[0]
        for name in sorted(self.names, key=len, reverse=True):
            text = re.sub(re.escape(name), _OWN, text, flags=re.I)
        text = _QUOTED.sub(lambda m: m[0] if m[0][1:-1] == _OWN else "…", text)
        text = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "<address>", text)
        text = re.sub(r"https?://\S+", "<link>", text)
        own_day = long_day(self.day)
        text = re.sub(r"\b[^\W\d_]+ \d{1,2} [^\W\d_]+ \d{4}\b", lambda m: m[0] if m[0] == own_day else "<another day>", text)
        text = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", lambda m: m[0] if m[0] == self.day.isoformat() else "<another day>", text)
        text = re.sub(r"\b\d{1,2}:\d{2}\b", lambda m: m[0] if m[0] in (START, LATER) else "<another time>", text)
        known = vocabulary()
        text = re.sub(r"[^\W\d_]+", lambda m: m[0] if m[0].casefold() in known else "…", text)
        text = re.sub(r"…(?:[\s,;:'’\"-]*…)+", "…", text)
        return text.replace(_OWN, "<title>")[:400]

    def write(self) -> None:
        with self._lock:
            self.data["seconds"] = round(time.monotonic() - self.begun, 1)
            tmp = self.out.with_suffix(self.out.suffix + ".part")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.out)


class _Lines(logging.Handler):
    """The skill's own log lines for the result. They hold counts, kinds, states and times, by the app's own rule."""

    KEEP = ("voxling.skills.google_calendar", "voxling.skills.calendar_change", "voxling.skills.calendar_check",
            "voxling.skills.events", "voxling.skills.event_form", "voxling.skills.runner", "voxling.skills.web",
            "voxling.skills.browsers")

    def __init__(self, book: Book) -> None:
        super().__init__(logging.INFO)
        self.book = book

    def emit(self, record: logging.LogRecord) -> None:
        if record.name in self.KEEP and len(self.book.data["log"]) < 300:
            at = round(time.monotonic() - self.book.begun, 1)
            self.book.data["log"].append(f"{at:6.1f} {record.name.rsplit('.', 1)[-1]}: {self.book.clean(record.getMessage())}")


# --------------------------------------------------------------------------- the steps


class Check:
    def __init__(self, book: Book, runner: Any, day: date, title: str, browser: str) -> None:
        self.book, self.runner, self.day, self.browser = book, runner, day, browser
        self.first, self.second = title, title + " B"
        self.title, self.at = title, START
        self.account, self.app = "", ""
        self.gone = False  # its event was read to be off the calendar again
        self.end = book.begun + LIMIT_S

    def left(self, reserve: float = RESERVE_S) -> float:
        return self.end - reserve - time.monotonic()

    async def call(self, step: str, name: str, words: str, args: dict[str, Any], *, yes: str = "", seconds: float = 0.0,
                   look: Any = None) -> dict:
        """One call of a skill, as the app makes it. ``yes``: the one question that gets a yes deletes the event with this
        title; every other question gets a no. ``look``: is shown each question before it is answered, to count what
        is on it; it changes no answer."""
        from voxling.skills.runner import DraftTracker

        asked: list[dict[str, str]] = []

        async def confirm(request: dict) -> bool:
            kind, text = str(request.get("kind") or ""), str(request.get("title") or "")
            ok = bool(yes) and kind == "delete" and yes.casefold() in text.casefold()
            asked.append({"kind": kind or "?", "answer": "yes" if ok else "no"})
            if look is not None:
                try:
                    look(request)
                except Exception:  # noqa: BLE001 - a count that fails never changes the answer
                    pass
            return ok

        self.book.begin(step)
        self.runner.drafts = DraftTracker(words)
        full = {**args, "app": "google", **({"browser": self.browser} if self.browser else {})}
        try:
            got = await asyncio.wait_for(self.runner.call(name, full, mode="background", confirm=confirm),
                                         max(5.0, min(STEP_S, seconds or self.left())))
        except asyncio.TimeoutError:
            self.book.end("timeout", asked=asked)
            await asyncio.sleep(2.0)  # the hands of the step that was cut off let go before the next one starts
            await self.cut_off(step)
            return {"status": "timeout"}
        except Exception as exc:  # noqa: BLE001 - a step that fails is named, and never skips the deletion
            self.book.end("error", asked=asked, why=type(exc).__name__)
            await self.cut_off(step)
            return {"status": "error"}
        status, verified = str(got.get("status") or ""), got.get("verified")
        data = got.get("data") if isinstance(got.get("data"), dict) else {}
        state = "done" if status == "done" and verified is True else "not confirmed" if status == "done" else status or "failed"
        more: dict[str, Any] = {"status": status, "verified": verified, "asked": asked,
                                "facts": {k: v for k, v in data.items() if isinstance(v, (bool, int, float))}}
        if state != "done":
            more["why"] = self.book.clean(got.get("summary"))
            if "page is open" in str(got.get("summary") or "") or "form is open" in str(got.get("summary") or ""):
                self.book.data["open_pages"].append(step)  # a tab with the unsaved page of its own event
        self.book.end(state, **more)
        return got

    async def cut_off(self, step: str) -> None:
        """After a step that ran out of time or failed: is the page of an event open in a window of the check? Then it is
        named (``open_pages``): what was typed on it is not saved. Read only; when it can't be read, the page is named as
        perhaps open. (Until the review of 24 Dec 2026 such a step ended with "nothing is left" while its page was open.)"""
        from voxling.skills import google_calendar as gc

        def work(hands: Any, _stop: threading.Event) -> bool:
            for window in gc._browser_windows()[:4]:
                place = gc.place_of(str(getattr(hands.page(window.hwnd, True), "url", "") or ""))
                if place is not None and place.kind == "eventedit":
                    return True
            return False

        try:
            is_open: bool | None = await asyncio.wait_for(gc._with_hands(work), 8.0)
        except Exception:  # noqa: BLE001 - "not known" is an answer
            is_open = None
        if is_open is not False and step not in self.book.data["open_pages"]:
            self.book.data["open_pages"].append(step if is_open else f"{step} (perhaps: the page could not be read)")
        self.book.write()

    async def mine(self) -> list[tuple[str, str]] | None:
        """Read-only: (title, start) of every event on the day that carries a title of this run. None: the calendar
        could not be read."""
        from voxling.skills import google_calendar as gc

        seconds = max(3.0, min(25.0, self.end - time.monotonic() - 2.0))

        def work(hands: Any, stop: threading.Event) -> Any:
            page = gc.Page(hands, 0, {"title": self.title, "day": self.day.isoformat(), "at": self.at, "which": ""}, True, stop,
                           seconds=seconds)
            # The check is given a window only while its title says Google Calendar, and a title can come a moment after
            # its page. One look at that moment said "the calendar could not be read", and the check stopped with its
            # event left behind (seen on the stand-in in Chrome, 24 Dec 2026). So its window is waited for, never guessed.
            begun = time.monotonic()
            while not page.attach():
                if time.monotonic() - begun >= min(WINDOW_S, seconds) or stop.wait(0.25):
                    return None
            lag = round(time.monotonic() - begun, 1)
            if lag >= 0.3:
                self.book.data["waited_for_its_window"] = max(lag, self.book.data.get("waited_for_its_window", 0.0))
            got = page.find(self.title, self.day, self.at)
            if got.state == "unknown":
                return None
            self.app = str(getattr(page.window, "app", "") or "").lower()
            self.book.data["browser"] = self.app
            if page.place is not None and page.place.account:
                self.account = page.place.account
            out: dict[tuple, tuple[str, str]] = {}
            for name in (self.second, self.first):  # the longer one first: an event is counted once
                for e in page.entries(name, self.day):
                    out.setdefault((e.at, tuple(e.item.screen_rect)), (name, e.at))
                    # How its own line is built (its own event's line only): its role, how many parts, which of them were read.
                    self.book.data["own_line"] = {"role": e.item.role, "parts": len(re.split(r"[,،]", e.item.name)),
                                                  "start_read": bool(e.at), "day_read": e.day is not None,
                                                  "minutes_read": bool(e.minutes)}
            return list(out.values())

        try:
            return await asyncio.wait_for(gc._with_hands(work), seconds + 3.0)
        except Exception as exc:  # noqa: BLE001 - "could not be read" is an answer
            self.book.data.setdefault("notes", []).append(f"a look at the day failed ({type(exc).__name__})")
            return None

    async def only_one(self, before: str) -> bool:
        """Is exactly one event of this run on its day? Its title and start are taken from the calendar. Else the check
        stops: nothing more is changed."""
        found = await self.mine()
        if found is not None and len(found) == 1:
            self.title, self.at = found[0]
            return True
        why = "the calendar could not be read" if found is None else "it is not on its day" if not found else \
            f"{len(found)} events carry a title of this run"
        self.book.skip(before, f"stopped: {why}")
        self.book.data["stopped"] = {"before": before, "why": why, "events_of_this_run": None if found is None else len(found)}
        return False

    async def change(self, step: str) -> None:
        when = when_words(self.day, self.at)
        if step == "rename":
            words, args = f"Rename the event {self.title} on {when} to {self.second}", {"new_title": self.second}
        elif step == "move":
            new = when_words(self.day, LATER)
            words, args = f"Move the event {self.title} on {when} to {new}", {"new_when": new}
        elif step == "place":
            words, args = f"Set the location of the event {self.title} on {when} to {PLACE}", {"location": PLACE}
        else:
            text = f"Made by Voxling's own check {self.first[-6:]}. It is deleted again."
            words, args = f"Set the description of the event {self.title} on {when} to: {text}", {"details": text}
        from voxling.skills import events

        got = await self.call(step, events.NAME, words, {"action": "change", "title": self.title, "when": when, **args})
        if got.get("status") == "done" and got.get("verified") is True:
            self.title, self.at = (self.second, self.at) if step == "rename" else (self.title, LATER) if step == "move" else \
                (self.title, self.at)

    async def guest_field(self) -> None:
        """Only with ``--guest-field``: a made-up address in the guests field of this run's own event, read, removed
        again, and the page left without saving."""
        from voxling.core.config import Settings
        from voxling.skills import calendar_change as ch
        from voxling.skills import google_calendar as gc
        from voxling.skills import guests
        from voxling.skills.base import SkillContext

        address = f"voxling-test-{self.first[-6:].lower()}@example.com"
        self.book.begin("guest field")
        base = {"action": "change", "app": "google", "title": self.title, "day": self.day.isoformat(), "at": self.at, "which": "",
                "new_title": self.title, "tell": False}
        plan = await gc.plan(dict(base), {}, SkillContext(settings=getattr(self.runner, "settings", None) or Settings(), request=""))
        if "error" in plan or "ask" in plan or not plan.get("hwnd"):
            self.book.end("failed", why="the event was not found for it")
            return

        facts: dict[str, Any] = {"field": False, "added": False, "removed": False, "page_closed": False}
        let_go = threading.Event()  # the step's own hands are off the page

        def fact(name: str, get: Any) -> None:
            """A fact for the result. One that can't be worked out is named, and never gets in the way of closing the page."""
            try:
                facts[name] = get()
            except ch.Stuck:
                raise
            except Exception as exc:  # noqa: BLE001
                facts[name] = {"failed": type(exc).__name__}

        def work(hands: Any, stop: threading.Event) -> None:
            try:
                page = gc._page(hands, plan, stop)
                before: set[tuple] | None = None
                try:
                    page.to_form(page.open())
                    facts["field"] = page.named(gc._GUEST_FIELD) is not None
                    first = page.read()
                    fact("before", lambda: {"rows_on_the_page": sum(1 for i in first if i.role == "row" and i.name.strip()),
                                            "rows": rows_facts(page, first), "removes": len(removes(first)),
                                            "meeting_button": any(google_id(i) == MEETING_ID for i in first)})
                    # Does the page say which account it is signed in to (yes or no, never the address)? After Save the
                    # skill holds an address on an event's card for the user's own only where the page or the card says so.
                    fact("account_named", lambda: bool(guests.account_of(first)))
                    # The gate that keeps a screen job from typing a guest here (``core.guest_field``): does it know
                    # this page by its address, find the guests field, and read the empty field as empty?
                    fact("gate", lambda: gate_facts(page, address))
                    facts["added"] = page.add_guest(address)
                    items = page.read()
                    facts["listed_as"] = "another name" if page.shown else "its address"
                    fact("rows", lambda: sorted({i.role for i in page.naming(items, address)}))
                    fact("line", lambda: line_facts(page, items, address))
                    # What the skill reads on a NEW event's form before it presses Save (``guests.form_read``): with
                    # the made-up address as the one approved guest, would this page's guest list pass? In counts and
                    # yes or no, never an address; nothing is pressed for it.
                    fact("form_before_save", lambda: form_facts(page, items, address))
                    fact("gate_with_the_guest", lambda: gate_facts(page, address))  # and reads the guest in the list
                    before = page.keys(items)
                    facts["removed"] = page.remove_guest(address)
                except ch.Stuck as exc:
                    facts["why"] = self.book.clean(str(exc).replace(address, "<address>"))
                facts["took_out"] = page.took_out
                # Each try to take the guest out: how (a press, a press with the focus on the line, Enter with the focus on
                # the button), whether the line went, and after how many seconds; and whether the focus was read on the button.
                fact("removal", lambda: dict(page.removal))
                try:
                    if before is not None:
                        now = page.read()
                        fact("after", lambda: after_facts(page, now, address, before))
                        if not facts["removed"]:
                            # How the line reads now that the focus was put on it: a Remove that came with the focus and
                            # was not taken is told here by where it is and how it is named, in counts.
                            fact("line_after", lambda: line_facts(page, now, address))
                            fact("focus_on_the_line", lambda: any(
                                e.focused and e.role not in gc._FIELD_ROLES and gc.names_guest(str(e.name or ""), address)
                                for e in page.hands.fields(page.hwnd)))
                    # What the calendar suggests for a name, in counts and kinds. Also when the guest's Remove did not
                    # work (24 Dec 2026, the first run with this flag): the field itself is empty again once the address
                    # is a guest, and the page is left without saving either way.
                    if facts["added"]:
                        try:
                            facts["suggestions"] = suggestions(page, GUEST_NAME)
                        except ch.Stuck:
                            facts["suggestions"] = {"typed": "stuck"}
                    facts.update(self._close(page))
                except ch.Stuck:
                    pass
                fact("hands", page.hands.told)
            finally:
                let_go.set()

        state, why = "", ""
        try:
            await asyncio.wait_for(gc._with_hands(work), max(5.0, min(STEP_S, self.left())))
        except asyncio.TimeoutError:
            state = "timeout"
        except Exception as exc:  # noqa: BLE001 - whatever it was: the page is closed all the same, and the event deleted
            state, why = "error", type(exc).__name__
        if state:
            # The step did not get to closing the page of its own event, where the made-up guest may be typed in: that is
            # done now, without saving, once the step's own hands are off the page. (Until the review of 24 Dec 2026 such
            # a step ended as "timeout" with the page open, unsaved, and named nowhere.)
            await asyncio.to_thread(let_go.wait, LET_GO_S)

            def close(hands: Any, stop: threading.Event) -> dict[str, Any]:
                page = gc._page(hands, plan, stop)
                page.read()
                if page.place is None or page.place.kind != "eventedit":
                    return {"page_closed": True, "page_was_open": False}
                return {**self._close(page), "page_was_open": True}

            try:
                facts.update(await asyncio.wait_for(gc._with_hands(close), CLOSE_S))
            except Exception as exc:  # noqa: BLE001
                facts.update(page_closed=False, close_failed=type(exc).__name__)
        if self.book.step.get("save_tried"):
            facts["save_tried"] = True
        if not facts["page_closed"]:
            self.book.data["open_pages"].append("guest field")
        ok = facts["added"] and facts["removed"] and not facts.get("save_tried")
        self.book.end(state or ("done" if ok else "failed"), facts=facts, **({"why": why} if why else {}))

    async def people(self) -> None:
        """Only with ``--people``: are saved people found by a name that is said in another writing than it was saved in,
        with no address asked for? Two made-up people are saved in a people list of the check's own, an event is asked
        for with their first names, and the skill's question is counted and answered no. Nothing is saved."""
        from voxling.core import guest_card
        from voxling.core import people as P
        from voxling.skills import events

        folder = Path(tempfile.mkdtemp(prefix="voxling-real-check-people-"))
        profile_list = P.store_path
        P.store_path = lambda: folder / "people.json"  # the check's own list: the profile's is neither read nor written
        cards: list[dict[str, Any]] = []
        when = when_words(self.day, START)
        try:
            P.PeopleStore().add_many([P.Person(name, address) for name, address in PEOPLE])
            got = await self.call(
                "people", events.NAME,
                f"Create an event called {self.first} in my Google calendar on {when} with {PEOPLE_SAID[0]} and {PEOPLE_SAID[1]}",
                {"action": "make", "title": self.first, "when": when, "attendees": list(PEOPLE_SAID)},
                seconds=max(10.0, self.left(8.0)), look=lambda request: cards.append(guest_card.of(request) or {}))
        finally:
            P.store_path = profile_list
            shutil.rmtree(folder, ignore_errors=True)
        step = self.book.step  # ended by ``call``: a question that got a no is "declined" there
        asked = step.get("asked") or []
        shown = [g for g in ((cards[0].get("guests") or ()) if cards else ()) if isinstance(g, dict)]
        from_list = [g for g in shown if g.get("state") == "ok" and g.get("source") == "list"]
        right = len(from_list) == len(PEOPLE) and [g.get("address") for g in shown] == [address for _name, address in PEOPLE]
        after = await self.mine()
        facts = {"saved_in_its_own_list": len(PEOPLE), "said": len(PEOPLE_SAID), "questions": len(asked),
                 "answered_yes": sum(1 for a in asked if a.get("answer") == "yes"), "guests_on_the_question": len(shown),
                 "with_an_address_from_the_list": len(from_list), "each_is_the_saved_person": right,
                 "events_of_this_run_after": None if after is None else len(after)}
        if after is None:
            self.book.data["left_behind"].append(f'perhaps "{self.first}" on {self.day.isoformat()} (the day could not be read '
                                                 "after the people step)")
        elif after:
            self.gone = False
            self.book.data["left_behind"].append(f'"{after[0][0]}" on {self.day.isoformat()} at {after[0][1]} (after the people '
                                                 "step, whose question got a no)")
        if step.get("state") not in ("timeout", "error"):
            came_out = right and len(asked) == 1 and not facts["answered_yes"] and got.get("status") == "declined" and after == []
            step["state"] = "done" if came_out else "an event is on the day" if after else "not as expected"
            if came_out:
                step.pop("why", None)  # the no was the answer the check gave
        step["facts"] = facts
        print(f"  {'people':12} {step['state']:14} ({len(from_list)} of {len(PEOPLE)} found in the list; the question got a no)",
              flush=True)
        self.book.write()

    async def guest_lookup(self) -> None:
        """Only with ``--guest-field --guest-lookup``: the skill's own look-up of a guest it has no address for
        (``skills.guests.lookup``), with the made-up name. A blank new-event page is opened, the name is typed in its
        guests field, the list under it is counted, the field is emptied and the page is closed. Nothing is saved."""
        from voxling.core.config import Settings
        from voxling.skills import guests
        from voxling.skills.base import SkillContext

        self.book.begin("guest lookup")
        ctx = SkillContext(settings=getattr(self.runner, "settings", None) or Settings(), request="")
        # In the browser the check itself works in (``--browser``), like every other step: never in another one.
        named = {"browser": self.browser} if self.browser else {}
        try:
            out, looked = await asyncio.wait_for(
                guests.lookup([guests.Guest(GUEST_NAME)], {"app": "google", **named}, ctx, browser=self.browser or None),
                max(5.0, min(STEP_S, self.left())))
        except asyncio.TimeoutError:
            self.book.data["open_pages"].append("guest lookup")  # it may be: nobody saw it close
            self.book.end("timeout")
            await asyncio.sleep(2.0)
            return
        one = out[0]
        facts = {"page": looked.page, "why": self.book.clean(looked.why), "typed": [t or "no field" for t in looked.typed],
                 "with_address": looked.rows, "without_address": looked.nameless, "still_changing": looked.restless,
                 "taken": looked.took, "to_choose_from": len(one.options), "state": one.state}
        if looked.page in ("open", "lost"):  # lost: a tab was opened and its page was never seen
            self.book.data["open_pages"].append("guest lookup")
        # Done: the page came, showed its guests field, was emptied and closed again. Who a made-up name fits is told in
        # the counts; nobody is called that, so on the real calendar nobody is taken.
        self.book.end("done" if looked.page == "closed" and not looked.why else "failed", facts=facts)

    @staticmethod
    def _close(page: Any) -> dict[str, Any]:
        """Close the page of this run's own event, never Save. A page that asks whether to discard what was not saved
        gets Discard: one button of the question that came up, known by its whole name, and nothing else. What is new
        on the page is told from a reading made once the page draws itself no more (``steady``), and the question's
        answers are the buttons of its own window (``question_answers``): the fifth real run pressed no Discard, since
        the page had drawn itself anew after the guest went and 19 of its own buttons counted as answers."""
        from voxling.skills import calendar_change as ch
        from voxling.skills import google_calendar as gc

        items, steady_s = steady(page)
        was, had = page.keys(items), frozenset((i.role, i.name) for i in items)  # what was on it, by place and by name
        out: dict[str, Any] = {"close_by_name": ch._pick(items, gc._CLOSE) is not None,
                               "close_by_id": any(google_id(i) == gc._CLOSE_ID for i in items), "steady_after_s": steady_s}
        page.leave_page()
        if not page.left:
            now = page.read()
            fresh = page.new(now, was)
            kinds: dict[str, int] = {}
            for i in fresh:
                kinds[i.role] = kinds.get(i.role, 0) + 1
            answers, how = question_answers(now, fresh, had)
            discard = [i for i in answers if ch._flat(i.name) in ch._words(*DISCARD)]
            # A question has two answers at least. A lone new button of that name can be a note's Dismiss ("Ignorer" and
            # "Negeren" mean both): it is not pressed.
            known = len(discard) == 1 and 2 <= len(answers) <= 4
            out["asked_on_close"] = {"new_on_the_page": dict(sorted(kinds.items())), "discard_known": known, "answers": len(answers),
                                     "answers_by": how}
            if known and page.hands.press(discard[0]) is not False and page.until(lambda _items: page.back_there(), LATE_CLOSE_S):
                page.left, out["discarded"] = True, True
            elif not answers and page.until(lambda _items: page.back_there(), LATE_CLOSE_S):
                page.left, out["closed_late"] = True, True  # it asked nothing, and took longer than a card takes to open
        out["page_closed"] = bool(page.left)
        return out

    async def bin(self) -> None:
        """Read-only: how many lines of Google's bin carry this run's code. The address of the bin is a guess."""
        from voxling.skills import browsers
        from voxling.skills import google_calendar as gc

        self.book.begin("bin")
        code = self.first[-6:].casefold()
        if gc.HOST != "calendar.google.com" or not self.app:
            self.book.end("skipped", why="only on the real calendar" if self.app else "the browser is not known")
            return

        def work(hands: Any, stop: threading.Event) -> dict[str, Any]:
            browser = next((b for b in browsers.installed() if b.key == self.app), None)
            if browser is None:
                return {"read": False, "why": "the browser is not known"}
            ok, _detail = browsers.launch(browser, f"{gc.HOME}/u/{self.account or '0'}/r/trash")
            if not ok:
                return {"read": False, "why": "the bin's page did not open"}
            end, last, same = time.monotonic() + 12.0, -1, 0
            while time.monotonic() < end and not stop.is_set():
                time.sleep(BIN_GAP_S)
                for window in [w for w in gc._browser_windows() if str(getattr(w, "app", "")).lower() == self.app][:3]:
                    page = hands.page(window.hwnd, True)
                    if "/r/trash" not in str(getattr(page, "url", "") or ""):
                        continue
                    n = len(page.items)
                    same = same + 1 if n == last else 0
                    last = n
                    if same >= 2:
                        return {"read": True, "items": n, "with_this_code": sum(code in i.name.casefold() for i in page.items)}
                    break
            return {"read": False, "why": "the bin's page was not read in time"}

        try:
            facts = await asyncio.wait_for(gc._with_hands(work), 16.0)
        except Exception as exc:  # noqa: BLE001
            facts = {"read": False, "why": type(exc).__name__}
        if facts.get("with_this_code"):
            self.book.data["left_behind"].append(f'"{self.title}" {IN_BIN}')
        self.book.end("done" if facts.get("read") else "not read", facts=facts)

    async def run(self, guest_field: bool, bin_: bool, guest_lookup: bool = False, people: bool = False) -> None:
        from voxling.skills import events

        book, when = self.book, when_words(self.day, START)
        made = await self.call("make", events.NAME, f"Create an event called {self.title} in my Google calendar on {when}",
                               {"action": "make", "title": self.title, "when": when})
        if isinstance(made.get("data"), dict) and made["data"].get("ask_browser"):
            book.data["outcome"] = "no browser was chosen: open Google Calendar in one, or name it with --browser"
            return
        found = await self.mine()
        if not found:
            if found is None:  # it may be there all the same: its title says where to look
                book.data["outcome"] = "the calendar could not be read"
                book.data["left_behind"].append(f'perhaps "{self.title}" on {self.day.isoformat()} (the calendar could not be read)')
            elif made.get("status") == "done" and "NOT saved" not in str(made.get("summary") or ""):  # Save was pressed
                book.data["outcome"] = "the event is not on its day"
                book.data["left_behind"].append(f'perhaps "{self.title}" on another day than {self.day.isoformat()} (Save was '
                                                "pressed, and it is not on its day)")
            else:
                book.data["outcome"] = "the event was not made"
                if "make" not in book.data["open_pages"]:
                    book.data["open_pages"].append("make")
            return
        if len(found) > 1:
            book.data["outcome"] = "stopped"
            book.data["stopped"] = {"before": "look", "why": f"{len(found)} events carry a title of this run"}
            book.data["left_behind"].append(f'"{self.title}" on {self.day.isoformat()}: {len(found)} of them, not touched')
            return
        self.title, self.at = found[0]
        book.data["made"] = True
        book.begin("look")
        again = await self.mine()
        book.end("done" if again == found and found[0] == (self.first, START) else "not as asked",
                 facts={"events_of_this_run": None if again is None else len(again), "at_the_asked_time": found[0][1] == START})
        for step in ("open", *CHANGES, "guest field"):
            if step == "guest field" and not guest_field:
                continue
            if self.left() < 10.0:
                book.skip(step, "no time left: the deletion comes first")
                continue
            if not await self.only_one(step):
                book.data["outcome"] = "stopped"
                break
            when = when_words(self.day, self.at)
            try:
                if step == "open":
                    await self.call(step, events.NAME, f"Open the event {self.title} on {when} in my Google calendar",
                                    {"action": "open", "title": self.title, "when": when})
                elif step == "guest field":
                    await self.guest_field()
                else:
                    await self.change(step)
            except Exception as exc:  # noqa: BLE001 - named, and the deletion still comes
                if self.book.step.get("step") == step and self.book.step.get("state") == "running":
                    self.book.end("error", why=type(exc).__name__)
                else:
                    self.book.data.setdefault("notes", []).append(f"the step {step} failed ({type(exc).__name__})")
                await self.cut_off(step)
        # The deletion: of exactly one event with a title of this run, or of none.
        found = await self.mine()
        if found is None or len(found) != 1:
            why = "the calendar could not be read" if found is None else "it is not there any more" if not found else \
                f"{len(found)} events carry a title of this run"
            book.skip("delete", why)
            if found is None or found:
                book.data["left_behind"].append(f'"{self.title}" on {self.day.isoformat()} ({why})')
            book.data["outcome"] = "stopped" if found else book.data["outcome"]
            if guest_field and guest_lookup:
                book.skip("guest lookup", "the check stopped before it")
            if people:
                book.skip("people", "the check stopped before it")
            return
        self.title, self.at = found[0]
        when = when_words(self.day, self.at)
        await self.call("delete", events.NAME, f"Delete the event {self.title} on {when} from my Google calendar",
                        {"action": "delete", "title": self.title, "when": when}, yes=self.title,
                        seconds=max(10.0, self.left(8.0)))
        book.begin("gone")
        found = await self.mine()
        if found is None:
            book.end("not read")
            book.data["left_behind"].append(f'perhaps "{self.title}" on {self.day.isoformat()} (the day could not be read again)')
        elif found:
            book.end("still there", facts={"events_of_this_run": len(found)})
            book.data["left_behind"].append(f'"{found[0][0]}" on {self.day.isoformat()} at {found[0][1]}')
        else:
            book.end("done")
            self.gone = True
        # The look-up of a made-up name, on a blank page of its own. After the deletion, which it has nothing to do with:
        # until 24 Dec 2026 it came before, and could use the time the deletion needed.
        if guest_field and guest_lookup:
            if self.left(4.0) > 12.0:
                await self.guest_lookup()
            else:
                book.skip("guest lookup", "no time left")
        # Saved people, said in another writing. Only once its own event is read to be gone: the day is then empty of
        # this run's titles, and stays so when the question gets its no.
        if people:
            if not self.gone:
                book.skip("people", "its own event was not read to be gone")
            elif self.left(4.0) > 14.0:
                await self.people()
            else:
                book.skip("people", "no time left")
        if bin_ and self.left(4.0) > 16.0:
            await self.bin()
        elif bin_:
            book.skip("bin", "no time left")


def _outcome(book: Book) -> tuple[str, int]:
    """In a word, and the process's exit code: 0 all steps done and nothing left; 1 a step did not come out and nothing is
    left on the calendar; 2 something is, or may be, left on the calendar; 3 it ran out of time."""
    data = book.data
    if data["outcome"] == "timed out":
        return "timed out", 3
    left = any(not line.endswith(IN_BIN) for line in data["left_behind"])
    if data["outcome"] != "running":  # stopped, not made, not found, no browser
        return data["outcome"], 2 if left else 1
    if left:
        return "something is left behind", 2
    bad = [s["step"] for s in data["steps"] if s["step"] != "bin" and s["state"] != "done"]
    return ("ok", 0) if not bad else ("not all steps came out: " + ", ".join(bad), 1)


async def run(*, real: bool, out: Path, guest_field: bool = False, bin_: bool = True, browser: str = "",
              settings: Any = None, guest_lookup: bool = False, people: bool = False) -> int:
    """The whole check. Without ``real`` it prints what it would do and touches nothing. With it, ``browser`` is required:
    the check reads only that browser's windows that show Google Calendar."""
    if real and not browser.strip():
        print("Nothing was touched: name the browser that is signed in to Google Calendar with --browser (Chrome, Edge or Brave).")
        return 1
    if guest_lookup and not guest_field:
        print("Nothing was touched: --guest-lookup is a part of --guest-field, and is not done without it.")
        return 1
    own_home = None
    if real and not any(os.environ.get(name) for name in ("VOXLING_HOME", "VAYKE_HOME")):
        own_home = os.environ["VOXLING_HOME"] = tempfile.mkdtemp(prefix="voxling-real-check-")
    try:
        return await _run(real, out, guest_field, bin_, browser, settings, guest_lookup, people)
    finally:
        if own_home is not None:
            os.environ.pop("VOXLING_HOME", None)
            shutil.rmtree(own_home, ignore_errors=True)


async def _run(real: bool, out: Path, guest_field: bool, bin_: bool, browser: str, settings: Any,  # noqa: C901
               guest_lookup: bool = False, people: bool = False) -> int:
    from voxling.skills import events

    day = events.NOW().date() + timedelta(days=AHEAD_DAYS)
    print("Voxling's check of its calendar skill in Google Calendar" + ("" if real else " (NOT run: add --real)"))
    for line in would_do(day, guest_field, bin_, guest_lookup, people):
        print("  - " + line)
    if not real:
        return 0
    from voxling.core.config import Settings
    from voxling.skills import browsers
    from voxling.skills import google_calendar as gc
    from voxling.skills import web
    from voxling.skills.base import load_all
    from voxling.skills.runner import SkillRunner

    if os.environ.get("PYTEST_CURRENT_TEST") and gc.HANDS is gc.Hands:
        raise RuntimeError("the real check never runs under pytest")
    key = browsers.known_key(browser)  # a browser's own name, whole: never a guess from part of one
    chosen = next((b for b in browsers.installed() if b.key == key), None) if key else None
    if chosen is None:
        print(f"Nothing was touched: {browser[:40]!r} is not a browser Voxling finds on this PC (Chrome, Edge or Brave).")
        return 1
    load_all()
    out.parent.mkdir(parents=True, exist_ok=True)
    title = new_title()
    book = Book(out, title, day, real)
    lines = _Lines(book)
    root = logging.getLogger("voxling")
    level = root.level
    root.addHandler(lines)
    root.setLevel(logging.INFO if level in (logging.NOTSET, logging.WARNING) or level > logging.INFO else level)
    make_hands, save, launch, opener, windows = gc.HANDS, browsers.SAVE, browsers.LAUNCH, web.OPENER, browsers.WINDOWS
    front = events.FRONT

    def calendar_windows() -> list[Any]:
        """The only windows the skill is given: the named browser's, with Google Calendar in front in them (its name is
        in the window's title)."""
        mine = [w for w in windows() if str(getattr(w, "app", "")).lower() == chosen.key and names_calendar(getattr(w, "title", ""))]
        if any(not gc.is_calendar_title(getattr(w, "title", "")) for w in mine):
            book.data["a_title_names_it_elsewhere"] = True  # the app's own rule would not have known that window
        return mine

    def window_facts() -> dict[str, Any]:
        """Counts only: how many windows that browser has, how many of their titles begin with Google Calendar's name (the
        app's rule), and how many carry it elsewhere in the title."""
        of_it = [w for w in windows() if str(getattr(w, "app", "")).lower() == chosen.key]
        mine = [w for w in of_it if gc.is_calendar_title(getattr(w, "title", ""))]
        more = [w for w in of_it if w not in mine and names_calendar(getattr(w, "title", ""))]
        return {"of_this_browser": len(of_it), "with_a_calendar_title": len(mine), "named_elsewhere_in_the_title": len(more),
                "title_scripts": sorted({_script(str(getattr(w, "title", ""))) for w in [*mine, *more]})}

    book.data["browser"] = chosen.key
    book.data["windows"] = window_facts()

    def counted(which: Any, url: str) -> tuple[bool, str]:
        book.data["tabs_opened"] += 1
        return launch(which, url)

    def counted_default(url: str) -> tuple[bool, str]:
        book.data["tabs_opened"] += 1
        return opener(url)

    gc.HANDS = lambda: Watch(make_hands(), book, lambda: {w.hwnd for w in calendar_windows()}, guest_field)
    browsers.SAVE = lambda _settings: None  # the check never writes the user's settings
    browsers.LAUNCH, web.OPENER, browsers.WINDOWS = counted, counted_default, calendar_windows
    events.FRONT = lambda: (calendar_windows() or [None])[0]  # "the window in front" is never another app's window here

    def hard() -> None:  # whatever hangs: the result is written, and the process ends
        book.data["outcome"] = "timed out"
        book.data["left_behind"].append(f'perhaps "{title}" on {day.isoformat()} (the check was cut off)')
        try:
            book.write()
        finally:
            os._exit(3)

    watchdog = threading.Timer(HARD_S, hard)
    watchdog.daemon = True
    watchdog.start()
    check = Check(book, SkillRunner(settings or Settings()), day, title, browser)
    try:
        # The look-up is named only when it is asked for: a run without it is called as before it came.
        asked_for = {**({"guest_lookup": True} if guest_lookup else {}), **({"people": True} if people else {})}
        await asyncio.wait_for(check.run(guest_field, bin_, **asked_for), LIMIT_S)
    except asyncio.TimeoutError:
        book.data["outcome"] = "timed out"
        book.data["left_behind"].append(f'perhaps "{check.title}" on {day.isoformat()} (the check ran out of time)')
    except Exception as exc:  # noqa: BLE001 - whatever it was: the result says so, and what may be left is named
        book.data["outcome"] = f"the check failed ({type(exc).__name__})"
        if book.step.get("state") == "running":
            book.step["state"] = "error"
        if not check.gone:
            book.data["left_behind"].append(f'perhaps "{check.title}" on {day.isoformat()} (the check failed before it was '
                                            "read to be gone)")
    finally:
        watchdog.cancel()
        gc.HANDS, browsers.SAVE, browsers.LAUNCH, web.OPENER, browsers.WINDOWS = make_hands, save, launch, opener, windows
        events.FRONT = front
        try:
            book.data["windows_at_the_end"] = window_facts()
        except Exception:  # noqa: BLE001 - a count that fails never loses the result
            pass
        root.removeHandler(lines)
        root.setLevel(level)
    word, code = _outcome(book)
    book.data["outcome"] = word
    book.write()
    print(f"outcome: {word}; {book.data['seconds']:.0f} s; {book.data['tabs_opened']} browser tab(s) opened and left open; "
          f"result: {out}")
    for line in book.data["left_behind"]:
        print("left behind: " + line)
    for step in book.data["open_pages"]:
        what = "a blank new-event page, unsaved" if step == "guest lookup" else "the unsaved page of the check's own event"
        print(f"left open: a browser tab with {what} (after: {step})")
    return code


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # the plan prints names in Arabic letters: a console in another code page must not stop the run
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--real", action="store_true", help="do it, in the user's real Google Calendar; without it nothing is touched")
    p.add_argument("--guest-field", action="store_true", help="also type a made-up address in the guests field of its own "
                   "event and remove it again, without saving (only when the user has allowed it)")
    p.add_argument("--guest-lookup", action="store_true", help="with --guest-field: also look a made-up name up on a blank "
                   "new-event page, as the skill does for a guest without an address; nothing is saved (only when the user "
                   "has allowed it)")
    p.add_argument("--people", action="store_true", help="after the deletion: ask for an event with two made-up people who "
                   "are saved in a people list of the check's own, said in another writing, and answer the skill's question "
                   "no; nothing is saved and nobody is invited")
    p.add_argument("--no-bin", action="store_true", help="do not read Google's bin at the end")
    p.add_argument("--browser", default="", help="required with --real: the browser that is signed in to Google Calendar, as the "
                   "user would name it (Chrome, Edge, Brave). Only its windows that show Google Calendar are read")
    p.add_argument("--out", default="", help="the JSON result (default: a file in the temporary folder)")
    args = p.parse_args(argv)
    out = Path(args.out) if args.out else Path(tempfile.gettempdir()) / "voxling-real-check-google-calendar.json"
    return asyncio.run(run(real=args.real, out=out, guest_field=args.guest_field, bin_=not args.no_bin, browser=args.browser,
                           guest_lookup=args.guest_lookup, people=args.people))


if __name__ == "__main__":
    sys.exit(main())
