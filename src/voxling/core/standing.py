"""Standing permissions ("Always allow"): kinds of steps the user told Voxling to stop asking about.

Every question a background skill asks has a **permission kind** (``Risk.permission``, or the kind its risk kind
stands for: ``of``). A kind is either

* **sensitive** (``Kind.always`` False): it sends, posts or shares to people, deletes or writes over the user's data,
  pays or orders, changes account, security or system settings, touches passwords, keys or private places, installs
  or runs programs, clicks in apps, or changes something in a connected app. It asks every time. Nothing here, in
  the settings file or in what anybody says can make it stop asking; or
* **not sensitive** (``Kind.always`` True): the only reason to ask is that it costs something or that a link or a
  prompt goes to the AI service. The user can allow such a kind once and for all (``ALLOWABLE``).

A question no code gave a kind is ``UNCLEAR``, which is sensitive.

What a standing permission is, strictly:

* **Per kind, and per service.** Allowing image generation allows nothing else, and allowing it for one service
  (``Risk.scope``: Voxling's own, or the user's own key at a named provider) does not allow it for another.
* **Only the user grants it**, and only on its own: by the "Always allow" button on the question card, or by a yes
  to Voxling's own question about it (``grant_question``), which the app says in its own voice. Saying "yes,
  always" to the first question is a yes to that question and makes Voxling ask the second one; it grants nothing
  by itself, because the first question may have been put in the model's words. The wish travels as a token
  (``offer`` / ``accept`` / ``taken``) that only those two places accept, and only the skill runner, which asked
  the question, turns it into a stored permission. No tool the model can call carries it.
* **Bounded.** On a standing permission one request never takes more than ``Kind.most`` units (8 images, 3
  videos), counting everything the request already made of that kind, asked or not; and no more than ``WINDOWS``
  allows in ten minutes and in an hour, whatever the requests were (16 and 24 images, 6 and 9 videos). More asks.
  A Voxling subscriber whose month's allowance is nearly used up (``NEARLY_USED``) is asked, and so is one whose
  allowance is not known or was last read more than ``ALLOWANCE_MAX_AGE_S`` ago: nothing runs on a guess.
* **Paused** in private mode and never used in Practice ("Show me how" runs nothing); Settings > Apps (Blocked,
  Ask first) and every refusal stand as they are.
* **Stored** in ``Settings.standing`` as ``kind -> "<format>|<kind version>|<scopes>|<day>|<how>"``. An entry of an
  unknown or sensitive kind, of another format or of an older kind version is dropped when it is read: it asks again.

A plain yes covers what its question named and nothing else (``RequestConsent``): the next call of the same kind
asks again. Only where a job's needs are known up front (``foreseen``) does the first question say them in numbers
("Making images (5)"), and then the yes covers exactly that many.

This is not "Allow everything" (``core.allow_all``), which is one expert switch for every ordinary risky step and
still asks before money, passwords, personal data and security. A standing permission is the opposite end: one
harmless kind at a time, each one the user said yes to by name. Pure Python, no Qt.
"""
from __future__ import annotations

import logging
import math
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterable

from .text import N_

log = logging.getLogger("voxling.standing")

FORMAT = 1  # of a stored entry
NEARLY_USED = 0.90  # of a subscriber's month: from here a standing permission asks again
OFFER_TTL_S = 900.0  # an offer nobody answered is forgotten after this
# On a standing permission, whatever the requests were: at most ``Kind.most`` times the factor within the seconds.
# (10 minutes: 16 images, 6 videos. One hour: 24 images, 9 videos.) A new line or a new request does not reset it.
WINDOWS: tuple[tuple[float, int], ...] = ((600.0, 2), (3600.0, 3))
ALLOWANCE_MAX_AGE_S = 600.0  # a subscriber's status older than this is not trusted: it is read again, or Voxling asks
VOXLING, OWN_KEY = "voxling", "key"  # the usual scopes: Voxling's own service, or the user's own key (":provider")


