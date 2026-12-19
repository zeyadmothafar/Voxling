"""Private conversation mode: a conversation that leaves no trace on this PC and uses no personal memory.

One switch for the whole process, read by everything that writes or remembers:

- the run history and the conversation history (``brain.history``, ``brain.memory.LiveHistory``) write nothing,
  and kept screenshots go with them;
- personal memory is neither read nor written (``brain.memory.allowed`` and the storage below it);
- the app log keeps technical events only (``PrivateLogFormatter``): no request, transcript or file text;
- generated pictures are saved only where the user asked (``skills.images``).

"On this PC only" (``local_only``) also refuses every call to an online service: the HTTP clients
Voxling makes carry ``httpx_guard``, the live conversation, the online speech services, the screen
worker and image generation refuse first with a plain sentence.

Private mode ends with the conversation (``conversation_ended``) unless the user chose to have every
conversation private (``Settings.private_always``). When it ends, what was kept in memory for the
conversation is cleared (``on_end``).
"""
from __future__ import annotations

import ipaddress
import logging
import re
import threading
import unicodedata
from typing import Any, Callable
from urllib.parse import urlsplit

from .redact import ScrubbingFormatter
from .text import N_
from .types import ProviderError

log = logging.getLogger("voxling.private")

_lock = threading.RLock()
_on = False
_local = False
_always = False  # Settings.private_always, as the controller last applied it
_always_local = False  # and whether those conversations stay on this PC
_generation = 0  # counts the times private mode started, so a buffer can tell it held private lines
_listeners: list[Callable[[bool, bool], None]] = []
_cleanups: list[Callable[[], None]] = []

# What the user reads when it starts, and in Settings: the conversation still goes online.
CLOUD_LINE = N_("Private: nothing is saved on this PC and your memory is not used. "
                "What you say still goes to the online AI service.")
LOCAL_LINE = N_("Private and on this PC only: nothing is saved and nothing goes online.")
BLOCKED = N_("Private mode is set to this PC only, so Voxling did not contact an online service.")
BLOCKED_HINT = N_("Use the AI on this PC, or turn off \"On this PC only\".")


class CloudBlocked(ProviderError):
    """An online service was asked for while private mode keeps everything on this PC."""

    def __init__(self, message: str = BLOCKED, hint: str = BLOCKED_HINT) -> None:
        super().__init__(message, hint=hint)


# ------------------------------------------------------------------ the switch


def active() -> bool:
    """A private conversation is on (or every conversation is private)."""
    return _on


def local_only() -> bool:
    """Private and on this PC only: no online service may be called."""
    return _on and _local


def always() -> bool:
    return _always


def generation() -> int:
    """Bumped each time private mode starts. Whatever was gathered under another number may hold what was
    said in a private conversation (or before it started), so a conversation that leaves private mode
    keeps only what comes after."""
    return _generation


def start(*, local: bool = False) -> None:
    """Make this conversation private (``local``: and on this PC only). Safe from any thread."""
    global _on, _local, _generation
    with _lock:
        changed = (not _on) or _local != bool(local)
        if not _on:
            _generation += 1
        _on, _local = True, bool(local)
    if changed:
        log.info("private mode on (on this PC only: %s)", bool(local))
        _notify()


def end() -> None:
    """Turn private mode off now and clear what the conversation kept in memory."""
    global _on, _local
    with _lock:
        was = _on
        _on, _local = False, False
    _clear()
    if was:
        log.info("private mode off")
        _notify()


def set_always(on: bool, *, local: bool = False) -> None:
    """Apply Settings' "make every conversation private": on starts it, off leaves a private conversation
    that is running to end with that conversation."""
    global _always, _always_local
    with _lock:
        _always, _always_local = bool(on), bool(on and local)
    if on:
        start(local=local)


def conversation_ended() -> None:
    """The conversation ended: what it kept in memory is cleared, and private mode ends with it unless
    every conversation is private (then the next one starts private again, even if the user turned it
    off for this one)."""
    if _always:
        _clear()
        start(local=_always_local)
    elif _on:
        end()


