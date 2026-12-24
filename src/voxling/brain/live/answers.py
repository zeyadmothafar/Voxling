"""What the user's words mean while Voxling waits for a yes.

A line is a yes only when nothing that matters is left once the yes itself, the step's own verb ("send it") and
polite words are taken out of it. "Yes, but change the subject first", "ok one second" and "send it to Bob instead"
leave something over: nothing runs on them, and the model is told what the user said (``CHANGED``). Any no in the
line is a no. Everything else is not an answer, and the question stays open.

The words of the five interface languages stand together, written as people write them; case, accents, Arabic vowel
marks and letter variants are folded away on both sides (``_words``).
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

YES, NO, CHANGED = "yes", "no", "changed"
MAX_WORDS = 12  # a longer line is a sentence about something, never a plain yes

_FOLD = str.maketrans("أإآٱىة", "اااايه")


def _words(text: str) -> list[str]:
    """The words of a line: lower case, no accents or Arabic marks, one form per Arabic letter, "yesss" as "yes"."""
    text = unicodedata.normalize("NFKC", text or "").lower().replace("\u2019", "'")
    text = re.sub("[\u0300-\u036f]", "", unicodedata.normalize("NFD", text))  # Latin accents only
    text = unicodedata.normalize("NFC", text).translate(_FOLD)
    text = re.sub("[\u064b-\u0652\u0640]", "", text)  # vowel marks and the stretch letter
    text = re.sub(r"([^\W\d_])\1{2,}", r"\1", text)
    out = []
    for word in re.split(r"[^\w']+", text):
        word = word.strip("'")
        if word.startswith("l'") and len(word) > 2:  # French: "l'envoyer" is "envoyer" with its object
            word = word[2:]
        if word:
            out.append(word)
    return out


def _set(*texts: str) -> frozenset[str]:
    """Single words, separated by spaces."""
    return frozenset(w for text in texts for w in _words(text))


def _phrases(*texts: str) -> tuple[tuple[str, ...], ...]:
    """Phrases, separated by commas; longest first."""
    found = {tuple(_words(p)) for text in texts for p in text.split(",")} - {()}
    return tuple(sorted(found, key=len, reverse=True))


# --------------------------------------------------------------------------- yes

_YES = _set(
    "yes yeah yep yup yea ya ok okay okey k sure confirm confirmed approve approved allow allowed accept accepted "
    "agree agreed proceed alright absolutely definitely certainly yalla",
    "sí claro vale adelante hazlo hágalo dale venga confirmo confirmar confirmado acepto aceptar apruebo permitir "
    "permite correcto okey listo",
    "oui ouais ouaip d'accord entendu volontiers absolument carrément autorise autoriser j'autorise confirmer "
    "confirme j'accepte j'approuve",
    "ja jawel jazeker prima graag oké akkoord natuurlijk tuurlijk uiteraard bevestig toestaan zeker klopt",
    "نعم ايوه ايوا ايواه اه اي اجل تمام اكيد بالتاكيد طبعا موافق موافقه اوافق ماشي طيب يلا يالله كمل كملي اتفضل "
    "اتفضلي تفضل تفضلي نفذ نفذي اوك اوكي اوكيه حاضر زين واخا اسمح السماح سماح واصل استمر ياريت صح مظبوط بالطبع قشطه اشطه تم",
)
_YES_PHRASES = _phrases(
    "go ahead, go ahead and, let's go ahead, i would like that, i'd like that, i want you to, i approve, i confirm, i agree, i allow it, go for it, of course, please do, sounds good, looks good, that's fine, that is fine, "
    "it's fine, all right, all good, let's go, let's do it, do it, do that, do this, that's right, that's correct, "
    "that's it, i do, i said yes, you can, you may, you can go ahead, by all means, you have my permission, "
    "i give you permission, permission granted, keep going, carry on, go on, continue, that works, works for me",
    "por supuesto, claro que sí, ya puedes, de acuerdo, está bien, eso es, desde luego, puedes hacerlo, sí puedes, tienes mi permiso, "
    "te doy permiso, sí que sí, continúa, continúe, sigue, siga",
    "vas y, allez y, c'est bon, c'est ok, fais le, faites le, fais ça, bien sûr, ça marche, tu peux, vous pouvez, "
    "tu peux y aller, vous pouvez y aller, tout à fait, je confirme, c'est ça, tu as ma permission, vous avez ma permission, "
    "je te donne la permission, continue, continuez, c'est parti, ça va, ça me va, je veux bien, "
    "c'est d'accord, allons y",
    "ga je gang, ga uw gang, doe maar, doe het maar, doe het, doe dat maar, ga maar, ga door, ga maar door, is goed, "
    "dat is goed, het is goed, dat mag, het mag, je mag, dat klopt, laat maar komen, je hebt mijn toestemming, doorgaan, ga verder, dat is prima, "
    "is prima, dat is oké, doe dat, dat wil ik",
    "يا ريت, توكل على الله, على بركة الله, اعمل كده, اعمله, اعملها, اعمليها, اعمليه, سويها, سويه, ساويها, ساويه, "
    "امشي فيها, ما عندي مانع, معنديش مانع, معك الاذن, عندك الاذن, معك اذني, عندك اذني, مسموح لك, مسموح",
)
# Say nothing of their own beside a yes. They hold a "no" word, so they go before a no is looked for.
_NEUTRAL = _phrases(
    "no problem, no problem at all, no worries, no objection, why not, don't worry",
    "no hay problema, sin problema, ningún problema, no pasa nada, por qué no",
    "pas de problème, pas de souci, aucun problème, aucun souci, pourquoi pas",
    "geen probleem, geen bezwaar, waarom niet",
    "مفيش مشكله, مافيش مشكله, ما في مشكله, مافي مشكله, مش مشكله, لا مشكله, مفيش مانع, مافيش مانع, ما في مانع, "
    "مافي مانع, لا مانع, لا باس, ليش لا, ليه لا",
)
_FILLER = _set(
    "please thanks thank pls oh ah um uh uhm er mm hmm hm well so now then just very really perfect great good nice "
    "cool fine exactly totally right all everything go voxling hey sir ma'am",
    "gracias pues bueno bien muy ya ahora perfecto genial exacto estupendo todo todos todas señor señora puede puedes",
    "merci stp svp maintenant bon parfait super alors donc exactement voilà très bien tout tous toutes allez",
    "alsjeblieft alstublieft asjeblieft hoor nu meteen direct dankje dankjewel bedankt goed top perfect mooi helemaal alles allemaal",
    "رجاء الرجاء شكرا الان دلوقتي دلوقت هلق هلا الحين هسه دابا حالا فورا ممتاز حلو كويس كويسه كده هيك هكذا يا باشا "
    "جدا بالظبط بالضبط الكل كله كلها كلهم عادي والله حبيبي حبيبتي فوكسلينج متاكد متاكده تقدر تقدري "
    "فيك فيكي يمكنك",
)
_FILLER_PHRASES = _phrases(
    "thank you, thank you very much, right away, right now, at once, for me, i'm sure, i am sure, sounds great, "
    "looks great, that's good, that's great, that's perfect, it's good, it's ok, it's okay, that's ok, that's okay, "
    "it is, i am, my friend, all of them, that one, this one, i want it, i want that, "
    "that's what i want",
    "por favor, ahora mismo, muchas gracias, estoy seguro, estoy segura, todo bien, muy bien",
    "s'il te plaît, s'il vous plaît, tout de suite, je suis sûr, je suis sûre, c'est parfait, très bien, merci beaucoup, pour moi",
    "dank je, dank je wel, dank u, dank u wel, ik weet het zeker, heel goed",
    "من فضلك, من فضلكم, لو سمحت, لو سمحتي, ان شاء الله, انشالله, باذن الله, على طول, يعطيك العافيه, الله يعطيك العافيه, الله يخليك, يلا بينا, "
    "انا متاكد, انا متاكده, انا موافق, انا موافقه, قم",
)

# --------------------------------------------------------------------------- the step's own verb


def _arabic(*stems: str) -> str:
    """An imperative with the endings it takes: ابعت, ابعته, ابعتها, ابعتهم, ابعتي, ابعتيه, ابعتهولي..."""
    ends = ("", "ه", "ها", "هم", "ي", "يه", "يها", "يهم", "وه", "وها", "وهم", "و", "لي", "هولي", "هالي", "يلي",
            "له", "لها", "لهم", "لو", "هوله", "هولها", "هالها")
    return " ".join(stem + end for stem in stems for end in ends)


def _spanish(*stems: str) -> str:
    """An imperative or infinitive with its object: envía, envíalo, envíalos..."""
    return " ".join(stem + end for stem in stems for end in ("", "lo", "la", "los", "las", "le", "melo", "mela", "selo", "sela"))


_VERBS = {
    "send": _set(
        "send post publish share reply forward submit email mail upload",
        _spanish("envia", "enviar", "envie", "manda", "mandar", "mande", "publica", "publicar", "comparte", "compartir",
                 "responde", "responder", "reenvia"),
        "envoie envoyez envoyer publie publiez publier partage partagez partager réponds répondez transfère",
        "stuur versturen verstuur sturen verzend verzenden plaats plaatsen deel delen beantwoord post",
        _arabic("ابعت", "ابعث", "ارسل", "بارسال", "رسل", "انشر", "شارك", "دز", "طرش", "صيفط", "رد", "تبعت", "ترسل"),
    ),
    "run": _set(
        "run open start launch install execute paste type print play connect restart close quit update",
        _spanish("ejecuta", "ejecutar", "ejecute", "abre", "abrir", "abra", "inicia", "iniciar", "instala", "instalar",
                 "instale", "pega", "pegar", "pegue", "imprime", "imprimir", "cierra", "cerrar", "conecta", "conectar"),
        "exécute exécutez exécuter lance lancez lancer ouvre ouvrez ouvrir installe installez installer colle collez "
        "coller imprime imprimer ferme fermez fermer connecte démarre démarrer",
        "open openen start starten installeer installeren plak plakken voer uitvoeren print printen sluit sluiten "
        "verbind draai",
        _arabic("شغل", "تشغل", "افتح", "تفتح", "ثبت", "نزل", "الصق", "اطبع", "سكر", "اقفل", "وصل"),
    ),
    "save": _set(
        "save create add make write replace overwrite book schedule move copy rename download export insert",
        _spanish("guarda", "guardar", "guarde", "crea", "crear", "cree", "agrega", "agregar", "agregue", "anade",
                 "anadir", "reemplaza", "reemplazar", "sobrescribe", "copia", "mueve", "descarga", "programa"),
        "enregistre enregistrez enregistrer sauvegarde sauvegarder crée créez créer ajoute ajoutez ajouter remplace "
        "remplacez remplacer écrase copie déplace télécharge",
        "bewaar bewaren opslaan maak maken voeg toevoegen vervang vervangen overschrijf kopieer verplaats plan download",
        _arabic("احفظ", "تحفظ", "سيف", "اعمل", "ضيف", "اضف", "انشئ", "استبدل", "انسخ", "انقل", "حمل", "سجل"),
    ),
    "delete": _set(
        "delete remove erase clear uninstall discard trash",
        _spanish("borra", "borrar", "borre", "elimina", "eliminar", "elimine", "quita", "quitar", "desinstala"),
        "supprime supprimez supprimer efface effacez effacer enlève enlever désinstalle",
        "verwijder verwijderen wis wissen",
        _arabic("امسح", "تمسح", "احذف", "تحذف", "شيل", "ازل"),
    ),
    "use": _set(
        "use", _spanish("usa", "usar", "use", "utiliza", "utilizar"), "utilise utilisez utiliser", "gebruik gebruiken",
        _arabic("استخدم", "استعمل"),
    ),
    "pay": _set(
        "pay buy order purchase",
        _spanish("paga", "pagar", "pague", "compra", "comprar", "compre", "pide", "pedir"),
        "paie paye payez payer achète achetez acheter commande commander",
        "betaal betalen koop kopen bestel bestellen",
        _arabic("ادفع", "اشتر", "اشتري", "اطلب"),
    ),
}
_FAMILY = {verb: family for family, verbs in _VERBS.items() for verb in verbs}
_VERB_PHRASES = {tuple(_words(p)): f for p, f in (
    ("sla het op", "save"), ("sla op", "save"), ("sla het maar op", "save"), ("voeg het toe", "save"),
    ("voer het uit", "run"), ("voer het maar uit", "run"), ("voer uit", "run"), ("puedes enviarlo", "send"))}
# What each verb stands for in Voxling's own (English) question.
_ASKED = {
    "send": re.compile(r"\b(?:send|sent|e-?mail|mail|messag|post|publish|shar|repl|forward|submit|invit|upload)", re.I),
    "run": re.compile(r"\b(?:run|open|start|launch|install|command|execut|past|print|play|connect|restart|clos|quit|"
                      r"updat|sign)", re.I),
    "save": re.compile(r"\b(?:sav|creat|add|mak|writ|replac|overwrit|book|schedul|mov|copy|copi|renam|download|export|"
                       r"insert|event|draft|calendar)", re.I),
    "delete": re.compile(r"\b(?:delet|remov|recycl|trash|eras|clear|uninstall|discard)", re.I),
    "use": re.compile(r"\b(?:use|mouse|keyboard)\b", re.I),
    "pay": re.compile(r"\b(?:pay|buy|order|purchas|checkout|subscri|transfer|credit)", re.I),
}
_OBJECTS = _set("it that this them these those", "le la les lui leur ça cela", "het dat deze dit die ze hem", "lo esto eso",
                "ده دي هذا هذي هاي هاد هذه له لها لهم الارسال بالارسال")
_SOFT = _set("maar even gewoon", "over")  # Dutch: "stuur het maar"; alone, "maar" is "but" and "even" is "a moment"
_WITH_VERB = _set("خلاص ممكن")  # "خلاص ابعته" is "fine, send it"; "طيب خلاص" may be "never mind"
_NOUNS = _set(
    "the a an my email mail message file files document event invitation invite meeting draft reply picture photo "
    "command app program page mouse keyboard",
    "el la los un una mi correo mensaje archivo archivos documento evento invitación reunión borrador respuesta ratón teclado",
    "le la les un une mon ma l'e-mail e mail courriel message fichier fichiers document événement invitation réunion "
    "brouillon réponse ma souris clavier",
    "de het een mijn mail bericht bestand bestanden document afspraak uitnodiging vergadering concept antwoord muis toetsenbord",
    "الايميل ايميل البريد الرساله رساله الملف الملفات المستند الموعد الاجتماع الدعوه المسوده الرد الماوس الفاره الكيبورد",
)
_GLUE = _set("to for from with in on at of the a an and", "a al el la los de del en para con y", "à au aux du des le les "
             "pour avec dans sur et", "naar aan voor met van de het een op en", "الى على في من مع عند")

# --------------------------------------------------------------------------- no, wait, change

_NO = _set(
    "no nope nah don't dont stop cancel wait not never didn't didnt won't wont can't cant shouldn't abort decline "
    "declined deny denied refuse reject",
    "nunca jamás cancela cancelar cancélalo cancele detente rechazo rechazar",
    "non pas jamais annule annulez annuler arrête arrêtez refuse refuser",
    "nee niet nooit annuleer annuleren weiger",
    "لا لاء لأ استنى استني الغي الغاء الغيه الغيها مش بلاش وقف وقفي وقفه توقف اوقف ارفض رافض رافضه ليس مو مب موب "
    "كنسل كنسله كنسلها",
)
_NO_PHRASES = _phrases("do not, hold on, not yet", "todavía no, pas encore", "ما بدي, ما ابي, ما ابغى, ما اريد")
_NO_ARABIC = re.compile(r"(?:ما)?مت\w{2,}ش|مات\w{2,}ش|ماب\w{2,}ش")  # Egyptian "don't ...": متبعتهاش, ماتعملش
# A line with none of the yes words that still says "not like this" or "not now": the question must not stay open
# for the next yes, which would answer something else.
_HOLD = _set(
    "but instead later first wait except unless until only if when before after rather tomorrow tonight",
    "pero primero luego después espera espere espérate salvo excepto solo cuando antes mañana mejor",
    "mais attends attendez plutôt sauf seulement quand avant après demain",
    "wacht wachten later eerst liever tenzij alleen als wanneer voordat morgen straks",
    "بس لكن استنا انتظر انتظري اصبر اصبري لحظه ثانيه دقيقه شويه شوي بعدين الاول بكره لو اذا قبل الا",
)
_ALONE = _phrases(
    "one second, one sec, a second, a sec, just a second, just a sec, one moment, a moment, just a moment, one minute, "
    "a minute, just a minute, hang on, give me a second, give me a moment, let me check, let me see, let me read it, "
    "let me think, later, change, instead",
    "un momento, un segundo, un minuto, momento, espera, espere, espérate, luego, después, más tarde, cambia, cambie, "
    "cámbialo, cámbiala, cambiar, corrige, modifica, en vez, en lugar",
    "un instant, un moment, une seconde, une minute, attends, attendez, plus tard, change, changez, corrige, modifie, "
    "modifiez, plutôt, au lieu",
    "een moment, een momentje, momentje, een seconde, een minuutje, wacht, wachten, straks, verander, wijzig, "
    "corrigeer, pas het aan, liever, in plaats, later",
    "لحظه, لحظه وحده, ثانيه, ثانيه واحده, دقيقه, شويه, شوي شوي, انتظر, انتظري, اصبر, اصبري, بعدين, غير, غيري, غيره, "
    "غيرها, عدل, عدلي, عدله, عدلها, بدل, بدله, بدلها, صحح, صلح",
)

_GOING_ON = _set("so um uh uhm er hmm mm", "donc", "dus")  # "okay, so": the rest of the sentence is still to come

# "Can you change the subject first?" is a question only in form.
_PLEAS = _phrases("can you, could you, would you, will you", "puedes, podrías, puede, podría",
                  "peux tu, tu peux, pourrais tu, pouvez vous, vous pouvez", "kun je, kunt u, zou je, wil je",
                  "ممكن, تقدر, تقدري, فيك, فيكي, بتقدر, ينفع")
_QUESTION_WORDS = _set("what why how which who whom whose when where هل ماذا ليه ليش ازاي كيف")
_ASKING_VERBS = _set("are is am was were do does did can could will would shall should may might have has est")
_ASKED_ABOUT = _set("you u it that this we i he she they there ce")


def _asks(words: list[str]) -> bool:
    """The line opens like a question: a question word, or "are you", "is it", "can you", "est-ce"."""
    first = words[0]
    if first in _QUESTION_WORDS:
        return True
    if len(words) < 2 or first not in _ASKING_VERBS:
        return False
    if first in ("do", "does", "did"):
        return words[1] in ("you", "u", "we", "i", "he", "she", "they")  # "do it" tells, "do you" asks
    return words[1] in _ASKED_ABOUT


def _without(words: list[str], phrases: tuple[tuple[str, ...], ...]) -> list[str]:
    """``words`` without any of ``phrases``."""
    out, i = [], 0
    while i < len(words):
        hit = next((p for p in phrases if tuple(words[i:i + len(p)]) == p), None)
        if hit is None:
            out.append(words[i])
        i += len(hit) if hit else 1
    return out


def _holds(words: list[str], phrases: tuple[tuple[str, ...], ...]) -> bool:
    return len(_without(words, phrases)) < len(words)


def _families(question: str) -> set[str]:
    return {family for family, words in _ASKED.items() if words.search(question)}


def _after_yes(words: list[str], question: str, fresh: bool) -> tuple[bool, bool, list[str]]:
    """(a yes was said, a verb of the step was said, the words left over)."""
    asked = _families(question)
    said_yes = said_verb = False
    acting = False  # the last word was a verb of the step: its object may follow
    agreed = False  # the last word was a yes: "allow it", "je mag het versturen"
    left: list[str] = []
    i = 0
    while i < len(words):
        hit = next((p for p in _YES_PHRASES if tuple(words[i:i + len(p)]) == p), None)
        if hit:
            said_yes, agreed, acting, i = True, True, hit[0] in ("doe", "ga"), i + len(hit)
            continue
        hit = next((p for p in _FILLER_PHRASES if tuple(words[i:i + len(p)]) == p), None)
        if hit:
            acting, agreed, i = False, False, i + len(hit)
            continue
        hit = next((p for p in _VERB_PHRASES if tuple(words[i:i + len(p)]) == p), None)
        word, family = words[i], _FAMILY.get(words[i], "")
        if hit:
            family = _VERB_PHRASES[hit]
        if word in _YES and not hit:
            said_yes, agreed, acting = True, True, False
        elif family:
            if asked and family not in asked:
                left.append(word)  # "delete it" is no answer to "Send this email?"
            else:
                said_verb = acting = True
        elif agreed and word in _OBJECTS:
            pass
        elif acting and (word in _OBJECTS or word in _SOFT or (fresh and word in _NOUNS)):
            pass
        elif word in _FILLER:
            acting = agreed = False
        else:
            left.append(word)
        i += len(hit) if hit else 1
    if said_verb:
        left = [w for w in left if w not in _WITH_VERB]
    return said_yes, said_verb, left


def _in_question(left: list[str], question: str) -> bool:
    """Everything left over is the question's own words: "yes, send it to Sam" to "Send an email to Sam"."""
    asked = set(_words(question))
    return bool(question) and left[-1] not in _GLUE and all(
        w in _GLUE or (w in asked and w not in _HOLD) for w in left)


