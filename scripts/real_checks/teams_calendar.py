"""Real-app check: a new Teams event, in the Teams app and in Teams in a browser, on the user's own PC.

    python scripts/real_checks/teams_calendar.py                      # prints what it would do; touches nothing
    python scripts/real_checks/teams_calendar.py --real               # runs it against the Teams that is open
    python scripts/real_checks/teams_calendar.py --real --only app    # one part: pick, app or web (comma-separated)
    python scripts/real_checks/teams_calendar.py --real --out result.json

It calls the calendar skills themselves (``office.calendar_event``, ``office.calendar_check``) through the skill runner:
no voice, no Gemini Live, no screen job. What it does, in this order:

1. **pick**: which Teams ``events.pick`` chooses with a Teams page in a browser in front, and with the Teams app in front.
2. **app**: makes one event in the Teams app, asks the check right after (it must not look again), shows today and then
   the event's day, looks the event up on its day, deletes it, and looks whether it is gone.
3. **web**: the same in Teams in a browser (in the Teams tab that is open; through Teams' link when there is none).

The user's limits, and how they are kept:

* Nothing is sent to anyone: no call ever has attendees, and a press on a control named like Send or Cancel meeting is
  refused here, whatever the skill wanted (``refused`` in the result counts them).
* No event that was there before is opened, changed, moved or deleted: each event of the check has a title of its own,
  "Voxling test" and a random code made in this run, on a day two weeks ahead. A press on a calendar entry that does not
  carry that title is refused here, and so is filling in any field while the check is not making its own event. Delete
  is asked for only after the calendar showed exactly one event of that title, and the yes to the skill's question is
  given only for that title, for the plain question (no other people, no series).
* What it made it deletes, and looks whether it is gone. What it could not see gone is named in ``left_behind``, by its
  own title, day and time only.
* Without ``--real`` nothing is touched. It stops within three minutes (no step starts after 170 s; the process ends at
  178 s whatever it is doing). pytest never collects it (``testpaths`` is ``tests``), and it refuses to run under pytest.
* The result is JSON: each step's state and seconds, counts and kinds of controls, which step failed and why, and the
  calendar skills' own log lines (structure only). No text of the calendar or the screen is written: no window title, no
  address, no name of an event or a control other than the check's own.

Voxling's own data is not used either: ``VOXLING_HOME`` is a temporary folder for the run.

Before a run: Teams is signed in. For the pick and the web parts a browser window shows Teams (its tab in front). The
part the fix of 24 Dec 2026 is about, opening the Calendar view from another view, is only tried when Teams shows another
view (its chat, say) when the check starts; ``view`` in the ``*_controls`` step says which it was.

It uses a few private helpers of the calendar skills (``calendar_check._windows``, ``events._front_calendar``): when
they are renamed, this file is changed with them (``tests/test_real_check_teams_calendar.py`` runs it on the tests' Teams).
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
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]

BUDGET_S = 170.0  # no step starts after this
HARD_S = 178.0  # the process ends here, whatever it is doing
DAYS_AHEAD = 14
PREFIX = "Voxling test"
AT = {"app": "19:00", "web": "21:00"}  # two times, should the first event still be there when the second is made
PARTS = ("pick", "app", "web")
# The most a step may take. The skills have their own, shorter, limits; these only stop a step that hangs.
LIMITS = {"pick": 8.0, "controls": 8.0, "make": 32.0, "check_again": 8.0, "show": 9.0, "look": 13.0, "delete": 40.0,
          "gone": 13.0}
CLEANUP_S = LIMITS["look"] + LIMITS["delete"] + LIMITS["gone"]  # kept for deleting what a part made
FORM = "a new event's form that may be open, not saved"

PLAN = f"""Without --real nothing is touched. With --real, against the Teams that is open, within three minutes:

  pick   bring a browser window that shows Teams to the front and ask events.pick which Teams it takes; the same with
         the Teams app in front. Nothing is made.
  app    make one event "{PREFIX} <code>" on the day {DAYS_AHEAD} days ahead at {AT['app']} in the Teams app, no attendees;
         ask the check right after (no second look); show today, then that day; look the event up on its day;
         delete it (only when exactly one event has that title); look whether it is gone.
  web    the same at {AT['web']} in Teams in a browser: in the Teams tab that is open, else through Teams' link in a new tab.

