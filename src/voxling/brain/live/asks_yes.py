"""Do Voxling's words ask for a yes that the user has given already?

On 31 Dec 2026 the user pressed Yes on a guest card 3.8 s after it came up, and the voice then asked them for about six
seconds to confirm on the card, while the event was being saved. From the moment a question is answered until its step is
over, ``LiveSession.question_answered`` stops such words and lets none of them start.

A sentence counts only when it asks the user to act ("Please press Yes", "I need your permission"), and what it asks for
is the step just answered. A result ("a confirmation email went to Sara"), another request ("click the link to join") and
a new question ("shall I send her the agenda too?") are heard: in doubt a sentence is played.

Only text helpers live here; the session keeps the state.
"""
from __future__ import annotations

import re

from .done_claim import _plain, content

_LEAD = r"(?:^|[,\u060c]\s*)\W*(?:(?:ok(?:ay)?|so|now|great|then|and|but|again|vale|bien|y|entonces|alors|et|goed|en|dus)\b[, ]*)*"
_EN = (_LEAD + r"(?:(?:please|just|now|first|simply)\b[, ]*)*(?:(?:go ahead|take a look)\s+and\s+)?|"
       r"\bplease\s+(?:[\w']+\s+){1,7}and\s+|"
       r"\b(?:please|can you|could you|would you|will you|(?:need|want|like|waiting for|wait for|ask(?:ing)?) you to|"
       r"you(?:'ll| will)? (?:just |still |first )*(?:need to|have to|must|can|should))\s+(?:(?:please|just|now|first|also)\s+)*(?:go ahead and\s+)?")
_ES = _LEAD + r"|\b(?:por favor|puedes|podr[ií]as|puede|tienes que|debes|necesito que|solo|basta con que)[, ]+"
_FR = (_LEAD + r"|\b(?:s'il (?:te|vous) pla[iî]t|peux-tu|pouvez-vous|tu peux|vous pouvez|tu dois|vous devez|il faut|veuillez|merci de)[, ]+")
_NL = _LEAD + r"|\b(?:alsjeblieft|alstublieft|kun je|kunt u|wil je|je moet|u moet|je kunt|graag)[, ]+"
_THING_EN = r"(?:yes|allow|approve|confirm|ok(?:ay)?|the card|the (?:yes|allow|confirm|green)?\s*button)\b"
# Pressing Yes on the card: it can only be about the question that was up.
_PRESS = re.compile(
    rf"(?:{_EN})(?:(?:press|click|tap|hit|choose|select)\s+(?:on\s+)?[\"']?{_THING_EN}|say\s+[\"']?yes\b|"
    r"(?:confirm|approve|allow)\s+(?:it\s+|this\s+|that\s+)?on the (?:card|screen)\b|(?:confirm|approve|allow)\s+(?:[\w']+\s+){1,5}on the card\b|(?:check|look at|answer)\s+the card\b)|"
    rf"(?:{_ES})(?:(?:pulsa|pulse|presiona|presione|toca|haz clic en|elige)\s+(?:en\s+)?[\"']?(?:s[ií]\b|permitir|aceptar|confirmar|"
    r"el bot[oó]n|la tarjeta)|di(?:me)? que s[ií]\b|(?:conf[ií]rma\w*|aprueba|apru[eé]balo)\s+en la (?:tarjeta|pantalla))|"
    rf"(?:{_FR})(?:(?:appuie[sz]?|appuyez|appuyer|clique[sz]?|cliquer|touche[zr]?)\s+(?:sur\s+)?[\"']?(?:oui\b|autoriser|confirmer|"
    r"le bouton|la carte)|dis(?:-moi)? oui\b|(?:confirme[rz]?|approuve[rz]?|valide[rz]?)(?:-le)?\s+sur (?:la carte|l'[ée]cran))|"
    rf"(?:{_NL})(?:(?:druk|klik|tik)\s+(?:even\s+)?op\s+(?:de\s+)?[\"']?(?:ja\b|toestaan|bevestigen|knop|kaart)|zeg (?:maar )?ja\b|"
    r"bevestig (?:het |dit )?op (?:de kaart|het scherm))", re.I)