@dataclass(frozen=True)
class Kind:
    """One kind of question. ``always``: the user may allow it once and for all."""

    id: str
    always: bool
    name: str  # what it is, as it stands in Settings and in a receipt ("Making images")
    covers: str  # one plain line for the docs: which questions are of this kind
    stops: str = ""  # allowable only: the one sentence Voxling says after "always" (what it no longer asks, and where to change it)
    most: int = 0  # allowable only: the most units one request takes on a standing permission
    unit: str = ""  # ... and what a unit is, for the question that follows a larger request
    spends: bool = False  # it uses a subscriber's allowance or paid credit
    version: int = 1  # raised when the kind comes to cover more: stored permissions of an older version ask again


def _sensitive(id_: str, name: str, covers: str) -> Kind:
    return Kind(id_, False, name, covers)


# --------------------------------------------------------------------------- the kinds

# Not sensitive: the user may allow these once and for all.
IMAGES = Kind(
    "images", True,
    N_("Making images"),  # tr: a kind of step in the list "Voxling does these without asking" in Settings > Safety
    "Generating images (images.generate). It asks because image generation uses the month's allowance or paid credit, "
    "and the prompt goes to the image service.",
    N_("From now on Voxling makes images without asking first. To change this later: Settings, then Safety."),  # tr: said aloud by Voxling, as its own question before the user allows making images for good, and once after they chose "Always allow". No word in it may mean yes on its own (not "you can", "go ahead", "allow", "okay"): a microphone that hears it must not write a yes
    most=8, unit="images", spends=True)
VIDEO = Kind(
    "video_summary", True,
    N_("Watching and summarizing videos"),  # tr: a kind of step in the list "Voxling does these without asking" in Settings > Safety
    "Summarizing a public YouTube video (web.video_summary). It asks because the link goes to the AI service and a "
    "summary is billed by the video's length.",
    N_("From now on Voxling watches and summarizes videos without asking first. To change this later: Settings, "
       "then Safety."),  # tr: said aloud by Voxling, as its own question before the user allows video summaries for good, and once after they chose "Always allow". No word in it may mean yes on its own (not "you can", "go ahead", "allow", "okay"): a microphone that hears it must not write a yes
    most=3, unit="videos", spends=True)

# Sensitive: these ask every time.
SEND = _sensitive("send", N_("Sending, posting or sharing"),  # tr: a kind of step Voxling always asks about
                  "Anything that reaches other people: an email or message, an invitation to guests, a post, a file "
                  "given to another app or service.")
DELETE = _sensitive("delete", N_("Deleting"),  # tr: a kind of step Voxling always asks about
                    "Deleting or removing files, slides, events, a drawing that was not saved, or data in a connected app.")
OVERWRITE = _sensitive("overwrite", N_("Replacing or writing over your data"),  # tr: a kind of step Voxling always asks about
                       "Replacing an existing file, writing over cells that hold data, restoring an older state, moving "
                       "many files at once.")
PAY = _sensitive("pay", N_("Paying or ordering"),  # tr: a kind of step Voxling always asks about
                 "Anything that pays, charges or orders.")
SETTINGS = _sensitive("settings", N_("Changing settings or accounts"),  # tr: a kind of step Voxling always asks about
                      "System, network, account and security settings on this PC, and settings, members or sharing in "
                      "a connected app.")
SECRETS = _sensitive("secrets", N_("Passwords, keys and private places"),  # tr: a kind of step Voxling always asks about
                     "Password and key stores, the clipboard, system folders and other private places; an address the "
                     "user did not give.")
INSTALL = _sensitive("install", N_("Installing or removing programs"),  # tr: a kind of step Voxling always asks about
                     "Installing, updating or uninstalling a program, and downloading a program or script file.")
RUN = _sensitive("run", N_("Running programs or commands"),  # tr: a kind of step Voxling always asks about
                 "A command, a shell or system tool, a program or script file, a command-line app the user added.")
