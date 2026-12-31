"""A subject for a new email that was given none.

31 Dec 2026: "write an email that ..." gave a good body under an empty subject line. The model that writes the body is
asked to write the subject too (the skills' ``subject`` field says so); when it gives none, ``for_body`` takes one from
the body itself, in the body's own language: its first heading, else its first sentence that says something (never
"Hi Sara," or "I hope you are well"). Every word of it stands in the email, and it may well give nothing: an empty
subject is better than a wrong one.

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

SHORT_LINE = 8  # words: a first line this short that ends with a comma, a colon or "!" greets, whatever its words
BARE_LINE = 2  # ... and a line this short that ends with nothing is a name or a label, not a subject
HAIL, HAIL_BARE = 6, 3  # words a greeting has at most before its comma, on the line the text begins on ("Dear Sara, the plan is ..."); names it calls without one
# How a greeting begins, for one on the same line as the text.
_GREETING = re.compile(
    r"^[¡¿]?(?:hi|hello|hey|dear|good (?:morning|afternoon|evening|day)|greetings|to whom it may concern|"
    r"hoi|hallo|beste|geachte|lieve|dag|goede(?:morgen|middag|navond|ndag)|"
    r"hola|estimad[oa]s?|querid[oa]s?|muy señor\w*|buen(?:os|as) (?:d[ií]as|tardes|noches)|"
    r"bonjour|bonsoir|salut|coucou|ch[eè]r(?:e|s|es)?|madame|monsieur|"
    r"مرحبا\w*|أهلا\w*|اهلا\w*|السلام عليكم(?: ورحم[ةه] الله)?(?: وبركاته)?|تحي[ةه] طيب[ةه]|عزيز\w*|السيد\w*|صباح الخير|مساء الخير)(?!\w)", re.I)
_JOINS = frozenset("and en y e et & و".split())
# Titles that are written with a full stop: it does not end the sentence.
_TITLES = frozenset("mr mrs ms mx dr prof sr jr st rev hon capt lt col gen sgt "  # English
                    "dhr mw mevr drs ir ing jhr sra srta dra lic lcdo ud uds dª "  # Dutch, Spanish
                    "m mm mme mmes mlle mlles pr د أ م ا أد".split())  # French, Arabic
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
# What never goes into a subject, which others can read over a shoulder or in a notification: an address, a link, a
# phone or account number, and a secret with its value ("the password is ..."). The words alone are no secret.
_DATE = re.compile(r"\b\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}\b|\b(?:19|20)\d\d\s*[-–/]\s*(?:19|20)\d\d\b")
_LONG_NUMBER = re.compile(r"\d(?:[\s-]{0,2}\d){6,}")
_IS = r"(?:[^.!?؟]{0,40}?(?:\s(?:is|was|es|est|هي|هو)\s|[:=])\s*"
_PRIVATE = re.compile(
    r"\S@\S|://|\bwww\.|"
    r"(?<!\w)(?:pass ?words?|pass ?codes?|passphrases?|pins?|pin ?codes?|otp|wachtwoord(?:en)?|toegangscode|pincode|contrase[ñn]as?|"
    r"mots? de passe|mdp|(?:ال)?(?:باس ?وورد|باس ?ورد)|كلم[ةه] (?:ال)?(?:سر|مرور)|(?:ال)?رقم (?:ال)?سري)(?!\w)" + _IS + r"\S|\s+\S*\d)|"
    # A word that is a secret only with a number after it: "the door code is 4711", not "the dress code is casual".
    r"(?<!\w)(?:codes?|c[oó]digos?|claves?|(?:ال)?(?:رمز|كود))(?!\w)" + _IS + r")\S{0,3}\d{3}|"
    r"(?<!\w)(?:ال)?(?:رمز|كود)(?: التحقق| الدخول)?\s+\d{3}", re.I)  # Arabic says no "is"
_ENDS = " \t.,;:!،؛…-–—"
# "Leave the subject empty": then it stays empty.
_WANTS_NONE = re.compile(
    r"(?:^|[,.;]|\b(?:with|and|but|want|need|leave|use|put|give(?: it)?))\s*no subject\b|\bwithout (?:an? |any )?subject\b|"
    r"\bsubject (?:line )?(?:empty|blank)\b|\b(?:empty|blank) subject\b|\b(?:remove|delete|clear|erase|drop) (?:the |its )?subject\b|"
    r"(?:^|[,.;]|\b(?:met|en|maar|wil))\s*geen onderwerp\b|\bzonder onderwerp\b|\bonderwerp leeg\b|\b(?:verwijder|wis) het onderwerp\b|"
    r"\bsin asunto\b|\basunto (?:vac[ií]o|en blanco)\b|\b(?:quita|borra|elimina) el asunto\b|"
    r"\bsans (?:objet|sujet)\b|\bobjet vide\b|\b(?:supprime|enl[èe]ve|efface)[rz]? (?:l['’]objet|le sujet)|"
    r"(?:بدون|بلا|من دون|من غير) (?:موضوع|عنوان)|(?:الموضوع|العنوان) فارغ|(?:احذف|امسح|شيل) الموضوع", re.I)
# "Why is there no subject", "it went without a subject": a complaint, not a wish.
_COMPLAINT = re.compile(
    r"\b(?:why|how come|waarom|por qu[eé]|pourquoi)\b|(?<!\w)(?:ليش|ليه|لماذا|لم)(?!\w)|"
    r"\b(?:is|was|has|had|went|came|got|sent)(?: \w+)? without (?:an? |any )?subject\b|\b(?:is|was|heeft|had|staat|ging)(?: \w+)? zonder onderwerp\b|"
    r"\b(?:est[aá]|qued[oó]|sali[oó]|lleg[oó]) sin asunto\b|\b(?:est|parti|arriv[ée]) sans (?:objet|sujet)\b|"
    r"(?:وصل\w*|راح\w*|طلع\w*|انبعت\w*) (?:بدون|بلا|من دون|من غير) (?:موضوع|عنوان)", re.I)
_ADD_ONE = re.compile(
    r"\b(?:add|write|give|put|make|need|needs|want)(?: (?:it|me|the \w+))? (?:one|a (?:\w+ )?subject)\b(?! without| with no)|"
    r"\b(?:zet|voeg|geef|schrijf|bedenk)\b.{0,15}\b(?:een onderwerp|er een|er eentje)\b|"
    r"\b(?:a[ñn]ade|a[ñn]ad[ií]|pon|ponle|agrega|escribe)(?:le)? (?:uno|un asunto)\b|"
    r"\b(?:ajoutes?|ajoutez|mets|mettez|[ée]cris)(?:[- ]en)? (?:un\b(?! mail| e-?mail| message)|un objet)|"
    r"(?:أضف|اضف|ضيف|حط|اكتب)\S* (?:له |لها )?(?:موضوع|عنوان|واحد)", re.I)
# The user's words are about the email's subject. A "title" can be somebody's job, and the Arabic word for one is an
# address too: neither counts.
_SUBJECT_WORD = re.compile(
    r"(?<!on the )(?<!on this )(?<!on that )(?<!au )(?<!\w)(?:subject|onderwerp\w*|asunto|objet|sujet)(?!\w)|"
    r"(?<!عن )(?<!بخصوص )(?<!\w)(?:ال|لل|و?ال)?موضوع\w*", re.I)
_CALL_IT = re.compile(
    r"\b(?:call|name|rename|title) (?:the|this|that|my) (?:new )?(?:e-?mail|mail|message|draft)\b|\bnoem (?:de|deze|het) (?:e-?mail|mail|bericht)\b|"
    r"\b(?:llama|titula) (?:al|el|a este) (?:correo|e-?mail|mensaje)\b|\b(?:appelle|nomme|intitule) (?:le |ce |l['’])(?:mail|e-?mail|message|courriel)\b|"
    r"(?<!\w)سم[ّيه]* (?:ال)?(?:ايميل|إيميل|رسال[ةه]|بريد)", re.I)
# The user asks to leave the subject as it is.
_KEEP_IT = re.compile(
    r"(?:do not|don['’]t|never|without|not)\s+(?:\w+ing |change |touch |alter |edit )(?:the |its )?subject\b|\bnot the subject\b|\bniet het onderwerp\b|\bno el asunto\b|\bpas l['’]objet\b|مش الموضوع|"
    r"\b(?:keep|leave)\s+(?:the |its )?(?:same )?subject(?: line)?(?:\s*[,.;!]|\s*$| as| the same| alone| unchanged| and| but)|"
    r"\bonderwerp (?:\w+ )?(?:niet|hetzelfde)|\b(?:sin (?:cambiar|tocar)|no (?:cambies|toques)) (?:el )?asunto|"
    r"\b(?:sans (?:changer|toucher)|ne (?:change|touche|changez|touchez) pas) (?:[àa] )?(?:l['’]|le |au )?(?:objet|sujet)|"
    r"(?:بدون|دون|من غير) (?:ما )?(?:تغيير|تغير\w*|تعديل) (?:ال)?موضوع|(?:لا|ما) (?:تغير\w*|تعدل\w*) (?:ال)?موضوع", re.I)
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
    return bool(re.search(r"\w", text)) and not looks_like_path(text)


def private_text(text: str) -> bool:
    """Does it hold an address, a link, somebody's number, or a secret with its value?"""
    return bool(_PRIVATE.search(text) or _LONG_NUMBER.search(_DATE.sub(" ", text)))


