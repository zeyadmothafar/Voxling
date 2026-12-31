"""A subject for a new email that was given none.

31 Dec 2026: "write an email that ..." gave a good body under an empty subject line. The model that writes the body is
asked to write the subject too (the skills' ``subject`` field says so); when it gives none, ``for_body`` takes one from
the body itself, in the body's own language: its first heading, else its first sentence that says something (never
"Hi Sara," or "I hope you are well"). No model, no guess: every word of it stands in the email.

Never used for an email that has a subject, nor when the user said they want none. In an email that is open already, the
subject that is there is replaced only when the user asked for that (``for_edit``)."""
from __future__ import annotations

import re
from typing import Any

from voxling.core import mail_markup as markup, names
from voxling.core.safety import looks_like_path

FIELD = ("For a new email. Short and plain, in the body's language: with a body, always write one yourself when the user gave "
         "none. Never put an address, a password, a code or a phone number in it.")
FIELD_EDIT = FIELD + " With edit true, leave it out unless the user asked to change the subject: the one that is there stays."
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
_GREETED = 6  # words a greeting has at most, titles not counted ("Dear Sara and everyone in the team,")
_GREETED_BARE = 4  # ... and without a comma: "Hi Sam the printer is broken" says something
_NAME_LINE = 4  # words of a line that only calls somebody: "Sara,"
_SAYS = re.compile(r"(?<!\w)(?:is|are|was|were|has|have|will|can|ist|zijn|heeft|est|sont|est[aá]n?|son)(?!\w)", re.I)
# Titles and other words that are written with a full stop: it does not end the sentence.
_TITLES = frozenset(
    "mr mrs ms mx dr prof sr jr st rev hon capt lt col gen sgt "  # English
    "dhr mw mevr drs ir ing mr jhr "  # Dutch
    "sra srta dra lic lcdo ud uds d dª "  # Spanish
    "m mm mme mmes mlle mlles me pr "  # French
    "د أ م ا أد السيد الدكتور الاستاذ الأستاذ المهندس".split())
_ABBREVIATIONS = _TITLES | frozenset(
    "no nr nos vs approx dept est fig vol ext tel inc ltd co corp jan feb mar apr jun jul aug sep sept oct nov dec "
    "bijv bv o.a m.b.t t.a.v z.s.m núm num pág av avda ej p.ej env ex c.-à-d e.g i.e".split())
_OPEN_ENDED = frozenset("etc enz a.m p.m am pm".split())  # ends the sentence only before a capital letter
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
    r"^(?:(?:i am|i['’]m) (?:just )?writing to (?:let you know that|inform you that|tell you that|ask (?:you )?(?:for|about))|"
    r"(?:i|we) (?:just )?(?:wanted|want|would like|['’]d like) to (?:let you know|inform you|tell you)(?: that)?|"
    r"(?:just )?(?:a (?:quick|short) (?:note|reminder|update) )(?:that|to say(?: that)?)|please note that|"
    r"ik wil(?:de)? (?:je|jullie|u) (?:even )?(?:laten weten|melden) dat|hierbij laat ik (?:je|jullie|u) weten dat|"
    r"(?:te|le|les|os) (?:escribo|quer[ií]a) (?:para )?(?:informar(?:te|le|les|os)?|avisar(?:te|le|les|os)?|decir(?:te|le|les|os)?)"
    r"(?: de)? que|"
    r"je (?:t|v)(?:e|ous)? ?['’]?[ée]cris pour (?:te|vous) (?:dire|informer) que|"
    r"(?:أود|أريد|أكتب إليك|أكتب إليكم) (?:أن )?(?:إعلامك|إعلامكم|إبلاغك|إبلاغكم|أعلمك|أعلمكم|أبلغك|أبلغكم|لإعلامك|لإبلاغك|لإبلاغكم) "
    r"(?:بأن|أن))\s*,?\s+", re.I)