QUIT = _sensitive("quit", N_("Ending an app or the PC's session"),  # tr: a kind of step Voxling always asks about
                  "Force-quitting an app (unsaved work is lost), shutting down, restarting or signing out.")
SCREEN = _sensitive("screen", N_("Clicking and typing in apps"),  # tr: a kind of step Voxling always asks about
                    "Every question of the safety gate about a mouse or keyboard step, and the question before "
                    "Voxling uses the real mouse and keyboard.")
CONNECTED = _sensitive("connected", N_("Changing something in a connected app"),  # tr: a kind of step Voxling always asks about
                       "A connected app's tool that changes something in the user's account there.")
LOCAL_NETWORK = _sensitive("local_network", N_("Opening an address on this PC or your network"),  # tr: a kind of step Voxling always asks about
                           "A page on this PC or the local network (a router), and formulas or tools that reach out by "
                           "themselves.")
ASK_FIRST = _sensitive("ask_first", N_("Apps you set to \"Ask first\""),  # tr: a kind of step Voxling always asks about; "Ask first" is a choice in Settings > Apps
                       "Settings > Apps \"Ask first\": the user's own rule.")
AGREE = _sensitive("agree", N_("Accepting terms or giving consent"),  # tr: a kind of step Voxling always asks about
                   "A button on a web page that accepts terms or conditions or gives consent, cookies included "
                   "(web.press).")
UNCLEAR = _sensitive("unclear", N_("Steps Voxling cannot place"),  # tr: a kind of step Voxling always asks about
                     "A question no code gave a kind, or a risk check that failed.")

KINDS: dict[str, Kind] = {k.id: k for k in (
    IMAGES, VIDEO, SEND, DELETE, OVERWRITE, PAY, SETTINGS, SECRETS, INSTALL, RUN, QUIT, SCREEN, CONNECTED,
    LOCAL_NETWORK, ASK_FIRST, AGREE, UNCLEAR)}
ALLOWABLE: tuple[Kind, ...] = tuple(k for k in KINDS.values() if k.always)

# A risk kind (``skills.base.Risk.kind``) that says by itself which permission kind a question is. "files", "system"
# and "network" do not (a replaced file, a moved folder and a link to the AI service are different things): a question
# of those names its permission kind itself, and tests/test_standing.py fails for one that does not.
FROM_RISK_KIND: dict[str, Kind] = {
    "delete": DELETE, "send": SEND, "command": RUN, "install": INSTALL, "privacy": SECRETS, "power": QUIT,
    "quit": QUIT, "app": ASK_FIRST,
}

# What the user hears or reads, once, when they say "always" to a question of a sensitive kind.
ONCE_ONLY = N_("That was a yes for this once. Voxling always asks before a step like this one.")  # tr: said once after the user answered "yes, always" to a question that can never be allowed for good
# ... and when they say it in private mode, where a standing permission is neither used nor given.
PRIVATE_ONCE = N_("That was a yes for this once. In private mode Voxling asks every time.")  # tr: said once after the user answered "yes, always" during private mode, to a question about making images or summarizing a video
# Why a question comes although its kind is allowed for good (added to the question's own reason).
LARGE = N_("This is more than Voxling does without asking, so it asks.")  # tr: under a question; the user had allowed this kind of step for good, but this request is unusually large
UNKNOWN_ALLOWANCE = N_("Voxling could not check how much of this month's allowance is left, so it asks.")  # tr: under a question; the user had allowed this kind of step for good, but the app could not read their subscription's status
NEARLY = N_("This month's allowance is nearly used up, so Voxling asks.")  # tr: under a question; the user had allowed this kind of step for good, but their subscription's monthly allowance is almost gone
OTHER_SERVICE = N_("You allowed this for another service, so Voxling asks.")  # tr: under a question; the user had allowed this kind of step for good, but for a different AI service than the one that would be used now
# Beside a step in a receipt or History.
RAN_STANDING = N_("Done without asking: you allowed this for good")  # tr: beside a step in a receipt or History: Voxling did it without the usual question because the user chose "Always allow" for this kind of step
RAN_REQUEST = N_("Done without asking again: you said yes earlier in this request")  # tr: beside a step in a receipt or History: Voxling did not ask a second time in the same request
# Voxling's own question, after the user answered "yes, always": the card's title (its text is ``Kind.stops``).
GRANT_TITLE = N_("Allow this from now on?")  # tr: title of a question card; the text under it says what Voxling would stop asking about
GRANT_KIND = "standing"  # the question's ``kind``: the app says it itself, and only a yes begun after that counts
# ... beside a step that was started that way and then failed or ran out of time (it may still be billed).
STARTED_STANDING = N_("Started without asking: you allowed this for good")  # tr: beside a step in a receipt or History that failed: Voxling had started it without the usual question because the user chose "Always allow" for this kind of step
STARTED_REQUEST = N_("Started without asking again: you said yes earlier in this request")  # tr: beside a step in a receipt or History that failed: Voxling had not asked a second time in the same request
BUTTON = N_("Always allow")  # tr: Button on the question card, beside "Not now" and "Allow": Voxling stops asking about this kind of step. Short: about 16 characters.