def _on_its_own(words: list[str], question: str) -> bool:
    """The step's verb with no yes beside it: "send it" always, "delete it" or "save the file" when that is the
    step Voxling asked about."""
    family = next((_FAMILY.get(w) for w in words if w in _FAMILY), "")
    if family in _families(question):
        return True
    fused = len(words) == 1 and family == "send" and not words[0].isascii()  # ابعته
    pronoun = len(words) > 1 and words[1] in _OBJECTS and words[0] in ("send", "run", "install", "paste")
    return pronoun or fused


def _asked_back(words: list[str]) -> str | None:
    """A line in the form of a question: a change when it asks for one, else no answer."""
    asks_for_it = words[0] in _YES or _holds(words, _PLEAS)
    return CHANGED if asks_for_it and (_holds(words, _ALONE) or any(w in _HOLD for w in words)) else None


def answer_kind(text: str, question: str = "", *, fresh: bool = True) -> str | None:
    """``YES``, ``NO``, ``CHANGED`` (a yes with something else in it, a wait or a change), or None: no answer.

    ``question``: what Voxling asked, in its own words. ``fresh``: the line was spoken after the question went up.
    When that isn't known, a line that repeats what the step does ("okay, send the email") may be the request itself
    written out late, so it is no plain yes."""
    raw = (text or "").strip()
    words = _words(raw)
    if not words:
        return None
    if raw.endswith(("?", "؟", "¿")) or raw.startswith("¿"):
        return _asked_back(words)  # "Are you sure?" asks; it doesn't answer
    neutral = _holds(words, _NEUTRAL)
    words = _without(words, _NEUTRAL)
    if not words:
        return None  # "no problem" alone says neither
    if not neutral and _asks(words):
        return _asked_back(words)  # "Are you sure" asks too, even without its question mark
    long = len(words) > MAX_WORDS
    if words[0] in _NO or (not long and (any(w in _NO or _NO_ARABIC.fullmatch(w) for w in words)
                                         or _holds(words, _NO_PHRASES))):
        return NO
    said_yes, said_verb, left = _after_yes(words, question, fresh)
    if long:
        return CHANGED if said_yes and words[0] in _YES else None
    plain = not left or (fresh and _in_question(left, question))
    if plain and (said_yes or (said_verb and _on_its_own(words, question))):
        return None if words[-1] in _GOING_ON else YES
    if not said_yes and not left:
        return None
    if said_yes or _holds(words, _ALONE) or (said_verb and any(w in _HOLD for w in left)):
        return CHANGED
    if said_verb and any(_FAMILY.get(w) in _families(question) for w in words):
        return CHANGED  # "send it to Bob" to "Send an email to Sam"
    return None