def subscribe(fn: Callable[[bool, bool], None]) -> Callable[[], None]:
    """Call ``fn(active, local_only)`` on every change; returns a function that unsubscribes."""
    with _lock:
        _listeners.append(fn)

    def unsubscribe() -> None:
        with _lock:
            if fn in _listeners:
                _listeners.remove(fn)
    return unsubscribe


def on_end(fn: Callable[[], None]) -> Callable[[], None]:
    """Call ``fn`` when a private conversation ends, to clear what it kept in memory; returns a function
    that takes it back."""
    with _lock:
        if fn not in _cleanups:
            _cleanups.append(fn)

    def remove() -> None:
        with _lock:
            if fn in _cleanups:
                _cleanups.remove(fn)
    return remove


def _notify() -> None:
    with _lock:
        listeners = list(_listeners)
        state = (_on, _on and _local)
    for fn in listeners:
        try:
            fn(*state)
        except Exception:
            log.warning("a private-mode listener failed", exc_info=True)


def _clear() -> None:
    with _lock:
        cleanups = list(_cleanups)
    for fn in cleanups:
        try:
            fn()
        except Exception:
            log.warning("clearing private conversation data failed", exc_info=True)
    try:
        from . import text

        with text._lock:  # recent messages with their values (requests, file names) for ``tr``
            text._recent.clear()
    except Exception:
        pass


def reset_for_tests() -> None:
    global _on, _local, _always, _always_local
    with _lock:
        _on = _local = _always = _always_local = False
        _listeners.clear()
        _cleanups.clear()


# ------------------------------------------------------------------ on this PC only


def _loopback(host: str | None) -> bool:
    if not host:
        return False
    host = host.strip("[]").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def on_this_pc(url: str) -> bool:
    """``url`` points at this PC (localhost, 127.0.0.1, ::1)."""
    try:
        return _loopback(urlsplit(str(url)).hostname)
    except ValueError:
        return False


def check_url(url: str) -> None:
    """Raise ``CloudBlocked`` when ``url`` is not on this PC and private mode keeps everything here."""
    if not local_only():
        return
    try:
        host = urlsplit(str(url)).hostname
    except ValueError:
        host = None
    if not _loopback(host):
        log.info("private mode refused a call to an online service")
        raise CloudBlocked()


def check_online(what: str = "") -> None:
    """Raise ``CloudBlocked`` before an online service is used. ``what``: a technical name for the log."""
    if local_only():
        log.info("private mode refused an online service: %s", what or "unnamed")
        raise CloudBlocked()


async def httpx_guard(request: Any) -> None:
    """An httpx ``request`` event hook (async clients): refuses online hosts in "on this PC only"."""
    check_url(str(request.url))


def httpx_guard_sync(request: Any) -> None:
    """The same for synchronous httpx clients."""
    check_url(str(request.url))


# ------------------------------------------------------------------ the voice switch

def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    text = re.sub(r"[ً-ْـ]", "", text)  # Arabic marks and tatweel
    text = "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")  # é -> e, أ -> ا
    text = text.replace("ى", "ي").replace("ة", "ه")  # however the transcript spells "الغى" or "الخاصة"
    text = re.sub(r"[^\w\s]", " ", text)
    return " ".join(text.split())


def _combos(forms: tuple[str, ...], objects: tuple[str, ...]) -> tuple[str, ...]:
    """Every form ("turn off {o}", "{o} uit") with every way of naming private mode."""
    return tuple(f.format(o=o) for f in forms for o in objects)


# The whole utterance must be one of these (after "please", "can you", "voxling", "ممكن", "por favor" and the
# like are taken off), so a sentence that merely mentions private mode never switches it. The spoken forms
# people really use are generated: each verb with each way of naming private mode, in the five languages,
# with the Gulf, Egyptian and Levantine Arabic verbs.
_EN_OBJ = ("private mode", "the private mode", "privacy mode", "incognito mode", "private conversation",
           "the private conversation", "private chat")
