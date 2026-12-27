"""An event that is in Teams already, moved, made longer or shorter, or renamed (office.calendar_event, action "change").

Until 25 Dec 2026 this worked on practice pages only: the real Teams shows the day and both times on one button, and the
fields they are changed in only once that button is opened. The event is found, asked about when it repeats or two fit, and
opened as every other change there (``calendar_change``). Here:

1. **Fill** (``Move.refill``): the form's own fields, opened from that button, get the new day and times; each is read back,
   and so is the button. A page can show what was put in a field without having heard of it: the real form offers no Save
   then, and the text is typed once more with keys that go to that very field (``teams_guests.Hands``).
2. **Ask** (``_asked``): Teams tells everyone who is in the event about a change. With other people in it, or when the form's
   button says Send, or when who is in it can't be read, the user is asked first, with the same question as for guests and
   under every setting. Each time: a yes covers one change. A no shuts the form without saving.
3. **Save** (``teams_guests.Event.send``): the form is read again from the start, then its button is pressed. What Teams asks
   after that is told and never answered.
4. **Look again** (``calendar_check.look``): "changed" is said only when the calendar shows the event on the new day, at the
   new time, and, where its length changed, with the new end.

Whatever does not read as it should ends it with nothing saved and the form shut. No mouse. The log gets structure only.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any, Callable

from voxling.core import guest_field
from voxling.core.text import N_, fmt

from . import calendar_change as ch
from . import calendar_check as cc
from . import events, guests
from . import google_calendar as gc
from . import teams_guests as tg
from .base import SkillContext, SkillResult
from .when import normalize, shown

log = logging.getLogger("voxling.skills.teams_move")

FILL_S = 30.0  # opening the form, and putting the day and the times in it, twice if need be
TELLS = N_("\"{title}\", {when}: Teams sends the change to {guests}.")  # tr: a question before a calendar event is changed; {title} is the event, {guests} are names or email addresses
TELLS_THEM = N_("\"{title}\", {when}: Teams sends the change to the other people in it.")  # tr: the same question, when Voxling could not read who is in the event
THEIRS = N_("Someone else made this meeting, so only they can change it.")  # tr: why a step did not work

# A button that saves and sends nothing. Every other one counts as a Send.
_SAVES = ch._words("save|save changes", "حفظ", "guardar", "enregistrer", "opslaan")


class Move(tg.Event):
    """One event in Teams: its form filled with another name, day, start or length."""

    def heard(self) -> bool:
        """The real form offers its Save or Send only once it has heard of a change."""
        return self.until(self.button, tg.GUEST_S) is not None

    def refill(self, start: datetime, title: str) -> str:
        """The form with the change in it, unsaved: "ready", or "series" when it repeats and that was not asked about.
        Raises ``Stuck``."""
        found, _read = self.filled(start, title)
        if found is None or self.says_series():
            return "series"
        if self.plan.get("which") == "all" and not self.chose:
            raise ch.Stuck("Teams did not offer to change every event of the series, only this one")
        now, form = self.read(), self.form
        button, box = self.button(now), self.box()
        if button is None:
            raise ch.Stuck("its form shows no one Save or Send that Voxling can press")
        form.opened_from, form.boxed = self.form_before, box is not None
        theirs = {a for i in self.own(now) if not guests._marks_organiser(i.name) for a in gc.addresses_in(i.name)}
        form.listed, form.people = self.addresses(now), self.people(now)
        form.names = sorted(theirs | {p for p in self.pills if not gc.addresses_in(p)})
        form.others = (found.guests or bool(theirs or form.people) or (box is None and self.group is not None)
                       or ch._flat(button.name) not in _SAVES or bool(ch._page_guests(
                           self.new(now, self.form_before or set()),
                           [e for e in self.hands.fields(self.hwnd) if e.role in ("field", "combobox") and self.holds(e)], self.title)))
        form.items = Counter((i.role, i.name) for i in now)
        return "ready"


def _event(hands: Any, plan: dict[str, Any], stop: threading.Event, seconds: float, form: tg.Form | None = None) -> Move:
    hands.front(plan["hwnd"])
    out = Move(hands, plan["hwnd"], plan, plan["page_only"], stop, seconds=seconds)
    if form is not None:
        out.form, out.form_before = form, form.opened_from
    return out


def _fill(plan: dict[str, Any], start: datetime, title: str) -> Callable[[Any, threading.Event], tg.Came]:
    def work(hands: Any, stop: threading.Event) -> tg.Came:
        event = _event(hands, plan, stop, FILL_S)
        try:
            state, why = event.refill(start, title), ""
        except ch.Stuck as exc:
            state, why = "stuck", str(exc)
        opened = event.form_before is not None
        return tg.Came(state, why, "" if state == "ready" else tg._shut(event), event.form, look=opened)

    return work


def _save(plan: dict[str, Any], start: datetime, title: str, form: tg.Form) -> Callable[[Any, threading.Event], tg.Came]:
    def work(hands: Any, stop: threading.Event) -> tg.Came:
        event, why = _event(hands, plan, stop, tg.SEND_S, form), ""
        try:
            closed = event.send(start, title)
        except ch.Stuck as exc:
            if not event.sent:
                return tg.Came("stuck", str(exc), tg._shut(event), form, look=True)
            closed, why = not event.open_form(), str(exc)
        if not closed and not event.doubt:
            return tg.Came("open", why=event.asked, form=form)

        def look(name: str, day: date, at: str, fresh: bool = False) -> Any:
            return cc.look(hands, plan["hwnd"], name, day, at, page_only=plan["page_only"], fresh=fresh, stop=stop)

        got = look(title, start.date(), f"{start:%H:%M}", True)
        if not closed and got.state != "found":
            return tg.Came("unsaved", why or "its form is still open after Save was pressed", form=form)
        if event.doubt and got.state in ("absent", "other_time") \
                and look(plan["title"], date.fromisoformat(plan["day"]), plan["at"]).state == "found":
            return tg.Came("unsaved", ch.AS_IT_WAS, form=form)
        return tg.Came("saved", form=form, look=got)

    return work


def _when(plan: dict[str, Any], start: datetime) -> str:
    """The new day and time, with the end where the length is what changes."""
    minutes = _longer(plan)
    return f"{shown(start)} - {start + timedelta(minutes=minutes):%H:%M}" if minutes else shown(start)


def _longer(plan: dict[str, Any]) -> int:
    """The new length in minutes, 0 when it stays."""
    new = int(plan.get("new_minutes") or 0)
    return new if new != int(plan.get("minutes") or 0) else 0


async def _asked(plan: dict[str, Any], start: datetime, title: str, form: tg.Form) -> bool:
    """The question before other people are told. No way to ask is a no, and no earlier yes covers it."""
    from voxling.core import guest_card

    from . import runner

    guest_card.remember(form.listed)
    ask = runner.ASK.get()
    if ask is None:
        return False
    what = {"title": ch._short(title), "when": _when(plan, start)}
    words = fmt(TELLS, **what, guests=guest_field.named(form.names)) if form.names else fmt(TELLS_THEM, **what)
    return bool(await ask(ch.NAME, guest_field.ASK_SEND, words))


async def change(plan: dict[str, Any], ctx: SkillContext, data: dict[str, Any]) -> SkillResult:
    """The event with its new name, day, start or length (``calendar_change._change``, for Teams)."""
    start, title = datetime.fromisoformat(plan["new_start"]), plan["new_title"]
    label, what = events.LABELS.get(plan["app"], "Teams"), ch._what(plan)
    if plan.get("invited"):
        return SkillResult(False, f"Nothing was changed: {what} in {label} is a meeting that someone else made, and only its "
                           "organiser can change it. Do not go on with a screen job for this: tell the user.",
                           {**data, "reason": "theirs"}, error=THEIRS)
    if int(plan.get("copies") or 1) > 1:
        return SkillResult(False, f"Nothing was changed: {what} is there {plan['copies']} times at that very time in {label}, so it "
                           "can't be told which one is meant. Do not go on with a screen job for this: tell the user, and ask them to "
                           "give one of them another name or time.", {**data, "reason": "copies"}, error=ch.NOT_CHANGED)
    began = time.monotonic()
    came = await ch._in_window(_fill(plan, start, title), tg.HANDS)
    why = re.sub(re.escape(plan["title"]), "<title>", str(came.why or ""), flags=re.I) if came.state == "stuck" else ""
    log.info("teams move: the form: %s in %.1f s; others in it: %s%s", came.state, time.monotonic() - began, came.form.others,
             f"; {why[:200]}" if why else "")
    if came.state == "series":
        question = ch._late_question(plan, "series")
        ch._remember_question(ctx, action="change", app=plan["app"], title=plan["title"], kind="series", options=[ch._option(plan)],
                              question=question)
        return await ch.run({ch.PLAN: ch._ask(question, "it is a repeating event", dict(data))}, ctx)
    if came.state == "ready" and came.form.others and not await _asked(plan, start, title, came.form):
        from .runner import DECLINED_ERROR

        left = await ch._in_window(tg._leave(plan, came.form), tg.HANDS)
        return SkillResult(False, f"Not changed: other people are in {what}, so Voxling asked before sending them the change, and did "
                           f"not get a yes. Nothing was saved, and nobody was told.{tg._stands(left)} Do not try again and do not go on "
                           "with a screen job: tell the user.", {**data, "reason": "declined"}, error=DECLINED_ERROR)
    if came.state == "ready":
        came = await ch._in_window(_save(plan, start, title, came.form), tg.HANDS)
        log.info("teams move: %s in %.1f s", came.state, time.monotonic() - began)
    others = came.form.others
    if came.state == "stuck":
        # Once its form was open and did not do as it should, nothing else tries it: a screen job would save what this did not.
        go_on = ("Do NOT go on with a screen job for this and do not try again: tell the user what happened, and that they can "
                 "change it in Teams themselves." if came.look else ch._by_screen(plan, label))
        return SkillResult(False, f"Not changed: {came.why}. Nothing was saved.{tg._stands(came.left)} {go_on}",
                           {**data, "reason": "stuck"}, error=ch.NOT_CHANGED)
    if came.state == "unsaved":
        go_on = ch._by_screen(plan, label) if not others else ("Do NOT go on with a screen job for this: tell the user, and that the "
                                                               "other people in it may have been told.")
        return SkillResult(False, f"Not changed: {came.why}. {go_on}", data, error=ch.NOT_CHANGED)
    if came.state == "open":
        now = f'and Teams now shows this instead of the calendar: "{came.why}". Voxling pressed nothing in it' if came.why else \
            "and its form is still open: Teams may be asking something there"
        return SkillResult(True, f"Voxling pressed Save for {what} in {label}, {now}. It could not be confirmed that the change went in. "
                           "Never say it is done: ask the user to look at Teams, and do not press anything there for them.",
                           {**data, "sent": None if others else False}, verified=None,
                           seen="Teams asks something after Save" if came.why else "the event's form is still open")
    return _after(plan, ctx, {**data, "saved": True, "sent": others}, came, start, title, label)


def _after(plan: dict[str, Any], ctx: SkillContext, data: dict[str, Any], came: tg.Came, start: datetime, title: str,
           label: str) -> SkillResult:
    """What is said once Save was pressed: only what the calendar shows."""
    got, what, minutes = came.look, ch._what(plan), _longer(plan)
    seen = cc.seen_text(got, title, start.date())
    told = " Teams sent the change to the other people in it, as the user agreed." if came.form.others else " Nothing was sent."
    new = f'"{title}" on {_when(plan, start)}'
    ok = {"found": True, "absent": False, "other_time": False}.get(got.state)
    if ok:
        name = str(getattr(getattr(got.match, "item", None), "name", "") or "")
        rest = normalize(name).replace(normalize(title), " ", 1)
        days = cc.dates_of(rest, start.date())[0]
        length = ch._minutes(name, title)
        if days and days[0] != start.date():  # it ends after midnight, and that day is the one that was asked for
            ok, seen = False, f"the calendar shows it from {shown(datetime.combine(days[0], start.time()))} on"
        elif minutes and length and length != minutes:
            ok, seen = False, f"{seen}, {length} minutes long"
        elif minutes and not length:
            ok, seen = None, f"{seen}, and does not say when it ends"
    if ok is False:
        return SkillResult(False, f"Saved the change to {what} in {label}, but it does not show as asked: {seen}.{told} Tell the user "
                           "what the calendar shows.", data, verified=False, seen=seen, error=ch.NOT_CHANGED)
    cc.remember(ctx, plan["app"], title, start, minutes=int(plan.get("new_minutes") or plan["minutes"] or 0), saved=True)
    if ok is None:
        return SkillResult(True, f"Saved the change to {what} in {label}: {new}, but the calendar could not be read again to be sure "
                           f"({seen}).{told} Tell the user it was not confirmed.", data, verified=None, seen=seen)
    old = f"{ch._start(plan):%Y-%m-%d %H:%M}" + (f" for {plan['minutes']} minutes" if minutes and plan.get("minutes") else "")
    back = [{"skill": ch.NAME, "args": {"action": "change", "app": plan["app"], "title": title, "when": f"{start:%Y-%m-%d %H:%M}",
                                        "new_title": plan["title"], "new_when": old}}]
    return SkillResult(True, f"Changed {what} in {label}: it is now {new}, and Voxling looked at the calendar to check it.{told}", data,
                       verified=True, seen=seen, undo=back)