# The end of a letter. The name may follow it, on the same line or the next ones.
_CLOSING = (r"(?:(?:with )?(?:kind|best|warm|warmest|kindest) (?:regards|wishes)|regards|(?:yours )?(?:sincerely|faithfully|truly)(?: yours)?|"
            r"all the best|(?:met )?(?:vriendelijke |hartelijke )?groet(?:en|jes)?|hoogachtend|mvg|(?:un )?(?:cordial )?saludos?(?: cordial(?:es)?)?|"
            r"atentamente|cordialmente|un abrazo|(?:bien )?cordialement|bien [àa] (?:toi|vous)|amicalement|[àa] bient[ôo]t|"
            r"(?:مع )?(?:أطيب |خالص |اطيب )?(?:ال)?تحي(?:[ةه]|ات)\w*|مع (?:خالص )?الشكر\w*|"
            r"وتفضلوا بقبول فائق الاحترام(?: والتقدير)?|تفضلوا بقبول فائق الاحترام(?: والتقدير)?)")
_THANKS = (r"(?:(?:many |with )?thanks(?: (?:a lot|again|in advance|so much))?|thank you(?: (?:very|so) much| in advance)?|cheers|best|yours|love|"
           r"take care|see you(?: soon)?|bedankt|dank je(?: wel)?|alvast bedankt|gracias|muchas gracias|merci(?: beaucoup| d['’]avance)?|"
           r"(?:و)?شكرا\w*(?: جزيلا\w*| لك\w*)?)")
_NAME = r"[^\W\d_][\w'’.-]*(?:\s+[^\W\d_][\w'’.-]*){0,3}"
_SIGN_OFF = re.compile(rf"^(?:{_CLOSING}(?:\s*[,،–—-]\s*{_NAME}|\s+(?!(?:for|to|on|from|voor|para|pour|por|من|على)\b){_NAME})?|{_THANKS}(?:\s*[,،–—-]\s*{_NAME})?)[\s,.!،]*$", re.I)
_SIGNED = 4  # lines a name and what stands under it take, after the sign-off
_SIGNED_WORDS = 6
_STOP = re.compile(r"[.!?؟…]+[\"'”’)]*\s+")
# What never goes into a subject, which others can read over a shoulder or in a notification: an address, a number
# that is somebody's or something's, a secret.
_DATE = re.compile(r"\b\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}\b|\b(?:19|20)\d\d\s*[-–/]\s*(?:19|20)\d\d\b")
_LONG_NUMBER = re.compile(r"\d{5,}|(?:\+|\b)\d(?:[\s().-]{0,2}\d){6,}")
_PRIVATE = re.compile(
    r"\S@\S|(?<!\w)(?:pass ?words?|pass ?codes?|passphrases?|pwd|pins?|\w*codes?|cvv|cvc|iban|bic|ssn|bsn|secrets?|"
    r"passport|credit card|bank account|wachtwoord(?:en)?|geheim|paspoort|rekeningnummer|"
    r"contrase[ñn]as?|claves?|c[oó]digos?|secreto|pasaporte|mots? de passe|mdp|passeport|"
    r"(?:ال)?(?:باس ?وورد|باس ?ورد|رمز|رموز|كود|اكواد|أكواد)|كلم[ةه] (?:ال)?(?:سر|مرور)|الرقم السري|رقم سري|جواز السفر)(?!\w)|"
    r"\b\d+[a-z]?,? (?:(?!on\b|the\b|in\b|at\b|of\b|a\b|to\b|and\b)[\w'’.-]+ ){1,3}"
    r"(?:street|st|road|rd|avenue|ave|lane|ln|boulevard|blvd|drive|court|square)\b|"
    r"\b\w{2,}(?:straat|laan|weg|plein|gracht|kade|dijk|steeg)\s+\d|"
    r"\b(?:calle|avenida|avda\.?|paseo|carretera|c/)\s+\D{1,30}\d|"
    r"\b\d+\s*(?:bis|ter)?,?\s+(?:rue|avenue|av\.|boulevard|chemin|all[ée]e|impasse|quai|place)\b|"
    r"(?<!\w)(?:شارع|طريق)\s+\D{1,30}\d|\d+\s+شارع", re.I)
