"""Never "done" after a step that failed, is not confirmed, or is still running.

On 20 Dec 2026 (23:11) an install ended with exit code 1 and its skill result said it failed, and the model told
the user it was done. ``LiveSession`` watches the model's own words like the language-drift catch
(``keep_language``): right after an acting step that failed, could not be confirmed, or still runs, a sentence that
claims success ("done", "installed", "finished", in English, Arabic, Spanish, French and Dutch) gets one correction
at once: "[Voxling] That step failed: tell the user exactly what happened." A sentence that also says it did not
work ("it is not installed", "the install failed"), or speaks of later ("I'll tell you when it's done"), claims
nothing.

A step that made fewer things than the request asked for (21 Dec 2026: six Word documents asked, one made; the
runner's count check, ``count_short``) is not done either: "done" then gets "6 asked, 1 made: say so".

While a request waits for the user's choice (``OFFER``; 22 Dec 2026), the same watch keeps an offer a question: a
sentence that says Voxling starts, or takes one by itself ("I suggest ...; I'll open its top stories"), is cut off.

Clicks and keys that went through are not done either (``UNSEEN``; 22 Dec 2026: "I've added the expense" after a click
that changed nothing). For one plain step the window must show that something changed. After several steps, or one the user
is asked about, the words "it's done" wait until a look at the screen has confirmed them (``LiveSession._look_at_claim``).

Only text helpers live here; the session keeps the state.
"""
from __future__ import annotations

import re
import unicodedata

FAILED, UNVERIFIED, RUNNING, UNCONFIRMED, SHORT = "failed", "unverified", "running", "unconfirmed", "short"
PARTIAL = "partial"  # a job made some of it, and what is missing is known (``JobOutcome.outcome`` incomplete)
OFFER = "offer"  # the user is to choose first: nothing may start
UNSEEN = "unseen"  # clicks and keys were sent, and nobody has looked yet at what came of them

# Success words, as whole words (a few are short phrases), in the five interface languages.
_SUCCESS = re.compile(
    r"\b(?:done|installed|finished|completed?|succeeded|successfully|all set|it worked|(?:is|it's) ready|"
    r"ready to (?:use|go)|up and running|"
    r"listo|lista|hecho|instalad[oa]|terminad[oa]|completad[oa]|ya est[aá]|funcion[oó]|"
    r"fait|termin[ée]e?|install[ée]e?|fini|finie|pr[eê]te?|r[ée]ussi|c'est bon|"
    r"klaar|gedaan|ge[iï]nstalleerd|voltooid|gelukt|het werkt|"
    # 22 Dec 2026: "I have scheduled it" was said before the request check (P(yes) 0.017) and passed this list.
    # A step done in the past tense counts as a claim too: made, saved, sent, scheduled...
    r"(?:i'?ve|i have|it'?s been|has been|have been|was|were|are|is|it'?s|they'?re)\s+(?:\w+\s+)?"
    r"(?:scheduled|created|saved|sent|made|added|moved|written|drafted|booked|set up|updated|changed|renamed|"
    r"deleted|attached|summari[sz]ed|opened|put|placed|filled|submitted|replaced|rewritten|extended|lengthened|"
    r"expanded|exported|copied|zipped|sorted|uploaded|posted)|"
    r"programad[oa]s?|guardad[oa]s?|enviad[oa]s?|cread[oa]s?|"
    r"programm[ée]e?s?|enregistr[ée]e?s?|envoy[ée]e?s?|cr[ée][ée]e?s?|"
    r"gepland|opgeslagen|verzonden|verstuurd|aangemaakt)\b", re.I)
