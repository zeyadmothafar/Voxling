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


# --------------------------------------------------------------------------- "yes, always"

# Said beside a yes, these ask for a standing permission (``core.standing``): "yes, always", "always allow this",
# "sí, siempre", "oui, toujours autoriser", "ja, altijd", "نعم دائما". Alone they say nothing: "Always." is no answer.
_ALWAYS = _phrases(
    "always, always allow, allow always",
    "siempre, permitir siempre, permite siempre",
    "toujours autoriser, autoriser toujours, autorise toujours",
    "altijd, altijd toestaan",
    "دائما, دايما, دوما, ودائما, ودايما, علي الدوام, اسمح دائما, اسمح دايما",
)
# ... the ones of them that carry the yes themselves ("always allow").
_ALWAYS_HAS_YES = _phrases(
    "always allow, allow always", "permitir siempre, permite siempre",
    "toujours autoriser, autoriser toujours, autorise toujours", "altijd toestaan", "اسمح دائما, اسمح دايما",
)
# These say it too, beside a yes: "yes, every time", "ok, from now on". The ones with a no in them ("don't ask me
# again", ``_NO_MORE``) are listed so that Voxling's own voice saying them is noticed (``has_always``). A line with
# one of them is never read as "yes, always", in any language: it is what the plain rules say (in English a no).
_ALWAYS_WITH_YES = _phrases(
    "every time, each time, from now on, for good, don't ask again, don't ask me again, dont ask again, "
    "dont ask me again, do not ask again, do not ask me again, stop asking, stop asking me, no need to ask, "
    "without asking, without asking me, never ask again, never ask me again",
    "cada vez, de ahora en adelante, a partir de ahora, en adelante, no me preguntes más, no me preguntes otra vez, "
    "no preguntes más, no vuelvas a preguntar, no me vuelvas a preguntar, sin preguntar, sin preguntarme",
    "à chaque fois, chaque fois, désormais, dorénavant, à partir de maintenant, à l'avenir, ne me demande plus, "
    "ne demande plus, ne me redemande pas, ne me redemande plus, sans demander, sans me demander",
    "elke keer, iedere keer, voortaan, vanaf nu, van nu af aan, vraag het niet meer, vraag niet meer, "
    "vraag het niet opnieuw, vraag het me niet meer, niet meer vragen, zonder te vragen",
    "كل مره, في كل مره, من الان فصاعدا, من الان, من هنا ورايح, من دلوقتي, لا تسالني مره اخري, لا تسالني مره ثانيه, "
    "لا تسالني تاني, لا تسال مره اخري, لا تسالني, متسالنيش تاني, ما تسالنيش تاني, متسالنيش, بدون سوال, من غير ما تسال, "
    "ولا تسالني مره اخري, ولا تسالني مره ثانيه, ولا تسالني تاني, ولا تسالني, ومتسالنيش تاني, ومتسالنيش, وما تسالنيش تاني, "
    "من غير ما تسالني, بدون ما تسالني, بلا ما تسالني",
)
_NOT = _set("don't dont not stop no never", "no", "ne", "niet", "لا ولا متسالنيش ومتسالنيش تسالنيش")
_NO_MORE = frozenset(p for p in _ALWAYS_WITH_YES if any(w in _NOT for w in p))  # "don't ask me again", "ne me demande plus"
# Words that may say it and may not: French "toujours" is also "still" ("oui, toujours": yes, still). In doubt the
# line is a yes for this once at most, never the wish for a standing permission.
_ALWAYS_UNSURE = _phrases("toujours")
# "As always", "comme toujours": the way it was before, not from now on.
_AS = _set("as like", "como", "comme", "zoals als", "كما زي مثل كالعاده")
# "I always do", "you always ask": somebody's habit, told. Not a wish for from now on.
_SUBJECT = _set("i we you they he she", "je j tu il elle on nous vous", "yo el ella nosotros", "ik jij wij hij zij u",
                "انا احنا انت انتي نحن")