_ENDS = " \t.,;:!،؛…-–—"
# "Leave the subject empty": then it stays empty.
_WANTS_NONE = re.compile(
    r"\b(?:no|without an?|without) subject\b|\bsubject (?:line )?(?:empty|blank)\b|\b(?:empty|blank) subject\b|"
    r"\b(?:geen|zonder) onderwerp\b|\bonderwerp leeg\b|\bsin asunto\b|\basunto (?:vac[ií]o|en blanco)\b|"
    r"\bsans (?:objet|sujet)\b|\bobjet vide\b|(?:بدون|بلا|من دون) (?:موضوع|عنوان)|(?:الموضوع|العنوان) فارغ", re.I)


# "There is no subject": a complaint, not a wish.
_HAS_NONE = re.compile(
    r"\b(?:there (?:is|was)|there['’]s|(?:it|email|mail|draft|that|this) (?:has|had|is|was|went|came)(?: \w+)?|(?:has|have|had|got)) "
    r"(?:no|without an?|without) subject\b|\b(?:er is|heeft|had|staat) (?:nog )?(?:geen|zonder) onderwerp\b|"
    r"\b(?:est[aá]|qued[oó]|sali[oó]) sin asunto\b|\b(?:est|parti) sans (?:objet|sujet)\b", re.I)
_ADD_ONE = re.compile(
    r"\b(?:add|write|give|put|make|need|needs|want)(?: (?:it|me|the \w+))? (?:one|a (?:\w+ )?subject)\b(?! without| with no)|"
    r"\b(?:zet|voeg|geef|schrijf|bedenk)\b.{0,15}\b(?:een onderwerp|er een|er eentje)\b|"
    r"\b(?:a[ñn]ade|a[ñn]ad[ií]|pon|ponle|agrega|escribe)(?:le)? (?:uno|un asunto)\b|"
    r"\b(?:ajoutes?|ajoutez|mets|mettez|[ée]cris)(?:[- ]en)? (?:un\b(?! mail| e-?mail| message)|un objet)|"
    r"(?:أضف|اضف|ضيف|حط|اكتب)\S* (?:له |لها )?(?:موضوع|عنوان|واحد)", re.I)
# The user's words are about the subject line ...
_SUBJECT_WORD = re.compile(
    r"(?<!on the )(?<!on this )(?<!on that )(?<!au )(?<!\w)(?:subject|title|heading|onderwerp\w*|titel|asunto|t[ií]tulo|objet|sujet|titre)(?!\w)|"
    r"(?<!عن )(?<!بخصوص )(?<!\w)(?:ال|لل|و?ال)?(?:موضوع|عنوان)\w*", re.I)
# ... and ask to leave it.
_KEEP_IT = re.compile(
    r"(?:do not|don['’]t|never|without|not)\s+(?:\w+ ){0,2}(?:the |its )?(?:subject|title)\b|"
    r"\b(?:keep|leave)\s+(?:the |its )?(?:same )?(?:subject|title)(?: line)?(?:\s*[,.;!]|\s*$| as| the same| alone| unchanged| and| but)|"
    r"\b(?:onderwerp|titel) (?:\w+ )?(?:niet|hetzelfde)|\b(?:sin (?:cambiar|tocar)|no (?:cambies|toques)) (?:el )?(?:asunto|t[ií]tulo)|"
    r"\b(?:sans (?:changer|toucher)|ne (?:change|touche|changez|touchez) pas) (?:[àa] )?(?:l['’]|le |au )?(?:objet|sujet|titre)|"
    r"(?:بدون|دون|من غير) (?:ما )?(?:تغيير|تغير\w*|تعديل) (?:ال)?(?:موضوع|عنوان)|(?:لا|ما) (?:تغير\w*|تعدل\w*) (?:ال)?(?:موضوع|عنوان)", re.I)
_CALL_IT = re.compile(r"\b(?:call|name|rename|title) it\b|\bnoem het\b|\bll[aá]malo\b|\bappelle[- ]l[ea]\b|(?:سمّيه|سميه|سمّه|سمه)", re.I)
_JUST_YES = re.compile(r"^(?:yes|yeah|yep|ok|okay|sure|please|do it|go ahead|do that|ja|graag|doe maar|s[ií]|claro|vale|oui|d['’]accord|"
                       r"vas-y|نعم|أيوه|ايوه|ايوا|أجل|اه|تمام|طيب|ماشي|اوكي)(?:[\s,.!،]+\w+){0,2}[\s.!]*$", re.I)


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