_PRESS_AR = re.compile(r"(?:^|\s)[وف]?(?:اضغط|اضغطي|تضغط|تضغطي|اكبس|اكبسي|تكبس|كبس|انقر|دوس)\s+(?:علي\s+|على\s+|ع\s*)?"
                       r"(?:نعم|اه|ايوه|موافق|تاكيد|سماح|زر|الزر|البطاقه|البطاقة|الكرت|الكارت)(?=\s|$|[.,!?؟،])|"
                       r"(?:^|\s)[وف]?(?:اكد|اكدي|اكدلي|وافق|وافقي)\s+(?:علي|على|ع)\s*(?:البطاقه|البطاقة|الكرت|الكارت|الشاشه|الشاشة)")
# "Please confirm ...", "I need your permission ...": what follows says whether it is about the step.
_ASKS = re.compile(
    rf"(?:{_EN})(?:confirm|approve|allow)\b|"
    r"\b(?:i|we)\s+(?:(?:still|just|only|first|will|'ll)\s+)*need\s+your\s+(?:\w+\s+)?(?:permission|approval|confirmation|go-ahead|yes|ok(?:ay)?)\b|"
    r"\byour\s+(?:permission|approval|confirmation|go-ahead|yes|ok(?:ay)?)\s+is\s+(?:still\s+)?(?:needed|required)\b|"
    r"\b(?:waiting|wait)\s+for\s+your\s+(?:permission|approval|confirmation|go-ahead|answer|yes|ok(?:ay)?)\b|"
    r"\b(?:once|when|if|as soon as|after)\s+you(?:'ve)?\s+(?:confirm|approve|allow|press yes|say yes|click yes|tap yes)(?:ed)?\b|"
    rf"(?:{_ES})(?:conf[ií]rma(?:lo|la|me|melo)?|confirme|confirmes|aprueba|apruebes|apru[eé]balo)\b|"
    r"\bnecesito\s+tu\s+(?:permiso|confirmaci[oó]n|aprobaci[oó]n)\b|"
    rf"(?:{_FR})(?:confirme[sz]?|confirmer|approuve[sz]?|approuver|valide[sz]?|valider)(?:-le)?\b|"
    r"\bj'ai\s+(?:encore\s+)?besoin\s+de\s+(?:ton|ta|votre)\s+(?:accord|autorisation|confirmation|permission)\b|"
    rf"(?:{_NL})(?:(?:het|dit|dat)\s+)?(?:bevestig(?:en)?|keur)\b|\bik\s+heb\s+(?:nog\s+)?(?:je|uw)\s+(?:bevestiging|toestemming|akkoord)\s+nodig\b", re.I)
_ASKS_AR = re.compile(r"(?:^\W*|[،,]\s*|(?:من فضلك|لو سمحت|رجاء|ممكن|لازم|فيك|بدي ياك|بدك)\s+)[وف]?"
                      r"(?:اكد|اكدي|اكدلي|تاكد|تاكدي|تاكدلي|وافق|وافقي|توافق|توافقي)(?=\s|$|[.,!?؟،])|"
                      r"(?:^|\s)(?:بحاجه|بحاجة|محتاج|محتاجه|بدي|احتاج)\s+(?:الي\s+|الى\s+)?(?:ل)?(?:موافقتك|تاكيدك)(?=\s|$|[.,!?؟،])")
# "Is that okay?", all by itself: the question that was up.
_OKAY = re.compile(r"^\W*(?:so[, ]+)?(?:is (?:that|this|it) (?:ok|okay|all right|alright|fine)(?: (?:with|for) you)?|(?:does that )?sounds? good|"
                   r"(?:shall|should|can|may) i go ahead|do i have your (?:ok|okay|permission|go-ahead)|"
                   r"¿?(?:te parece bien|est[aá] bien|procedo|puedo seguir)|(?:c'est|ça te va|d'accord|je continue)|is dat goed|mag ik doorgaan)\W*\?\W*$",
                   re.I)
# An offer to do it asks for this yes only when it names the same step: "Shall I save the event?".
_OFFERS = re.compile(
    r"\b(?:shall i|should i|do you want me to|would you like me to|want me to|may i|can i|is it ok(?:ay)? (?:if i|to)|"
    r"quieres que|puedo|debo|veux-tu que je|voulez-vous que je|est-ce que je|dois-je|puis-je|zal ik|wil je dat ik|wilt u dat ik|"
    r"mag ik|moet ik)\b", re.I)