_AR_OBJ = ("الوضع الخاص", "وضع خاص", "وضع الخصوصيه", "المود الخاص", "البرايفت مود", "برايفت مود", "البرايفت",
           "المحادثه الخاصه", "الوضع السري")
_ES_OBJ = ("modo privado", "el modo privado", "la conversacion privada", "modo incognito", "el modo incognito")
_FR_OBJ = ("mode prive", "le mode prive", "la conversation privee", "mode incognito", "le mode incognito")
_NL_OBJ = ("privemodus", "prive modus", "de privemodus", "de prive modus", "incognitomodus", "prive gesprek",
           "het prive gesprek")

_ON = (
    "private mode", "private mode on", "go private", "private conversation", "private chat", "start private mode",
    "turn on private mode", "switch to private mode", "enable private mode",
    "وضع خاص", "الوضع الخاص", "شغل الوضع الخاص", "فعل الوضع الخاص", "محادثة خاصة", "وضع خاص من فضلك",
    "modo privado", "activa el modo privado", "activar modo privado", "activar el modo privado", "conversacion privada",
    "mode prive", "active le mode prive", "activer le mode prive", "passe en mode prive", "conversation privee",
    "privemodus", "prive modus", "privemodus aan", "prive modus aan", "zet privemodus aan", "prive gesprek",
) + _combos(("turn on {o}", "switch on {o}", "turn {o} on", "switch {o} on", "{o} on", "start {o}", "enable {o}",
             "activate {o}", "enter {o}", "go into {o}", "switch to {o}", "go to {o}", "use {o}"), _EN_OBJ) \
  + _combos(("شغل {o}", "شغلي {o}", "شغللي {o}", "فعل {o}", "فعللي {o}", "ادخل {o}", "خش {o}", "حول {o}",
             "حولني {o}", "ابدا {o}", "افتح {o}", "تشغيل {o}", "تفعيل {o}", "تشغل {o}", "تفعل {o}"), _AR_OBJ) \
  + _combos(("activa {o}", "activar {o}", "pon {o}", "usa {o}", "entra en {o}", "cambia a {o}", "inicia {o}"),
            _ES_OBJ) \
  + _combos(("active {o}", "activer {o}", "activez {o}", "mets {o}", "lance {o}", "passe en {o}", "passer en {o}",
             "utilise {o}"), _FR_OBJ) \
  + _combos(("zet {o} aan", "schakel {o} in", "{o} aanzetten", "{o} inschakelen", "start {o}", "ga naar {o}",
             "{o} aan"), _NL_OBJ)
_LOCAL = (
    "private mode on this pc only", "private and on this pc only", "private mode local only",
    "وضع خاص على هذا الجهاز فقط", "الوضع الخاص على هذا الجهاز فقط",
    "modo privado solo en este equipo", "modo privado solo en este pc",
    "mode prive sur ce pc uniquement", "mode prive uniquement sur ce pc",
    "privemodus alleen op deze pc", "prive modus alleen op deze pc",
)
# "On this PC only" off: still private, but online services may be used again.
_ONLINE = _combos(("turn off {o}", "switch off {o}", "{o} off", "disable {o}", "stop {o}", "end {o}"),
                  ("on this pc only", "this pc only", "local only")) \
    + ("allow online services again", "private but online",
       "الغي على هذا الجهاز فقط", "اوقف على هذا الجهاز فقط", "اطفي على هذا الجهاز فقط", "شيل على هذا الجهاز فقط",
       "بطل على هذا الجهاز فقط", "الغاء على هذا الجهاز فقط", "ايقاف على هذا الجهاز فقط",
       "desactiva solo en este equipo", "desactivar solo en este equipo", "quita solo en este equipo",
       "solo en este equipo desactivado", "desactive sur ce pc uniquement", "desactiver sur ce pc uniquement",
       "desactive uniquement sur ce pc", "sur ce pc uniquement desactive", "alleen op deze pc uit",
       "zet alleen op deze pc uit", "alleen op deze pc uitzetten")