def kind(id_: Any) -> Kind:
    """The kind with this id; ``UNCLEAR`` for one nobody knows."""
    return KINDS.get(str(id_ or ""), UNCLEAR)


def of(risk: Any) -> Kind:
    """The permission kind of a question (a ``skills.base.Risk``): the one it names, else the one its risk kind
    stands for, else ``UNCLEAR``. A name nobody knows is ``UNCLEAR`` too: it never passes for an allowable kind."""
    named = str(getattr(risk, "permission", "") or "")
    if named:
        return KINDS.get(named, UNCLEAR)
    return FROM_RISK_KIND.get(str(getattr(risk, "kind", "") or ""), UNCLEAR)


# --------------------------------------------------------------------------- what is stored


@dataclass(frozen=True)
class Grant:
    """One stored permission."""

    kind: Kind
    scopes: tuple[str, ...]
    since: str  # the day it was given, ISO
    how: str  # "button" | "voice"


def _clean_scope(scope: Any) -> str:
    text = "".join(c for c in str(scope or "").lower() if c.isalnum() or c in ":_-")[:40]
    return text


def _parse(kind_id: str, value: Any) -> Grant | None:
    found = KINDS.get(str(kind_id))
    if found is None or not found.always or not isinstance(value, str):
        return None
    parts = value.split("|")
    if len(parts) != 5 or parts[0] != str(FORMAT) or parts[1] != str(found.version):
        return None
    scopes = tuple(s for s in (_clean_scope(p) for p in parts[2].split(",")) if s)
    if not scopes or parts[4] not in ("button", "voice"):
        return None
    try:
        since = date.fromisoformat(parts[3]).isoformat()
    except ValueError:
        return None
    return Grant(found, scopes, since, parts[4])


def _format(grant: Grant) -> str:
    return "|".join((str(FORMAT), str(grant.kind.version), ",".join(grant.scopes), grant.since, grant.how))


def _store(settings: Any) -> dict:
    own = getattr(settings, "own_settings", settings)  # behind the engine's view: the user's own settings
    held = getattr(own, "standing", None)
    if not isinstance(held, dict):
        held = {}
        try:
            own.standing = held
        except Exception:  # noqa: BLE001 - settings that cannot hold it: nothing is allowed for good
            pass
    return held


def clean(stored: Any) -> dict[str, str]:
    """What a settings file may hold: only whole entries of allowable kinds, in this format. Everything else goes
    (an entry of a sensitive or unknown kind never loosens anything)."""
    out: dict[str, str] = {}
    if not isinstance(stored, dict):
        return out
    for key, value in stored.items():
        grant = _parse(key, value)
        if grant is not None:
            out[grant.kind.id] = _format(grant)
    return out


