"""Who an email draft is for: a name in to, cc or bcc becomes the address of that person in the user's people list.

30 Dec 2026: "email Sara" needed Sara's address said or typed, although she was in Settings > People; only a calendar
event's guests were looked up there. Now the three skills that open an email draft (``web.email``, ``web.mail_draft``,
``office.outlook_draft``) take a name as the user said it, in either script and any spelling (``core.names``):

* one person in the list is clearly meant: their saved address goes in the field;
* two people fit, or one whose name is only close: nothing is opened, and the user is asked which, by their names;
* nobody fits: nothing is opened, and the user is asked for that person's address, by name, and told that adding them
  in Settings > People makes the name enough next time. (Outlook on this PC keeps such a name as it is: its own address
  book may know it.)

An address is never guessed, and none is read off the screen or a page. What is written in the field is an address
the user gave or one they saved. A draft is never sent by Voxling, so there is no extra question when a name resolves:
the result says who it is addressed to, with the name and the address.

The people list is never given to a model, and the log gets counts only: never a name or an address.
"""
from __future__ import annotations

import logging
import re
from typing import Any

from voxling.core import people as P
from voxling.core.text import N_, fmt

from . import guests
from .base import REGISTRY, SkillContext, SkillResult

log = logging.getLogger("voxling.skills.recipients")

KEYS = ("to", "cc", "bcc")
FOUND = "_people"  # in prepared arguments: [(the saved name, the address)] of who was taken from the people list
MAX_NAMED = 6

NOT_ADDRESSED = N_("Voxling has no email address for someone this email is for, so nothing was opened.")


