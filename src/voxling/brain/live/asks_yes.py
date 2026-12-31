"""Do Voxling's words ask for a yes that the user has given already?

On 31 Dec 2026 the user pressed Yes on a guest card 3.8 s after it came up, and the voice then asked them for about six
seconds to confirm on the card, while the event was being saved. From the moment a question is answered,
``LiveSession.question_answered`` stops such words and lets none of them start.

Only text helpers live here; the session keeps the state.
"""
from __future__ import annotations

import re

from .done_claim import _plain, content

# Words that send the user to an answer: "please confirm", "press Yes on the card", "I need your permission".
_ASKS = re.compile(
    r"\b(?:please|just|can you|could you|would you|you(?:'ll)? (?:need|have) to|you can|you to|do you|your)\b.{0,60}?"
    r"\b(?:confirm|confirmation|approve|approval|press|click|tap|allow|permission|say yes|go-ahead)\b|"
    r"^\W*(?:press|click|tap|confirm|approve|say yes|check the card|look at the card)\b|\bon the card\b|"
    r"\b(?:is (?:that|this|it) (?:ok|okay|all right|alright|correct|right)|sound good)\b(?=[^.!]*(?:\?|$))|"
    r"\b(?:confirma|confirmar(?:lo|la|me)?|confirmes|conf[ií]rmal[oa]|conf[ií]rmame|aprueba|apruebes|aprobar(?:lo|la)?|"
    r"pulsa|pulses|presiona|presiones|haz clic|di que s[ií]|tu (?:permiso|confirmaci[oó]n|aprobaci[oó]n)|en la tarjeta)\b|"
    r"\b(?:confirme[rsz]?|confirmes|(?:ta|votre) confirmation|approuve[rsz]?|appuie[sz]?|appuyer|appuyez|clique[rsz]?|"
    r"(?:ton|votre) (?:accord|autorisation)|sur la carte)\b|"
    r"\b(?:bevestig(?:en|t)?|(?:je|uw) (?:bevestiging|toestemming|akkoord)|keur\w* .{0,30}goed|goedkeuren|druk op|klik op|"
    r"tik op|op de kaart)\b", re.I)
_ASKS_AR = re.compile(r"(?:^|\s)[وف]?(?:اضغط|اضغطي|تضغط|تضغطي|اكبس|اكبسي|تكبس|كبس|اكد|اكدي|اكدلي|تاكد|تاكدلي|تاكيدك|وافق|وافقي|"
                      r"توافق|توافقي|موافقتك|موافق|بالموافقه|البطاقه|البطاقة|الكرت|الكارت)(?=\s|$|[.,!?؟،])")
# An offer to do it, which asks for this yes only when it speaks of the same step: "Shall I save the event?".
_OFFERS = re.compile(
    r"\b(?:shall i|should i|do you want me to|would you like me to|want me to|may i|can i|ok(?:ay)? to|ready to|"
    r"quieres que|puedo|debo|lo guardo|procedo|veux-tu que|voulez-vous que|est-ce que je|dois-je|puis-je|je peux|"
    r"zal ik|wil je dat ik|wilt u dat ik|mag ik|moet ik)\b", re.I)
_OFFERS_AR = re.compile(r"(?:^|\s)(?:هل|بدك|بتحب|تحب|عايزني|عاوزني|تبغاني|تبيني|تريد|تريدني)(?=\s)")
# "Thanks for confirming", "You said yes, so I'm on it", "I'll confirm once it's saved": the answer was heard.
_HEARD = re.compile(
    r"\b(?:thanks?|thank you|you(?:'ve| have)? (?:confirmed|approved|said|pressed|agreed)|for (?:confirming|approving)|"
    r"i(?:'ll| will) (?:confirm|let you)|confirmed|approved|gracias|confirmado|merci|je (?:te |vous |le |l')?confirme|"
    r"confirm[ée]e|confirmé|bedankt|dank|ik (?:bevestig|zal)|bevestigd)\b", re.I)
_HEARD_AR = re.compile(r"(?:^|\s)(?:شكرا|تسلم|تسلمي|تم|وافقت|اكدت|ضغطت)(?=\s|$|[.,!?؟،])")
_SENTENCES = re.compile(r"(?<=[.!?\u061f;:])\s+|\n+")

def asks_yes(text: str, what: str = "") -> bool:
    """Does a sentence of ``text`` ask the user to allow the step ``what`` ("Please press Yes on the card")?"""
    for sentence in _SENTENCES.split(_plain(text)):
        sentence = sentence.strip()
        if not sentence or _HEARD.search(sentence) or _HEARD_AR.search(sentence):
            continue
        if _ASKS.search(sentence) or _ASKS_AR.search(sentence):
            return True
        if (_OFFERS.search(sentence) or _OFFERS_AR.search(sentence)) and content(sentence) & content(what):
            return True
    return False
