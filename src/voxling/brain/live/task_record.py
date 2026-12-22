"""What a worker task made and touched, kept in code for the follow-ups of the conversation.

On 21 Dec 2026 (21:41-21:52) the user had five Word summaries made, then said "make the summaries more detailed".
By then the live model's context had been trimmed (``gemini.CONTEXT_TRIGGER_TOKENS``) after a 44,600-token
``web.read``, nothing said which five files they were, and the model searched the Desktop and opened files in an
unrelated private folder. Here every worker task leaves a ``TaskRecord`` built from its steps' results, not from
what any model said: the goal, the files made or changed (paths), tabs and addresses opened, events and drafts,
windows and apps touched, which steps were verified, and the question still open. The records go:

- to the job worker at the start of every task (``background``), so "make those longer" names the five paths;
- to the live model, compactly, in each job's note (``brief``), and in the note a fresh session starts with.

Only text and small lists live here; ``LiveTools`` keeps the records of the conversation (``records``).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

MAX_RECORDS = 6  # the newest tasks of a conversation that are kept
MAX_ITEMS = 12  # of each kind in one record
_PATH = re.compile(r"^(?:[a-zA-Z]:\\|\\\\|~\\|%\w+%\\|(?:desktop|documents|downloads|pictures|music|videos|onedrive)\\)"
                   r"[^\n<>\"|?*]{1,240}$", re.I)
_URL = re.compile(r"^https?://[^\s]{3,400}$", re.I)
_PATH_KEYS = frozenset({"path", "paths", "saved_to", "file", "files", "output", "zip", "documents", "docs", "made",
                        "attachments",
                        "created", "written", "to", "target", "destination", "new_path"})
_URL_KEYS = frozenset({"url", "urls", "tabs", "links", "opened", "pages", "tabs_verified"})
_MAIL = ("web.mail_with_files", "web.mail_draft", "web.email", "web.mail_attach", "office.outlook_draft")
_EVENT = ("office.calendar_event", "web.calendar")
_WINDOW = ("apps.open", "apps.switch_to", "apps.front", "office.word_open", "office.excel_open", "files.open")
# A skill that only reads: a path it names was read, not made or changed.
_READS = re.compile(r"\.(calendar_check|read|find|list|properties|links|search|now_playing|excel_read|ppt_read|word_read|"
                    r"find_and_read|mail_read|battery|datetime|info|network|storage|volume_get|theme_get|"
                    r"brightness_get|wifi_status|wifi_networks|displays|power_plans)$")


def _clip(text: Any, n: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _add(items: list[str], value: str) -> None:
    if value and value not in items and len(items) < MAX_ITEMS:
        items.append(value)


@dataclass
class TaskRecord:
    goal: str
    outcome: str = "running"  # verified | incomplete | not_verified | failed | asking | waiting | stopped | running
    summary: str = ""
    files: list[str] = field(default_factory=list)  # made or changed
    read: list[str] = field(default_factory=list)  # only read
    links: list[str] = field(default_factory=list)  # tabs and addresses opened
    events: list[str] = field(default_factory=list)
    drafts: list[str] = field(default_factory=list)
    windows: list[str] = field(default_factory=list)
    verified: list[str] = field(default_factory=list)  # steps whose change was read back or checked
    unverified: list[str] = field(default_factory=list)  # changes nothing confirmed
    failed: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # asked for, and not there at the end
    there: list[str] = field(default_factory=list)  # what the look at the end found (``skills.end_state``)
    question: str = ""  # what the task is waiting for the user to answer
    unseen_events: dict[str, str] = field(default_factory=dict)  # title -> its line in ``unverified``

    def settle(self, end: Any) -> None:
        """The look at the end of the job (``end_state.EndState``) replaces what the steps left open on their way:
        a doubt a later step or a reading settled is gone, and so is a step that did not work when all is there."""
        self.verified += [x for x in end.settled if x not in self.verified]
        self.unverified = list(end.doubts)
        self.missing, self.there = list(end.missing), list(end.there)
        self.failed = list(end.failed) + ([] if end.complete else [x for x in end.stumbles if x not in end.failed])

    def add_step(self, name: str, args: dict, result: Any, said: str = "", verdict: bool | None = None) -> None:
        """One step of the worker (``name``: a skill, screen_job, act...) and its result. ``said``: the step's own
        sentence; ``verdict``: ``evidence.skill_verdict`` (True verified, False unproven change, None no change)."""
        args = args if isinstance(args, dict) else {}
        res = result if isinstance(result, dict) else {}
        what = _clip(said or name, 90)
        ok = res.get("ok", "error" not in res) is not False
        if res.get("status") == "asking":
            data = res.get("data") if isinstance(res.get("data"), dict) else {}
            self.question = _clip(data.get("question") or res.get("error") or res.get("summary"), 200)
            return
        if not ok:
            _add(self.failed, f"{what}: {_clip(res.get('error') or res.get('result') or res.get('summary'), 120)}")
            return
        if verdict is True:
            _add(self.verified, what)
        elif verdict is False:
            _add(self.unverified, what)
        data = res.get("data") if isinstance(res.get("data"), dict) else {}
        title = " ".join(str(data.get("title") or args.get("title") or "").split()).casefold()
        action = str(args.get("action") or "")
        if name == "office.calendar_event" and verdict is False and title:
            self.unseen_events[f"-{title}" if action == "delete" else title] = what
        elif name == "office.calendar_check" and isinstance(data.get("found"), bool):
            # Saved but not confirmed then, seen on the calendar now; or deleted but not confirmed, and gone now.
            line = self.unseen_events.pop(title if data["found"] else f"-{title}", "")
            if line in self.unverified:
                self.unverified.remove(line)
                _add(self.verified, line)
        reads = bool(_READS.search(name))
        found: tuple[list[str], list[str]] = ([], [])
        _walk(res.get("data"), found, 0)
        _walk({k: v for k, v in args.items() if k in _PATH_KEYS or k in _URL_KEYS}, found, 0)
        for path in found[0]:
            _add(self.read if reads else self.files, path)
        if not reads:
            for path in found[0]:
                if path in self.read:
                    self.read.remove(path)
        for url in found[1]:
            _add(self.links, url)
        if name in _EVENT:
            old = _clip(args.get("title") or args.get("subject") or args.get("text"), 60)
            title = _clip(args.get("new_title"), 60) or old
            when = _clip(args.get("new_when") or args.get("when") or args.get("date") or args.get("start"), 60)
            if action in ("delete", "change") and old:  # what was listed before is no longer so
                self.events = [e for e in self.events if not e.casefold().startswith(f"'{old}'".casefold())]
            if action == "delete":
                if verdict is True:
                    _add(self.events, f"'{old}' was deleted" if old else "an event was deleted")
                return
            app = _clip(args.get("app") or data.get("app"), 30)
            _add(self.events, " ".join(x for x in (f"'{title}'" if title else "event", f"at {when}" if when else "",
                                                   f"in {app}" if app else "") if x))
        elif name in _MAIL:
            to = args.get("to")
            to = ", ".join(map(str, to)) if isinstance(to, list) else str(to or "")
            subject = _clip(args.get("subject"), 60)
            service = _clip(args.get("service") or ("outlook" if name.startswith("office") else ""), 20)
            _add(self.drafts, " ".join(x for x in (f"{service} draft" if service else "draft",
                                                   f"to {_clip(to, 60)}" if to else "",
                                                   f"'{subject}'" if subject else "") if x))
        elif name in _WINDOW:
            target = args.get("name") or args.get("app") or args.get("path")
            if target:
                _add(self.windows, _clip(target, 60))
        elif name == "screen_job":
            _add(self.windows, "screen: " + _clip(args.get("text"), 70))

    @property
    def empty(self) -> bool:
        """Nothing made, read, opened or touched (a question answered from a result, a task that did nothing)."""
        return not any((self.files, self.read, self.links, self.events, self.drafts, self.windows, self.unverified,
                        self.failed, self.question))

    def brief(self, limit: int = 700) -> str:
        """The record in a few lines (for the live model and the worker): what was made, where, what is open."""
        parts = [f"Task: {_clip(self.goal, 140)} -> {self.outcome}"]
        for label, items in (("files made or changed", self.files), ("files read", self.read),
                             ("tabs", self.links), ("events", self.events), ("drafts", self.drafts),
                             ("windows", self.windows), ("missing", self.missing), ("not verified", self.unverified),
                             ("failed", self.failed)):
            if items:
                parts.append(f"{label}: " + "; ".join(items))
        if self.question:
            parts.append(f"waiting for the user's answer to: {self.question}")
        text = "\n".join(parts)
        return text if len(text) <= limit else text[: limit - 1] + "…"


def _walk(node: Any, found: tuple[list[str], list[str]], depth: int, key: str = "") -> None:
    """Paths and addresses in a result's data, by the key they sit under (``_PATH_KEYS``, ``_URL_KEYS``) or by
    their shape."""
    if depth > 4:
        return
    if isinstance(node, dict):
        for k, v in list(node.items())[:40]:
            _walk(v, found, depth + 1, str(k).lower())
    elif isinstance(node, (list, tuple)):
        for v in list(node)[:40]:
            _walk(v, found, depth + 1, key)
    elif isinstance(node, str):
        s = node.strip()
        if _URL.match(s) and (key in _URL_KEYS or key in _PATH_KEYS or not key or key == "url"):
            if s not in found[1]:
                found[1].append(s)
        elif _PATH.match(s) and (key in _PATH_KEYS or key == "path") and "\\" in s:
            if s not in found[0]:
                found[0].append(s)


# Words that point back at what was made before ("make them longer", "email that file", "move the event").
_FOLLOW = re.compile(
    r"\b(?:them|those|these|that|this|it|they|the same|again|the (?:files?|documents?|docs?|summar(?:y|ies)|event|"
    r"meeting|deck|slides|presentation|workbook|sheet|spreadsheet|report|draft|email|tabs?|pages?|articles?|chart))\b|"
    r"\b(?:esos|esas|estos|estas|eso|ellos|ellas|ces|cela|ça|ceux|celles|deze|die|dat)\b|"
    r"(?:^|\s)(?:هذه|هذا|تلك|ذلك|هؤلاء|نفس|الملفات|المستندات|الملخصات|الحدث|الاجتماع|المسودة|العرض)(?=\s|$|[.,!؟،])", re.I)


def is_follow_up(request: str) -> bool:
    """The request refers back to something made before ("make them longer", "email that file")."""
    return bool(_FOLLOW.search(" ".join(str(request or "").split())))


def keep(records: list[TaskRecord], record: TaskRecord) -> None:
    """Add a record and keep only the newest ``MAX_RECORDS``."""
    if record not in records:
        records.append(record)
    del records[:-MAX_RECORDS]


def background(records: list[TaskRecord], limit: int = 2400) -> str:
    """What the worker reads before a task: the earlier tasks of this conversation, newest last. A follow-up
    ("make them longer", "email that file") works on these, never on a search of the user's folders."""
    if not records:
        return ""
    lines = [r.brief(800) for r in records[-4:]]
    text = ("Earlier tasks in this conversation, newest last (Voxling's own record of what they made; a follow-up "
            "such as 'make them longer', 'move that event' or 'email that file' means these files, events and "
            "drafts: use their paths and names as given, and never search the user's folders for them):\n"
            + "\n\n".join(lines))
    return text if len(text) <= limit else "…" + text[-(limit - 1):]