def private_text(text: str) -> bool:
    """Does it hold an address, somebody's number or a secret?"""
    return bool(_PRIVATE.search(text) or _LONG_NUMBER.search(_DATE.sub(" ", text)))


def _ends_here(before: str, after: str) -> bool:
    """Does the full stop at the end of ``before`` end the sentence? Not after "Mr.", "J." or "د."."""
    if not before.endswith(".") or before.endswith(".."):
        return True
    word = before[:-1].split()[-1].lstrip("(\"'“‘") if before[:-1].split() else ""
    if len(word) == 1 and word.isalpha() and not word.islower():  # an initial, or the Arabic "د."
        return False
    word = word.casefold()
    if word in _ABBREVIATIONS or re.fullmatch(r"(?:\w\.)+\w", word) and word not in _OPEN_ENDED:
        return False
    return word not in _OPEN_ENDED or after[:1].isupper()


def sentences(text: str) -> list[str]:
    out, start = [], 0
    for m in _STOP.finditer(text):
        if _ends_here(text[start:m.end()].rstrip(" \"'”’)"), text[m.end():]):
            out.append(text[start:m.end()].strip())
            start = m.end()
    return [x for x in [*out, text[start:].strip()] if x]


def _after_greeting(line: str) -> str:
    """A line without the greeting it opens with: "" when it only greets or only calls somebody ("Dear Mr. Smith,",
    "Sara,"), and the line itself when it does neither."""
    first = sentences(line)[0]
    rest = line[len(first):].strip()
    hail = _GREETING.match(first)
    if not hail:
        words = line.split()
        only_name = line[-1] in ",،" and not re.search(r"[,،]", line[:-1]) or words[0].rstrip(".").casefold() in _TITLES and len(words) > 1
        if only_name and len(words) <= _NAME_LINE + 1 and not _SAYS.search(line) or len(words) == 1 and names.is_given_name(line.strip(_ENDS)):
            return ""
        return line
    hello, mark, tail = re.sub(r"[،!:]", ",", first, count=1).partition(",") if re.search(r"[,،!:]", first) else (first, "", "")
    called = [w for w in hello.split() if w.rstrip(".").casefold() not in _TITLES]
    if _SAYS.search(hello) and first[hail.end():].strip(_ENDS):
        return line
    if len(called) <= (_GREETED if mark else _GREETED_BARE) or not first[hail.end():].strip(_ENDS):
        return " ".join(x for x in (tail.strip(" ,،"), rest) if x)
    return line


def for_body(body: Any) -> str:
    """A short, plain subject from the body's own words, or "" when it says nothing to take one from. A greeting, a
    sign-off with the name under it, and a sentence with something private in it are never it."""
    blocks = [b for b in markup.parse(str(body or "").replace("\r\n", "\n")) if b.kind != markup.BLANK and b.text.strip()]
    for block in blocks:
        if block.kind == markup.HEADING and not private_text(markup.plain(block.text)):
            subject = _tidy(block.text)
            if _usable(subject):
                return subject
    lines = [" ".join(markup.plain(b.text).split()) for b in blocks if b.kind != markup.HEADING]
    lines = [x for x in lines if x]
    said = False  # something was said: from there on a line is no greeting
    for i, line in enumerate(lines):
        if _SIGN_OFF.match(line):
            if said or len(lines) - i - 1 <= _SIGNED and all(len(x.split()) <= _SIGNED_WORDS for x in lines[i + 1:]):
                return ""  # what follows is who wrote it
            continue
        if not said:
            line = _after_greeting(line)
        for sentence in sentences(line) if line else ():
            if _MANNERS.match(sentence) or _SIGN_OFF.match(sentence):
                continue
            said = True
            if private_text(sentence):
                continue
            subject = _tidy(_LEAD_IN.sub("", sentence, count=1))
            if _usable(subject):
                return subject
    return ""


def _said(ctx: Any) -> list[str]:
    """What the user said for this request, line by line, the newest last."""
    lines = [str(x) for x in getattr(ctx, "lines", ()) or () if str(x).strip()]
    whole = str(getattr(ctx, "request", "") or "").strip()
    return lines or ([whole] if whole else [])