_SUCCESS_AR = re.compile(r"(?:^|\s)(?:تم|خلصت|خلص|خلصنا|انتهى|انتهيت|اكتمل|جاهز|جاهزه|نجح|نجحت|اتثبت|اتنزل|ثبتته|ثبتها|"
                         r"حفظت|حفظته|حفظتها|انشات|انشاته|انشاتها|ارسلت|ارسلته|ارسلتها|جدولت|جدولته|جدولتها|"
                         r"عملت|عملته|عملتها|سويت|سويته|سويتها|اضفت|نقلت|كتبت)"
                         r"(?=\s|$|[.,!؟،])")
# Words that make a sentence say it did not work, or speak of later or of a condition: then it claims nothing.
_NOT_A_CLAIM = re.compile(
    r"\b(?:not|no|never|n't|nothing|failed|fail|fails|error|errors|couldn|unable|problem|isn|wasn|didn|hasn|"
    r"haven|won|will|'ll|going to|let me|about to|once|when|if|after|until|still|yet|waiting|try|trying|"
    r"falló|fallo|fall[oó]|error|todav[ií]a|a[uú]n|cuando|voy a|vamos a|va a|si|"
    r"pas|jamais|échou[ée]|échec|erreur|encore|quand|dès|vais|va|si|"
    r"niet|geen|mislukt|fout|nog|zodra|wanneer|als|ga|gaat|zal)\b", re.I)
_NOT_A_CLAIM_AR = re.compile(r"(?:^|\s)(?:لم|لا|ما|مش|مو|ليس|فشل|فشلت|خطأ|غلط|مشكله|مشكلة|بعد|لسه|لسا|عندما|لما|لو|اذا|"
                             r"سوف|حاول|بحاول)(?=\s|$|[.,!؟،])")
_SENTENCES = re.compile(r"(?<=[.!?\u061f;:])\s+|\n+")


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text or "")).replace("\u2019", "'")
    for a in "أإآ":
        text = text.replace(a, "ا")
    return re.sub(r"[\u064b-\u0652\u0640]", "", text)  # harakat and tatweel


def claims_done(text: str) -> bool:
    """Does one sentence of ``text`` tell the user it worked ("Grok Build is installed", "تم التثبيت")?"""
    for sentence in _SENTENCES.split(_plain(text)):
        sentence = sentence.strip()
        if not sentence or sentence.endswith(("?", "\u061f", "¿")) or sentence.startswith("¿"):
            continue  # "Is it installed?" asks
        latin = bool(_SUCCESS.search(sentence)) and not _NOT_A_CLAIM.search(sentence)
        arabic = bool(_SUCCESS_AR.search(sentence)) and not _NOT_A_CLAIM_AR.search(sentence)
        if latin or arabic:
            return True
    return False


# "I've opened it, but I couldn't verify it": the words such a doubt has. They only decide whether the decision model is
# asked about it (``LiveSession._judge_with``), so a word too many costs nothing but the question.
_DOUBT = re.compile(
    r"\b(?:couldn't|could not|can't|can ?not|unable|not able|wasn't able|haven't|not sure|unsure|unverified|unconfirmed|"
    r"not (?:been )?(?:verified|confirmed|checked)|"
    r"no (?:lo |la |se |he |me )*(?:pud[eo]|puedo|podido|logr\w+|consegu\w+)|sin (?:verificar|confirmar|comprobar)|"
    r"no (?:est[oáa]y?|es) (?:\w+ )?(?:segur\w+|confirmad\w+|verificad\w+)|"
    r"pas (?:pu|réussi|parvenue?|sûre?|certaine?|confirm\w+|vérifi\w+|en mesure)|(?:peux|puis) pas|impossible|sans pouvoir|"
    r"(?:kon|kan|kunnen|gelukt)\b.{0,40}\bniet|niet (?:zeker|bevestigd|gecontroleerd|geverifieerd|kunnen))\b", re.I)
_DOUBT_AR = re.compile(r"(?:^|\s)و?(?:لم|ما|مش|مو|لا|لن|غير|ماقدرت|مقدرتش|معرفتش|ماعرفت|تعذر)(?=\s|$)")


