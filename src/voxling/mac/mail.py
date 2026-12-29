"""Open an email draft: the recipients, the subject and the text the user gave, and nothing else.

A draft opens in the Mac's own mail app, in Gmail or in Outlook on the web, through the address each of them has for
it. Voxling never sends: the user presses Send. In a typed command the words of the email are the user's own; a longer text
is written there.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

from ..core.text import N_, fmt, marked
from .actions import MacActionError
from .people import find_people, shown

MAX_LINK = 2048  # characters; an Arabic letter takes six of them
_REQUEST = re.compile(
    r"^(?:(?:okay|ok|sure),?\s+)?(?:(?:please|can you|could you|i want you to)\s+)?"
    r"(?:(?:write|draft|compose|prepare|open|create|start|make|send)\s+(?:(?:a|an|the|new)\s+)*e-?mail(?:\s+draft)?\s+to"
    r"|e-?mail)\s+(?P<rest>\S.*)$", re.I | re.S)
_APP = re.compile(r"[\s,]+(?:in|on|with|using)\s+(?:(?:my|the)\s+)?(?:(?P<gmail>gmail|google mail)|"
                  r"(?P<outlook>(?:microsoft )?outlook on the web)|(?P<app>apple mail|mail app|default mail app))$", re.I)
_SUBJECT = re.compile(r"\s+(?:about|with (?:the )?subject|subject)\s+", re.I)
_BODY = re.compile(r"[\s,]+(?:and\s+)?(?:saying|that says|with (?:the )?(?:text|body|message))\s+", re.I)
_LABELS = {"app": N_("your mail app"), "gmail": "Gmail", "outlook": N_("Outlook on the web (work or school)")}
_TARGETS = {"gmail": ("https", "mail.google.com", "/mail/"),
            "outlook": ("https", "outlook.office.com", "/mail/deeplink/compose")}


@dataclass(frozen=True)
class MailDraft:
    people: tuple[tuple[str, str], ...]  # (name, address)
    subject: str
    body: str
    service: str
    url: str

    @property
    def title(self) -> str:
        return fmt("Open an email draft in {app}", app=marked(_LABELS[self.service]))

    @property
    def details(self) -> tuple[str, ...]:
        lines = [fmt("To: {people}", people=", ".join(shown(*person) for person in self.people))]
        if self.subject:
            lines.append(fmt("Subject: {subject}", subject=self.subject))
        if self.body:
            lines.append(fmt("Text: {text}", text=self.body))
        return (*lines, N_("Voxling sends nothing. You check the draft and press Send."))


def _quiet(text: str) -> str:
    """The same text with nothing readable between quotation marks, so no word in them divides the request."""
    return re.sub(r'"[^"]*"|“[^”]*”|«[^»]*»', lambda m: m[0][0] + "\x01" * (len(m[0]) - 2) + m[0][-1], text)


def _plain(text: str) -> str:
    text = text.strip().strip(",").strip()
    if len(text) > 1 and (text[0], text[-1]) in {('"', '"'), ("“", "”"), ("«", "»"), ("'", "'")}:
        text = text[1:-1].strip()
    return text


def match_mail(text: str, said: str = "") -> MailDraft | None:
    """The draft these words ask for. ``said``: the user's own words, when ``text`` was written by a planning model."""
    request = _REQUEST.match(text.strip())
    if request is None:
        return None
    rest = request["rest"].rstrip()
    app = _APP.search(_quiet(rest.rstrip(".!? ")))
    service = app.lastgroup if app else "app"
    if app:
        rest = rest[:app.start()]
    body = _BODY.search(_quiet(rest))
    words, rest = (_plain(rest[body.end():]), rest[:body.start()]) if body else ("", rest)
    about = _SUBJECT.search(_quiet(rest))
    subject, names = (_plain(rest[about.end():]), rest[:about.start()]) if about else ("", rest)
    named = app is not None or bool(re.search(r"@|\bat\b.+\bdot\b", names))
    try:
        people = find_people(names.strip(" ,.!?"), said or text)
    except MacActionError:
        if named or said:
            raise
        # "Write an email to my boss about a raise" is a question for the assistant, unless the list knows who it is.
        from ..skills import guests

        if any(guest.options or guest.address for guest in guests.resolve(names.strip(" ,.!?"), lines=(text,))):
            raise
        return None
    if any(unicodedata.category(c) in {"Cc", "Cs", "Zl", "Zp"} for c in subject + words):
        raise MacActionError(N_("Enter the email request on a single line."))
    if said:
        folded = " ".join(said.casefold().split())
        if any(" ".join(part.casefold().split()) not in folded for part in (subject, words)):
            raise MacActionError("The subject and the text must be the user's own words.")
    return _draft(people, subject, words, service)


def make_draft(names: str, subject: str, words: str, service: str, said: str) -> MailDraft:
    """The draft an assistant asked for. Everyone in ``names`` must stand in ``said``, the user's own words. The subject and
    the text may be the assistant's: the user reads both before the draft opens, and sends it themselves."""
    subject, words = " ".join(subject.split()), "\n".join(" ".join(line.split()) for line in words.strip().splitlines())
    if any(unicodedata.category(c) in {"Cc", "Cs", "Zl", "Zp"} or c in "\u202d\u202e" for c in subject + words.replace("\n", "")):
        raise MacActionError("The subject or the text holds hidden characters.")
    return _draft(find_people(names, said), subject, words, service)


def _draft(people, subject: str, words: str, service: str) -> MailDraft:
    if len(subject) > 255:
        raise MacActionError(N_("This is too long for a draft link. Open the draft first and write the text there."))
    return MailDraft(people, subject, words, service, _link(service, [a for _n, a in people], subject, words))


def _link(service: str, to: list[str], subject: str, body: str) -> str:
    """The address that opens the draft (the ones of ``skills.webmail.SERVICES``, which fills in a page the Mac can't)."""
    names = {"to": ",".join(to), "su" if service == "gmail" else "subject": subject, "body": body}
    if service == "app":
        names.pop("to")
        start = "mailto:" + ",".join(quote(a, safe="@") for a in to)
    else:
        start = "{}://{}{}".format(*_TARGETS[service])
    fixed = "view=cm&fs=1&" if service == "gmail" else ""
    fields = fixed + "&".join(f"{name}={quote(value, safe='@,')}" for name, value in names.items() if value)
    url = start + ("?" + fields if fields else "")
    if len(url) > MAX_LINK:
        raise MacActionError(N_("This is too long for a draft link. Open the draft first and write the text there."))
    return url


def _open(url: str) -> bool:
    from AppKit import NSWorkspace
    from Foundation import NSURL

    link = NSURL.URLWithString_(url)
    return link is not None and bool(NSWorkspace.sharedWorkspace().openURL_(link))


def perform_mail(draft: MailDraft) -> str:
    """Open the approved draft. Nothing is sent."""
    if not isinstance(draft, MailDraft) or draft.service not in _LABELS:
        raise MacActionError(N_("Choose an email draft to review."))
    link = urlsplit(draft.url)
    if ((draft.service == "app" and link.scheme != "mailto") or link.fragment
            or (draft.service != "app" and (link.scheme, link.netloc, link.path) != _TARGETS[draft.service])):
        raise MacActionError(N_("The email link is invalid."))
    try:
        opened = _open(draft.url)
    except (ImportError, OSError):
        opened = False
    name = marked(_LABELS[draft.service])
    if not opened:
        raise MacActionError(fmt("Could not open the email draft in {app}.", app=name))
    return fmt("Asked {app} to open the draft. Nothing was sent. Check it and press Send yourself.", app=name)