def _ends_here(before: str, after: str) -> bool:
    """Does the full stop at the end of ``before`` end the sentence? Only before a capital letter (Arabic has none: any
    letter), and not after a title or an initial ("Mr.", "J.", "د.")."""
    if not before.endswith(".") or before.endswith(".."):
        return True
    word = (before[:-1].split() or [""])[-1].lstrip("(\"'“‘")
    first = after.lstrip("(\"'“‘¡¿*#-")[:1]
    if first and (not first.isalpha() or first.islower()):
        return False
    return not (word.casefold() in _TITLES or len(word) == 1 and word.isalpha() and not word.islower())


def sentences(text: str) -> list[str]:
    out, start = [], 0
    for m in _STOP.finditer(text):
        if _ends_here(text[start:m.end()].rstrip(" \"'”’)"), text[m.end():]):
            out.append(text[start:m.end()].strip())
            start = m.end()
    return [x for x in [*out, text[start:].strip()] if x]


def _calls(part: str) -> bool:
    """Is this only who is called ("Tom and Lee", "Monsieur", "PhD")?"""
    words = part.split()
    return 0 < len(words) <= 4 and all(w[0].isupper() or w in _JOINS or names.is_given_name(w) for w in words)


def _after_greeting(line: str) -> str:
    """The first line without its greeting; "" when it is nothing but one."""
    if len(line.split()) <= SHORT_LINE and line[-1] in ",،:!":
        return ""
    hail = _GREETING.match(line)
    if not hail:
        return line
    hello, *rest = re.split(r"[,،:!]\s*", line, maxsplit=1)
    if not rest or len(hello.split()) > HAIL:
        first = sentences(line)[0]  # "Hi Sam. The printer is broken."
        return line[len(first):].strip() if len(first[hail.end():].split()) <= HAIL_BARE else line
    line = rest[0]
    while (parts := re.split(r"[,،:!]\s*", line, maxsplit=1))[1:] and _calls(parts[0]):  # "Hi Sara, Tom and Lee, the ..."
        line = parts[1]
    return line.strip()


