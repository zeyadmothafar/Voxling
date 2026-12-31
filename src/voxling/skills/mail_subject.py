"""A subject for a new email that was given none.

31 Dec 2026: "write an email that ..." gave a good body under an empty subject line. The model that writes the body is
asked to write the subject too (the skills' ``subject`` field says so); when it gives none, ``for_body`` takes one from
the body itself, in the body's own language: its first heading, else its first sentence that says something (never
"Hi Sara," or "I hope you are well"). No model, no guess: every word of it stands in the email.

Never used for an email that has a subject, nor when the user said they want none."""
from __future__ import annotations

import re
from typing import Any

from voxling.core import mail_markup as markup
from voxling.core.safety import looks_like_path

FIELD = ("Short and plain, in the body's language. With a body, always write one yourself when the user gave none; "
         "never leave it out.")
MOST_CHARS = 60
MOST_WORDS = 9
LEAST_CLAUSE = 12  # characters a first clause needs to stand by itself as a subject

# A line, or the start of one, that greets: up to its comma, or the whole line when nothing follows.
_GREETING = re.compile(
    r"^(?:hi|hello|hey|dear|good (?:morning|afternoon|evening|day)|greetings|to whom it may concern|"
    r"hoi|hallo|beste|geachte|lieve|dag|goede(?:morgen|middag|navond|ndag)|"
    r"hola|estimad[oa]s?|querid[oa]s?|buen(?:os|as) (?:d[ií]as|tardes|noches)|"
    r"bonjour|bonsoir|salut|coucou|ch[eè]r(?:e|s|es)?|madame|monsieur|"
    r"مرحبا\w*|أهلا\w*|اهلا\w*|السلام عليكم(?: ورحم[ةه] الله)?(?: وبركاته)?|تحي[ةه] طيب[ةه]|عزيز\w*|السيد\w*|صباح الخير|مساء الخير)(?!\w)", re.I)
_GREETED = 6  # words a greeting has at most ("Dear Sara and everyone in the team,")
_GREETED_BARE = 4  # ... and without a comma: "Hi Sam the printer is broken" says something
# A sentence of manners, which says nothing about the email.
_MANNERS = re.compile(
    r"^(?:(?:i|we) (?:hope|trust)\b.{0,60}\b(?:well|day|week|weekend|email|message)\b|(?:i )?hope (?:you|this|all)\b|"
    r"how are you|thank you for your (?:email|message)$|"
    r"(?:ik )?hoop(?: ik)? dat\b.{0,60}\bgoed\b|hoe gaat het|"
    r"espero que\b.{0,60}\bbien\b|c[oó]mo est[aá]s?|"
    r"j['’]esp[eè]re que\b.{0,60}\bbien\b|comment (?:vas|allez)|"
    r"(?:أتمنى|اتمنى|آمل|نأمل|أرجو) أن (?:تكون|تكونوا|تكوني|يصلك|تصلك)|كيف حالك)", re.I)
# Words before what a sentence is about.
_LEAD_IN = re.compile(
    r"^(?:(?:i am|i['’]m) (?:just )?writing to (?:let you know that|inform you that|tell you that|ask)|"
    r"(?:i|we) (?:just )?(?:wanted|want|would like|['’]d like) to (?:let you know|inform you|tell you)(?: that)?|"
    r"(?:just )?(?:a (?:quick|short) (?:note|reminder|update) )(?:that|to say(?: that)?)|please note that|"
    r"ik wil(?:de)? (?:je|jullie|u) (?:even )?(?:laten weten|melden) dat|hierbij laat ik (?:je|jullie|u) weten dat|"
    r"(?:te|le|les|os) (?:escribo|quer[ií]a) (?:para )?(?:informar(?:te|le|les|os)?|avisar(?:te|le|les|os)?|decir(?:te|le|les|os)?)"
    r"(?: de)? que|"
    r"je (?:t|v)(?:e|ous)? ?['’]?[ée]cris pour (?:te|vous) (?:dire|informer) que|"
    r"(?:أود|أريد|أكتب إليك|أكتب إليكم) (?:أن )?(?:إعلامك|إعلامكم|إبلاغك|إبلاغكم|أعلمك|أعلمكم|أبلغك|أبلغكم|لإعلامك|لإبلاغك|لإبلاغكم) "
    r"(?:بأن|أن))\s*,?\s+", re.I)
