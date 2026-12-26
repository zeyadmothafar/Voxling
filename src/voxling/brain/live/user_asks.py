"""Do the user's own words ask to switch the mode, or to turn the camera on?

The ``mode`` and ``camera`` tools do nothing unless the user's own last line asks for exactly that, so a page, an
email or a document cannot talk the model into it. Naming the thing is not enough: "Explain how to change my desktop
background" and "Read my email about the camera order" name one and ask for something else (audit of 26 Dec 2026). A
line counts only when a verb that switches or works stands right before the name ("work in the background", "turn on
my camera"), or when the line is nothing but the name ("In the background, please", as an answer).

Unsure means no: the model then asks the user, who says it plainly or presses the button on the panel. Pure Python;
the words of the five interface languages stand together.
"""
from __future__ import annotations

import re
import unicodedata

# --------------------------------------------------------------------------- the mode

# The names of each mode, as the user says them.
_MODE_TARGET_WORDS = {
    "dry-run": ("practice", "practise", "rehearsal", "dry run", "تدريب", "التدريب", "تجربة", "práctica",
                "practica", "ensayo", "essai", "entraînement", "oefenen", "oefening"),
    "guide": ("show me how", "guide mode", "show-me-how", "أرني كيف", "ارني كيف", "وريني ازاي", "وريني إزاي",
              "muéstrame cómo", "muestrame como", "montre-moi comment", "laat zien hoe", "laat me zien hoe"),
    "background": ("background", "in the background", "خلفية", "الخلفية", "segundo plano", "arrière-plan",
                   "arriere-plan", "achtergrond"),
    "drive": ("use my mouse", "use the mouse", "mouse mode", "drive mode", "استخدم الماوس", "استخدام الماوس",
              "استخدم الفأرة", "وضع الماوس", "usa mi ratón", "usa el ratón", "modo ratón", "utilise ma souris",
              "utiliser la souris", "mode souris", "gebruik mijn muis", "muismodus"),
}
# These hold their own verb ("use my mouse", "show me how"); the others are names and need one near them.
_NAMES_ONLY = frozenset(("guide mode", "mouse mode", "drive mode", "وضع الماوس", "modo ratón", "mode souris",
                         "muismodus")) | frozenset(_MODE_TARGET_WORDS["dry-run"] + _MODE_TARGET_WORDS["background"])


def _bag(text: str) -> frozenset[str]:
    return frozenset(_plain(text).split())


def _plain(text: str) -> str:
    """Lower case, one form per Arabic letter and no Arabic vowel marks; Latin accents stay, as people type them."""
    text = unicodedata.normalize("NFKC", text or "").casefold().replace("\u2019", "'")
    text = text.translate(str.maketrans("أإآ", "ااا"))
    return re.sub("[\u064b-\u0652\u0640]", "", text)


# Verbs that switch to a mode, or that say how Voxling is to work.
_SWITCH = _bag(
    "switch change go turn set put use do work run act stay keep continue operate move start enable activate make be "
    "let let's lets try want "
    "شغل شغلي اشتغل اشتغلي اعمل اعملي اعمله اعملها نفذ نفذي كمل كملي حول حولي غير غيري انتقل روح خليك خلي بدل ادخل "
    "فعل ابدا استخدم خلينا عايز اريد بدي "
    "cambia cambie cambiar pasa pase pasar ponte pon trabaja trabaje trabajar hazlo haz haga hacer hacerlo usa use usar "
    "activa activar sigue siga ejecuta ejecútalo quiero "
    "passe passez passer mets mettez mettre travaille travaillez travailler fais fais-le faites faites-le faire utilise "
    "utilisez utiliser active activez activer continue continuez reste exécute exécute-le veux "
    "schakel ga gaan werk werken doe doen gebruik zet blijf voer draai start probeer wil laten laat")
# What may stand between that verb and the mode's name, besides a few other words: the name must be where the verb
# leads. "in the background" is how Voxling works, "the background" may be a picture on the desktop.
_INTO = {
    "background": _bag("in into to في بال الى على وضع en a in naar op de al modo mode"),
    "dry-run": _bag("to in into as a let's lets و في الى على وضع عمل en a al como modo de la el un una mode l' le "
                    "en à comme naar in als de een"),
    "guide": _bag("to into in the a"),
    "drive": _bag("to into in the a الى على في al a modo en mode au naar in de"),
}
_DETERMINERS = _bag("the a an your my le la les un une el los una de het een")
# What may follow the name: nothing, polite words, a word that goes on about the work. A noun ("the background
# picture", "the practice test") makes it the name of something else.
_AFTER = _bag(
    "mode modus please now from while until and so instead again first for this it that thanks thank whenever when "
    "if today then or with without run "
    "من لو الان دلوقتي هلق هلا الحين و لحد لما بدل رجاء "
    "por ahora mientras y hasta para gracias si con sin primero "
    "s'il stp svp maintenant pendant et jusqu'à pour merci d'abord avec sans "
    "alsjeblieft graag nu terwijl en tot voor bedankt eerst aan met zonder werken")