def may_doubt(text: str) -> bool:
    """Could ``text`` say that Voxling was not able to see that it worked?"""
    plain = _plain(text)
    return bool(_DOUBT.search(plain) or _DOUBT_AR.search(plain))


# Words that make "it is made" mean all of it. Told what is missing, the model may say what was made: "I've saved five
# summaries" is true, "all six are saved" is not.
_ALL = re.compile(r"\b(?:all|every|everything|both|each|done|finished|completed?|all set|ready|successfully|"
                  r"tod[oa]s?|list[oa]|terminad[oa]s?|completad[oa]s?|cada|"
                  r"tou[st]|toutes?|termin[ée]e?s?|fini(?:e|s|es)?|pr[eê]te?s?|chaque|"
                  r"alles?|allemaal|klaar|voltooid|elk[e]?)\b", re.I)
_ALL_AR = re.compile(r"(?:^|\s)و?(?:كل|كله|كلها|كلهم|جميع|جميعها|الكل|كامل|كامله|خلصت|خلص|انتهيت|انتهى|اكتمل|جاهز|جاهزه|جاهزين)(?=\s|$|[.,!؟،])")
_PART = re.compile(r"\b(?:but|except|only|missing|all but|out of|of the (?:two|three|four|five|six|seven|eight|nine|ten|\d+)|"
                   r"left out|still need|pero|menos|falta\w*|s[oó]lo|excepto|salvo|mais|sauf|manqu\w*|seulement|"
                   r"maar|behalve|ontbre\w*|alleen|slechts)\b", re.I)
_PART_AR = re.compile(r"(?:^|\s)و?(?:لكن|بس|الا|ناقص\w*|باقي\w*|فقط|ما عدا)(?=\s|$|[.,!؟،])")


_NUMBER_WORDS = {w: n for n, words in {
    2: "two dos deux twee اثنين اتنين", 3: "three tres trois drie ثلاثه تلاته ثلاث تلات", 4: "four cuatro quatre vier اربعه اربع",
    5: "five cinco cinq vijf خمسه خمس", 6: "six seis zes سته ست", 7: "seven siete sept zeven سبعه سبع",
    8: "eight ocho huit acht ثمانيه تمانيه ثمان", 9: "nine nueve neuf negen تسعه تسع", 10: "ten diez dix tien عشره عشر"}.items()
    for w in words.split()}


def _numbers(text: str) -> set[int]:
    words = re.findall(r"\w+", _plain(text).casefold().replace("ة", "ه"))
    return {int(w) if w.isdigit() else _NUMBER_WORDS[w] for w in words if (w.isdigit() and len(w) < 4) or w in _NUMBER_WORDS}


def claims_all(text: str, what: str = "", *, ended: bool = False) -> bool:
    """Does ``text`` tell the user that all of it is done, though ``what`` is missing ("1 of the 6 documents")?

    Only sentences that have ended are judged ("I've saved five of them, but ..." is still being said), and what was
    made may be told: "I've saved five summaries" passes, "all six are saved" and "I've saved six summaries" do not.
    ``ended``: the turn is over; now a plain "they are saved" that never said a part is missing counts as well."""
    plain = _plain(text)
    total = max(_numbers(" ".join(re.findall(r"of the \w+|\w+ [^.;]{0,40}? asked", what))), default=0)
    told = False
    for sentence in _SENTENCES.split(plain):
        sentence = sentence.strip()
        if not sentence or not (ended or sentence[-1] in ".!;:\u061f?") or not claims_done(sentence):
            continue
        if _PART.search(sentence) or _PART_AR.search(sentence):
            continue
        numbers = _numbers(sentence)
        if _ALL.search(sentence) or _ALL_AR.search(sentence) or (total and total in numbers):
            return True
        told = told or not numbers
    return ended and told and not (_PART.search(plain) or _PART_AR.search(plain))


