"""Do the user's words plainly ask for a new calendar event?

23 Dec 2026: "I want you to do the same thing on my Gmail calendar. I want a dummy event on next Friday at 7:00 p.m." came
right after an event had been deleted in Teams, and the live model asked to delete in Google Calendar what it should have
made there. ``calendar_change.settle_action`` stops a deletion or a change that the newest words speak against.

Only what says so outright counts: a verb of making or of wishing, a word for one that is not there yet ("a", "another",
"the same"), and an event. Everything that may be about an event that is there leaves it open (``_OPEN``): a word for deleting
or changing, a "not", a "the", a correction ("I said Friday"), a question about what was done. Then nothing is stopped.

The five languages, on ``when.normalize``d text (no accents, one spelling of Arabic letters). Pure Python; nothing is logged.
"""
from __future__ import annotations

import re

from .when import normalize

_EVENT = (r"(?:(?:[\w-]*(?:event|meeting|afspraak|vergadering)|appointment|evento|reunion|cita|evenement|gebeurtenis)s?|"
          r"afspraken|vergaderingen|reuniones|rendez-vous|rdv)")
# One that is not there yet, or one more like it.
_ONE = (r"(?:an?|(?:a |the |another )?new|another|one(?: more)?|the same|"
        r"una?|(?:un |una )?(?:otr[oa] )?nuev[oa]|otr[oa]|(?:el |la )?mism[oa]|"
        r"une|(?:une? )?autre|(?:une? )?nouve(?:au|l|lle)|(?:le |la )?meme|"
        r"(?:nog )?een(?: nieuwe?)?|nieuwe?|(?:de|het)?zelfde)")
# Words between "a" and "event" say what kind of event it is ("a short team meeting"). These say that it is about another
# thing ("a guest to the event", "a note for my meeting").
_OTHER = (r"(?:the|my|our|your|his|her|their|this|that|it|to|for|of|from|with|on|in|at|about|into|and|or|el|la|los|las|mi|su|al|del|"
          r"para|por|con|en|le|les|mon|ma|mes|au|du|pour|avec|sur|dans|het|mijn|naar|van|voor|met|op|aan)")
_KIND = rf"(?:(?!{_OTHER}(?![\w'-]))[\w'-]+ ){{0,5}}?"
_MAKE = (r"(?:mak(?:e|ing)|creat(?:e|ing)|add(?:ing)?|put|book(?:ing)?|set(?: up)?|schedul(?:e|ing)|plan|arrange|organi[sz]e|"
         r"crea(?:r|me|s)?|crees?|anad(?:e|eme|ir|as)|agreg(?:a|ame|ar|ues)|pon(?:er|me|gas)?|program(?:a|ame|ar|es)|"
         r"agend(?:a|ame|ar|es)|haz(?:me)?|hacer|hagas|reserv(?:a|ame|ar)|"
         r"creer|creez|ajoute(?:r|z|s)?|met(?:s|tre|tez|tes)|planifie(?:r|z|s)?|programme(?:r|z|s)?|fai(?:s|re|tes)|fasses|reserve(?:r|z)?|"
         r"maak|maken|aanmaken|creeer|creeren|voeg|toevoegen|zet(?:ten)?|plannen|inplannen|boek(?:en)?)")
_WISH = (r"(?:want|need|(?:would|'d|d) (?:like|love)|quiero|quisiera|queremos|necesito|me gustaria(?: tener)?|veux|voudrais|aimerais|"
         r"souhaite|il me faut|wil(?: graag)?|graag)")
_AR_EVENT = r"(?:حدثا?|اجتماعا?|موعدا?|ايفنت|event|meeting)"
_AR_MAKE = (r"(?:[تين]?عمل|اعمل|اعملي|[تي]?سوي|[تين]نشئ|انشئ|انشئي|انشاء|اضف|ضيف|ضيفي|[تي]ضيف|اضافه|حط|حطي|[تي]حط|ضع|[تي]ضع|"
            r"احجز|[تي]حجز|سجل|[تي]سجل)")