def listed(settings: Any) -> list[Grant]:
    """The user's standing permissions, in the order of ``ALLOWABLE``."""
    held = _store(settings)
    found = (_parse(k.id, held.get(k.id)) for k in ALLOWABLE)
    return [g for g in found if g is not None]


def granted(settings: Any, kind_: Kind, scope: str = "") -> bool:
    """Is ``kind_`` allowed for good, for this service?"""
    if not kind_.always:
        return False
    grant = _parse(kind_.id, _store(settings).get(kind_.id))
    return grant is not None and (_clean_scope(scope) or VOXLING) in grant.scopes


def granted_elsewhere(settings: Any, kind_: Kind, scope: str = "") -> bool:
    """It is allowed for good, but for another service than this one."""
    grant = _parse(kind_.id, _store(settings).get(kind_.id)) if kind_.always else None
    return grant is not None and (_clean_scope(scope) or VOXLING) not in grant.scopes


def grant(settings: Any, kind_: Kind, scope: str = "", how: str = "button", *, today: date | None = None) -> bool:
    """Store a standing permission. False, and nothing is stored, for a sensitive kind: whatever calls this."""
    if not kind_.always or KINDS.get(kind_.id) is not kind_:
        log.warning("standing: a permission for a kind that always asks was not stored")
        return False
    scope = _clean_scope(scope) or VOXLING
    held = _store(settings)
    before = _parse(kind_.id, held.get(kind_.id))
    scopes = tuple(dict.fromkeys((*(before.scopes if before else ()), scope)))[-6:]
    held[kind_.id] = _format(Grant(kind_, scopes, (today or date.today()).isoformat(),
                                   how if how in ("button", "voice") else "button"))
    log.info("standing: %s is allowed for good (%s)", kind_.id, how)
    return True


def revoke(settings: Any, kind_id: str) -> bool:
    """Ask again for this kind. True when there was a permission to take away."""
    held = _store(settings)
    had = held.pop(str(kind_id), None) is not None
    if had:
        log.info("standing: %s asks again", kind_id)
    return had


def clear(settings: Any) -> int:
    """Ask again for everything. Returns how many permissions went."""
    held = _store(settings)
    n = len(held)
    held.clear()
    if n:
        log.info("standing: every kind asks again (%d removed)", n)
    return n


# --------------------------------------------------------------------------- the offer and its answer


@dataclass
class _Offer:
    kind: Kind
    scope: str
    offered: bool  # "Always allow" may be chosen for it
    at: float
    how: str = ""  # "button" | "asked" once the user said always


_offers: dict[str, _Offer] = {}
_lock = threading.Lock()


def offer(kind_: Kind, scope: str = "", *, offered: bool | None = None, clock: Any = time.monotonic) -> dict:
    """What a question carries (``request["standing"]``): a token for the user's "always", the kind, and whether
    "Always allow" may be chosen (``offer``: only for an allowable kind)."""
    now = float(clock())
    token = uuid.uuid4().hex
    may = bool(kind_.always if offered is None else offered and kind_.always)
    with _lock:
        for old in [t for t, o in _offers.items() if now - o.at > OFFER_TTL_S]:
            _offers.pop(old, None)
        while len(_offers) >= 64:
            _offers.pop(next(iter(_offers)))
        _offers[token] = _Offer(kind_, _clean_scope(scope) or VOXLING, may, now)
    return {"token": token, "kind": kind_.id, "offer": may}


def of_request(request: Any) -> dict | None:
    """The standing part of a question, when it has one."""
    part = request.get("standing") if isinstance(request, dict) else None
    return part if isinstance(part, dict) and part.get("token") else None


def offered(request: Any) -> bool:
    """May "Always allow" be chosen for this question?"""
    part = of_request(request)
    if part is None or part.get("offer") is not True:
        return False
    with _lock:
        held = _offers.get(str(part["token"]))
    return held is not None and held.offered