_EN_OFF = _combos((
    "end {o}", "stop {o}", "exit {o}", "leave {o}", "quit {o}", "disable {o}", "deactivate {o}", "cancel {o}",
    "close {o}", "kill {o}", "finish {o}", "drop {o}", "turn off {o}", "switch off {o}", "shut off {o}",
    "turn {o} off", "switch {o} off", "{o} off", "get out of {o}", "come out of {o}", "go out of {o}",
    "get me out of {o}", "take me out of {o}", "no more {o}", "done with {o}", "enough {o}", "end the {o}",
), _EN_OBJ + ("private", "incognito")) + ("stop being private", "no longer private", "not private anymore")
_AR_DIRECT = ("اطفي", "طفي", "اطفئ", "سكر", "سكرلي", "اقفل", "اقفللي", "قفل", "الغي", "الغيلي", "الغ", "لغي", "بطل",
              "ابطل", "وقف", "وقفلي", "اوقف", "شيل", "شيللي", "انهي", "عطل", "الغاء", "ايقاف", "اغلاق", "اطفاء",
              "تعطيل", "انهاء", "بلاش", "كفايه", "كفاك",
              # "ممكن تطفي الوضع الخاص": the "can you" form
              "تطفي", "تسكر", "تقفل", "تلغي", "توقف", "تبطل", "تشيل", "تنهي", "تعطل")
_AR_FROM = ("اطلع", "اخرج", "طلعني", "خرجني", "اخرجني", "اطلعني", "نطلع", "نخرج", "خلينا نطلع", "خلينا نخرج",
            "فكني", "الخروج", "خروج", "تطلع", "تخرج", "تطلعني", "تخرجني")
_AR_OFF = _combos(tuple(v + " {o}" for v in _AR_DIRECT) + tuple(v + " من {o}" for v in _AR_FROM)
                  + ("{o} off", "{o} لا", "بدون {o}", "مش عايز {o}", "مش عاوز {o}", "ما ابي {o}", "ما بدي {o}",
                     "ما ابغى {o}", "مابي {o}", "مابدي {o}"), _AR_OBJ)
_AR_OFF += tuple("خلاص " + p for p in _AR_OFF) + tuple(p + " خلاص" for p in _AR_OFF)  # "خلاص" alone is not a filler
_ES_OFF = _combos(tuple(v + " {o}" for v in (
    "desactiva", "desactivar", "quita", "quitar", "apaga", "apagar", "cancela", "cancelar", "termina", "terminar",
    "cierra", "cerrar", "deten", "detener", "parar", "finaliza", "finalizar", "sin", "basta de", "se acabo",
)) + ("{o} desactivado", "{o} off", "{o} no mas"), _ES_OBJ) + tuple(
    f"{v} {o}" for v in ("sal", "salir", "salte", "salgamos", "sacame", "fuera") for o in (
        "del modo privado", "de modo privado", "de la conversacion privada", "del modo incognito"))
_FR_OFF = _combos(tuple(v + " {o}" for v in (
    "desactive", "desactiver", "desactivez", "arrete", "arreter", "arretez", "coupe", "couper", "coupez", "ferme",
    "fermer", "enleve", "enlever", "termine", "terminer", "quitte", "quitter", "quittez", "annule", "annuler",
    "stoppe", "stopper", "stop", "plus de", "assez de", "fini le", "fin du",
)) + ("{o} desactive", "{o} off"), _FR_OBJ) + tuple(
    f"{v} {o}" for v in ("sors", "sortir", "sortez", "sortons", "fais moi sortir", "faites moi sortir", "fin")
    for o in ("du mode prive", "de la conversation privee", "du mode incognito"))