# "I'll open its top six stories", "Let me start with BBC News", "opening Reuters now": the work, announced.
_START = (r"open(?:ing)?|start(?:ing)?|get(?:ting)? (?:the|its|those|them|you|started)|go(?:ing)? (?:with|ahead|to)|"
          r"us(?:e|ing)|tak(?:e|ing)|pull(?:ing)? up|bring(?:ing)? up|summari[sz](?:e|ing)|creat(?:e|ing)|mak(?:e|ing)|"
          r"sav(?:e|ing)|begin(?:ning)?|pick(?:ing)?|choos(?:e|ing)|gather(?:ing)?|fetch(?:ing)?|load(?:ing)?|head(?:ing)? to")
_ANNOUNCES = re.compile(
    rf"\b(?:i'll|i will|i am|i'm|i'm going to|i am going to|let me|let's|we'll)\s+(?:now |just |then |go ahead and |also |right away |"
    rf"going to )*(?:{_START})\b|"
    r"\b(?:voy a|vamos a|d[ée]jame|perm[ií]teme)\s+(?:abrir|empezar|usar|tomar|resumir|crear|hacer|guardar|elegir|ir a)\b|"
    r"\b(?:abrir[ée]|empezar[ée]|usar[ée]|tomar[ée]|resumir[ée]|abro|empiezo|estoy abriendo)\b|"
    r"\b(?:je vais|on va|laisse[- ]moi)\s+(?:ouvrir|commencer|utiliser|prendre|r[ée]sumer|cr[ée]er|faire|enregistrer|choisir)\b|"
    r"\bj'(?:ouvre|ouvrirai|utilise)\b|\bje (?:commence|prends|choisis|prendrai|commencerai)\b|"
    r"\b(?:ik ga|ik zal|laat me)\s+(?:\w+\s+){0,6}?(?:openen|beginnen|gebruiken|nemen|samenvatten|maken|opslaan|kiezen)\b|"
    r"\bik (?:open|begin|gebruik|neem|kies|start)\b", re.I)
_ANNOUNCES_AR = re.compile(r"(?:^|\s)و?(?:س(?:افتح|ابدا|استخدم|اخذ|الخص|اعمل|اقوم)|(?:رح|راح|سوف)\s+(?:افتح|ابدا|ابدي|استخدم|اخذ|"
                           r"الخص|اعمل|نفتح)|(?:ه|ح)(?:افتح|ابدا|ابتدي|استخدم|اخد|الخص|اعمل)|(?:خليني|دعني)\s+(?:افتح|ابدا|"
                           r"الخص|اعمل)|بفتح|ببدا|عم\s+(?:افتح|بفتح))(?=\s|$|[.,!؟،])")
# ... unless it waits for them: "once you choose, I'll open it", "tell me which one and I'll start".
_WAITS = re.compile(r"\b(?:once|when|as soon as|after|if|whichever|which|prefer|tell me|let me know|you (?:choose|pick|want|like)|your (?:choice|pick)|"
                    r"suggest(?:ions?)?|options?|cuando|una vez|en cuanto|si|dime|prefier\w*|elij\w*|elig\w*|quand|d[èe]s que|une fois|dis-moi|"
                    r"dites|pr[ée]f[èe]r\w*|choisi\w*|zodra|wanneer|als|laat (?:me|het) weten|zeg|kies(?:t)?|voorkeur|liever)\b", re.I)
_WAITS_AR = re.compile(r"(?:^|\s)و?(?:لما|عندما|بعد|اذا|لو|بس|حالما|اللي|اي|ايهما|تختار\w*|اختار\w*|تفضل\w*|تحب|قل|احكيلي|خبرني|اقتراحات|خيارات)(?=\s|$|[.,!؟،])")
_ASKS = re.compile(r"[?\u061f]|\b(?:let me know|tell me|which (?:one|would|do)|your (?:choice|pick)|d[ií]me|cu[aá]l|"
                   r"dis-moi|dites-moi|lequel|laquelle|laat (?:me|het) weten|zeg (?:me|het)|welke)\b", re.I)