def spoken_answer(text: str) -> str | None:
    """``"yes"`` when a line is plainly a yes, ``"no"`` when it says no, else None ("yes, but..." included)."""
    kind = answer_kind(text)
    return kind if kind in (YES, NO) else None


# --------------------------------------------------------------------------- a yes to a guest card

_BEFORE_ARABIC = ("وال", "بال", "لل", "ال", "و", "ف", "ب", "ل", "ك")  # written onto the word after them: "وعمر" is "and Omar"
_no_names: frozenset[str] | None = None


def _not_a_name() -> frozenset[str]:
    """The words of a yes itself, folded as names are: a guest is never named by "yes", "sure" or "send"."""
    global _no_names
    if _no_names is None:
        from voxling.core import people as P

        own = [*_YES, *_GLUE, *_NOUNS, *_OBJECTS, *_FILLER, *_FAMILY, *(w for p in (*_YES_PHRASES, *_FILLER_PHRASES) for w in p)]
        _no_names = frozenset(w for word in own for w in P.words(word))
    return _no_names


def _said_names(text: str) -> list[str]:
    """The words of a line that could be someone's name, with an Arabic word also without what is written onto it."""
    from voxling.core import people as P

    out: list[str] = []
    for word in P.words(text):
        if word in _not_a_name():
            continue
        out.append(word)
        if any("\u0600" <= c <= "\u06ff" for c in word):
            out += [word[len(p):] for p in _BEFORE_ARABIC if word.startswith(p) and len(word) - len(p) >= 2]
    return out


