"""What a request counts, in its own words: how many of each thing, and whether each item gets its own.

23 Dec 2026: "take the top six news articles, put summary for each one of them. In a Word document on my desktop" was meant as
six documents. The words that decide are small ones, and speech to text cuts sentences anywhere, so this reads the words around
each mention of a document, never the punctuation:

* EACH: "a document for each", "each in a document", "separate documents", "six documents";
* ONE: "one document", "the same document", "all of them in a document", "a document with the six summaries";
* "each in a document" alone is only worked out, never said outright (``Spread.loose``). What else is said of that document
  counts for more: one name for it ("save it as Tech news") or "a summary of each in a new document" is ONE, and "a summary of
  each in a document, and leave it open" is open (27 Dec 2026: one document with three summaries was refused twice);
* open: "put them in a document". Nothing is counted then, and the model decides;
* there already: "attach all six documents", "a summary of the six documents", "translate six documents". What a request
  reads, attaches, sends, opens, moves or changes is not a thing to make (23 Dec 2026: an email with the six documents
  attached was called incomplete, because the job's text said "attach all six Word documents").

English, Arabic, Spanish, French and Dutch, on folded words (``chart_wishes.fold``). Words only, no model. The phrases tried are
the table in ``tests/test_counted.py``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any

from .chart_wishes import fold

EACH, ONE, OPEN = "each", "one", ""
MOST = 50  # "2026", "100 words": no list anyone asks for

NUMBER_WORDS = {
    # English, Spanish, French, Dutch, Arabic (and its Egyptian and Gulf spellings): 2 to 12
    "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "couple": 2,
    "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10,
    "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "sept": 7, "huit": 8, "neuf": 9, "dix": 10,
    "twee": 2, "drie": 3, "vier": 4, "vijf": 5, "zes": 6, "zeven": 7, "acht": 8, "negen": 9, "tien": 10,
    "اثنين": 2, "اتنين": 2, "ثلاث": 3, "ثلاثة": 3, "ثلاثه": 3, "تلات": 3, "تلاتة": 3, "تلاته": 3, "اربع": 4, "أربع": 4,
    "اربعة": 4, "أربعة": 4, "اربعه": 4, "خمس": 5, "خمسة": 5, "خمسه": 5, "ست": 6, "ستة": 6, "سته": 6, "سبع": 7, "سبعة": 7,
    "سبعه": 7, "ثمان": 8, "ثمانية": 8, "ثمانيه": 8, "تمانية": 8, "تمانيه": 8, "تسع": 9, "تسعة": 9, "تسعه": 9, "عشر": 10,
    "عشرة": 10, "عشره": 10,
}
_FOLDED = {fold(w): n for w, n in NUMBER_WORDS.items()}
# "In a Word document on my desktop.": speech to text ended the sentence before its last words, or the user paused there.
_REST = re.compile(
    r"^(?:(?:and|y|et|en|و) )?(?:(?:each|every|all|cada|todos?|todas?|chacune?|chaque|tous|toutes|elk|ieder|alle|allemaal|كل|كلهم)(?: (?:one|of them|"
    r"uno|una|ellos|ellas|d'eux|een|واحد|وحده))? )?"
    r"(?:(?:in|into|on|onto|as|to|with|for|al|en|para|con|como|dans|sur|pour|avec|comme|op|naar|als|voor|met|في|علي|الي|مع)(?!\w)|"
    r"a (?=(?:mi|la|el|un|mon|ma|mes) )|(?=(?:ب|ك|ل)(?:ال|ملف|مستند|وورد|وثيق)))")
_A_CLAUSE = re.compile(  # somebody does or is something: a sentence of its own
    r"(?<!\w)(?:i|we|you|he|she|it|they|there|is|are|was|were|have|has|need|want|yo|tengo|quiero|hay|es|esta|estan|je|j|j'ai|tu|vous|il|elle|est|"
    r"sont|ai|ik|je hebt|wij|we|is|zijn|heb|انا|عندي|عندك|هناك|فيه|بدي|اريد)(?!\w)")


def rest_of_sentence(text: str) -> bool:
    """These words are no sentence: they say where the thing asked for just before goes, or as what ("in a Word document on
    my desktop"). Whether they do belong to it is for the one who asks (``asked.goes_on``)."""
    folded = fold(text)
    return bool(_REST.match(folded)) and len(folded.split()) <= 14 and not _A_CLAUSE.search(folded) and not re.search(r"[?؟]", text)


NUMBER = r"(?:\d{1,2}|" + "|".join(sorted(map(re.escape, _FOLDED), key=len, reverse=True)) + r")"


def _n(word: str) -> int:
    return int(word) if word.isdigit() else _FOLDED.get(word, 0)


# --------------------------------------------------------------------------- the small words that decide

_TIME = (r"(?:day|days|week|weeks|month|months|year|years|hour|hours|minute|minutes|morning|evening|night|time|times|quarter|"
         r"dia|dias|semana|mes|ano|hora|vez|jour|semaine|mois|annee|an|heure|fois|dag|week|maand|jaar|uur|keer|"
         r"يوم|اسبوع|شهر|سنه|ساعه|مره|شي|شيء)")
_THEM = r"(?:them|these|those|it|ellos|ellas|estos|estas|esos|esas|eux|elles|hen|ze|deze|die)"
_WHOLE = r"(?:the|my|our|those|these|los|las|les|des|de|ces|mes|mis)"
_STORIES_WORDS = (r"news|articles?|stories|headlines|links|noticias|articulos|titulares|actualites|nouvelles|artikelen|nieuwsberichten|berichten|"
                  r"(?:ال)?(?:اخبار|مقالات|عناوين|قصص|مواضيع)")
_STORIES = f"(?:{_STORIES_WORDS})"
# "each", "each one of them", "every one of the six articles", "cada una de ellas", "chacun d'eux", "elk van hen", "كل واحد منهم"
_ITEM = (rf"(?:each|every)(?! {_TIME}\b)(?: single)?(?: and every)?(?: one)?(?: of (?:{_THEM}|{_WHOLE}(?: \w+){{1,3}}?))?(?!\w)|"
         rf"cada(?! {_TIME}\b)(?: un[oa])?(?: de (?:{_THEM}|{_WHOLE}))?(?!\w)|"
         rf"chaque(?! {_TIME}\b)(?!\w)|chacune?(?: d (?:entre )?{_THEM}| de {_WHOLE}| des)?(?!\w)|"
         rf"(?:elke?|iedere?)(?! {_TIME}\b)(?: van (?:{_THEM}|de))?(?!\w)|"
         rf"(?:و|ف|ب|ل|لل)?كل(?! (?:ال\w+|{_TIME}\b|{NUMBER}\b))(?: (?:واحد\w*|وحده))?(?: من(?:هم|هن|ها|هما)?)?(?= |$)")
_ITEM_EACH = re.compile(rf"(?<!\w)(?:{_ITEM}|one by one|separately|individually|respectively|uno por uno|por separado|separement|un par un|"
                        r"een voor een|afzonderlijk|(?:منفصل|لحال|لوحد)\w*|علي حده)")
# "all of them", "everything together", "todas", "allemaal", "كلهم"
_ALL = re.compile(
    rf"(?<!\w)(?:(?:{_THEM} )?all(?: together)?(?: of)?(?: (?:{_THEM}|the|my))?(?: {NUMBER})?(?: (?:summaries|articles|stories|news))?|"
    r"everything|together|combined?|merged?|"
    r"tod[oa]s(?: (?:ell[oa]s|est[oa]s|l[oa]s))?|todo|junt[oa]s?|tous|toutes|tout|ensemble|alles|allemaal|alle|samen in|bij elkaar|"
    r"و?كل(?:هم|ها|هن)|كل ال\w+|و?جميع\w*|سوا|مع بعض|معا)(?!\w)")
_SUMMARIES = r"(?:summaries|resumenes|resumes|samenvattingen|(?:ال)?ملخصات)"
_THE_SIX = re.compile(rf"(?<!\w){NUMBER} (?:\w+ )?{_SUMMARIES}(?!\w)")
# "them", "ponlas", "mets-les", "zet ze", "حطهم": several things, with nothing said about one place or many
_SEVERAL = re.compile(
    rf"(?<!\w)(?:them|these|those|{_SUMMARIES}|\w{{2,}}(?:nl|al|el|rl)[oa]s|\w+ les(?= (?:dans|en|sur|a)(?: |$))|ze(?= (?:in|op)(?: |$))|"
    r"(?:و|ف)?(?:حط|ضع|خلي|اكتب|احفظ|اجمع|جمع|سوي)\w*(?:هم|ها|هن))(?!\w)")
# One thing: "a summary", "the first one"
_SINGLE = re.compile(r"(?<!\w)(?:the (?:first|last|second|third|best|main|same)(?: (?:one|story|article|link|result|page))?(?! (?:\w+ )?" + NUMBER
                     + r"\b)|el primero|la primera|le premier|la premiere|(?:de|het) eerste|الاول|الاولي|اول واحد)(?!\w)")

_SEPARATE = re.compile(r"separate|seperate|own|individual|different|distinct|separad[oa]s?|propi[oa]s?|aparte?|distint[oa]s?|diferentes?|"
                       r"individuales?|separee?s?|propres?|distinctes?|differente?s?|individuel(?:le)?s?|eigen|aparte|afzonderlijke?|losse?|"
                       r"verschillende|منفصل\w*|مستقل\w*|مختلف\w*|لحال\w*|لوحد\w*|خاص\w*")
_SINGLE_ONE = re.compile(r"one|1|single|same|sol[oa]|unic[oa]|mism[oa]|seule?|meme|unique|enkele?|hetzelfde|zelfde|dezelfde|نفس|وحيد\w*|واحد\w*")
_PLAIN = frozenset("new blank empty fresh word microsoft office google simple short long little nice proper professional full page only just nuevo nueva "
                   "nouveau nouvelle nieuw nieuwe leeg vacio vide de tipo".split())
_A = frozenset("a an un una une een".split())
_THE = frozenset("the that this these those my your his her their our el la los las ese esa este esta esos estos esas estas "
                 "mi mis tu tus le les l ce ces cet cette mon ma mes ton tes vos het die dat deze mijn je jouw".split())
_KINDS = frozenset("news article story report summary meeting text attached created saved generated finished resulting".split())  # "six news documents"
_THERE = frozenset("open existing last previous first abiertos abiertas ouverts ouvertes open geopende المفتوحه".split())
_MORE = frozenset("another more additional extra otro otra autre ander andere nog final".split())
_EVERY = frozenset("each every cada chaque elk elke ieder iedere كل لكل".split())
_ALL_WORDS = frozenset(["كل"])  # with a number it says "all six"
# What is done with things that are there already, in the forms a request and a job's text use.
_OPENS = r"open(?:ing|en)?|abr(?:e|ir|iendo|eme)|ouvr(?:e|ir|ez|ant)|[وف]?[تن]?(?:افتح|فتح)"
_USES = (
    r"attach(?:ing)?|enclos(?:e|ing)|read(?:ing)?|summari[sz](?:e|ing)|translat(?:e|ing)|print(?:ing)?|merg(?:e|ing)|combin(?:e|ing)|compar(?:e|ing)|"
    r"send(?:ing)?|e ?mail(?:ing)?|forward(?:ing)?|shar(?:e|ing)|delet(?:e|ing)|remov(?:e|ing)|mov(?:e|ing)|cop(?:y|ying)|find(?:ing)?|convert(?:ing)?|"
    r"zip(?:ping)?|compress(?:ing)?|clos(?:e|ing)|check(?:ing)?|review(?:ing)?|proofread(?:ing)?|edit(?:ing)?|chang(?:e|ing)|updat(?:e|ing)|"
    r"fix(?:ing)?|correct(?:ing)?|rewrit(?:e|ing)|(?:re)?format(?:ting)?|shorten(?:ing)?|expand(?:ing)?|renam(?:e|ing)|upload(?:ing)?|us(?:e|ing)|"
    r"tak(?:e|ing)|go(?:ing)? through|look(?:ing)? at|"
    # Spanish
    r"adjunt(?:a|ar|ando|e|ame)|anex(?:a|ar|ando)|le(?:e|er|yendo)|resum(?:e|ir|iendo)|tradu(?:ce|cir|ciendo|zca)|imprim(?:e|ir)|envi(?:a|ar|ando|e|ale)|"
    r"mand(?:a|ar|ando|ale)|reenvi(?:a|ar)|compart(?:e|ir)|muev[ea]|mover|moviendo|copi(?:a|ar)|borr(?:a|ar)|elimin(?:a|ar)|cierr[ea]|cerrar|busc(?:a|ar)|"
    r"encuentra|conviert[ea]|convertir|comprim(?:e|ir)|combin(?:a|ar)|compar(?:a|ar)|revis(?:a|ar)|renombr(?:a|ar)|us(?:a|ar|ando)|cambi(?:a|ar)|corrige|corregir|"
    r"actualiz(?:a|ar)|"
    # French
    r"joi(?:ns|ndre|gnez|gnant)|attach(?:e|er|ez|ant)|annex(?:e|er)|li(?:s|re|sez|sant)|resum(?:er|ez|ant)|tradui(?:s|re|sez|sant)|imprim(?:er|ez)|"
    r"envo(?:ie|yer|yez|yant)|transfer(?:e|er|ez)|partag(?:e|er|ez)|deplac(?:e|er|ez|ant)|copi(?:e|er|ez)|supprim(?:e|er|ez)|effac(?:e|er|ez)|ferm(?:e|er|ez)|"
    r"cherch(?:e|er|ez)|trouv(?:e|er|ez)|converti(?:s|r|ssez)|compress(?:e|er|ez)|fusionn(?:e|er|ez)|verifi(?:e|er|ez)|renomm(?:e|er|ez)|utilis(?:e|er|ez|ant)|"
    r"modifi(?:e|er|ez)|corrig(?:e|er|ez)|"
    # Dutch
    r"voeg|bijvoegen|lees|lezen|vat|vertaal|vertalen|print(?:en)?|afdrukken|stuur|sturen|verstuur|versturen|verzend(?:en)?|deel|delen|verplaats(?:en)?|"
    r"kopieer|kopieren|verwijder(?:en)?|wis|sluit(?:en)?|zoek(?:en)?|vind(?:en)?|converteer|comprimeer|combineer|vergelijk(?:en)?|controleer|bekijk|hernoem|"
    r"gebruik(?:en)?|wijzig(?:en)?|bewerk(?:en)?|corrigeer|"
    # Arabic, with "and" and the present's first letter on the word
    r"[وف]?[اتن]?(?:رفق|ارفاق|قرا|قراءه|لخص|تلخيص|ترجم|ترجمه|طبع|بعت|بعث|رسل|ارسل|ارسال|نقل|نسخ|حذف|مسح|سكر|غلق|اغلق|قفل|حول|ضغط|رفع|راجع|شوف|عدل|غير|صحح|شارك)")
# ... and what makes new ones. "I want six documents" does too, unless it is an email they are wanted in.
_CREATES = (
    r"mak(?:e|ing)|creat(?:e|ing)|writ(?:e|ing)|draft(?:ing)?|prepar(?:e|ing)|compos(?:e|ing)|build(?:ing)?|generat(?:e|ing)|produc(?:e|ing)|"
    r"haz(?:me)?|hacer|cre(?:a|ar|ando|ame)|escrib(?:e|ir|iendo|eme)|redact(?:a|ar|ando)|prepar(?:a|ar|ando)|gener(?:a|ar|ando)|"
    r"fai(?:s|re|tes)|cree|creer|creez|redig(?:e|er|ez)|ecri(?:s|re|vez)|prepar(?:er|ez)|gener(?:e|er|ez)|"
    r"maak|maken|schrijf|schrijven|stel|genereer|"
    r"[وف]?[اتن]?(?:عمل|سوي|كتب|جهز|نشي|صنع)")
_WANTS = r"want|need|get|give|quiero|necesito|quisiera|dame|veux|voudrais|donne|wil|geef|[وف]?(?:بدي|اريد|عايز|ابغي|محتاج)"
_EVERYONE = r"(?:all|both|every one|todos|todas|ambos|ambas|tous|toutes|alle|al|allemaal|[وف]?(?:كل|جميع))(?: of)?"
_OF, _FOR = ("of|from|about|de|desde|sobre|du|des|d|van|uit|over|من|عن", "for|per|para|por|pour|voor")
_MESSAGE = (r"(?:(?:gmail|outlook) )?(?:e ?mails?|mail|draft|message|correo(?: electronico)?|mensaje|borrador|courriel|brouillon|bericht|concept|"
            r"[وبل]{0,2}(?:ال)?(?:ايميل|بريد|رساله|مسوده))")
_ITS = r"(?:the|this|that|an?|my|your|our|new|same|el|la|un|una|este|esta|ese|mi|nuevo|nueva|l|le|une?|ce|cet|cette|mon|nouvel|nouveau|de|het|een|deze|dit|dat|mijn|nieuwe?)"
_JOINS = r"with|contain(?:s|ing)|includ(?:e|es|ing)|add(?:ing)?|con|incluye(?:ndo)?|anade|agrega|avec|contenant|ajoute|met|voeg|مع|[وف]?في(?:ه|ها)|[وف]?(?:ضيف|اضف)"
# What an email's "with" does not reach across: something else is made or saved from there on.
_NO_MAKER = rf"(?!(?:{_CREATES}|put|save|pon|guarda|mets|enregistre|zet|bewaar|حط|احفظ)(?!\w))"


def _ends(pattern: str) -> re.Pattern[str]:
    """``pattern``, right before the things it is about ("all" of them)."""
    return re.compile(rf"(?<!\w)(?:{pattern})(?: {_EVERYONE})?$")


_WHOM = (rf"(?: (?!(?:{_OF}|{_FOR}|and|or|to|in|into|on|as|y|en|a|como|et|dans|sur|comme|op|naar|als|في|على|علي|{_STORIES_WORDS})(?!\w))\w+)?"
         rf"(?: (?:to|in|into|al|a|en|au|aan|على|علي)(?: {_ITS})* (?:{_MESSAGE}|it))?")  # "send Sam", "attach to the email"
_A_SET = r"(?:an?|una?|une|een) (?:\w+ )?(?:set|group|series|total|pack|bundle|grupo|serie|conjunto|groupe|ensemble|reeks|totaal) (?:of|de|van)"
_SET = rf"(?: {_A_SET})?"
_USED = {False: _ends(rf"(?:{_USES}|{_OPENS}){_WHOM}"), True: _ends(rf"(?:{_USES}){_WHOM}")}  # True: tabs, made by opening them
_CREATED = {False: _ends(rf"(?:{_CREATES})(?: (?:me|us|up|about|around|moi|nous|mij|لي))?{_SET}"),
            True: _ends(rf"(?:{_CREATES}|{_OPENS}|add|anade|ajoute|voeg)(?: (?:me|us|up|about|around|moi|nous|mij|لي))?{_SET}")}
_WANTED = _ends(rf"(?:{_WANTS})(?: (?:me|us|moi|nous|mij|to have|tener|avoir|hebben))?{_SET}")
_PART_OF, _SET_OF = _ends(rf"{_OF}|{_FOR}"), _ends(_A_SET)  # "a summary of six documents", "a total of six documents"
_IN_A_MESSAGE = _ends(rf"{_MESSAGE}(?: ,)?(?: (?:{_NO_MAKER}\w+|,)){{0,14}}? (?:{_JOINS})"
                       rf"(?:(?: {_NO_MAKER}(?!(?:in|into|dans)(?!\w))\w+){{1,8}}? (?:and|plus|y|e|et|en))?")
_LISTED = re.compile(r"(?<!\w)(?:attachments?|adjuntos?|pieces? jointes?|bijlagen?|(?:ال)?مرفقات)(?: ,)?$")  # "Attachments: six documents"
_ATTACHED = re.compile(
    rf"^(?: ,)?(?: (?:are|were|is|should be|to be|must be|also|all|zijn|sont|son))*(?: (?:attached|enclosed|(?:as|como|comme|als)(?: (?:an?|its|the|un|una|des))?"
    rf"(?: (?:file|archivos?|email))? (?:attachments?|adjuntos?|pieces? jointes?|bijlagen?)|adjunt[oa]s?|anex[oa]s?|en pieces? jointes?|joints?|jointes?|bijgevoegd|"
    rf"[كو]?(?:ال)?مرفق\w*|(?:toe )?(?:to|in|al|a|en|au|dans|aan)(?: {_ITS})* {_MESSAGE}|to it|toe|mee|[بل]{{1,2}}(?:ال)?(?:ايميل|بريد|رساله|مسوده)))(?!\w)")
_EARLIER = re.compile(
    r"^(?: (?:that|which|que|qui|die))?(?: (?:you|we|i|voxling|have|has|had|were|was|are|been|ya|deja|al|net|hebt|je|tu|as|on|a))*"
    r"(?: (?:already|just|earlier|previously|recently|ya|deja|al|net|eerder|antes)(?: (?:been|were))?(?: \w+ed)?| (?:made|created|written|saved|generated) (?:earlier|before|already|just now|"
    r"previously)| (?:you|we|i|voxling)(?: have| has)?(?: just| already)? (?:made|created|wrote|saved|did)| (?:creados|hechos) (?:antes|ya)| que (?:ya )?(?:creaste|hiciste|"
    r"creamos|hicimos)| (?:اللي|التي) (?:عملت|سوي|انشا|كتبت)\w*)(?!\w)")
_OF_THEIRS = re.compile(r"^ (?:summar(?:y|ies)|texts?|contents?|titles?|names?|attachments?|links?)(?!\w)")  # "six document summaries"
_CHANGED = re.compile(
    r"^(?: (?:look|a bit|bit|much|even|more|less|muy|mas|plus|meer))*(?: (?:longer|shorter|better|bigger|smaller|bold|formal|detailed|clear(?:er)?|simpler|professional|"
    r"right to left|left to right|read only|largos|cortos|longs|courts|langer|korter|اطول|اقصر|in(?:to)? (?:arabic|english|spanish|french|dutch|german)|"
    r"en (?:arabe|ingles|espanol|frances|anglais|espagnol|francais)|in het \w+|بالعربي\w*|بالانجليزي\w*))(?!\w)")


def _there(lead: list[str], after: str, *, opened: bool = False) -> bool:
    """The things named here are there already: something is done with them ("attach all six documents"), something else is
    made of them ("a summary of six documents"), or they go with an email. ``lead``: the words before the number and the
    determiner; ``opened``: opening these makes them (tabs)."""
    before = " ".join(lead[-24:])
    everyone = bool(re.search(rf"(?<!\w){_EVERYONE}$", before))
    if _CREATED[opened].search(before):  # "make all six documents longer" changes them, "make six documents" makes them
        return everyone and bool(_CHANGED.match(after))
    if _WANTED.search(before) or _SET_OF.search(before):
        return bool(_ATTACHED.match(after))
    return any(p.search(before) for p in (_USED[opened], _PART_OF, _IN_A_MESSAGE, _LISTED)) or any(
        p.match(after) for p in (_ATTACHED, _EARLIER))


_NEGATED = re.compile(
    r"(?<!\w)(?:not|don t|dont|do not|does not|never|without|instead of|rather than|no (?:l[oa]s |l[oa] )?(?:pongas|metas|juntes|quiero|hagas|crees|"
    r"guardes)|en vez de|en lugar de|sin|pas|sans|au lieu d\w*|niet|geen|zonder|in plaats van|مش|مو|بدون|بدل|بلاش|(?:لا|ما) [تا]\w+)(?!\w)[^,]*$")
_CORRECTS = re.compile(r"(?<!\w)(?:no|instead|rather|actually|in fact|sorry|i mean|wait|mejor|en realidad|perdon|plutot|en fait|pardon|liever|eigenlijk|nee|"
                       r"non|لا|بدل|احسن|قصدي|اقصد)(?!\w)")
_PLACE = (r"(?:(?: ,)? (?:on|in|to|at|onto|under|en|a|sur|dans|op|naar|علي|في)(?: (?:the|my|your|el|mi|la|le|mon|het|mijn|de|سطح))? "
          r"(?!(?:each|every|cada|chaque|chacune?|elke?|كل)\b)\w+(?: (?:folder|carpeta|dossier|map))?| (?:عال|بال|ب)\w+)?")
_FOR_EACH = re.compile(rf"^{_PLACE}(?:(?: ,)? (?:for|per|of|about|para|por|de|sobre|pour|par|sur|voor|van|over|عن) (?:{_ITEM})|(?: ,)? لكل(?! ال)(?!\w)|"
                       rf" (?:{_ITEM})|(?: ,)? (?:one|uno?|una|une|een|eentje|واحد\w*) (?:(?:for|per|para|por|pour|par|voor) )?(?:{_ITEM})|"
                       rf"(?: ,)? (?:per|por|par)(?! (?:page|pagina|{_TIME})\b) \w+)")
_FOR_ALL = re.compile(rf"^{_PLACE}(?: ,)? (?:for|of|about|para|de|con|sobre|pour|avec|voor|van|met|with|{_SUMMARIES}) (?:{_THEM} )?(?:all|everything|"
                      r"tod[oa]s?|tous|toutes|tout|alles|allemaal|alle)(?!\w)")
_HOLDS = re.compile(rf"^{_PLACE}(?: ,)?(?: (?:that|which|and|que|qui|dat|die))? ?(?:with|containing|contains|has|holds|holding|including|listing|con|"
                    r"contenga|tenga|incluya|avec|contenant|contient|met|bevat|waarin|فيه\w*|فيها|يحتوي\w*|يضم|يحوي|مع)(?!\w)(?P<rest>(?: \S+){0,8})")
_ABOUT = re.compile(rf"^{_PLACE} (?:about|on|regarding|comparing|sobre|acerca|over|عن|حول) (?!{_THEM}\b|the (?:articles?|stories|news)|my (?:desk|doc|down)|"
                    r"el escritorio|mi escritorio|(?:het|mijn) bureau)\w+")
# "A summary of each in a new document": one thing said about all of them, and the place it goes. A comma or a new sentence between
# the two, or a verb ("and put it in"), and it is no longer one phrase. Short texts only: "a version (a translation) of each" is a
# document of its own.
_SHORT_TEXT = (r"(?:summar(?:y|ies)|overview|paragraph|sentence|line|note|description|resumen|parrafo|frase|nota|resume|paragraphe|phrase|note|"
               r"samenvatting|alinea|zin|notitie|(?:ال)?(?:ملخص|فقره|جمله|نبذه)\w*)")
_OF_EACH = re.compile(rf"(?<!\w){_SHORT_TEXT}(?: (?!(?:and|then|y|et)(?!\w)){_NO_MAKER}\w+){{0,3}}? (?:for|of|about|para|de|sobre|pour|van|voor|over|عن|من|(?=ل)) ?(?:{_ITEM})(?: (?!(?:and|then|y|et|puis|luego|daarna)(?!\w))"
                      rf"{_NO_MAKER}\w+){{0,6}}?(?P<cut> ,)? \w+$")
_NEW = re.compile(r"(?:brand )?new|nuev[oa]|nouveau|nouvel(?:le)?|nieuwe?|جديد\w*")
_IT = (r"(?:it|this|that|the (?:\w+ )?(?:document|doc|file)|(?:el|este) (?:documento|archivo)|(?:le|ce) (?:document|fichier)|(?:het|dit) (?:\w+ )?(?:document|bestand)|"
       r"(?:ال)?(?:مستند|ملف))")
_SAVES = (rf"(?:sav(?:e|ing)|stor(?:e|ing)|keep(?:ing)?) {_IT}|(?:guard|grab|almacen)\w*(?:l[oa]| {_IT})|(?:enregistr|sauvegard)\w* (?:l[ea]|{_IT})|"
          rf"(?:sla|bewaar) (?:{_IT}|het|hem)(?: op)?|[وف]?(?:احفظ|خزن|سيف)(?:ه|ها| {_IT})")
_CALLS = (rf"(?:nam(?:e|ing)|call(?:ing)?|titl(?:e|ing)) {_IT}|(?:nombr|llam|titul)\w*l[oa]|(?:nomm|appel|intitul)\w* l[ea]|noem (?:het|hem|{_IT})|"
          r"[وف]?سم[يو]?(?:ه|ها)")
_CALLED = r"(?:called|named|titled|entitled|llamad[oa]|titulad[oa]|nommee?|appelee?|intitulee?|genaamd|getiteld|اسم(?:ه|ها)|بعنوان|باسم)"
_AS = (r"(?:as|under|with the name|como|con el nombre(?: de)?|comme|sous(?: le nom(?: de)?)?|avec le nom|als|onder(?: de naam)?|met de naam|"
       r"باسم|بعنوان|ك)")
# ... and what is no one name for it: "save it as its headline", "as a Word document", "as soon as", "name it after the story"
_NO_NAME = (r"(?!(?:(?:its?|each|every|their|whatever|after|by|with|a|an|one|word|docx?|documents?|pdf|text|html|soon|well|usual|separate|different|new|"
            r"sus?|cada|una?|chaque|chacune?|son|sa|une|zijn|haar|elke?|ieder|een|كل|عنوان\w*|اسم\w*|ملف\w*|مستند\w*|وورد)|"
            r"(?:the|el|la|le|de|het|l) (?:\w+ )?(?:headline|title|name|story|article|titulo|titular|nombre|titre|nom|titel|kop|naam))(?!\w))")
_ONE_NAME = re.compile(rf"(?<!\w)(?:(?:{_SAVES})(?: (?!(?:and|then|as|y|et|و\w*)(?!\w))\w+){{0,6}}? {_AS}|(?:{_CALLS})(?: {_AS})?|{_CALLED}(?: {_AS})?) {_NO_NAME}"
                       r"\w")
_NUMBERED_NAMES = re.compile(r"(?<!\w)(\w+) (?:1|one)(?!\w).*(?<!\w)\1 (?:2|two)(?!\w)")  # "called Story 1, Story 2 and Story 3"
_LEFT_AS_ONE = re.compile(rf"(?<!\w)(?:{_SAVES}|(?:leav(?:e|ing)|open|show|put|send) {_IT}|(?:dej|abr|muestr|pon)\w*l[oa]|(?:laiss|ouvr|montr|met)\w* l[ea]|"
                          r"(?:laat|open|zet|toon) (?:het|hem)|[وف]?(?:خلي|اترك|افتح|حط|ضع)(?:ه|ها))(?!\w)")
# From here on the words are about something else that is made.
_NEXT_THING = re.compile(rf"(?<!\w)(?:{_CREATES}|another|otro|otra|autre|ander|excel|spreadsheet|workbook|powerpoint|presentation|presentacion|presentatie|pdf|"
                         r"e ?mail|correo|courriel|اكسل|عرض|ايميل)(?!\w)")


def _one_name(words: str) -> bool:
    """One name for what is made ("save it as Tech news"), so there is one of it."""
    named = _ONE_NAME.search(words)
    return named is not None and not _NEXT_THING.search(words[:named.start()]) and not _NUMBERED_NAMES.search(words[named.start():])


def names_one_file(text: Any) -> bool:
    """Does a line give one name for the document it speaks of?"""
    return _one_name(_words(text))


_ASIDE = re.compile(r"(?:in|on|into|to|en|a|dans|sur|op|naar|as|at|with)")  # words before a mention that say nothing about it


# --------------------------------------------------------------------------- the things

_DOC_ONE = (r"(?:word |google |microsoft )?(?:document|doc|docx)(?: (?:de )?word)?|word ?(?:file|bestand|document)|fichier (?:de )?word|"
            r"documento(?: (?:de )?word)?|archivo (?:de )?word|[وبلف]{0,2}(?:ال)?(?:مستند|وثيقه|ملف) (?:ال)?(?:وورد|ورد|word)|"
            r"[وبلف]{0,2}(?:ال)?(?:مستند|وثيقه)|[وبلف]{0,2}(?:ال)?وورد|word")
_DOC_MANY = (r"(?:word |google |microsoft )?(?:documents|docs)(?: (?:de )?word)?|word ?(?:files|bestanden|documenten)|fichiers (?:de )?word|"
             r"documentos(?: (?:de )?word)?|archivos (?:de )?word|documenten|[وبلف]{0,2}(?:ال)?ملفات (?:ال)?(?:وورد|ورد|word)|"
             r"[وبلف]{0,2}(?:ال)?(?:مستندات|وثايق)")
_FILE_ONE, _FILE_MANY = r"file|archivo|fichero|fichier|bestand|[وبلف]{0,2}(?:ال)?ملف", r"files|archivos|ficheros|fichiers|bestanden|[وبلف]{0,2}(?:ال)?ملفات"
_TAB_ONE = r"tab|pestana|onglet|tabblad|[وبلف]{0,2}(?:ال)?(?:تبويب|تاب)|علامه تبويب"
_TAB_MANY = r"tabs|pestanas|onglets|tabbladen|[وبلف]{0,2}(?:ال)?تبويبات|علامات تبويب"
_MAIL_ONE = r"e ?mail|mail|correo(?: electronico)?|courriel|[وبل]?(?:ال)?(?:ايميل|بريد)"
_MAIL_MANY = r"e ?mails|mails|correos(?: electronicos)?|courriels|(?:ال)?(?:ايميلات|رسايل)"
_SHEET_ONE = r"(?:work)?sheet|hoja(?: de calculo)?|feuille(?: de calcul)?|werkblad|(?:ال)?(?:شيت|ورقه عمل)"
_SHEET_MANY = r"(?:work)?sheets|hojas(?: de calculo)?|feuilles(?: de calcul)?|werkbladen|tabbladen in excel|(?:ال)?(?:شيتات|اوراق عمل)"
_SLIDE_ONE = r"slide|diapositiva|diapositive|dia|(?:ال)?شريحه"
_SLIDE_MANY = r"slides|diapositivas|diapositives|dia s|(?:ال)?شرايح|(?:ال)?سلايدات"
_SUMMARISE = r"summari[sz]\w*|summary|summaries|resum\w*|samenvat\w*|vat \w+|\w*لخص\w*|تلخيص|\w*ملخص\w*"


@dataclass(frozen=True)
class Spread:
    """How a request spreads things over documents. ``n``: a number said for the documents themselves; ``also_one``: one
    with everything is asked for too; ``loose``: EACH was worked out from "each in a document", nobody said "separate" or a
    number of documents, so the user may have meant one."""

    kind: str = OPEN
    n: int = 0
    also_one: bool = False
    loose: bool = False

    def __bool__(self) -> bool:
        return self.kind != OPEN


@dataclass(frozen=True)
class _Mention:
    kind: str | None  # EACH, ONE, OPEN, or None: a document that is there already, a folder, one more
    n: int = 0
    more: bool = False  # "and one more document ..."
    at: int = 0
    weak: bool = False  # only "the documents": says there are several, not how many to make
    loose: bool = False  # EACH, but only by "each" near "a document"


def _last(text: str) -> str:
    """What the nearest words before a mention say: EACH, ALL, "the six", "several", "single" or ""."""
    best, where = "", -1
    for name, pattern in (("each", _ITEM_EACH), ("all", _ALL), ("six", _THE_SIX), ("several", _SEVERAL), ("single", _SINGLE)):
        for m in pattern.finditer(text):
            if m.end() > where or (m.end() == where and name != "several"):
                best, where = name, m.end()
    return f"{best}:{len(text[where:].split())}" if best else ""


def _before(words: list[str]) -> tuple[str, int, set[str], int]:
    """(the word that determines the noun, the number said, the marks on the way, how many words were used)."""
    det, n, marks, used = "", 0, set(), 0
    kinds = 0  # words such as "news" right before the noun: passed over only on the way to a number or a determiner
    for word in reversed(words[-7:]):
        if word == ",":
            break
        if word in _KINDS:
            kinds += 1
            continue
        if _SEPARATE.fullmatch(word):
            marks.add("separate")
        elif _n(word) >= 2:
            n = _n(word)
        elif _SINGLE_ONE.fullmatch(word):
            marks.add("one")
        elif word in _MORE:
            marks.add("more")
        elif word in _THERE:
            marks.add("there")
        elif word in _EVERY:
            det, used = "each", used + kinds + 1
            break
        elif word in _A or word in _THE:
            det, used = "a" if word in _A else "the", used + kinds + 1
            break
        elif word not in _PLAIN:
            break
        used, kinds = used + kinds + 1, 0
    return det, n, marks, used


def _mention(words: str, start: int, end: int, many: bool, floor: int, noun: str, opened: bool) -> _Mention:
    before, after = words[floor:start].split(), words[end:]
    det, n, marks, used_words = _before(before)
    lead = before[: len(before) - used_words]
    after_words = after.split()[:2]
    if after_words and _SEPARATE.fullmatch(after_words[0]):
        marks.add("separate")
    if after_words and _SINGLE_ONE.fullmatch(after_words[0]) and not re.match(r"one|1", after_words[0]):
        marks.add("one")
    arabic_the = bool(re.match(r"[وبلف]{0,2}ال", noun))
    prep = lead[-1] if lead else ""
    more = "more" in marks

    def says(kind: str, number: int = 0) -> _Mention:
        head = " ".join(lead[-8:] + (["no"] if det == "" and prep == "no" else []))
        if kind in (EACH, ONE) and _NEGATED.search(head):
            kind, number = (ONE if kind == EACH else EACH), 0
        return _Mention(kind, number, more, start)

    if noun in ("word", "وورد") and not (prep and _ASIDE.fullmatch(prep)) and not n:
        return _Mention(None, at=start)
    used = _there(lead, after, opened=opened)
    everyone = bool(re.fullmatch(_EVERYONE, prep))
    if n and n <= MOST:
        there = det == "the" or arabic_the or (not opened and "there" in marks) or prep in _EVERY - _ALL_WORDS or bool(lead) and lead[-1] in _THE
        if there or used or not many and _OF_THEIRS.match(after) and noun.startswith(("doc", "tab", "slide", "sheet")):
            return _Mention(None, n, at=start)
        if everyone and not (_CREATED[opened].search(" ".join(lead)) or _WANTED.search(" ".join(lead))):
            return _Mention(None, n, at=start, weak=True)  # "save all six documents": the ones made before, or in this request
        return says(EACH, n)
    if many:
        folder = noun in ("documents", "documentos", "documenten", "مستندات", "المستندات", "بالمستندات", "docs") and "separate" not in marks and (
            det == "the" and bool(re.match(r"(?:my|mis|mes|mijn)", before[-1] if before else "")) or not det and prep in (
                "in", "into", "to", "en", "a", "dans", "naar", "op", "في") or re.match(r" (?:folder|carpeta|map)\b", after) is not None)
        if folder:
            return _Mention(None, at=start)
        if "separate" not in marks and (det == "the" or arabic_the):
            return _Mention(None, at=start, weak=not used and not opened)  # "each of these documents", "attach the documents"
        if "separate" not in marks and (used or everyone):
            return _Mention(None, at=start, weak=not used)
        return says(EACH) if "one" not in marks else _Mention(None, at=start)
    if det == "each":  # "a summary for each document", "read each document": there already; "each in a document" is not this
        return _Mention(None, at=start) if used or before[-used_words:][:1] == ["لكل"] else says(EACH)
    if used and (det == "the" or arabic_the or _ATTACHED.match(after)):  # "attach the document of each article"
        return _Mention(None, at=start)
    near, _, far = _last(" ".join(lead)).partition(":")
    close = near and int(far) <= 3
    if _FOR_ALL.match(after):
        return says(ONE)
    held = _HOLDS.match(after)
    if held and not (_FOR_EACH.match(after)):
        rest = held["rest"]
        if re.search(rf"(?<!\w)(?:{_ITEM})", rest):
            return _Mention(EACH if "separate" in marks else ONE if "one" in marks else OPEN, at=start)
        if _ALL.search(rest) or re.search(rf"(?<!\w){_SUMMARIES}(?!\w)", rest) or re.match(rf"(?: the| los| las| les| de)? {NUMBER}\b", rest):
            return says(ONE)
    if _FOR_EACH.match(after):
        return says(EACH)
    if "separate" in marks:
        return says(ONE if near in ("all", "six") and close else EACH)
    if "one" in marks:
        # "each summary in one document" can be meant both ways; "a summary for each of them, in one document" can not
        direct = near == "each" and int(far) <= 2 and not re.search(
            rf"(?:for|of|para|de|pour|van|voor|ل) (?:{_ITEM})(?: \w+){{0,2}}$", " ".join(lead))
        return _Mention(OPEN, at=start) if direct else says(ONE)
    if det == "the" or arabic_the or more:
        return _Mention(None, more=more, at=start)
    if _ABOUT.match(after) and not close:
        return _Mention(OPEN, at=start)
    if near == "each":
        return _each_near(" ".join(lead), before + after_words, after, says)
    if near in ("all", "six") and close:
        return says(ONE)
    return _Mention(OPEN, at=start)


def _each_near(lead: str, around: list[str], after: str, says: Any) -> _Mention:
    """"Each" stands before "a document", and nothing says outright whether each gets its own: what is said of that document."""
    since = [m.end() for m in _ITEM_EACH.finditer(lead)][-1]
    if _one_name(lead[since:] + " , " + after):
        return says(ONE)
    new = any(_NEW.fullmatch(w) for w in around[-6:])
    phrase = _OF_EACH.search(lead)
    if phrase is not None and new and not phrase["cut"]:
        return says(ONE)  # "a short summary of each in a new document"
    done = _LEFT_AS_ONE.search(after)
    if phrase is not None and (new or done and not _NEXT_THING.search(after[:done.start()])) or new and re.search(
            rf"(?<!\w)(?:{_SUMMARISE}) (?:{_ITEM})(?: (?!(?:and|then|y|et)(?!\w)){_NO_MAKER}\w+){{0,6}}$", lead):
        return says(OPEN)  # it can be meant both ways
    return replace(says(EACH), loose=True)


def _nouns(words: str, one: str, many: str) -> list[tuple[int, int, bool]]:
    pattern = re.compile(rf"(?<!\w)(?:(?P<many>{many})|(?P<one>{one}))(?!\w)")
    return [(m.start(), m.end(), m["many"] is not None) for m in pattern.finditer(words)]


def _read(words: str, one: str, many: str, opened: bool = False) -> tuple[Spread, list[_Mention]]:
    """``opened``: these are made by opening them (tabs): "open five tabs" asks for five."""
    found: list[_Mention] = []
    floor = 0
    for start, end, plural in _nouns(words, one, many):
        found.append(_mention(words, start, end, plural, floor, words[start:end], opened))
        floor = end
    kind, n, also, at, loose = OPEN, 0, False, 0, True
    for m in found:
        if m.kind in (None, OPEN):
            continue
        if m.kind == EACH:
            also = also or kind == ONE
            kind, n, loose = EACH, m.n or n, loose and m.loose
        elif kind == EACH and not _CORRECTS.search(words[at:m.at]) and (m.more or m.at - at > 0 and re.search(
                r"(?<!\w)(?:and|also|then|plus|y|tambien|luego|et|aussi|puis|en|ook|daarna|و\w*|كمان|ثم)(?!\w)", words[at:m.at])):
            also = True
        else:
            kind, n, loose = ONE, 0, True
        at = m.at
    also = also or kind == EACH and any(m.more for m in found)
    loose = loose and kind == EACH
    if kind == OPEN and any(m.weak for m in found):  # "summarize each ..., and save the documents": several are to be made
        if _ITEM_EACH.search(words):
            kind = EACH
        elif re.search(rf"(?<!\w){_STORIES}(?!\w)", words):  # "summarize the six articles and save all six documents"
            n = max(m.n for m in found if m.weak)
            kind = EACH if n else OPEN
    return Spread(kind, n, also and kind == EACH, loose), found


def _document_nouns(words: str) -> tuple[str, str]:
    """"File" means a Word document only where Word is spoken of, and no other kind of file."""
    if re.search(r"(?<!\w)(?:word|[وبلف]?(?:ال)?وورد)(?!\w)", words) and not re.search(
            r"(?<!\w)(?:excel|pdfs?|zip|powerpoint|text|csv|images?|photos?|اكسل)(?!\w)", words):
        return f"{_DOC_ONE}|{_FILE_ONE}", f"{_DOC_MANY}|{_FILE_MANY}"
    return _DOC_ONE, _DOC_MANY


# What Voxling writes behind a request for its worker (``hand_over.job_text``): what was said before, and what is done already.
_NOTES = re.compile(r"\((?:Said before it, oldest first|Voxling's voice heard this|Done for it already)\b.*?(?:\)(?=\s*(?:$|\(|\+ ))|$)", re.S | re.I)


# The answer to a question of Voxling's, behind a typed request (``controller``): "(You asked: "…" The user answered: "…")".
_ANSWERED = re.compile(r'\(You asked: "(?P<asked>[^()]*)" The user answered: "(?P<answer>[^()]*)"\)\s*$', re.I)
_FILLERS = frozenset("yes no please just only in into for of with the them it all together everything put make a file files thanks "
                     "si solo en para de con las los el la todo todas todos oui non juste seulement dans pour avec les le tout tous toutes "
                     "ja nee alleen maar voor van met de het ze alles allemaal graag نعم لا بس فقط في من".split())
_JUST_ONE = frozenset("un una uno une een eentje".split())  # "one" as an answer, "a" anywhere else


def one_or_each(answer: Any) -> str:
    """A few words that answer "one document with all of them, or one for each?" without naming a document: EACH, ONE or ""."""
    text = fold(answer)
    words = _ITEM_EACH.sub(" each ", text).replace(",", " ").split()
    if not words or len(words) > 8 or any(not (w in _FILLERS or w == "each" or w in _JUST_ONE or _n(w) >= 2 or _SEPARATE.fullmatch(w)
                                               or _SINGLE_ONE.fullmatch(w) or _ALL.fullmatch(w)) for w in words):
        return OPEN  # it says something else too
    if any(w == "each" or _SEPARATE.fullmatch(w) for w in words):
        return EACH
    if any(_SINGLE_ONE.fullmatch(w) or w in _JUST_ONE for w in words):
        return ONE
    return EACH if any(_n(w) >= 2 for w in words) and not _ALL.search(text) else OPEN


def _answered(m: re.Match[str]) -> str:
    """Asked "one document, or one for each?", the answer alone counts, and a bare "one" or "separate" gets the noun it was asked about."""
    asked = fold(m["asked"])
    if not (re.search(rf"(?<!\w)(?:{_DOC_ONE}|{_DOC_MANY})(?!\w)", asked) and any(map(_SINGLE_ONE.fullmatch, asked.split())) and (
            _ITEM_EACH.search(asked) or any(_SEPARATE.fullmatch(w) or _n(w) >= 2 for w in asked.split()))):
        return m[0]
    kind = one_or_each(m["answer"]) or (ONE if _ALL.fullmatch(fold(m["answer"])) else OPEN)  # "all together"
    return {EACH: ". A separate Word document for each", ONE: ". All of them in one Word document"}.get(kind, f'. {m["answer"]}')


def _words(text: Any) -> str:
    text = _ANSWERED.sub(_answered, str(text or ""))
    text = _NOTES.sub(" ", re.sub(r"https?://\S+", " ", str(text or ""))).replace("één", "1").replace("Eén", "1")
    return fold(text)


def spread(text: Any) -> Spread:
    """One Word document for each item, one for all of them, or left open."""
    words = _words(text)
    return _read(words, *_document_nouns(words))[0]


# --------------------------------------------------------------------------- how many of each

_MAKE = (r"(?:make|create|write|draft|prepare|compose|build|generate|add|start|want|need|haz|crea|escribe|redacta|prepara|fais|cree|redige|ecris|"
         r"prepare|maak|schrijf|stel|اعمل|سوي|اكتب|جهز|انشي|اصنع)")
# "with three sheets", "a presentation with five slides", "a five-slide deck"
_PARTS = r"(?:with|of|has|having|containing|con|de|avec|met|van|من|فيه|فيها|مع|ب)"
_DECK = r"(?:presentation|deck|powerpoint|slide ?show|presentacion|diaporama|presentatie|عرض|برزنتيشن|بوربوينت)"
_BOOK = r"(?:excel|workbook|spreadsheet|libro|classeur|werkmap|اكسل|مصنف)"


def _made_of(words: str, whole: str, one: str, many: str) -> int:
    """How many parts a new thing is to have: "a presentation with five slides", "a five-slide deck"."""
    for pattern in (rf"(?<!\w){whole}(?: \w+){{0,5}}? {_PARTS} (?P<n>{NUMBER}) (?:\w+ )?(?:{many})(?!\w)",
                    rf"(?<!\w)(?:a|an) (?:\w+ )?(?P<n>{NUMBER}) (?:{one}) (?:\w+ ){{0,2}}?{whole}(?!\w)",
                    rf"(?<!\w){_MAKE}(?: me)? (?P<n>{NUMBER}) (?:\w+ )?(?:{many})(?!\w)(?!.{{0,30}}(?<!\w)(?:this|that|the|open) {whole})"):
        m = re.search(pattern, words)
        if m and re.search(rf"(?<!\w){_MAKE}(?!\w)", words) and not re.search(
                rf"(?<!\w)(?:this|that|the|open|current) {whole}", words):
            before = words[:m.start()].split()
            if not _there(before[: len(before) - _before(before)[3]], words[m.end():]):  # "attach a presentation with five slides"
                return _n(m["n"])
    return 0


def _items(words: str) -> int:
    """How many things a request is about, when it does not call them articles or stories: "for each of these three people"."""
    unit = (rf"(?:{_TIME}|pages?|words?|paragraphs?|sentences?|lines?|points?|bullets?|percent|dollars?|euros?|pm|am|o clock|paginas?|palabras|parrafos?|"
            r"mots|phrases|woorden|alinea s|zinnen|صفح\w*|كلم\w*|فقر\w*|اسطر)")
    after = re.search(rf"(?:{_ITEM.replace('{1,3}?', '{0,1}?')}) ?(?:(?:of|de|des|van|من) )?(?:(?:the|these|those|my|our|los|las|mis|les|mes|de|mijn) )?"
                      rf"(?:top |main |first |اهم )?(?P<n>{NUMBER}) (?!{unit}\b)\w+", words)
    if after:
        return _n(after["n"])
    found = {_n(m["n"]) for m in re.finditer(rf"(?<!\w)(?<!at )(?<!las )(?P<n>{NUMBER}) (?!{unit}\b)(?!,)\w+", words)}
    found = {n for n in found if 2 <= n <= MOST}
    return found.pop() if len(found) == 1 else 0


def items_asked(text: Any) -> dict[str, int]:
    """How many documents, tabs, summaries and so on a request asks for: "open those six news, each in its own tab, summarise
    each, a Word document each" -> 6 of each. Only counts of two or more (one is no list)."""
    words = _words(text)
    found: dict[str, int] = {}

    def put(kind: str, n: int) -> None:
        if 2 <= n <= MOST:
            found[kind] = max(found.get(kind, 0), n)

    for kind, noun in (("summaries", _SUMMARIES), ("stories", _STORIES)):
        for m in re.finditer(rf"(?<!\w)(?P<n>{NUMBER}) (?:[^\W\d]+ ){{0,3}}?{noun}(?!\w)", words):
            put(kind, _n(m["n"]))
    docs, mentions = _read(words, *_document_nouns(words))
    tabs, tab_mentions = _read(words, _TAB_ONE, _TAB_MANY, opened=True)
    each_tab = tabs.kind == EACH or bool(re.search(rf"(?<!\w)(?:{_TAB_MANY})(?!\w)", words)) and tabs.kind != ONE
    n = max([*found.values(), *(m.n for m in mentions if m.kind is None)], default=0)
    if tabs.kind != ONE:  # "the top six in tabs", "five pages in new tabs"; not "the six open tabs"
        there = {m.at for m in tab_mentions if m.kind is None}
        for m in re.finditer(rf"(?<!\w)(?P<n>{NUMBER}) (?:[^\W\d]+ ){{0,3}}?(?P<noun>{_TAB_MANY})(?!\w)", words):
            if m.start("noun") not in there:
                put("tabs", _n(m["n"]))
        n = n or found.get("tabs", 0)
    if tabs.n:
        put("tabs", tabs.n)
        n = n or tabs.n
    elif each_tab and n and (tabs.kind == EACH or re.search(r"(?<!\w)(?:new|nuevas?|nouveaux|nieuwe|جديده) (?:tabs|pestanas|onglets|tabbladen)", words)):
        put("tabs", n)
    if docs.kind == EACH:
        put("documents", docs.n or n or _items(words))
        n = n or found.get("documents", 0)
    if n and re.search(rf"(?<!\w)(?:{_SUMMARISE})(?!\w)", words) and (_ITEM_EACH.search(words) or _SEPARATE.search(words)):
        put("summaries", n)
    if mentions and not docs and "stories" not in found and all(m.kind is None for m in mentions):
        found.pop("summaries", None)  # of documents that are there: no pages to read for them
    put("slides", _made_of(words, _DECK, _SLIDE_ONE, _SLIDE_MANY))
    put("sheets", _made_of(words, _BOOK, _SHEET_ONE, _SHEET_MANY))
    put("emails", _emails(words))
    return {k: v for k, v in found.items() if k != "stories" or len(found) == 1}


def _emails(words: str) -> int:
    """New emails to write: "three emails", "an email to each of these three people"; never the ones to read or answer."""
    explicit = re.search(rf"(?<!\w)(?!(?:add|start)\b){_MAKE}(?: me)? (?:up )?(?P<n>{NUMBER}) (?:\w+ ){{0,2}}?(?:{_MAIL_MANY})(?!\w)", words)
    if explicit:
        return _n(explicit["n"])
    each = re.search(rf"(?<!\w)(?:an?|un|une|una|een|one) (?:\w+ )?(?:{_MAIL_ONE}) (?:(?:to|for|a|para|pour|naar|aan|voor) )?(?:{_ITEM})", words)
    return _items(words) if each else 0


# --------------------------------------------------------------------------- said to the model


_SAID = {"documents": lambda w: "|".join(_document_nouns(w)) + f"|{_FILE_ONE}|{_FILE_MANY}", "tabs": lambda w: f"{_TAB_ONE}|{_TAB_MANY}",
         "slides": lambda w: f"{_SLIDE_ONE}|{_SLIDE_MANY}|{_DECK}", "sheets": lambda w: f"{_SHEET_ONE}|{_SHEET_MANY}|{_BOOK}",
         "emails": lambda w: f"{_MAIL_ONE}|{_MAIL_MANY}"}


def speaks_of(kind: str, text: Any) -> bool:
    """Is ``text`` (a job's own) about this kind of thing at all? A job for the tabs alone owes nobody a document."""
    words = _words(text)
    return kind not in _SAID or bool(re.search(rf"(?<!\w)(?:{_SAID[kind](words)})(?!\w)", words))


_NOUNS = {"documents": (_DOC_ONE, _DOC_MANY), "tabs": (_TAB_ONE, _TAB_MANY), "slides": (_SLIDE_ONE, _SLIDE_MANY),
          "sheets": (_SHEET_ONE, _SHEET_MANY), "emails": (_MAIL_ONE, _MAIL_MANY)}


def only_uses(kind: str, text: Any) -> bool:
    """Does ``text`` speak of things of this kind, and only of ones that are there already ("attach them", "those documents")?"""
    if kind not in _NOUNS:
        return False
    words = _words(text)
    how, found = _read(words, *_NOUNS[kind], opened=kind == "tabs")
    if not found and kind == "documents":  # "attach those files"
        how, found = _read(words, _FILE_ONE, _FILE_MANY)
    return bool(found) and not how and all(m.kind is None for m in found)


def from_job(request: Any, job: Any) -> tuple[dict[str, int], Spread]:
    """What the text of a job counts, for a request whose own words count nothing ("yes, do that"). The live model writes that text, so it
    can't ask for things of a kind the user spoke of as there already (23 Dec 2026: "those documents" became six to make)."""
    asked = {k: n for k, n in items_asked(job).items() if not only_uses(k, request)}
    return asked, Spread() if only_uses("documents", request) else spread(job)


def summarised(text: Any) -> bool:
    """Does the request ask for summaries (and not for translations, copies or anything else of its own)?"""
    return bool(re.search(rf"(?<!\w)(?:{_SUMMARISE})(?!\w)", _words(text)))


def names_several(title: Any, n: int) -> bool:
    """A title for ``n`` things together: "Top news", "Six summaries", "ملخص اهم الاخبار"."""
    words = _words(title)
    return bool(re.search(rf"(?<!\w)(?:{_SUMMARIES}|{_STORIES})(?!\w)", words)) or any(
        _n(m[0]) == n for m in re.finditer(rf"(?<!\w){NUMBER}(?!\w)", words))


def told(asked: dict[str, int], how: Spread, text: Any = "") -> str:
    """The count in plain words, for the model that is about to do the work ("" when the request counts nothing)."""
    words = _words(text)
    item = "article" if re.search(rf"(?<!\w){_STORIES}(?!\w)", words) else "item"
    parts: list[str] = []
    n = asked.get("documents", 0)
    if n:
        line = f"{n} Word documents, one for each {item}"
        parts.append(line + (", and one more that holds all of them" if how.also_one else ", not one document with all of them"))
    elif how.kind == ONE:
        parts.append(f"ONE Word document that holds everything, not one for each {item}")
    if asked.get("tabs"):
        parts.append(f"{asked['tabs']} tabs")
    if asked.get("emails"):
        parts.append(f"{asked['emails']} emails, each its own draft, not one to everybody")
    if asked.get("sheets"):
        parts.append(f"{asked['sheets']} sheets")
    if asked.get("slides"):
        parts.append(f"{asked['slides']} slides")
    if not parts:
        return ""
    by = ""
    if n and item == "article":
        by = (f" web.articles_to_docs with count {n} does all of it in one call (tabs, reading, summaries, documents); for texts you have "
              "already: office.word_many once, with all of them.")
    elif n:
        by = f" office.word_many makes all {n} in one call."
    return f"Counted from the user's own words: {'; '.join(parts)}.{by} The job is finished only when that many are there."