# What the permission is for, said beside it: "always allow this", "siempre para esto". It adds nothing.
_ALWAYS_FOR = _phrases(
    "for this, for that, for these, for those, for things like this, for this kind of thing",
    "para esto, para eso, para estas cosas",
    "pour ça, pour cela, pour ceci, pour ce genre de choses",
    "hiervoor, daarvoor, voor dit, voor dat, voor dit soort dingen",
    "لهذا, لهذه, بهذا, بهذه, بذلك, لده, لدي, في هذا, لهذا النوع",
)
# A yes in the forms that go with "always" and are not in the table of plain yeses.
_ALWAYS_YES = _phrases(
    "allow it, allow this, allow that",
    "permítelo, permítela, permítalo, permítelo todo",
    "autorise le, autorise la, autorise ça, autorise cela",
    "sta toe, sta het toe, sta dit toe, sta dat toe, laat het toe, laat dit toe",
    "اسمح به, اسمح بها, اسمح بهذا, اسمحي, اسمحي به",
)
_AND = _set("and", "y e", "et", "en", "و")  # "yes and always": the word that joins them goes with the marker
# "Always confirm" asks to be asked every time: beside "always", these words are never the yes.
_CONFIRM = _set("confirm confirms confirmed confirming confirmation ask asks asking check", "confirmar confirma confirmo "
                "confirme confirmes confirmado pregunta preguntar preguntame", "confirmer confirme confirmez demande demander "
                "demandez", "bevestig bevestigen bevestigt bevestiging vraag vragen", "اكد تاكيد اكدلي اسال اسالني اسالي تسالني")


def _says_always(words: list[str]) -> tuple[bool, bool, bool, bool, list[str], bool]:
    """(a marker was said, one that needs a yes of its own was said, a marker that carries its yes was said ("always
    allow"), it is in doubt what one of them means ("as always", "toujours"), the words without them, one of them
    was "don't ask me again")."""
    alone = needs_yes = with_yes = unsure = no_more = False
    out: list[str] = []
    i = 0
    while i < len(words):
        strong = next((p for p in _ALWAYS if tuple(words[i:i + len(p)]) == p), None)
        weak = None if strong else next((p for p in _ALWAYS_WITH_YES if tuple(words[i:i + len(p)]) == p), None)
        doubt = None if strong or weak else next((p for p in _ALWAYS_UNSURE if tuple(words[i:i + len(p)]) == p), None)
        hit = strong or weak or doubt
        if hit is None:
            out.append(words[i])
            i += 1
            continue
        alone, needs_yes = alone or strong is not None, needs_yes or weak is not None
        with_yes = with_yes or strong in _ALWAYS_HAS_YES
        no_more = no_more or weak in _NO_MORE
        unsure = unsure or doubt is not None
        if out and out[-1] in _AS:
            out.pop()
            unsure = True  # "yes, as always"
        elif out and out[-1] in _SUBJECT:
            unsure = True  # "sure, I always do"
        elif out and out[-1] in _AND:
            out.pop()
        i += len(hit)
    return alone, needs_yes, with_yes, unsure, out, no_more


def has_always(text: Any) -> bool:
    """The line holds words that ask for a standing permission (whoever said it)."""
    alone, needs_yes, _with_yes, unsure, _rest, _no_more = _says_always(_words(str(text or "")))
    return alone or needs_yes or unsure