def allowable(request: Any) -> bool:
    """Is this the question of a kind that is not sensitive (making images, a video summary), whether or not its
    card offers "Always allow" this time? (Not in private mode, over a bound, or with the allowance in doubt: then it
    asks and offers nothing, and "yes, always" is a yes for this once.)"""
    part = of_request(request)
    if part is None or request.get("kind") == GRANT_KIND:
        return False
    with _lock:
        held = _offers.get(str(part["token"]))
    return held is not None and held.kind.always


def clicked(request: Any) -> None:
    """Voxling's own question about a standing permission (``grant_question``) was answered yes with the button on
    its card, not in words: the permission is recorded as given by the button."""
    part = of_request(request)
    if part is None or not isinstance(request, dict) or request.get("kind") != GRANT_KIND:
        return
    with _lock:
        held = _offers.get(str(part["token"]))
        if held is not None:
            held.how = "button"


def accept(request: Any, how: str) -> bool:
    """The user said "always" to this question: on its card (``how`` "button"), or beside the yes in their own line
    that answers it ("asked": that grants nothing yet, the runner then asks Voxling's own question). Only noted
    here; the runner that asked decides what it means (``taken``). False for a question that carries no offer (a
    step on the screen): the caller tells the user that it asks every time."""
    part = of_request(request)
    if part is None or how not in ("button", "asked"):
        return False
    with _lock:
        held = _offers.get(str(part["token"]))
        if held is None:
            return False
        held.how = how
    return True


def taken(part: Any) -> str:
    """How the user said "always" to the question that carried ``part`` ("button", "asked" or ""), and forget it:
    an answer counts once."""
    if not isinstance(part, dict):
        return ""
    with _lock:
        held = _offers.pop(str(part.get("token") or ""), None)
    return held.how if held is not None else ""


def drop(part: Any) -> None:
    taken(part)


def grant_question(kind_: Kind, scope: str = "") -> dict:
    """Voxling's own question after "yes, always": shall this kind run without asking from now on? The app says it
    in its own voice (``brain.live.app_voice``: fixed words, never the model's), and only a plain yes begun after the
    whole of it was said, or the button on its card, answers it. It offers nothing further; its standing part only
    tells the runner whether the button answered it (``clicked``, ``taken``)."""
    return {"kind": GRANT_KIND, "title": GRANT_TITLE, "detail": kind_.stops, "say": kind_.stops, "x": None, "y": None,
            "standing": offer(kind_, scope, offered=False)}


# --------------------------------------------------------------------------- what ran without a question, lately

_uses: list[tuple[float, str, int]] = []  # (when, kind, units) run on a standing permission, in this run of the app


def note_use(kind_: Kind, size: int, *, now: float | None = None) -> None:
    """``size`` units of this kind ran on a standing permission."""
    at = time.monotonic() if now is None else float(now)
    longest = max(seconds for seconds, _factor in WINDOWS)
    with _lock:
        _uses[:] = [u for u in _uses if at - u[0] <= longest][-400:]
        _uses.append((at, kind_.id, max(1, int(size))))


def used_within(kind_: Kind, seconds: float, *, now: float | None = None) -> int:
    at = time.monotonic() if now is None else float(now)
    with _lock:
        return sum(n for when, kind_id, n in _uses if kind_id == kind_.id and at - when <= seconds)


def over_window(kind_: Kind, size: int, *, now: float | None = None) -> bool:
    """Would ``size`` more units be more than a standing permission takes in ten minutes or in an hour?"""
    return bool(kind_.most) and any(used_within(kind_, seconds, now=now) + max(1, size) > kind_.most * factor
                                    for seconds, factor in WINDOWS)


def forget_uses() -> None:
    """Start counting anew (tests)."""
    with _lock:
        _uses.clear()


# --------------------------------------------------------------------------- one request