_ABOUT = _bag("explain how what what's whats why describe does mean means meaning about "
              "اشرح اشرحلي ليه ليش ازاي كيف ايه ما explica explícame cómo como qué porqué explique explique-moi comment "
              "pourquoi quoi quel uitleg leg hoe wat waarom")
# The whole line may be the name with only these around it.
_ONLY = _bag(
    "in the mode please now yes yeah ok okay just instead voxling a to let's lets first do it "
    "في وضع من فضلك لو سمحت ايوه نعم اوكي طيب الان دلوقتي "
    "en modo por favor sí si ahora vale el la mode s'il te vous plaît plait oui maintenant le d'accord "
    "de op modus alsjeblieft graag ja nu oké")
# "use the mouse wheel", "show me how much is left": the words go on to something else.
_NOT_AFTER = {
    "drive": _bag("wheel settings properties driver drivers speed sensitivity battery pad"),
    "guide": _bag("much many long big large far old often fast soon well good bad"),
}
_NEAR = 5  # words before the name in which its verb must stand

# A mode named after one of these ("don't use my mouse", "no practice") is not asked for.
_MODE_NEGATIONS = frozenset(
    "don't dont not never no stop without nicht ne pas sin sans nunca jamais niet geen nooit".split()
    + ["لا", "مش", "بلاش", "بدون", "ما", "متستخدمش"]
)
_MODE_NEGATION_AFTER = frozenset(("niet", "pas"))  # "gebruik mijn muis niet"


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[^\w'-]+", _plain(text)) if w]


def _named(phrase: str, target: str, before: list[str], after: list[str]) -> bool:
    """Is the mode's name, with the words around it in the line, a request for that mode?"""
    if any(w in _MODE_NEGATIONS for w in before[-3:]) or any(w in _MODE_NEGATION_AFTER for w in after[:2]):
        return False
    if after and after[0] in _NOT_AFTER.get(target, ()):
        return False
    if phrase not in _PLAIN_NAMES:  # "use my mouse", "show me how": the verb is in it
        return not any(w in _ABOUT for w in before[-3:])
    rest = before + after
    if len(rest) <= 6 and all(w in _ONLY for w in rest):
        return True  # "In the background, please"
    if after and after[0] not in _AFTER:
        return False
    near = before[-_NEAR:]
    if not any(w in _SWITCH for w in near) or any(w in _ABOUT for w in before[-_NEAR - 1:]):
        return False
    if after and after[0] in ("mode", "modus") or phrase.split()[0] in _MODE_NOUNS:
        return True  # "turn on background mode"
    link = next((w for w in reversed(before) if w not in _DETERMINERS), "")
    # "do a dry run", "make it a rehearsal": the verb itself leads there; a background needs its "in" or "to"
    return phrase.startswith("in ") or link in _INTO[target] or (target != "background" and link in _SWITCH)


_PLAIN_NAMES = frozenset(_plain(p) for p in _NAMES_ONLY)
_MODE_NOUNS = frozenset(("guide", "mouse", "drive", "وضع", "modo", "mode", "muismodus"))


def asks_for_mode(text: str, target: str | None = None) -> bool:
    """Whether the user's own words ask for a mode (``target``: that one in particular)."""
    words = _words(text)
    low = " " + " ".join(words) + " "
    for t in [target] if target else list(_MODE_TARGET_WORDS):
        for name in _MODE_TARGET_WORDS.get(t, ()):
            phrase = _plain(name)
            start = low.find(f" {phrase} ")
            while start >= 0:
                if _named(phrase, t, low[:start].split(), low[start + len(phrase) + 2:].split()):
                    return True
                start = low.find(f" {phrase} ", start + 1)
    return False


# --------------------------------------------------------------------------- the camera

# The user's own body, or what they hold: only the camera can see that. "look at this" and "see this" are as often
# about the screen ("look at this email").
_LOOK_AT_ME = tuple(" ".join(_words(p)) for p in (
    "look at me", "see me", "what am i holding", "what's in my hand", "what is in my hand", "شوفني", "بص عليا",
    "اللي في ايدي", "اللي بايدي", "ما في يدي", "mírame", "mirame", "qué tengo en la mano", "regarde-moi",
    "regarde moi", "qu'est-ce que je tiens", "kijk naar mij", "zie je mij", "wat heb ik in mijn hand"))
_CAMERA = _bag("camera webcam web-cam cam كاميرا الكاميرا الكميرا كاميرتي بالكاميرا للكاميرا cámara camara caméra")
# Verbs that turn it on or look through it ...
_CAMERA_ON = _bag(
    "turn switch open start enable activate use show look see put take launch "
    "شغل شغلي تشغيل افتح افتحي فتح فعل فعلي استخدم استخدمي استعمل بص بصي شوف شوفي انظر ولع ورني وريني "
    "enciende encienda encender prende prender activa active activar abre abra abrir usa use usar utiliza pon ponga "
    "mira mire mirar ve conecta inicia "
    "allume allumez allumer active activez activer ouvre ouvrez ouvrir utilise utilisez utiliser mets mettez démarre "
    "démarrez lance lancez regarde regardez "
    "zet schakel open start activeer gebruik doe kijk")
# ... and the only words that may stand between such a verb and the camera ("take a look through my camera"): with
# any other word there, the verb is about something else ("open the email about the camera").
_CAMERA_LINK = _bag(
    "on up the my your a an to through with via using in at this that it these me from it's look photo picture and web "
    "لي ليا من على في ب خلال بتاعتي بتاعي حقتي ده دي هذا هذه "
    "la el mi tu esto esta con por a través de en "
    "la ma ta votre cette ça ceci avec par à travers dans le "
    "de het mijn je dit deze met door via in naar even eens")
_CAMERA_AFTER = _bag(
    "on please now so to for and again off if while then or thanks here too "
    "من لو الان دلوقتي هلق الحين و عشان علشان لي "
    "por ahora y para otra gracias encendida s'il stp svp maintenant et pour encore merci "
    "aan alsjeblieft graag nu en om voor weer in mee")
_CAMERA_ONLY = _bag("the my on please now yes ok okay camera voxling الان من فضلك la mi por favor ma s'il te vous plaît "
                    "de mijn aan alsjeblieft")
# Words that turn a request around ("don't turn on my camera", "turn the camera off"). A clause that
# names the camera with one of these is not a request to turn it on.
_CAMERA_NOT = frozenset((
    "not", "no", "don't", "dont", "do not", "never", "stop", "off", "close", "disable", "without", "won't",
    "can't", "cannot", "shouldn't", "mustn't", "leave the camera", "keep the camera off", "turn off", "switch off",
    "لا", "مش", "بلاش", "اقفل", "قفل", "اطفي", "طفي", "اطفئ", "اوقف", "وقف", "بدون",
    "ايقاف", "اغلاق", "لن", "ممنوع",
    "nunca", "apaga", "apagar", "apágala", "sin", "deja de", "cierra", "desactiva", "jamás",
    "ne", "pas", "jamais", "éteins", "eteins", "éteindre", "arrête", "arrete", "sans", "ferme", "coupe", "désactive",
    "niet", "geen", "nooit", "uit", "zonder", "sluit",
))
# Where a sentence turns: each part is judged on its own ("turn on the camera, I'm not sure what this is").
_CLAUSE_BREAK = re.compile(r"[.,;:!?؟،\n]+|\s(?:but|and|then|لكن|بس|ثم|pero|y|luego|mais|et|puis|maar|dan)\s",
                           re.IGNORECASE)


def _negated(words: list[str], low: str) -> bool:
    for w in words:
        if w in _CAMERA_NOT or w.startswith("n'"):  # French: "n'allume pas"
            return True
        # Egyptian Arabic wraps a verb in ma-...-sh: "متشغلش", "ماتفتحش".
        if len(w) > 3 and w[0] == "م" and w[-1] == "ش":
            return True
    return any(f" {phrase} " in low for phrase in _CAMERA_NOT if " " in phrase)


def _turns_on(words: list[str]) -> bool:
    """Does a verb that turns the camera on lead straight to it in this part of the line?"""
    if len(words) <= 5 and all(w in _CAMERA_ONLY or w in _CAMERA for w in words):
        return any(w in _CAMERA for w in words)
    for i, word in enumerate(words):
        if word not in _CAMERA or (i + 1 < len(words) and words[i + 1] not in _CAMERA_AFTER):
            continue  # "the camera order", "the camera settings"
        for before in reversed(words[:i]):
            if before in _CAMERA_ON:
                return True
            if before not in _CAMERA_LINK:
                break
    return False


def asks_for_camera(text: str) -> bool:
    """Whether the user's own words ask to turn the camera on: a part of the line asks for it, and nothing in that
    part says not to."""
    for clause in _CLAUSE_BREAK.split(_plain(text)):
        words = _words(clause.replace("web cam", "webcam"))
        low = " " + " ".join(words) + " "
        if (any(f" {p} " in low for p in _LOOK_AT_ME) or _turns_on(words)) and not _negated(words, low):
            return True
    return False


__all__ = ["asks_for_camera", "asks_for_mode"]