def wants_none(ctx: Any) -> bool:
    """Did the user say that the email is to have no subject? What they said last about it counts; "there is no
    subject" is no such wish."""
    none = False
    for line in _said(ctx):
        marks = [(m.start(), True) for m in _WANTS_NONE.finditer(_HAS_NONE.sub(" ", line))]
        marks += [(m.start(), False) for m in _ADD_ONE.finditer(line)]
        if marks:
            none = max(marks)[1]
        elif _HAS_NONE.search(line):
            none = False
    return none


def change_asked(subject: Any, ctx: Any) -> bool:
    """Did the user, in what they said last, ask for another subject for the email that is open?"""
    said = _said(ctx)
    if not said:
        return False
    near = said[-1:]
    if len(said) > 1:
        answer = " ".join(said[-1].casefold().split()).strip(" .!\"'")
        wanted = " ".join(str(subject or "").casefold().split()).strip(" .!\"'")
        # "Change the subject." "To what?" "Team lunch": the answer is the subject. Or a plain yes.
        if _JUST_YES.match(said[-1]) or wanted and wanted in answer and len(answer.split()) <= len(wanted.split()) + 4:
            near = said[-2:]
    text = " . ".join(near)
    if _KEEP_IT.search(text):
        return False
    return bool(_SUBJECT_WORD.search(text) or _CALL_IT.search(text) or _WANTS_NONE.search(text))


def translating(ctx: Any) -> bool:
    """Do the user's newest words ask for a translation?"""
    from .webmail import _says_translate

    return bool(_says_translate((_said(ctx) or [""])[-1]))


def from_user(subject: Any, ctx: Any) -> bool:
    """Did the user say this subject themselves? True too when their words are not known."""
    said = " ".join(" ".join(_said(ctx)).casefold().split())
    return not said or " ".join(str(subject or "").casefold().split()).strip(_ENDS) in said


def for_edit(args: dict[str, Any], ctx: Any, there: str | None, *, translates: bool = False) -> tuple[str | None, str]:
    """(the subject to write into the email that is open, or None to leave it; one Voxling took from the body, or "").

    ``there``: the subject it has; None when it shows none that can be read (an answer in its thread). A subject that is
    there is replaced only when the user asked for that: the model often sends one along with a new body. A call that
    changes nothing but the subject is such a wish. ``translates``: Outlook on this PC, where the model translates the
    subject itself."""
    subject = args.get("subject")
    if subject is None:
        given = missing(args, ctx) if there == "" else ""
        return given or None, given
    subject = str(subject)
    alone = not any(v for k, v in args.items() if k not in ("subject", "edit", "service", "browser", "on_the_web"))
    if alone or change_asked(subject, ctx):
        return subject, ""
    if there == "":
        return (subject if subject.strip() and not wants_none(ctx) else None), ""
    if there and translates and subject.strip():
        mark = re.match(r"\s*(?:re|fwd?|tr|rv|antw|رد)\s*[:：]\s*", there, re.I)
        return (mark[0].lstrip() if mark and not subject.casefold().startswith(mark[0].strip().casefold()) else "") + subject, ""
    return None, ""


def kept_note(there: str | None) -> str:
    """What the model reads when its subject was not written."""
    now = f'The subject "{there}" stays' if there else "The email's subject was left as it is"
    return (f"{now}: the user did not ask to change it. If it does not fit the new text any more, ask them. ")


def fitting(subject: str, fits: Any) -> str:
    """The most of ``subject`` that ``fits``, at least three words of it; "" when not even that does."""
    words = subject.split()
    for n in range(len(words), 0, -1):
        if n < len(words) and n < 3:
            break
        if fits(" ".join(words[:n])):
            return " ".join(words[:n]).strip(_ENDS) if n < len(words) else subject
    return ""


def missing(args: dict[str, Any], ctx: Any) -> str:
    """The subject to give an email that has a body and was given no subject; "" when nothing is to be added."""
    if str(args.get("subject") or "").strip() or not str(args.get("body") or "").strip() or wants_none(ctx):
        return ""
    return for_body(args.get("body"))


def note(subject: str) -> str:
    """What the model reads about a subject Voxling took from the body."""
    return (f'No subject was given, so Voxling took one from the text: "{subject}". Tell the user; to change it, call '
            "this again with edit true and only the subject. ")