def always_answer(text: str, question: str = "", *, fresh: bool = True, offered: bool = False) -> tuple[str | None, bool]:
    """(what the line answers; it also says "always").

    ``offered`` False (every question that asks every time: sending, deleting, a command, a step on the screen): the
    answer is ``answer_kind``'s and nothing else, whatever the line says about always. "Ok, don't ask me again" is the
    no it always was, "Always confirm" the change it always was, and "Always." alone no answer. The second value only
    says that a line which is a plain yes anyway also holds such words (the user hears once that this kind asks every
    time).

    ``offered`` True (the question may be allowed for good, ``core.standing``): a line that is a no by the plain
    rules stays a no. Else the markers are taken out, and the line says "yes, always" only when what is left is a yes
    on its own, with nothing of the question's words in it: "yes, always", "always allow this", "ok, from now on".
    A marker alone ("always.") is never enough, "confirm" beside it is never the yes ("always confirm" asks to be
    asked), and where it is in doubt what was meant ("yes, as always", "oui, toujours", "sure, I always do") the line
    is a yes for this once at most."""
    raw = (text or "").strip()
    plain = answer_kind(raw, question, fresh=fresh)
    words = _words(raw)
    if not words or len(words) > MAX_WORDS or raw.endswith(("?", "؟", "¿")) or raw.startswith("¿"):
        return plain, False
    alone, needs_yes, with_yes, unsure, rest, no_more = _says_always(words)
    if not (alone or needs_yes or unsure):
        return plain, False
    if not offered:
        return plain, plain == YES
    if plain == NO or no_more or any(w in _CONFIRM for w in rest):
        return plain, False  # ("ok, don't ask me again", "d'accord, ne me demande plus": the plain rules, in every language)
    rest = _without(rest, _ALWAYS_FOR)
    said_yes = with_yes or _holds(rest, _ALWAYS_YES)
    rest = _without(rest, _ALWAYS_YES)
    yes_too, verb, left = _after_yes(rest, "", False) if rest else (False, False, [])
    if said_yes:
        left = [w for w in left if w not in _FILLER and w not in _OBJECTS]  # "always allow this"
    if (said_yes or yes_too) and not verb and not left:
        return YES, not unsure
    if rest and answer_kind(" ".join(rest), question, fresh=fresh) == YES:
        return YES, False  # "yes, always make them": a yes to the question, and no clear wish for more
    return plain, False


# --------------------------------------------------------------------------- an answer to a guest card


def answer_to_card(text: Any, question: str, card: Any, *, fresh: bool = True) -> str | None:
    """What a line means to a question that carries a guest card (``core.guest_card``). ``card`` None: an ordinary
    question, judged by ``answer_kind``.

    Since the fourth review (25 Dec 2026) nothing said approves a guest card (``card_answer.SPOKEN_YES``): only its Yes
    button invites. So leaving a card up is always safe, and since the fifth review the newest line is judged by
    ``card_answer.reply``: a plain no is ``NO``; a line that asks for a change (a guest, an address, a day or a time, a
    word of change or of limit) is ``CHANGED``, and the card is taken away; a yes, or a line with a yes in it and no
    change, is ``YES`` (the card stays, and the user hears once to press Yes on it); a question where the card is is
    ``card_answer.WHERE`` (it stays, and they hear where it is); anything else is None, and the card stays.

    Where a spoken yes may approve (the switch on), the older rule holds. A yes to a card invites every guest on it, so
    nothing is worked out from the words of the line: it is a yes only when the whole line is a line of one table
    (``card_answer``), and never when a word of it may be a guest's name. A plain no is ``NO``; polite words alone are
    None and leave the card up; any other line is ``CHANGED``, and the card is taken away. ``text`` may be several
    lines said one after another (``tools`` holds a yes for a moment).

    Three reviews on 24 Dec 2026. First a yes that named one guest invited all of them. Then names were weighed in
    the line, and "Just Sara." left the question open for the next "yes". Then names decided nothing, but the yes was
    still found by taking the step's verb and its object out of the line: "Sí, invítala." ("yes, invite her") left
    nothing over, and invited both. The grammar that ordinary questions are judged with is not used for a card."""
    if not isinstance(card, dict):
        return answer_kind(str(text or ""), question, fresh=fresh)
    from voxling.core import card_answer

    if not card_answer.SPOKEN_YES:
        lines = [text] if isinstance(text, str) else [str(p) for p in text or ()]
        return card_answer.reply(lines[-1] if lines else "", card)
    return card_answer.judge(text, card, names=True)