def _without_sign_off(lines: list[str]) -> list[str]:
    """The lines before "Kind regards," and the name under it."""
    for i in range(max(0, len(lines) - 1 - _SIGNED), len(lines)):
        short = len(lines[i].split()) <= SHORT_LINE and lines[i][-1] in ",،"
        if (short or _SIGN_OFF.match(lines[i])) and all(len(x.split()) <= _SIGNED_WORDS for x in lines[i + 1:]):
            return lines[:i]
    return lines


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
    if lines:
        lines[0] = _after_greeting(lines[0])
    for line in _without_sign_off([x for x in lines if x]):
        if len(line.split()) <= BARE_LINE and line[-1] not in ".?؟!…":
            continue
        for sentence in sentences(line):
            if _MANNERS.match(sentence) or _SIGN_OFF.match(sentence) or private_text(sentence):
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
        complains = bool(_COMPLAINT.search(line))
        marks = [] if complains else [(m.start(), True) for m in _WANTS_NONE.finditer(line)]
        marks += [(m.start(), False) for m in _ADD_ONE.finditer(line)]
        if marks:
            none = max(marks)[1]
        elif complains:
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
    gives nothing but the subject is such a wish ("rtl": false is something else that is given). An empty subject never
    takes away the one there, unless the user wants none. ``translates``: Outlook on this PC, where the model translates the
    subject itself."""
    subject = args.get("subject")
    if not str(subject or "").strip() and not (subject is not None and wants_none(ctx)):
        given = missing(args, ctx) if there == "" else ""
        return given or None, given
    subject = str(subject)
    alone = not any(v is not None for k, v in args.items() if k not in ("subject", "edit", "service", "browser", "on_the_web"))
    if alone or change_asked(subject, ctx):
        return subject, ""
    if there == "":
        return (None if wants_none(ctx) else subject), ""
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