_OFFERS_AR = re.compile(r"(?:^|\s)(?:هل|بدك|بتحب|تحب|عايزني|عاوزني|تبغاني|تبيني|تريد|تريدني)(?=\s)")
_NEW = re.compile(r"\b(?:too|also|as well|another|else|instead|next|afterwards?|tambi[eé]n|adem[aá]s|otr[oa]s?|luego|aussi|autre|ensuite|ook|"
                  r"nog een|andere?|daarna)\b|(?:^|\s)(?:كمان|ايضا|برضه|غير|تاني|ثاني|بعدين)(?=\s|$|[.,!?؟،])", re.I)
# "Thanks for confirming", "You said yes, so I'm on it", "I'll confirm once it's saved": the answer was heard.
_HEARD = re.compile(
    r"\b(?:thanks?|thank you|you(?:'ve| have)? (?:confirmed|approved|said|pressed|agreed)|for (?:confirming|approving)|"
    r"i(?:'ll| will) (?:confirm|let you)|confirmed|approved|gracias|confirmado|merci (?!de)|je (?:te |vous |le |l')?confirme|"
    r"confirm[ée]e|confirmé|bedankt|dank|ik (?:bevestig|zal)|bevestigd)\b", re.I)
_HEARD_AR = re.compile(r"(?:^|\s)(?:شكرا|تسلم|تسلمي|تم|وافقت|اكدت|ضغطت)(?=\s|$|[.,!?؟،])")
_SENTENCES = re.compile(r"(?<=[.!?\u061f;:])\s+|\n+")
# What an ask may say without naming anything: "Please confirm that I should go ahead with it on the card".
_PLAIN = content("yes no it okay card screen button should shall would like need want first then before continue go ahead going proceed "
                 "right correct answer question step moment when once here there only just still "
                 "tarjeta pantalla botón seguir favor antes primero debo haga quiero carte écran bouton plaît avant continuer kaart scherm knop "
                 "alsjeblieft alstublieft verder doorgaan mag moet البطاقة الشاشة فضلك سمحت حتى مشان عشان اكمل على ع الكرت الكارت لي اول")


def _this_step(rest: str, what: str) -> bool:
    """What an ask goes on to say is about ``what``, or says nothing in particular."""
    if _NEW.search(rest):
        return False
    words = content(rest) - _PLAIN
    return not words or len(words & content(what)) * 2 >= len(words)


def _asks(sentence: str, what: str) -> bool:
    if _HEARD.search(sentence) or _HEARD_AR.search(sentence):
        return False
    if _PRESS.search(sentence) or _PRESS_AR.search(sentence) or _OKAY.search(sentence):
        return True
    if (m := _ASKS.search(sentence) or _ASKS_AR.search(sentence)) and _this_step(sentence[m.end():], what):
        return True
    if (m := _OFFERS.search(sentence) or _OFFERS_AR.search(sentence)) and not _NEW.search(sentence):
        words = [w for w in re.findall(r"[^\W\d_]{3,}", sentence[m.end():]) if content(w)]
        step = content(what)
        return bool(words and content(words[0]) & step and content(" ".join(words)) & step
                    and len(content(" ".join(words)) & step) * 2 > len(content(" ".join(words))))
    return False


def _split(text: str) -> tuple[list[str], str]:
    """(the finished sentences, the one still being said)."""
    parts = [p.strip() for p in _SENTENCES.split(_plain(text)) if p.strip()]
    if parts and parts[-1][-1] not in ".!?\u061f;:":
        return parts[:-1], parts[-1]
    return parts, ""


def asks_yes(text: str, what: str = "", *, ended: bool = False) -> bool:
    """Does a sentence of ``text`` ask the user to allow the step ``what`` ("Please press Yes on the card")? One that is
    still being said counts only with ``ended`` (no more words come), or when it can mean nothing else."""
    done, last = _split(text)
    if any(_asks(s, what) for s in done):
        return True
    return bool(last) and (_asks(last, what) if ended else bool(
        (_PRESS.search(last) or _PRESS_AR.search(last)) and not _HEARD.search(last) and not _HEARD_AR.search(last)))


def unfinished(text: str) -> int:
    """Which sentence of ``text`` is still being said (1 for the first), 0 for none: nothing can judge it yet."""
    done, last = _split(text)
    return len(done) + 1 if last or not done else 0


def may_ask(text: str) -> bool:
    """The words of the sentence still being said are those of a request: the voice waits for the rest of it."""
    last = _split(text)[1]
    return bool(_ASKS.search(last) or _ASKS_AR.search(last) or _OFFERS.search(last) or _OFFERS_AR.search(last))