@dataclass
class RequestConsent:
    """What the user said yes to in one request, and what the request made. A yes covers what its question named:
    the call itself, and the numbers the card stated for the rest of the request (``cover``), exactly. Nothing is
    covered that no card said."""

    yes: dict[tuple[str, str], int] = field(default_factory=dict)  # (kind, scope) -> units a card named that are still to come
    made: dict[str, int] = field(default_factory=dict)  # kind -> units this request ran in any way, asked or not
    asked: int = 0  # questions this request asked
    skipped: int = 0  # steps that ran without one (a standing permission, or numbers an earlier card named)
    foreseen: list[tuple[Kind, str, int]] = field(default_factory=list)  # what the job will still ask for, as far as known

    def covered(self, kind_: Kind, scope: str, size: int) -> bool:
        return kind_.always and self.yes.get((kind_.id, scope), 0) >= max(1, size)

    def cover(self, kind_: Kind, scope: str, size: int) -> None:
        """The card the user said yes to named ``size`` more units of this kind for this request: exactly those run
        without another question."""
        if kind_.always and size > 0:
            self.yes[(kind_.id, scope)] = min(kind_.most, int(size))

    def ran(self, kind_: Kind, scope: str, size: int, how: str) -> None:
        """A call of this kind runs: ``how`` "asked" (the user said yes to it), "always" (a standing permission) or
        "request" (numbers an earlier card named)."""
        size = max(1, size)
        self.made[kind_.id] = self.made.get(kind_.id, 0) + size
        if how != "asked":
            self.skipped += 1
        if how == "request":
            self.yes[(kind_.id, scope)] = max(0, self.yes.get((kind_.id, scope), 0) - size)
        self._came(kind_, scope, size)

    def _came(self, kind_: Kind, scope: str, size: int) -> None:
        """A foreseen call has come: it is no longer something still to ask about."""
        same = [i for i, (k, s, _n) in enumerate(self.foreseen) if k is kind_ and s == scope]
        exact = [i for i in same if self.foreseen[i][2] == size]
        if same:
            del self.foreseen[(exact or same)[0]]

    def to_come(self, kind_: Kind, scope: str, size: int) -> list[tuple[Kind, str, int]]:
        """What the job is known to need besides the call that asks now, summed per kind and service."""
        rest = list(self.foreseen)
        same = [i for i, (k, s, _n) in enumerate(rest) if k is kind_ and s == scope]
        exact = [i for i in same if rest[i][2] == max(1, size)]
        if same:
            del rest[(exact or same)[0]]
        sums: dict[tuple[str, str], tuple[Kind, str, int]] = {}
        for k, s, n in rest:
            sums[(k.id, s)] = (k, s, sums.get((k.id, s), (k, s, 0))[2] + n)
        return list(sums.values())

    def expect(self, items: Iterable[tuple[Kind, str, int]]) -> None:
        """What the job is known to need next (the steps of one plan): asked together with the first of them."""
        self.foreseen = [(k, s, max(1, n)) for k, s, n in items if k.always][:12]


@dataclass(frozen=True)
class Decision:
    """How standing permissions bear on one question."""

    kind: Kind
    scope: str = VOXLING
    size: int = 1
    run: str = ""  # "always": runs on a standing permission; "request": on this request's earlier yes; "": it asks
    offer: bool = False  # the question may offer "Always allow"
    note: str = ""  # why it asks although the kind is allowed for good


def allowance(secrets: Any, *, refresh: bool = False) -> str:
    """A Voxling subscriber's month, as far as the app truly knows: "ok", "nearly" (``NEARLY_USED`` or more is
    used) or "unknown" (no status was ever read for the saved key, or the one held is older than
    ``ALLOWANCE_MAX_AGE_S``). ``refresh``: read it again first when it is missing or old. That asks the service and
    may take a moment: never call it so on the thread that runs the conversation."""
    try:
        from .subscription import subscription

        held = subscription()
        status, age = held.known(secrets)
        if refresh and (status is None or age > ALLOWANCE_MAX_AGE_S):
            held.refresh(secrets, wait=True, force=True)
            status, age = held.known(secrets)
    except Exception:  # noqa: BLE001 - not known
        log.warning("standing: the subscription status could not be read")
        return "unknown"
    if status is None or age > ALLOWANCE_MAX_AGE_S:
        return "unknown"
    if getattr(status, "active", True) is not True or getattr(status, "used_known", True) is not True:
        return "unknown"  # a plan that is not active, or a status that did not say how much is used
    try:
        share = float(getattr(status, "used_share", None))
    except (TypeError, ValueError):
        return "unknown"
    if not math.isfinite(share) or share < 0:
        return "unknown"
    return "nearly" if share >= NEARLY_USED else "ok"