_NL_OFF = _combos((
    "zet {o} uit", "schakel {o} uit", "doe {o} uit", "zet {o} af", "{o} uitzetten", "{o} uitschakelen", "{o} uit",
    "stop {o}", "stop met {o}", "{o} stoppen", "beeindig {o}", "{o} beeindigen", "verlaat {o}", "{o} verlaten",
    "ga uit {o}", "uit {o}", "weg met {o}", "klaar met {o}", "geen {o} meer",
), _NL_OBJ)
_OFF = (
    "private mode off", "end private mode", "stop private mode", "turn off private mode", "exit private mode",
    "leave private mode", "disable private mode",
    "اوقف الوضع الخاص", "أوقف الوضع الخاص", "إيقاف الوضع الخاص", "ايقاف الوضع الخاص", "الغ الوضع الخاص",
    "اخرج من الوضع الخاص",
    "desactiva el modo privado", "desactivar modo privado", "desactivar el modo privado", "salir del modo privado",
    "modo privado desactivado",
    "desactive le mode prive", "desactiver le mode prive", "quitte le mode prive", "quitter le mode prive",
    "arrete le mode prive", "mode prive desactive",
    "privemodus uit", "prive modus uit", "zet privemodus uit", "stop privemodus", "stop prive modus",
) + _EN_OFF + _AR_OFF + _ES_OFF + _FR_OFF + _NL_OFF
# Back to normal: these leave private mode only while it is on ("go back to normal" means something else then).
_NORMAL = (
    "back to normal", "go back to normal", "normal mode", "back to normal mode", "go back to normal mode",
    "switch to normal mode", "switch back to normal", "return to normal", "return to normal mode", "normal again",
    "regular mode", "back to regular mode", "go back to regular mode",
    "الوضع العادي", "وضع عادي", "ارجع عادي", "رجعها عادي", "خليه عادي", "خلينا عادي", "رجوع للوضع العادي",
    "vuelve al modo normal", "volver al modo normal", "volvamos al modo normal", "regresa al modo normal",
    "regresar al modo normal", "vuelve a lo normal", "modo normal",
    "reviens au mode normal", "revenir au mode normal", "revenez au mode normal", "repasse en mode normal",
    "repasser en mode normal", "retour au mode normal", "retour a la normale", "reviens a la normale", "mode normal",
    "terug naar normaal", "ga terug naar normaal", "terug naar de normale modus", "ga terug naar de normale modus",
    "normale modus", "zet terug naar normaal",
) + tuple(f"{v} {p}" for v in ("ارجع", "رجعني", "رجعنا", "رجع", "خلينا نرجع", "نرجع", "حولني", "حول")
          for p in ("للوضع العادي", "عالوضع العادي", "على الوضع العادي", "الى الوضع العادي", "الوضع العادي"))

# "vayke", "فايك": the app's old name, which people may still say for a while.
_FILLERS = sorted({
    "hey voxling", "ok voxling", "okay voxling", "voxling", "hey vayke", "ok vayke", "okay vayke", "vayke", "please", "pls", "plz", "kindly", "ok", "okay", "alright", "so",
    "now", "and", "just", "can you", "could you", "would you", "will you", "can we", "could we", "i want to",
    "i d like to", "i would like to", "let s", "lets",
    "من فضلك", "لو سمحت", "لو سمحتي", "ممكن", "يلا", "طيب", "بليز", "عايز", "عاوز", "عايزه", "بدي", "ابي", "ابغى",
    "ابغي", "اريد", "حابب", "يا فوكسلينغ", "فوكسلينغ", "يا فايك", "فايك", "تقدر",
    "por favor", "puedes", "podrias", "quiero", "vale", "bueno", "ahora", "oye", "venga",
    "s il te plait", "s il vous plait", "tu peux", "peux tu", "pouvez vous", "je veux", "je voudrais", "maintenant",
    "bon", "allez",
    "alsjeblieft", "graag", "kun je", "kan je", "kunt u", "wil je", "wilt u", "nu", "even", "oke",
}, key=len, reverse=True)
_TRAILING = sorted({
    "please", "pls", "now", "right now", "for me", "thanks", "thank you", "voxling", "vayke",
    "من فضلك", "لو سمحت", "لو سمحتي", "لو تكرمت", "الحين", "هلا", "هلق", "دلوقتي", "دلوقت", "الان", "بليز", "يا فوكسلينغ", "يا فايك",
    "por favor", "ahora", "ya", "gracias", "por fa",
    "s il te plait", "s il vous plait", "maintenant", "merci",
    "alsjeblieft", "nu", "graag", "even", "dank je",
}, key=len, reverse=True)
_FILLER = re.compile(r"^(?:(?:%s) )+|(?: (?:%s))+$" % ("|".join(map(re.escape, (_norm(f) for f in _FILLERS))),
                                                      "|".join(map(re.escape, (_norm(f) for f in _TRAILING)))))