_AR_WISH = r"(?:اريدك?|بدي|بدنا|عايزه?|عاوزه?|ابغي|ابغا|ابي|احتاج|محتاج|اود|حابب?)"
_FOR_ME = r"(?:[ -](?:me|us|moi|nous|mij|ons))?"
_NEW = re.compile(
    rf"\b(?:{_MAKE}{_FOR_ME}|{_WISH}) {_ONE} {_KIND}{_EVENT}(?!\w)|"
    rf"\bbesoin d'une? {_KIND}{_EVENT}(?!\w)|"
    rf"(?:^|[,.;:!?] )(?:(?:a|another|otro|otra) )?(?:new|nuev[oa]|nouve(?:au|l|lle)|nieuwe?) {_KIND}{_EVENT}(?!\w)|"
    # "Create it on my Gmail calendar", "add it to my calendar": what is created is not there yet.
    rf"\bcreat(?:e|ing) (?:it|one|this|that|them|the {_KIND}{_EVENT})(?!\w)|"
    r"\badd (?:it|one|this|that|the same(?: \w+)?) (?:to|on|in) (?:\w+ ){0,2}(?:calendar|agenda|google|gmail|teams|outlook)\b|"
    r"\bcrea(?:lo|la|rlo|rla)\b|\bcree[rz]?[ -]l[ea]\b|\bmaak (?:het|hem|die|deze|er een) (?:\w+ ){0,6}?aan\b|"
    rf"(?<!\w){_AR_MAKE}(?: ?(?:لي|لنا))? (?:نفس ال|نفس )?(?:\w+ )?{_AR_EVENT}(?!\w)|"
    rf"(?<!\w){_AR_WISH} (?:ان )?{_AR_EVENT}(?!\w)")

# Deleting, moving or renaming one that is there, a "not", a correction, or a question about what was done.
_OPEN = re.compile(
    r"\b(?:delet\w*|remov\w*|cancel\w*|eras\w+|gone|get rid|take \w+(?: \w+){0,3} off|mov(?:e|ed|ing)|reschedul\w*|renam\w*|postpon\w*|"
    r"chang\w*|shift|undo|revert|instead|not|never|don'?t|didn'?t|doesn'?t|isn'?t|wasn'?t|can'?t|won'?t|said|told|asked|meant|wrong|"
    r"mistake|supposed|"
    r"borr\w+|elimin\w+|quit(?:a|ar|e|es|ado|alo|ala)|muev\w+|mover\w*|cambi\w+|renombr\w+|aplaz\w+|pospon\w*|deshaz|en vez|en lugar|"
    r"nunca|tampoco|dije|pedi|equivocad\w+|error|"
    r"supprim\w*|effac\w*|annul\w*|enlev\w*|retir\w*|deplac\w*|renomm\w*|report\w*|decal\w*|modifi\w*|au lieu|plutot|pas|jamais|dit|"
    r"demande|erreur|trompe\w*|"
    r"verwijder\w*|wis(?:sen)?|schrap\w*|verplaats\w*|verzet\w*|hernoem\w*|wijzig\w*|verander\w*|in plaats|liever|niet|geen|nooit|zei|"
    r"gezegd|gevraagd|bedoel\w*|fout|verkeerd)\b|"
    r"\bno (?:(?:me|te|lo|la|nos) )?(?:quiero|necesito|cre\w+|pong\w+|agreg\w+|anad\w+|hag\w+|program\w+|agend\w+)\b|"
    r"^(?:(?:so|and|but|ok|okay|oh|well)[, ]+)*(?:did|have|has|had|is|are|was|were|why|what|where|when|which|who|how|does|do)\b(?! the same)|"
    r"\b(?:as|ai|avez|avons|ont|avait|avais|aviez|il a|elle a|on a)(?:[ -]\w+){0,2} (?:cree|ajoute|planifie|programme|reserve|mis|fait)\b|"
    r"(?<!\w)(?:[وف]?(?:احذف|[تين]حذف|حذف|محذوف|امسح|[تين]مسح|مسح|الغ|الغي|[تين]لغي|الغاء|شيل|[تين]شيل|ازل|[تين]زيل|ازاله|انقل|[تين]نقل|"
    r"نقل|غير|[تين]غير|تغيير|اجل|[تين]اجل|تاجيل|سمي|عدل|[تين]عدل|تعديل)(?:ه|ها|ي|لي)?|لا|ما|مو|مش|ليس|لن|لم|بدل|قلت|طلبت|قصدي|قصدت|"
    r"غلط|خطا|ليش|ليه|لماذا|هل)(?!\w)")
# "No, I want ..." answers a question: what comes after it counts. "Don't delete it" asks for nothing to be deleted.
_NO_FIRST = re.compile(r"^(?:(?:no|nope|nee|non|لا)[,.!;:]+ |no (?=(?:i|i'?d|we|please|just|create|make|add|schedule|book|put)\b))+")
_LEFT_ALONE = re.compile(
    r"\b(?:do not|don'?t|never|no need to) (?:delete|remove|cancel|erase|touch|change|move)(?: (?:it|that|this|them|anything))?\b|"
    r"\bno (?:(?:lo|la|los|las) )?(?:borr|elimin|cancel|quit)\w+\b|\bne (?:(?:le|la|les) |l')?(?:supprim|annul|effac|enlev)\w+ (?:pas|rien)\b|"
    r"\b(?:verwijder|annuleer|wis) (?:(?:het|hem|die|deze|dat) )?niet\b|\bniet (?:verwijderen|annuleren|wissen)\b|"
    r"(?<!\w)(?:لا|ما) (?:تحذف|تمسح|تلغي|تشيل)(?:ه|ها|ي|لي)?(?!\w)")