_SIGN_OFF = re.compile(
    r"^(?:(?:kind|best|warm) (?:regards|wishes)|regards|sincerely|yours|cheers|thanks|thank you|best|"
    r"(?:met )?(?:vriendelijke )?groet\w*|groetjes|saludos|atentamente|un saludo|cordialement|merci|bien [àa] (?:toi|vous)|"
    r"(?:مع )?(?:أطيب )?(?:خالص )?التحي\w*|مع تحيات\w*|شكرا\w*)[\s,.!،]*$", re.I)
_SENTENCE = re.compile(r"(?<=[.!?؟…])\s+")
_ENDS = " \t.,;:!،؛…-–—"
# "Leave the subject empty": then it stays empty.
_WANTS_NONE = re.compile(
    r"\b(?:no|without an?|without) subject\b|\bsubject (?:line )?(?:empty|blank)\b|\b(?:empty|blank) subject\b|"
    r"\b(?:geen|zonder) onderwerp\b|\bonderwerp leeg\b|\bsin asunto\b|\basunto (?:vac[ií]o|en blanco)\b|"
    r"\bsans (?:objet|sujet)\b|\bobjet vide\b|(?:بدون|بلا|من دون) (?:موضوع|عنوان)|(?:الموضوع|العنوان) فارغ", re.I)


def _shortened(text: str) -> str:
    """At most ``MOST_CHARS`` characters and ``MOST_WORDS`` words, cut where a part of the sentence ends if it can be."""
    words = text.split()
    if len(text) <= MOST_CHARS and len(words) <= MOST_WORDS:
        return text
    clause = re.split(r"[,;:،؛]\s|\s[-–—]\s", text, maxsplit=1)[0]
    if LEAST_CLAUSE <= len(clause) <= MOST_CHARS and 2 <= len(clause.split()) <= MOST_WORDS:
        return clause
    kept: list[str] = []
    for word in words[:MOST_WORDS]:
        if len(" ".join([*kept, word])) > MOST_CHARS:
            break
        kept.append(word)
    return " ".join(kept) or text[:MOST_CHARS]


def _tidy(text: str) -> str:
    text = _shortened(" ".join(markup.plain(text).split()).strip(_ENDS + "#*\"“”")).strip(_ENDS)
    return text[:1].upper() + text[1:]


def _usable(text: str) -> bool:
    return bool(re.search(r"\w", text)) and not looks_like_path(text) and "://" not in text


def for_body(body: Any) -> str:
    """A short, plain subject from the body's own words, or "" when it says nothing to take one from."""
    blocks = [b for b in markup.parse(str(body or "").replace("\r\n", "\n")) if b.kind != markup.BLANK and b.text.strip()]
    for block in blocks:
        if block.kind == markup.HEADING:
            subject = _tidy(block.text)
            if _usable(subject):
                return subject
    for block in blocks:
        for sentence in _SENTENCE.split(" ".join(markup.plain(block.text).split())):
            hail = _GREETING.match(sentence)
            if hail:
                hello, comma, rest = re.sub(r"[،!]", ",", sentence, count=1).partition(",")
                if len(hello.split()) <= (_GREETED if comma else _GREETED_BARE) or not sentence[hail.end():].strip(_ENDS):
                    sentence = rest.strip() if comma else ""
            if not sentence or _MANNERS.match(sentence) or _SIGN_OFF.match(sentence):
                continue
            subject = _tidy(_LEAD_IN.sub("", sentence, count=1))
            if _usable(subject):
                return subject
    return ""


def wants_none(ctx: Any) -> bool:
    """Did the user say that the email is to have no subject?"""
    said = " ".join([str(getattr(ctx, "request", "") or ""), *(str(x) for x in getattr(ctx, "lines", ()) or ())])
    return bool(_WANTS_NONE.search(said))


def missing(args: dict[str, Any], ctx: Any) -> str:
    """The subject to give an email that has a body and was given no subject; "" when nothing is to be added."""
    if str(args.get("subject") or "").strip() or not str(args.get("body") or "").strip() or wants_none(ctx):
        return ""
    return for_body(args.get("body"))


def note(subject: str) -> str:
    """What the model reads about a subject Voxling took from the body."""
    return (f'No subject was given, so Voxling took one from the text: "{subject}". Tell the user; to change it, call '
            "this again with edit true and only the subject. ")