def _table(phrases: tuple[str, ...]) -> frozenset[str]:
    return frozenset(_norm(p) for p in phrases)


_ON_N, _LOCAL_N, _OFF_N = _table(_ON), _table(_LOCAL), _table(_OFF)
_ONLINE_N, _NORMAL_N = _table(_ONLINE), _table(_NORMAL)


def match_phrase(text: str) -> str | None:
    """"on", "local" (on this PC only), "off", "online" ("on this PC only" off, still private) or None: what a
    spoken or typed sentence asks of private mode. Only a whole sentence that asks for it switches it."""
    said = _norm(text)
    if len(said) > 80:
        return None
    said = _FILLER.sub("", said).strip()
    if said in _ONLINE_N:
        return "online"
    if said in _OFF_N or (said in _NORMAL_N and active()):
        return "off"
    if said in _LOCAL_N:
        return "local"
    if said in _ON_N:
        return "on"
    return None


# What the live model may switch when the user asks in their own words (``asks_to_switch``): a line must
# name private mode, ask to turn it on or off, and not be negated ("don't turn off private mode").
_NAMES = frozenset(_norm(w) for w in (
    "private", "privacy", "incognito", "privado", "privada", "prive", "privee", "privemodus", "incognitomodus",
    "خاص", "الخاص", "خاصه", "الخاصه", "الخصوصيه", "برايفت", "البرايفت", "السري"))
_NORMAL_WORDS = frozenset(_norm(w) for w in ("normal", "normale", "normaal", "regular", "العادي", "عادي"))
_OFF_WORDS = frozenset(_norm(w) for w in (
    "off", "exit", "leave", "quit", "stop", "end", "disable", "deactivate", "cancel", "close", "out", "kill",
    "finish", "done", "enough",
    *_AR_DIRECT, *(v.split()[-1] for v in _AR_FROM), "برا",
    "desactiva", "desactivar", "desactivalo", "apaga", "apagar", "apagalo", "quita", "quitar", "quitalo", "sal",
    "salir", "salte", "salgamos", "sacame", "termina", "terminar", "cierra", "cerrar", "cancela", "cancelar", "deten",
    "detener", "parar", "fuera", "desactivado", "finaliza",
    "desactive", "desactiver", "desactivez", "arrete", "arreter", "arretez", "coupe", "couper", "ferme", "fermer",
    "quitte", "quitter", "quittez", "sors", "sortir", "sortez", "enleve", "enlever", "termine", "terminer", "annule",
    "annuler", "stoppe", "fin",
    "uit", "uitzetten", "uitschakelen", "stoppen", "verlaat", "verlaten", "beeindig", "beeindigen"))
_ON_WORDS = frozenset(_norm(w) for w in (
    "enable", "start", "activate", "begin", "enter",
    "شغل", "شغلي", "شغله", "فعل", "فعله", "ادخل", "خش", "ابدا", "تشغيل", "تفعيل", "تشغل", "تفعل",
    "activa", "activar", "activalo", "pon", "inicia", "entra",
    "active", "activer", "activez", "mets", "lance",
    "aanzetten", "inschakelen", "activeer"))