_BOOKS = r"(?:create|add|schedule|book|plan|arrange|crea|creame|anade|agrega|programa|agenda|ajoute|planifie|boek)"


ANSWER_WORDS = 8  # "Yes, go ahead", "Friday the 25th at 7 pm", "the first one, please"


def is_answer(line: str, title: str = "") -> bool:
    """Is it as short as an answer to a question, and says nothing about deleting, changing, or something that went wrong?"""
    words, name = normalize(line), normalize(title)
    if name:
        words = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "theevent", words)
    return len(re.findall(r"[^\W_]+", words)) <= ANSWER_WORDS and not _OPEN.search(words)


def asks_new(line: str, title: str = "") -> bool:
    """Do the words plainly ask for a new event, and for nothing else? ``title``: the event the call names, so "schedule lunch
    with Sam on Friday" counts too, and an event called "Move house" says nothing about moving one."""
    words, name = _NO_FIRST.sub("", normalize(line)), normalize(title)
    if len(name) > 2:
        words = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "theevent", words)  # reads as an event, and as no other word
    words = _LEFT_ALONE.sub(" , ", words)
    if _OPEN.search(words):
        return False
    return bool(_NEW.search(words) or re.search(rf"\b{_BOOKS}{_FOR_ME} theevent\b", words))


# "Add a participant", "invite Sam to it", "remove the guest": about the people in an event (24 Dec 2026).
_GUESTS = re.compile(
    r"\b(?:participants?|guests?|attendees?|invitees?|invit(?:e|es|ed|ing|ation|ations)|invitad[oa]s?|asistentes?|participantes?|"
    r"invita(?:r|le|les|me)?|inviter|invitez|gast|gasten|deelnemers?|genodigden?|uitnodig\w*|nodig)\b|"
    r"(?<!\w)(?:ال)?(?:مدعو\w*|ضيف|ضيوف|مشارك\w*|ادع|ادعو|اعزم|دعوه)(?!\w)")
# "... without emailing them", "don't send an invitation": no email is to go to the guest.
_NO_EMAIL = re.compile(
    r"\b(?:without|don'?t|do not|dont|no need to|never) (?:\w+ ){0,3}?(?:send\w*|e-?mail\w*|mail\w*|notif\w+|invitations?|tell\w*|"
    r"inform\w*|let(?:ting)? \w+ know)\b|\bno (?:e-?mails?|invitations?|notifications?)\b|"
    r"\bsin (?:\w+ ){0,2}?(?:enviar\w*|correos?|avisar\w*|notificar\w*|invitacion|mandar\w*)\b|"
    r"\bno (?:(?:le|les) )?(?:envies|mandes|avises|notifiques)\b|"
    r"\bsans (?:\w+ ){0,2}?(?:envoyer|e-?mail|mail|prevenir|notifier|invitation|informer)\b|"
    r"\bn'(?:envoie|envoyez) (?:pas|rien)\b|\bne (?:(?:le|la|les|lui|leur) )?(?:previens|notifie|informe)\w* pas\b|"
    r"\bzonder (?:\w+ ){0,3}?(?:e-?mail\w*|mail\w*|uitnodiging|bericht|melding)\b|\bgeen (?:e-?mail|mail|uitnodiging|bericht|melding)\b|"
    r"\b(?:mail|stuur|verstuur) (?:\w+ ){0,2}?(?:niet|niets|niks)\b|"
    r"(?<!\w)(?:بدون|من غير|من دون|بلا) (?:\w+ ){0,1}?(?:ارسال|ايميل\w*|بريد|دعوه|اشعار\w*|رساله|اخبار\w*|تبليغ\w*)|"
    r"(?<!\w)(?:لا|ما) (?:ترسل|تبعت|تبعث|تخبر|تبلغ)\w*")


def says_guests(line: str) -> bool:
    """Are the words about the people in an event (a guest, a participant, inviting someone)?"""
    return bool(_GUESTS.search(normalize(line)))


# "Don't forget to send him the invite" asks for the email (it read as "don't ... send" until the review of 24 Dec 2026).
_REMINDS = re.compile(r"\b(?:forget\w*|fail\w*|hesitat\w*|olvid\w+|oubli\w+|vergeet|vergeten)\b|(?<!\w)تنس\w*")


def says_no_email(line: str) -> bool:
    """Did the user say that no email is to go out ("add her without sending an invitation")? It only chooses the answer to
    Google's question about the email: the user is asked about a new guest either way (``calendar_change.risk``)."""
    return any(not _REMINDS.search(m[0]) for m in _NO_EMAIL.finditer(normalize(line)))