def nearly_used(secrets: Any) -> bool:
    """A Voxling subscriber's month is known to be nearly used up."""
    return allowance(secrets) == "nearly"


def decide(settings: Any, secrets: Any, consent: RequestConsent | None, risk: Any, *, user_rule: bool = False,
           private_mode: bool = False, now: float | None = None) -> Decision:
    """What happens to a skill's question. ``user_rule``: Settings > Apps "Ask first" asks for it, which nothing here
    changes. ``private_mode``: a standing permission is neither used nor offered. ``now``: the clock's reading, for
    the bounds over time (tests)."""
    kind_ = of(risk)
    scope = _clean_scope(getattr(risk, "scope", "")) or VOXLING
    try:
        size = max(1, int(getattr(risk, "size", 1) or 1))
    except (TypeError, ValueError):
        size = 1
    if not kind_.always or user_rule or private_mode:
        return Decision(kind_, scope, size)
    metered = kind_.spends and scope == VOXLING

    def month() -> str:
        """Why a subscriber's month makes this step ask ("" when it does not)."""
        state = allowance(secrets) if metered else "ok"
        return "" if state == "ok" else NEARLY if state == "nearly" else UNKNOWN_ALLOWANCE

    if consent is not None and consent.covered(kind_, scope, size):
        # Numbers a card named, and the user said yes to them. A month that is nearly used up by now, or not known,
        # asks once more all the same.
        return Decision(kind_, scope, size, note=month()) if month() else Decision(kind_, scope, size, run="request")
    if not granted(settings, kind_, scope):
        note = OTHER_SERVICE if granted_elsewhere(settings, kind_, scope) else ""
        return Decision(kind_, scope, size, offer=True, note=note)
    made = consent.made.get(kind_.id, 0) if consent is not None else 0
    if kind_.most and (made + size > kind_.most or over_window(kind_, size, now=now)):
        return Decision(kind_, scope, size, note=LARGE)
    if month():
        return Decision(kind_, scope, size, note=month())
    return Decision(kind_, scope, size, run="always")


__all__ = [
    "ALLOWABLE", "ALLOWANCE_MAX_AGE_S", "ASK_FIRST", "BUTTON", "CONNECTED", "DELETE", "Decision", "FORMAT", "FROM_RISK_KIND",
    "GRANT_KIND", "GRANT_TITLE", "Grant", "IMAGES", "INSTALL", "KINDS", "Kind", "LARGE", "LOCAL_NETWORK", "NEARLY",
    "NEARLY_USED", "ONCE_ONLY", "OTHER_SERVICE", "OVERWRITE", "OWN_KEY", "PAY", "PRIVATE_ONCE", "QUIT", "RAN_REQUEST",
    "RAN_STANDING", "RUN", "RequestConsent", "SCREEN", "SECRETS", "SEND", "SETTINGS", "STARTED_REQUEST", "STARTED_STANDING",
    "UNCLEAR", "UNKNOWN_ALLOWANCE", "VIDEO",
    "VOXLING", "WINDOWS", "accept", "allowable", "allowance", "clean", "clear", "clicked", "decide", "drop", "forget_uses", "grant",
    "grant_question",
    "granted", "kind", "listed", "nearly_used", "note_use", "of", "of_request", "offer", "offered", "over_window", "revoke",
    "taken", "used_within",
]