# "on" and "aan" ask for it only as "turn on", "switch on" or the last word: "stop private mode on this PC" does not.
_ON_PARTICLES, _ON_VERBS = frozenset(("on", "aan")), frozenset(("turn", "switch", "put", "zet", "doe"))
_NOT_BEFORE = frozenset(_norm(w) for w in (
    "don", "dont", "not", "never", "t", "no", "nunca", "jamas", "ne", "jamais", "niet", "geen", "nooit", "sin",
    "لا", "مش", "ما", "بلاش", "لن", "ممنوع", "مو", "مب"))
_NOT_AFTER = frozenset(("pas", "niet", "plus"))
# A question about private mode ("is private mode on?", "هل الوضع الخاص شغال") asks nothing of it.
_QUESTION = frozenset(_norm(w) for w in (
    "is", "are", "was", "what", "why", "how", "does", "did", "when", "where", "which", "who",
    "هل", "ليش", "ليه", "شو", "ايش", "وش", "كيف", "ازاي", "ماذا", "متى",
    "que", "por que", "porque", "como", "cual", "esta", "pourquoi", "comment", "quoi", "qu", "est",
    "waarom", "hoe", "wat", "staat"))


def _cue(words: list[str], cues: frozenset[str]) -> bool:
    """A word of ``cues`` that no "don't", "لا", "ne ... pas" or "niet" turns around."""
    for i, w in enumerate(words):
        if w in cues and not (set(words[max(0, i - 3):i]) & _NOT_BEFORE or set(words[i + 1:i + 3]) & _NOT_AFTER):
            return True
    return False


def asks_to_switch(text: str) -> str | None:
    """"on", "off", "local", "online" or None: what the user's own words ask of private mode, said any way they like
    ("can you get me out of private mode now", "طلعني من الوضع الخاص لو سمحت"). Looser than ``match_phrase``:
    the live model decides to call its ``private`` tool, and this only checks the user really asked, so text on
    the screen cannot switch it. Negated lines ask nothing."""
    whole = match_phrase(text)
    if whole is not None:
        return whole
    words = _FILLER.sub("", _norm(text)).split()
    if not words or len(words) > 40 or words[0] in _QUESTION:
        return None
    names = bool(set(words) & _NAMES)
    normal = active() and bool(set(words) & _NORMAL_WORDS)
    if not (names or normal):
        return None
    off = _cue(words, _OFF_WORDS) or (normal and _cue(words, _NORMAL_WORDS))
    on = _cue(words, _ON_WORDS) or any(
        w in _ON_PARTICLES and (i == len(words) - 1 or (i and words[i - 1] in _ON_VERBS))
        and not set(words[max(0, i - 3):i]) & _NOT_BEFORE for i, w in enumerate(words))
    if off and not on:
        return "off"
    if on and not off and names:
        return "on"
    return None


# ------------------------------------------------------------------ the app log


class PrivateLogFormatter(ScrubbingFormatter):
    """The log file's formatter: every line is scrubbed of keys and tokens (``ScrubbingFormatter``), and
    while private mode is on a line keeps its fixed wording, its numbers and the names of exceptions,
    but never the text values put into it: a request, a transcript, a file name or an error message
    may hold what the user said."""

    def format(self, record: logging.LogRecord) -> str:
        if not active():
            return super().format(record)
        safe = logging.makeLogRecord(record.__dict__)
        safe.msg = str(record.msg)
        if record.args:
            args = record.args if isinstance(record.args, tuple) else (record.args,)
            safe.args = tuple(a if isinstance(a, (bool, int, float)) or a is None else "[private]" for a in args)
            try:
                safe.msg % safe.args
            except (TypeError, ValueError, KeyError):
                safe.msg, safe.args = str(record.msg), None
        if record.exc_info and record.exc_info[0] is not None:
            safe.exc_info = None
            safe.exc_text = f"{record.exc_info[0].__name__} (details left out in private mode)"
        else:
            safe.exc_text = None
        safe.stack_info = None
        return super().format(safe)