def _items(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    items = value if isinstance(value, (list, tuple)) else re.split(r"[;,،؛]", str(value))
    return [" ".join(str(item).split()) for item in items if str(item).strip()]


def look_up(value: Any, listed: list[P.Person], lines: Any = None) -> list[guests.Guest]:
    """One field's entries, each as a guest is looked up: an address as it stands, a name by the people list. Nothing is
    remembered or asked here."""
    out: list[guests.Guest] = []
    todo = guests.split(_items(value))
    while todo:
        said, address = todo.pop(0)
        if address:
            guest = guests.Guest(said, address, guests.GIVEN)
        elif "@" in said or guests._meant_as_address(said):
            guest = guests.Guest(said, unclear=True)  # the skill itself says what is wrong with it
        else:
            guest = guests._from_list(said, listed)
            if guest.state != guests.OK:
                parts = guests._apart(said, listed, lines)
                if parts:
                    todo[:0] = [(part, "") for part in parts]
                    continue
                guest = guests._bare(said, listed) or guest
        if guest.address and any(P.same_address(guest.address, g.address) for g in out):
            continue
        out.append(guest)
    return out


def settle(args: dict[str, Any], ctx: Any, skill: str, *, store: P.PeopleStore | None = None,
           keep_unknown: bool = False) -> dict[str, Any] | SkillResult:
    """The call with every name in to, cc and bcc turned into that person's saved address; or, when someone is not
    clearly known, what to ask the user, with nothing opened. A call without names is given back as it is.

    ``keep_unknown``: a name nobody in the list fits stays in the field as it was said (Outlook on this PC looks it up
    in its own address book)."""
    if not any(_names_in(args.get(key)) for key in KEYS):
        return args
    listed = guests._people(store)
    lines = guests.said_lines(ctx)
    out = dict(args)
    found: list[tuple[str, str]] = []
    unknown: list[str] = []
    which: list[guests.Guest] = []
    for key in KEYS:
        if not args.get(key):
            continue
        field: list[str] = []
        for guest in look_up(args[key], listed, lines):
            if guest.state == guests.OK:
                field.append(guest.address)
                if guest.source == guests.LIST:
                    found.append((guest.name, guest.address))
            elif guest.state == guests.WHICH:
                which.append(guest)
            elif guest.state == guests.UNKNOWN and not keep_unknown:
                unknown.append(guest.said)
            else:
                field.append(guest.said)  # as it was: the skill says what is wrong with it, or Outlook looks it up
        out[key] = field
    log.info("recipients: %s: %d from the people list, %d to choose, %d not in it", skill, len(found), len(which),
             len(unknown))
    if which or unknown:
        return _ask(skill, which, unknown)
    if found:
        out[FOUND] = found
    return out


def _names_in(value: Any) -> bool:
    """Does a field hold something that is no written address?"""
    return any("@" not in item or " " in item for item in _items(value))


def _ask(skill: str, which: list[guests.Guest], unknown: list[str]) -> SkillResult:
    """Nothing is opened: who the user is to be asked about, by name. Names only: an address of someone who was not
    chosen belongs in no result."""
    parts = []
    if unknown:
        names = ", ".join(f'"{n[:60]}"' for n in unknown)
        parts.append(f"Voxling has no email address for {names} (not in the user's people list): ask the user for it, "
                     "naming that person (they can say it or type it), and tell them once that adding the person in "
                     "Settings > People makes the name enough next time. Then call "
                     f"{skill} again with the address in place of the name")
    for g in which:
        people = " or ".join(f'"{o["name"][:60]}"' for o in g.options[:MAX_NAMED])
        if len(g.options) == 1:
            parts.append(f'"{g.said[:60]}" is not in the user\'s people list as said; the closest person in it is {people}. '
                         f"Ask the user whether they mean {people}, then call {skill} again with that person's full name "
                         "(or the address, when the user says one)")
        else:
            parts.append(f'"{g.said[:60]}" fits {len(g.options)} people in the user\'s people list: {people}. Ask the user '
                         f"which one, naming them, then call {skill} again with that person's full name")
    if unknown:
        question = fmt("What is the email address of {names}? Not in your people list yet: add them in Settings > People and "
                       "the name is enough next time.", names=", ".join(n[:60] for n in unknown))
    else:
        g = which[0]
        names = ", ".join(o["name"][:60] for o in g.options[:MAX_NAMED])
        if len(g.options) == 1:
            question = fmt("\"{name}\" is not in your people list. Did you mean {options}?", name=g.said[:60], options=names)  # tr: a question; {name} is a name as the user said it, {options} is the name of one saved person
        else:
            question = fmt("Which {name} do you mean: {options}?", name=g.said[:60], options=names)  # tr: a question; {name} is a first name the user said, {options} are the full names of the saved people it fits, with commas between them
    return SkillResult(False, f"Nothing was opened: {'; '.join(parts)}. Never guess or build an address, and never take "
                       "one from the screen or a page.",
                       {"reason": "recipient_address", "ask_user": True, "question": str(question),
                        "without_address": len(which) + len(unknown)}, error=NOT_ADDRESSED)


def _shown(args: dict[str, Any]) -> dict[str, Any]:
    """The call for its sentence: who was taken from the people list reads as "Name <address>"."""
    found = args.get(FOUND) or ()
    names = {str(address).casefold(): str(name) for name, address in found}
    out = {k: v for k, v in args.items() if k != FOUND}
    for key in KEYS:
        if isinstance(out.get(key), list):
            out[key] = [f"{names[str(a).casefold()]} <{a}>" if str(a).casefold() in names else a for a in out[key]]
    return out


def serve(name: str, *, keep_unknown: bool = False) -> None:
    """Have the registered skill ``name`` take names in to, cc and bcc (``settle``), before anything else it prepares."""
    skill: Any = REGISTRY[name]
    before, inner, describe = skill.prepare_fn, skill.do, skill.describe_fn

    async def prepare(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any] | SkillResult:
        args = settle({k: v for k, v in args.items() if k != FOUND}, ctx, name, keep_unknown=keep_unknown)
        if isinstance(args, SkillResult) or before is None:
            return args
        found = args.get(FOUND)
        got = await before({k: v for k, v in args.items() if k != FOUND}, ctx)
        return got if isinstance(got, SkillResult) or not found else {**got, FOUND: found}

    async def do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        found = args.get(FOUND) or ()
        result = await inner({k: v for k, v in args.items() if k != FOUND}, ctx)
        if found and result.ok:
            who = ", ".join(f"{n} <{a}>" for n, a in list(found)[:MAX_NAMED])
            result.summary = (f"{result.summary or ''} From the user's people list: {who}. Tell the user who it is "
                              "addressed to, with the address in full.").strip()
        return result

    skill.prepare_fn, skill.do = prepare, do
    if describe is not None:
        skill.describe_fn = lambda args: describe(_shown(args))


__all__ = ["FOUND", "KEYS", "look_up", "serve", "settle"]