It never has attendees, never presses Send, never opens an event without the check's own title, and names in
"left_behind" what it could not see gone. The result is a JSON file (--out), with no text of the calendar or the screen.
"""

# What a skill's summary says, as marks of the check's own: the summary itself is not written (it can quote a form).
MARKS = ("NOT made", "NOT saved", "NOT sent", "Not done", "Not shown", "Not known", "left it as it is", "sign in",
         "found the event there", "read it there a moment ago", "would end the same way", "could not look at the calendar",
         "in the Teams tab that is open", "in a new tab", "shows", "Deleted", "is gone", "Ask the user", "another day",
         "could not read", "reads differently", "screen")
DATA_KEYS = ("app", "saved", "opened", "date", "start", "teams", "shown", "deleted", "sent", "ask_user", "instead", "reason",
             "unconfirmed", "browser", "why", "state")
KEEP = ("calendar look:", "after Save", "before Save", "before the form", "the form reads", "teams in the browser",
        "office.calendar_event", "office.calendar_check", "skill office.calendar")
# Names a button for a new event may have: which of them the page has is reported, never a name that is not in this list.
PROBES = ("new", "new event", "new meeting", "new item", "add event", "create", "create event", "meet now",
          "schedule a meeting", "schedule meeting", "+ new", "nuevo", "nuevo evento", "nueva reunión", "nouveau",
          "nouvel événement", "nouvelle réunion", "nieuw", "nieuwe gebeurtenis", "nieuwe vergadering", "جديد", "حدث جديد",
          "اجتماع جديد")
_SENDS = re.compile(r"\b(?:send|cancel meeting|cancel event|cancel the meeting|cancellation|forward|reply|invite)\b|"
                    r"إرسال|ارسال|enviar|envoyer|verzenden|versturen", re.I)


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
                    self.lines.append((time.monotonic(), text))
        except Exception:  # noqa: BLE001 - a log line never stops the check
            pass


class Check:
    """One run: its clock, its steps, its events, and the result as it stands."""

    def __init__(self, out: Path, parts: tuple[str, ...], browser: str = "", today: date | None = None) -> None:
        self.out, self.parts, self.browser = out, parts, browser
        self.began = time.monotonic()
        self.today = today or date.today()
        self.day = self.today + timedelta(days=DAYS_AHEAD)
        self.tap = Tap()
        self.spent: dict[str, list] = {}  # what the skills' hands did in the step: [how often, seconds]
        self.refused: Counter = Counter()  # presses the check itself refused
        self.asked: list[dict[str, Any]] = []  # the skills' questions, and the check's answers
        self.may_delete = ""  # the one title a yes is given for, while its deletion runs
        self.may_fill = False  # a field is only ever filled in while the check's own event is being made
        self.events: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()
        self.result: dict[str, Any] = {
            "check": "teams_calendar", "version": 1, "real": True, "commit": "", "parts": list(parts),
            "started": datetime.now().isoformat(timespec="seconds"), "day": self.day.isoformat(), "seconds": 0.0,
            "stopped": "", "windows": {}, "steps": [], "asked": self.asked, "refused": {}, "left_behind": [], "verdict": {}}

    # -- the clock

    def left(self) -> float:
        return BUDGET_S - (time.monotonic() - self.began)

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
                for e in self.events.values() if e["status"] not in ("not made", "gone")]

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

    # -- one step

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
        self.spent.clear()
        try:
            state, facts = await asyncio.wait_for(work(), most)
        except asyncio.TimeoutError:
            state, facts = "stopped", {"why": f"took longer than {most:.0f} s"}
        except Exception as exc:  # noqa: BLE001 - told in the result; the next step still runs
            state, facts = "failed", {"why": f"the check itself raised {type(exc).__name__}"}
        entry.update(state=state, seconds=round(time.monotonic() - started, 2), facts=facts)
        if self.spent:
            entry["hands"] = {k: list(v) for k, v in self.spent.items()}
        lines = [(at, text) for at, text in self.tap.lines[mark:]]
        entry["looks"] = sum(text.startswith("calendar look:") for _at, text in lines)
        entry["log"] = [f"{at - started:6.1f} s  {self.scrub(text, 420)}" for at, text in lines]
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


def _guard_and_time(check: Check) -> Callable[[], None]:
    """Refuse presses the check does not allow, and count and time what the skills' hands do. Returns the undo.
    Only the real hands are wrapped (tests bring their own)."""
    from voxling.skills import calendar_change as ch
    from voxling.skills import calendar_check as cc

    undo: list[tuple[Any, str, Any]] = []

    def wrap(cls: Any, name: str) -> None:
        real = cls.__dict__.get(name)
        if real is None:
            return

        def timed(self: Any, *a: Any, **k: Any) -> Any:
            if name == "press" and a:
                why = allowed_press(a[0], check.titles(), cc.is_entry)
                if why:
                    check.refused[why] += 1
                    return False
            if name == "fill" and not check.may_fill:
                check.refused["a fill outside making the event"] += 1
                return None
            at = time.perf_counter()
            out = None
            try:
                out = real(self, *a, **k)
                return out
            finally:
                used = check.spent.setdefault(name, [0, 0.0])
                used[0], used[1] = used[0] + 1, round(used[1] + time.perf_counter() - at, 2)
                if name == "fields":
                    stats = getattr(getattr(self, "uia", None), "last_stats", None) or {}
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

        setattr(cls, name, timed)
        undo.append((cls, name, real))

    if cc.READER is cc.WindowReader and ch.HANDS is ch.Hands:
        for method in ("page", "press", "show", "scroll", "front"):
            wrap(cc.WindowReader, method)
        for method in ("fields", "fill", "leave"):
            wrap(ch.Hands, method)

    def back() -> None:
        for cls, name, real in undo:
            setattr(cls, name, real)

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


async def run(check: Check) -> dict[str, Any]:
    """The whole check. The skills' seams (``calendar_change.HANDS`` and the like) are the real ones unless a test
    replaced them."""
    from voxling.core.config import Settings
    from voxling.skills import calendar_change as ch
    from voxling.skills import calendar_check as cc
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
    runner, shower = SkillRunner(Settings()), SkillRunner(Settings())  # the second one knows of no event that was made

    async def call(with_: Any, name: str, words: str, args: dict[str, Any]) -> dict[str, Any]:
        if "attendees" in args or args.get("action") not in (None, "make", "delete"):
            raise RuntimeError("not a call of this check")  # never attendees, never a change
        with_.drafts = DraftTracker(words)
        return await with_.call(name, args, mode="background", confirm=check.confirm)

    def app_window() -> Any:
        return next((w for w in events.new_teams_windows() if cc._allowed(w)), None)

    def web_window() -> Any:
        return next((w for w in cc._windows("teams_web") if cc._allowed(w)), None)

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
        page_only = place == "web"
        title = f"{PREFIX} {secrets.token_hex(3).upper()}"
        ev = {"title": title, "day": check.day.isoformat(), "at": AT[place], "where": app, "status": "not made"}
        check.events[place] = ev
        more = {"browser": check.browser} if check.browser and place == "web" else {}

        def when() -> str:
            return f"{ev['day']} {ev['at']}"

        async def controls() -> tuple[str, dict[str, Any]]:
            def read() -> tuple[str, dict[str, Any]]:
                window = find()
                if window is None:
                    return "skipped", {"why": "no window of it is open"}
                fronted = to_front(window)
                reader = cc.READER()
                try:
                    page = reader.page(window.hwnd, page_only)
                finally:
                    reader.close()
                return "ok", {"fronted": fronted, **census(page, check.today, place == "web")}

            return await asyncio.to_thread(read)

        async def make() -> tuple[str, dict[str, Any]]:
            ev["status"] = "an event that may be on the calendar"  # named from here on, until it is seen to be gone
            mark = len(check.tap.lines)
            check.may_fill = True
            try:
                out = await call(runner, events.NAME, f"create an event called {title} on my Teams calendar {said}",
                                 {"title": title, "when": when(), "action": "make", "app": app, **more})
            finally:
                check.may_fill = False
            facts, data = check.told(out), out.get("data") if isinstance(out.get("data"), dict) else {}
            if place == "web" and "in a new tab" in facts["marks"]:
                check.result.setdefault("left_open", []).append("a browser tab that Teams' link opened")
            state = next((text.rsplit(": ", 1)[1].split(",")[0] for _at, text in reversed(check.tap.lines[mark:])
                          if "Teams save:" in text or "Teams in a browser" in text), "")
            facts["save"] = check.scrub(state, 30)
            if data.get("app") != app:
                facts["why"] = "the skill used another calendar than the one asked for"
            # The skill's own word for how the save ended. "unseen" and "unconfirmed": Save was pressed and the form
            # closed, and the calendar did not show the event (the result's "saved" stays False then).
            if data.get("saved") is True or state in ("saved", "elsewhere", "unseen", "unconfirmed"):
                if data.get("saved") is True and re.fullmatch(r"\d{4}-\d\d-\d\d", str(data.get("date") or "")) \
                        and re.fullmatch(r"\d\d:\d\d", str(data.get("start") or "")):
                    ev["day"], ev["at"] = data["date"], data["start"]  # where the calendar shows it
                seen = out.get("verified") is True
                ev["saved"] = True
                ev["status"] = "an event on the calendar" if seen else "an event that may be on the calendar"
                return ("ok" if seen else "unconfirmed"), facts
            if state in ("sign_in", "left") or not data or data.get("opened") is False or data.get("ask_user"):
                ev["status"] = "not made"  # refused, a question, a sign-in page, or a form of the user's own: nothing of ours
            else:
                ev["status"] = FORM
            return "failed", facts

        async def check_again() -> tuple[str, dict[str, Any]]:
            if ev["status"] == "not made":
                return "skipped", {"why": "nothing was made"}
            mark = len(check.tap.lines)
            out = await call(runner, cc.NAME, f"is the event {title} on my Teams calendar {said}?",
                             {"title": title, "when": when(), "app": app})
            looks = sum(text.startswith("calendar look:") for _at, text in check.tap.lines[mark:])
            return ("ok" if looks == 0 else "failed"), {**check.told(out), "looked_again": looks}

        def show(which: date) -> Callable[[], Any]:
            async def work() -> tuple[str, dict[str, Any]]:
                out = await call(shower, cc.NAME, f"open my Teams calendar {said} on that day, I want to see it",
                                 {"when": which.isoformat(), "app": app})
                facts = check.told(out)
                return ("ok" if facts.get("shown") is True else "failed"), facts

            return work

        def look(fresh: bool, want: str) -> Callable[[], Any]:
            """Look for the event on its day. The step is "ok" when the calendar says ``want`` (found, or absent after
            Delete), else it has the look's own state; ``facts["state"]`` always has it."""
            async def work() -> tuple[str, dict[str, Any]]:
                stop = threading.Event()

                def read() -> tuple[str, dict[str, Any]]:
                    window = find()
                    if window is None:
                        return "failed", {"why": "no window of it is open"}
                    day = date.fromisoformat(ev["day"])
                    reader = cc.READER()
                    try:
                        got = cc.look(reader, window.hwnd, title, day, ev["at"], page_only=page_only,
                                      seconds=LIMITS["look"] - 4.0, fresh=fresh, today=check.today, stop=stop)
                        facts: dict[str, Any] = {"state": got.state, "why": check.scrub(got.why, 200), "in_view": got.in_view,
                                                 "entries": got.entries,
                                                 "copies": got.match.copies if got.match is not None else 0}
                        if got.state in ("found", "absent", "other_time"):
                            page = reader.page(window.hwnd, page_only)
                            view = None if page.error else cc.view_of(page, check.today)
                            if view is not None:
                                facts["own_title"] = len(cc.entries_of(page, view, title))
                                facts["on_page"] = sum(1 for i in page.items if cc.is_entry(i))
                        return ("ok" if got.state == want else got.state), facts
                    finally:
                        reader.close()

                try:
                    return await asyncio.to_thread(read)
                except asyncio.CancelledError:
                    stop.set()
                    raise

            return work

        async def delete() -> tuple[str, dict[str, Any]]:
            check.may_delete = title
            try:
                out = await call(runner, events.NAME, f"delete the event {title} from my Teams calendar {said}",
                                 {"title": title, "when": when(), "action": "delete", "app": app})
            finally:
                check.may_delete = ""
            facts = check.told(out)
            return ("ok" if facts.get("deleted") is True else "unconfirmed" if facts.get("deleted") is None and facts["ok"]
                    else "failed"), facts

        window = await asyncio.to_thread(find)
        check.result["windows"][place] = 0 if window is None else 1
        cc.KEEP_S = kept
        await check.step(f"{place}_controls", LIMITS["controls"], controls)
        made = await check.step(f"{place}_make", LIMITS["make"], make, keep=CLEANUP_S, whole=True)
        if made["state"] == "skipped" or ev["status"] == "not made":
            return
        if ev.get("saved"):
            await check.step(f"{place}_check_again", LIMITS["check_again"], check_again, keep=CLEANUP_S)
            cc.KEEP_S = 0.0  # from here on every look is a new one
            await check.step(f"{place}_show_today", LIMITS["show"], show(check.today), keep=CLEANUP_S)
            await check.step(f"{place}_show_day", LIMITS["show"], show(date.fromisoformat(ev["day"])), keep=CLEANUP_S)
        cc.KEEP_S = 0.0
        # Whatever the skill said: is it on its day? (A form that stayed open may have been saved all the same.)
        seen = await check.step(f"{place}_look", LIMITS["look"], look(True, "found"),
                                keep=LIMITS["delete"] + LIMITS["gone"])
        facts = seen["facts"]
        if facts.get("state") == "absent":
            if ev["status"] != FORM:
                ev["status"] = "an event that Save was pressed for, and that its day does not show"
            return
        if facts.get("state") != "found":
            return  # it could not be looked at: nothing is deleted unseen
        ev["status"] = "an event on the calendar"
        if facts.get("copies") != 1 or facts.get("own_title") != 1:
            seen["facts"]["why"] = "its title does not match exactly one event: nothing is deleted"
            ev["status"] = "an event on the calendar (not deleted: its title did not match exactly one event)"
            return
        before = facts.get("on_page")
        await check.step(f"{place}_delete", LIMITS["delete"], delete, keep=LIMITS["gone"])
        gone = await check.step(f"{place}_gone", LIMITS["gone"], look(False, "absent"))
        if gone["facts"].get("state") == "absent":
            ev["status"] = "gone"
            after = gone["facts"].get("on_page")
            if isinstance(before, int) and isinstance(after, int):
                gone["facts"]["others_changed"] = after != before - 1  # one event fewer on the page, and no other
        elif gone["facts"].get("state") == "found":
            ev["status"] = "an event on the calendar (Delete did not remove it)"
        else:
            ev["status"] = "an event that may still be on the calendar (it could not be looked at after Delete)"

    try:
        check.result["windows"]["teams_route"] = (await asyncio.to_thread(events._teams_app))[0] or "none"
        if "pick" in check.parts:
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
        back()
        logger.removeHandler(check.tap)
        logger.setLevel(level)
        states = {s["step"]: s["state"] for s in check.result["steps"]}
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
    parser.add_argument("--browser", default="", help="the browser for Teams' link, when the skill asks which")
    parser.add_argument("--out", default="", help="where the JSON result goes")
    opts = parser.parse_args(argv)
    parts = tuple(p for p in PARTS if not opts.only or p in {x.strip() for x in opts.only.split(",")})
    if not parts:
        parser.error("--only takes pick, app and web")
    if not opts.real:
        print(PLAN)
        print("Parts of this run: " + ", ".join(parts) + ". Add --real to run it.")
        return 0
    if "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules:
        print("This check does not run under pytest.")
        return 2
    out = Path(opts.out) if opts.out else Path(tempfile.gettempdir()) / "voxling-real-checks" / "teams_calendar.json"
    home = Path(tempfile.mkdtemp(prefix="voxling-realcheck-"))
    os.environ["VOXLING_HOME"] = str(home)  # none of Voxling's own data is read or written
    sys.path.insert(0, str(ROOT / "src"))
    check = Check(out.resolve(), parts, opts.browser.strip())
    check.result["commit"] = _commit()

    def clock() -> None:  # the last word: three minutes, whatever a step is doing
        time.sleep(max(0.0, HARD_S - (time.monotonic() - check.began)))
        check.write("the clock: the process was ended after three minutes")
        os._exit(3)

    threading.Thread(target=clock, daemon=True).start()
    code = 1
    try:
        result = asyncio.run(run(check))
        left = result["left_behind"]
        code = 2 if left else 0 if not result["verdict"]["not_ok"] else 1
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
    sys.stdout.flush()
    os._exit(code)  # worker threads of a step that was stopped do not keep the process alive


if __name__ == "__main__":
    sys.exit(main())
