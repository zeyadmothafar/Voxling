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

Only text helpers live here; the session keeps the state.
"""
from __future__ import annotations

import re
import unicodedata

FAILED, UNVERIFIED, RUNNING, UNCONFIRMED, SHORT = "failed", "unverified", "running", "unconfirmed", "short"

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
    r"programad[oa]|guardad[oa]|enviad[oa]|cread[oa]|"
    r"programm[ée]e?|enregistr[ée]e?|envoy[ée]e?|cr[ée][ée]e?|"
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
    return _NOTES.get(state, _NOTES[FAILED]).format(what=what or "(no details).")