def _marks(guest: dict) -> list[str]:
    """The words a guest on the card may be called by: their name as it was said and as it is written, and the part of
    their address before the @."""
    from voxling.core import people as P

    texts = [str(guest.get("name") or "")]
    said, address = str(guest.get("said") or ""), str(guest.get("address") or "")
    if "@" not in said and guest.get("source") != "given":  # a name; an address that was said in words is no name
        texts.append(said)
    texts.append(re.sub(r"[._+\-]+", " ", address.partition("@")[0]))
    return [w for text in texts for w in P.words(text) if len(w) >= 2 and not w.isdigit() and w not in _not_a_name()]


def fewer_guests(text: str, card: Any) -> bool:
    """A line that names some of the guests of a guest card (``core.guest_card``) and not every one of them: "yes, just
    Sara" to a card that lists Sara and Omar.

    24 Dec 2026, review: words after a yes that stand in the question count as a plain yes ("yes, send it to Sam" to
    "Send an email to Sam"), and a guest card's question holds every guest's name. So "yes, Sara" was a yes to all of
    them, and Omar got an invitation the user had just left out. A guest counts as named by a word that is theirs
    alone on this card, as a transcript may write it (``people.may_be``); a line that names every guest so stays a
    yes, and so does one that names nobody ("yes, invite them")."""
    from voxling.core import people as P

    guests = [g for g in (card.get("guests") if isinstance(card, dict) else None) or () if isinstance(g, dict)]
    said = _said_names(text) if guests else []
    if not said:
        return False
    marks = [_marks(g) for g in guests]

    def named(by: list[str]) -> bool:
        return any(P.may_be(word, mark) for word in said for mark in by)

    if not any(named(by) for by in marks):
        return False
    for i, by in enumerate(marks):
        others = [mark for j, other in enumerate(marks) if j != i for mark in other]
        if not named([mark for mark in by if not any(P.may_be(mark, o) for o in others)]):
            return True  # this guest was not named, or only by a word that is also another guest's
    return False


def answer_to_card(text: str, question: str, card: Any, *, fresh: bool = True) -> str | None:
    """``answer_kind`` for a question that carries a guest card: a yes to fewer guests than the card lists is a change,
    so nothing is saved and the user's words go to the model. ``card`` None: an ordinary question."""
    kind = answer_kind(text, question, fresh=fresh)
    return CHANGED if kind == YES and card is not None and fewer_guests(text, card) else kind