_ASKS_AR = re.compile(r"(?:^|\s)و?(?:شو|ايش|اي|ايهما|انهي|وش|تفضل\w*|تحب\w*|قل لي|احكيلي|خبرني)(?=\s|$|[.,!؟،])")
_SEVERAL = re.compile(r",|\b(?:or|two|three|either|o|u|ou|soit|deux|trois|dos|tres|of|twee|drie|and|y|et|en)\b", re.I)
_SEVERAL_AR = re.compile(r"،|(?:^|\s)(?:او|ولا|و\w+)(?=\s|$|[.,!؟،])")
_CLAUSES = re.compile(r"(?<=[.!?\u061f;:])\s+|\n+")
ANNOUNCED_WORDS = 4  # this many words after "I'll open": enough to know it does not wait for the user


def announces(text: str, *, ended: bool = False) -> bool:
    """Does Voxling say it starts, or takes one by itself, while the user is to choose?"""
    for sentence in _CLAUSES.split(_plain(text)):
        sentence = sentence.strip()
        found = _ANNOUNCES.search(sentence) or _ANNOUNCES_AR.search(sentence)
        if not found or _WAITS.search(sentence) or _WAITS_AR.search(sentence):
            continue
        over = ended or sentence[-1:] in ".!?\u061f;:"
        if over or len(sentence[found.end():].split()) >= ANNOUNCED_WORDS:
            return not sentence.endswith(("?", "\u061f"))  # "Shall I ...", "I'll use Reuters, okay?" asks
    return False


def offers(text: str) -> bool:
    """Does a whole turn offer more than one option and ask which?"""
    plain = _plain(text)
    return bool(_ASKS.search(plain) or _ASKS_AR.search(plain)) and bool(_SEVERAL.search(plain) or _SEVERAL_AR.search(plain))


_NOTES = {
    FAILED: ("[Voxling] That step failed, so it is not done: {what} You just told the user it worked. Correct it now "
             "in a few words: tell the user exactly what happened, and never say it is done."),
    UNVERIFIED: ("[Voxling] That step wasn't confirmed: {what} You just told the user it worked. Correct it now in "
                 "a few words: tell the user exactly what happened and that it is not confirmed."),
    # The request's latest evidence: a check of the screen answered "no" or was unsure (the screen check after an
    # unconfirmed "done", or the model's own check). 20 Dec 2026, 23:19: five Chrome tabs, two unsure checks, and
    # the model said it had finished successfully.
    UNCONFIRMED: ("[Voxling] That wasn't confirmed: tell the user exactly what you did and what you couldn't "
                  "confirm. {what} Never say it finished or worked."),
    SHORT: ("[Voxling] Not all of it is done: {what} You just told the user it was all done. Correct it now in a "
            "few words: say how many were made and how many are missing, then make the missing ones or say why "
            "they could not be made."),
    PARTIAL: ("[Voxling] Not all of it is done. {what} You just told the user it was. Correct it now in a few words: say "
              "exactly what is missing, and doubt nothing that was made."),
    OFFER: ("[Voxling] Nothing has started: the user asked to choose first. Offer two or three options now, a few "
            "words on each, and end with one short question: which one do they want? {what} Never pick one yourself, and "
            "never say you'll open or start anything before they answer."),
    RUNNING: ("[Voxling] That step is still running, so it is not done yet: {what} Correct it now in a few words: "
              "it is still working, and its result comes as a note when it finishes."),
}


def correction(state: str, what: str) -> str:
    """The note sent when the model claims success after a step in ``state``."""
    what = " ".join(str(what or "").split())
    if len(what) > 220:
        what = what[:219] + "…"
    if what and what[-1] not in ".!?":
        what += "."
    if state == OFFER:
        return " ".join(_NOTES[OFFER].format(what=what).split())
    return _NOTES.get(state, _NOTES[FAILED]).format(what=what or "(no details).")
