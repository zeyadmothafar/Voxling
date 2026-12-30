"""What a press or a typed form on a web page may do, decided before it happens (``web.press``, ``web.type``).

Every press gets one **class** from ``CLASSES``. A class is either

* **harmless**: it only changes what the page shows and can be put back by pressing again or going back (it opens a
  link, shows more or less, switches a tab of the page, sorts, filters, plays or pauses, closes a box, opens a menu,
  goes to the next page, runs a search box's own search). It runs at once; or
* **sensitive**: it could pay, order, send, post, sign in or out, delete, save a setting, accept terms, download, or
  send a form. It asks the user first, every time, with a permission kind (``core.standing``) that can never be
  allowed for good.

Anything this table cannot place is ``unknown``, which is sensitive. There is no third way out: ``classify_press``
and ``classify_submit`` return a member of ``CLASSES`` for whatever they are given, and a test fails for a control
that gets none.

How a class is found, in this order, the strict answer first:

1. A control without words is ``unknown``.
2. The control's own words name something sensitive ("Buy now", "Delete", "Sign out", "Accept all", "Save"), or
   pair a harmless verb with a thing that is not harmless ("Close account", "Cancel order"): that sensitive class.
   Only an exact harmless phrase is let past this ("Clear filters" is a filter, though "clear" alone deletes).
3. A link with a web address opens a page, unless the address itself names an action ("/logout", "/delete").
4. What the page's structure says: a tab of the page, a control inside a part the page calls filters or sorting, a
   control that only opens and closes something (it has an expanded and a collapsed state).
5. The control's words are exactly a harmless phrase ("Show more", "Next", "Play", "Close", "Search").
6. Otherwise ``unknown``.

Words on the page never make a press harmless by saying so: only the control's own name, its role, its address and
what it sits in are read, the sensitive reading always wins, and on a checkout or sign-in page (told by the page's
address) "Next" and "Search" ask as well. A password, a code or a card number is never typed (``secret_field``,
``secret_text``): the user types those.

Five languages: English, Arabic, Spanish, French and Dutch. Pure Python, no Qt, no machine access.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable
from urllib.parse import unquote, urlsplit

from voxling.core import allow_all, safety, standing
from voxling.core.text import N_

from .web_page import _label

# --------------------------------------------------------------------------- the classes


@dataclass(frozen=True)
class PressClass:
    id: str
    harmless: bool
    does: str  # plain English for the model's result: what a press of this class does
    permission: str = ""  # sensitive only: the permission kind of its question (``standing.KINDS``; never allowable)
    area: str = ""  # sensitive only: the protected area that keeps it asking under "Allow everything" (``allow_all``)
    reason: str = ""  # sensitive only: the question's text, with {name} and {site}


def _harmless(id_: str, does: str) -> PressClass:
    return PressClass(id_, True, does)


OPEN = _harmless("open", "opens a page")
EXPAND = _harmless("expand", "shows more or less of the page")
TAB = _harmless("tab", "switches a tab of the page")
SORT = _harmless("sort", "sorts what the page lists")
FILTER = _harmless("filter", "filters what the page lists")
MEDIA = _harmless("media", "plays, pauses or changes how a video or sound plays")
CLOSE = _harmless("close", "closes a box or goes back")
BANNER = _harmless("banner", "closes a cookie banner with its most private choice")
MENU = _harmless("menu", "opens a menu")
PAGE = _harmless("page", "goes to another page of the same list")
SEARCH = _harmless("search", "runs the site's own search")
FILL = _harmless("fill", "puts text into a field without sending it")

PAY = PressClass("pay", False, "may pay, order, book or add to a basket", standing.PAY.id, allow_all.MONEY,
                 N_('This presses "{name}" on {site}, which may pay, order, book or add to a basket.'))  # tr: a question before Voxling presses a button on a website
SEND = PressClass("send", False, "may send, post or share something", standing.SEND.id, allow_all.SENSITIVE,
                  N_('This presses "{name}" on {site}, which may send, post or share something.'))  # tr: a question before Voxling presses a button on a website
FORM = PressClass("form", False, "sends a form to the site", standing.SEND.id, allow_all.SENSITIVE,
                  N_('This sends what was typed into "{name}" to {site}.'))  # tr: a question before Voxling submits a form on a website; {name} is the field's label
DELETE = PressClass("delete", False, "may delete or reset something", standing.DELETE.id, allow_all.SECURITY,
                    N_('This presses "{name}" on {site}, which may delete or reset something.'))  # tr: a question before Voxling presses a button on a website
ACCOUNT = PressClass("account", False, "may sign in or out, or save a change to the account or its settings",
                     standing.SETTINGS.id, allow_all.SECURITY,
                     N_('This presses "{name}" on {site}, which may sign in or out, or change the account or its '
                        'settings.'))  # tr: a question before Voxling presses a button on a website
TERMS = PressClass("terms", False, "accepts terms or gives consent", standing.AGREE.id, allow_all.SECURITY,
                   N_('This presses "{name}" on {site}, which accepts terms or gives consent.'))  # tr: a question before Voxling presses a button on a website
DOWNLOAD = PressClass("download", False, "may download or install a file", standing.INSTALL.id, allow_all.INSTALLS,
                      N_('This presses "{name}" on {site}, which may download or install a file.'))  # tr: a question before Voxling presses a button on a website
UNKNOWN = PressClass("unknown", False, "does something Voxling cannot tell from the page", standing.UNCLEAR.id,
                     allow_all.UNCLEAR,
                     N_('Voxling cannot tell what "{name}" on {site} does, so it asks first.'))  # tr: a question before Voxling presses a button on a website

CLASSES: dict[str, PressClass] = {c.id: c for c in (
    OPEN, EXPAND, TAB, SORT, FILTER, MEDIA, CLOSE, BANNER, MENU, PAGE, SEARCH, FILL,
    PAY, SEND, FORM, DELETE, ACCOUNT, TERMS, DOWNLOAD, UNKNOWN)}


@dataclass(frozen=True)
class Verdict:
    cls: PressClass
    why: str = ""  # plain English: what decided it


# --------------------------------------------------------------------------- words


def _any(*phrases: str) -> str:
    """A regex alternation of folded phrases, the longest first; an Arabic one also with its article."""
    out = []
    for phrase in sorted({_label(p) for p in phrases if _label(p)}, key=len, reverse=True):
        body = r"\s+".join(re.escape(w) for w in phrase.split())
        out.append(("(?:ال)?" + body) if "\u0600" <= phrase[0] <= "\u06ff" else body)
    return "(?:" + "|".join(out) + ")"


def _inside(*phrases: str) -> re.Pattern[str]:
    return re.compile(r"(?<!\w)" + _any(*phrases) + r"(?!\w)")


def _whole(*phrases: str, extra: int = 0) -> re.Pattern[str]:
    """The label is one of the phrases, with at most ``extra`` more words after or before it (captured as "rest")."""
    more = r"(?:\s+\w+){0,%d}" % extra if extra else ""
    return re.compile(r"^(?P<a>(?:\w+\s+){0,%d})" % extra + _any(*phrases) + r"(?P<b>" + more + r")$" if extra
                      else r"^" + _any(*phrases) + r"$")


def _both(cls: PressClass, *phrases: str, extra: int = 0) -> tuple[PressClass, re.Pattern[str], re.Pattern[str] | None]:
    return cls, _whole(*phrases), (_whole(*phrases, extra=extra) if extra else None)


# Harmless phrases: the label must BE one of these (with a few more words where that is usual), never merely hold one.
_HARMLESS: tuple[tuple[PressClass, re.Pattern[str], re.Pattern[str] | None], ...] = (
    _both(FILTER,
        "filter", "filters", "filter by", "all filters", "show filters", "hide filters", "more filters", "clear filters",
        "clear all filters", "reset filters", "remove filter", "remove filters", "clear search", "apply filters",
        "refine", "refine results", "show results",
        "تصفية", "فلتر", "فلاتر", "مسح الفلاتر", "تطبيق الفلاتر", "تصفية النتائج", "عرض النتائج",
        "filtrar", "filtros", "borrar filtros", "limpiar filtros", "aplicar filtros", "mostrar resultados",
        "filtrer", "filtres", "effacer les filtres", "appliquer les filtres", "afficher les résultats",
        "filteren", "filter wissen", "filters wissen", "filters toepassen", "resultaten tonen", extra=1),
    _both(SORT,
        "sort", "sort by", "sorted by", "order by", "newest", "newest first", "oldest", "oldest first", "latest",
        "most recent", "most popular", "popular", "top rated", "best match", "relevance", "most relevant",
        "price low to high", "price high to low", "lowest price", "highest price", "a to z", "z to a",
        "ترتيب", "ترتيب حسب", "فرز", "فرز حسب", "الأحدث", "الأقدم", "الأكثر شيوعا", "الأكثر مشاهدة", "الأعلى تقييما",
        "السعر من الأقل إلى الأعلى", "السعر من الأعلى إلى الأقل", "الأكثر صلة",
        "ordenar", "ordenar por", "más recientes", "más antiguos", "más populares", "relevancia", "mejor valorados",
        "precio de menor a mayor", "precio de mayor a menor",
        "trier", "trier par", "plus récents", "plus anciens", "plus populaires", "pertinence", "mieux notés",
        "prix croissant", "prix décroissant",
        "sorteren", "sorteer op", "sorteren op", "nieuwste", "oudste", "populairste", "relevantie", "best beoordeeld",
        "prijs laag naar hoog", "prijs hoog naar laag", extra=3),
    _both(EXPAND,
        "show more", "see more", "view more", "read more", "load more", "more", "show less", "see less", "less",
        "show all", "see all", "view all", "expand", "expand all", "collapse", "collapse all", "details",
        "more details", "show details", "hide details", "show transcript", "more results", "continue reading",
        "more info", "more information", "learn more",
        "المزيد", "عرض المزيد", "إظهار المزيد", "اقرأ المزيد", "تحميل المزيد", "عرض الكل", "عرض أقل", "التفاصيل",
        "مزيد من التفاصيل", "توسيع", "طي", "مزيد من النتائج", "متابعة القراءة",
        "mostrar más", "ver más", "leer más", "cargar más", "más", "ver todo", "mostrar menos", "ver menos",
        "detalles", "más detalles", "más información", "más resultados", "seguir leyendo",
        "afficher plus", "voir plus", "lire la suite", "charger plus", "plus", "voir tout", "afficher moins",
        "voir moins", "détails", "plus de détails", "en savoir plus", "plus de résultats",
        "meer", "meer tonen", "toon meer", "lees meer", "meer laden", "alles bekijken", "alles tonen", "minder tonen",
        "toon minder", "meer details", "meer informatie", "meer resultaten", "verder lezen", extra=3),
    _both(MEDIA,
        "play", "pause", "resume", "mute", "unmute", "replay", "rewind", "fast forward", "full screen", "fullscreen",
        "exit full screen", "captions", "subtitles", "skip ad", "skip ads", "skip intro", "play video", "pause video",
        "next slide", "previous slide", "theater mode", "cinema mode",
        "تشغيل", "إيقاف مؤقت", "استئناف", "كتم الصوت", "إلغاء كتم الصوت", "إعادة التشغيل", "ملء الشاشة",
        "تخطي الإعلان", "الترجمة",
        "reproducir", "pausar", "pausa", "reanudar", "silenciar", "activar sonido", "pantalla completa",
        "saltar anuncio", "omitir anuncio", "subtítulos",
        "lire", "lecture", "reprendre", "couper le son", "activer le son", "plein écran", "ignorer l'annonce",
        "passer l'annonce", "sous-titres",
        "afspelen", "pauzeren", "pauze", "hervatten", "dempen", "dempen opheffen", "volledig scherm",
        "advertentie overslaan", "ondertiteling", extra=1),
    _both(CLOSE,
        "close", "dismiss", "hide", "not now", "no thanks", "no, thanks", "maybe later", "later", "skip", "cancel",
        "back", "go back", "x", "close dialog", "close menu", "close this", "close banner",
        "إغلاق", "أغلق", "ليس الآن", "لا شكرا", "لاحقا", "تخطي", "إلغاء", "رجوع", "العودة",
        "cerrar", "ahora no", "no gracias", "más tarde", "omitir", "cancelar", "atrás", "volver",
        "fermer", "pas maintenant", "non merci", "plus tard", "ignorer", "passer", "annuler", "retour",
        "sluiten", "niet nu", "nee bedankt", "later", "overslaan", "annuleren", "terug"),
    _both(MENU,
        "menu", "open menu", "main menu", "navigation", "navigation menu", "more options", "more actions",
        "categories", "all categories", "browse",
        "القائمة", "القائمة الرئيسية", "خيارات أخرى", "خيارات إضافية", "الفئات", "الأقسام", "كل الفئات",
        "menú", "abrir menú", "más opciones", "categorías", "todas las categorías",
        "ouvrir le menu", "plus d'options", "catégories", "toutes les catégories",
        "menu openen", "meer opties", "categorieën", "alle categorieën"),
    _both(PAGE,
        "next", "previous", "prev", "next page", "previous page", "older", "newer", "older posts", "newer posts",
        "first page", "last page",
        "التالي", "السابق", "الصفحة التالية", "الصفحة السابقة", "الأقدم", "الأحدث",
        "siguiente", "anterior", "página siguiente", "página anterior",
        "suivant", "précédent", "page suivante", "page précédente",
        "volgende", "vorige", "volgende pagina", "vorige pagina"),
    _both(SEARCH,
        "search", "find", "search button", "submit search", "start search",
        "بحث", "ابحث",
        "buscar", "búsqueda",
        "rechercher", "chercher", "recherche", "lancer la recherche",
        "zoeken", "zoek", extra=2),
)

# What a harmless verb must not stand beside ("Close account", "Cancel order", "Hide payment details").
_NOT_HARMLESS_THINGS = _inside(
    "account", "order", "orders", "subscription", "membership", "booking", "reservation", "payment", "payments",
    "card", "password", "notifications", "cart", "basket", "bag", "plan", "appointment", "meeting", "event", "profile",
    "terms", "cookies", "all cookies", "consent", "permission", "permissions", "ticket", "tickets", "trial",
    "حساب", "طلب", "اشتراك", "عضوية", "حجز", "دفع", "بطاقة", "كلمة المرور", "الإشعارات", "السلة", "موعد", "اجتماع",
    "الشروط", "ملفات تعريف الارتباط", "تذكرة",
    "cuenta", "pedido", "suscripción", "membresía", "reserva", "pago", "tarjeta", "contraseña", "notificaciones",
    "carrito", "cesta", "cita", "reunión", "términos",
    "compte", "commande", "abonnement", "adhésion", "réservation", "paiement", "carte", "mot de passe",
    "notifications", "panier", "rendez-vous", "réunion", "conditions",
    "bestelling", "abonnement", "lidmaatschap", "boeking", "reservering", "betaling", "kaart", "wachtwoord",
    "meldingen", "winkelwagen", "winkelmand", "afspraak", "vergadering", "voorwaarden")

# Sensitive words beyond the safety gate's own (``safety.RISK_WORDS``: pay, delete, send, sign in), anywhere in a label.
_SENSITIVE: tuple[tuple[PressClass, re.Pattern[str]], ...] = (
    (PAY, _inside(
        "add to cart", "add to basket", "add to bag", "buy now", "buy", "book", "book now", "reserve", "order", "rent",
        "upgrade", "get premium", "go premium", "start free trial", "start trial", "free trial", "bid", "place bid",
        "tip", "top up", "redeem", "cart", "basket", "checkout",
        "أضف إلى السلة", "إضافة إلى السلة", "أضف للسلة", "احجز", "حجز", "اطلب", "اطلب الآن", "ترقية", "السلة",
        "añadir al carrito", "agregar al carrito", "añadir a la cesta", "reservar", "pedir", "alquilar", "mejorar",
        "ajouter au panier", "réserver", "louer", "essai gratuit",
        "in winkelwagen", "toevoegen aan winkelwagen", "in winkelmand", "reserveren", "boeken", "huren", "upgraden")),
    (DELETE, _inside(
        "clear", "clear all", "reset", "archive", "block", "unfriend", "leave", "leave group", "revoke", "wipe",
        "trash", "move to trash", "cancel subscription", "cancel order", "cancel booking", "cancel membership",
        "مسح الكل", "إعادة تعيين", "أرشفة", "حظر", "مغادرة", "إلغاء الاشتراك", "إلغاء الطلب", "إلغاء الحجز",
        "limpiar", "restablecer", "archivar", "bloquear", "abandonar", "cancelar suscripción", "cancelar pedido",
        "réinitialiser", "archiver", "bloquer", "vider", "quitter", "annuler l'abonnement", "annuler la commande",
        "wissen", "resetten", "archiveren", "blokkeren", "verlaten", "abonnement opzeggen", "bestelling annuleren")),
    (SEND, _inside(
        "share", "comment", "reply", "tweet", "repost", "retweet", "message", "contact", "contact seller", "apply now",
        "rsvp", "invite", "like", "dislike", "upvote", "downvote", "follow", "unfollow", "react", "rate", "review",
        "write a review", "report", "flag", "vote", "join", "join now", "going", "interested", "ask", "request",
        "مشاركة", "شارك", "تعليق", "علق", "رد", "إعجاب", "أعجبني", "متابعة", "تابع", "تقييم", "قيم", "إبلاغ", "تصويت",
        "صوت", "انضم", "انضمام", "دعوة", "راسل", "تواصل",
        "compartir", "comentar", "responder", "me gusta", "seguir", "valorar", "denunciar", "reportar", "votar",
        "unirse", "invitar", "contactar", "solicitar",
        "partager", "commenter", "répondre", "j'aime", "suivre", "noter", "signaler", "voter", "rejoindre",
        "inviter", "contacter", "demander",
        "delen", "reageren", "beantwoorden", "vind ik leuk", "volgen", "beoordelen", "melden", "stemmen",
        "deelnemen", "uitnodigen", "contact opnemen", "aanvragen", "plaatsen")),
    (TERMS, _inside(
        "accept", "accept all", "accept cookies", "accept all cookies", "allow all", "allow cookies",
        "allow all cookies", "agree", "i agree", "i accept", "agree and continue", "accept and continue",
        "yes, i agree", "i understand", "consent", "i consent", "accept terms",
        "قبول", "اقبل", "أوافق", "موافق", "قبول الكل", "موافقة", "السماح للكل", "قبول ملفات تعريف الارتباط",
        "aceptar", "aceptar todo", "aceptar todas", "acepto", "de acuerdo", "estoy de acuerdo", "permitir todas",
        "accepter", "tout accepter", "j'accepte", "d'accord", "autoriser tout", "tout autoriser",
        "accepteren", "alles accepteren", "akkoord", "ik ga akkoord", "alles toestaan")),
    (ACCOUNT, _inside(
        "sign out", "log out", "logout", "signout", "sign up", "signup", "register", "create account",
        "create an account", "switch account", "save", "save changes", "update", "apply", "apply changes", "confirm",
        "enable", "disable", "turn on", "turn off", "allow", "deny", "verify", "connect", "disconnect", "link account",
        "change password", "reset password", "forgot password", "edit profile", "authorize", "authorise", "grant",
        "continue with google", "continue with apple", "continue with facebook", "continue with microsoft",
        "notify me", "remind me", "subscribe", "unsubscribe", "opt in", "opt out", "set as default",
        "تسجيل الخروج", "خروج", "إنشاء حساب", "تسجيل", "سجل", "حفظ", "تحديث", "تطبيق", "تأكيد", "تفعيل", "تعطيل",
        "السماح", "ربط", "تغيير كلمة المرور", "نسيت كلمة المرور", "إلغاء الاشتراك", "أبلغني", "ذكرني",
        "cerrar sesión", "salir", "registrarse", "crear cuenta", "guardar", "actualizar", "aplicar", "confirmar",
        "activar", "desactivar", "permitir", "conectar", "desconectar", "cambiar contraseña", "avísame",
        "darse de baja", "cancelar suscripción",
        "se déconnecter", "déconnexion", "s'inscrire", "créer un compte", "enregistrer", "sauvegarder",
        "mettre à jour", "appliquer", "confirmer", "activer", "désactiver", "autoriser", "connecter", "déconnecter",
        "se désabonner", "s'abonner", "me prévenir",
        "uitloggen", "afmelden", "registreren", "account aanmaken", "opslaan", "bijwerken", "toepassen", "bevestigen",
        "inschakelen", "uitschakelen", "toestaan", "verbinden", "uitschrijven", "wachtwoord wijzigen")),
    (DOWNLOAD, _inside(
        "download", "export", "save as", "install", "get the app", "get app",
        "تنزيل", "تحميل", "تثبيت", "تصدير",
        "descargar", "instalar", "exportar",
        "télécharger", "installer", "exporter",
        "downloaden", "installeren", "exporteren")),
)
_CANCELS = _inside(  # ending something that was ordered or joined ("order" alone is a purchase)
    "cancel order", "cancel subscription", "cancel booking", "cancel membership", "cancel reservation", "cancel plan",
    "إلغاء الاشتراك", "إلغاء الطلب", "إلغاء الحجز", "cancelar suscripción", "cancelar pedido", "cancelar reserva",
    "annuler l'abonnement", "annuler la commande", "annuler la réservation", "abonnement opzeggen",
    "bestelling annuleren", "boeking annuleren")
_GATE = {"pay": PAY, "delete": DELETE, "send": SEND, "credentials": ACCOUNT}  # the safety gate's own words

# What a page calls the part that holds its filters or its sorting (a parent's name, in the page's structure).
_FILTER_PART = _inside("filter", "filters", "refine", "refinements", "facets", "sort", "sort by", "sorting",
                       "تصفية", "فلاتر", "الفلاتر", "ترتيب", "فرز", "filtros", "filtrar", "ordenar", "filtres",
                       "filtrer", "trier", "tri", "filteren", "sorteren", "sorteer")
# An address that does something when it is opened.
_ACTION_PATH = (
    (ACCOUNT, re.compile(r"(?:^|[/_\-.=?&])(?:log[_\-]?out|sign[_\-]?out|logoff|unsubscribe|optout|opt[_\-]out|"
                         r"disconnect|deactivate)(?:$|[/_\-.=?&])")),
    (DELETE, re.compile(r"(?:^|[/_\-.=?&])(?:delete|remove|destroy|trash|cancel[_\-]?(?:order|subscription))"
                        r"(?:$|[/_\-.=?&])")),
    (PAY, re.compile(r"(?:^|[/_\-.=?&])(?:add[_\-]?to[_\-]?(?:cart|basket|bag)|addtocart|buy[_\-]?now|purchase|"
                     r"place[_\-]?order|one[_\-]?click)(?:$|[/_\-.=?&])")),
    (SEND, re.compile(r"(?:^|[/_\-.=?&])(?:vote|upvote|downvote|like|follow|share|report|rsvp)(?:$|[/_\-.=?&])")),
)
# A link to a program, a script or an installer: opening it downloads the file.
_PROGRAM_FILE = re.compile(r"\.(?:exe|msi|msix|appx|bat|cmd|ps1|vbs|scr|com|jar|apk|dmg|pkg|deb|rpm|iso|reg|lnk|hta)$")
# "Apply" in a page's filters shows the list again with them; anywhere else it may save something.
_APPLY = _whole("apply", "apply filters", "apply filter", "update results", "show results", "see results",
                "تطبيق", "تطبيق الفلاتر", "عرض النتائج", "aplicar", "aplicar filtros", "ver resultados",
                "appliquer", "appliquer les filtres", "voir les résultats", "toepassen", "filters toepassen",
                "resultaten tonen")
_WEB_SCHEMES = ("http", "https")
_STATEFUL_ROLES = ("checkbox", "radio", "row", "combobox", "button", "menuitem", "slider")


def _sensitive_in(label: str, role: str) -> PressClass | None:
    """The sensitive class the words of ``label`` name, or None. Terms come before the account words they hold
    ("Allow all" is consent, "Allow" alone is a setting)."""
    if _CANCELS.search(label):
        return DELETE
    for cls in (TERMS, PAY):
        if next(p for c, p in _SENSITIVE if c is cls).search(label):
            return cls
    gate = safety.label_risk(label, role if role in ("button", "menuitem", "link", "checkbox", "radio", "tab",
                                                     "combobox") else "button")
    if gate:
        return _GATE.get(gate, UNKNOWN)
    for cls, pattern in _SENSITIVE:
        if pattern.search(label):
            return cls
    return None


def _harmless_phrase(label: str) -> PressClass | None:
    """The harmless class whose phrase the label IS; None when it is not one, or when the few words around the
    phrase name something that is not harmless ("Show more payment options")."""
    for cls, exact, _loose in _HARMLESS:
        if exact.match(label):
            return cls
    for cls, _exact, loose in _HARMLESS:
        m = loose.match(label) if loose is not None else None
        if not m:
            continue
        rest = " ".join(m.groupdict().get(k) or "" for k in ("a", "b")).strip()
        if rest and (_NOT_HARMLESS_THINGS.search(rest) or _sensitive_in(rest, "button") is not None):
            return None
        return cls
    return None


def address_class(address: str) -> PressClass | None:
    """What opening ``address`` does when the address itself names an action (sign out, delete, add to a basket)."""
    try:
        parts = urlsplit(str(address or ""))
    except ValueError:
        return UNKNOWN
    text = unquote(f"{parts.path}?{parts.query}").lower()
    if _PROGRAM_FILE.search(unquote(parts.path).lower()):
        return DOWNLOAD
    for cls, pattern in _ACTION_PATH:
        if pattern.search(text):
            return cls
    return None


def classify_press(role: str, name: str, *, address: str = "", parents: Iterable[tuple[str, str]] = (),
                   page_url: str = "", expands: bool = False, fields: int = 0) -> Verdict:
    """The class of one press. ``role`` and ``name`` are the control's own; ``address`` a link's; ``parents`` the
    (role, name) of what it sits in, nearest first; ``page_url`` the page's address; ``expands``: it has an expanded
    and a collapsed state; ``fields``: how many fields the page has that are not its search box (a "Next" beside a
    form is not the next page of a list)."""
    role = str(role or "").lower()
    label = _label(name)
    if not label:
        return Verdict(UNKNOWN, "it has no words")
    protected = allow_all.url_category(page_url)
    parents = list(parents)[:6]
    in_filters = any(_FILTER_PART.search(_label(n)) for _r, n in parents)
    if _APPLY.match(label) and role != "link" and not protected and (in_filters or _FILTER_PART.search(label)):
        return Verdict(FILTER, "it applies the page's filters")
    phrase = _harmless_phrase(label)
    if phrase is None:
        found = _sensitive_in(label, role)
        if found is None and _NOT_HARMLESS_THINGS.search(label) and role != "link" and not expands:
            found = UNKNOWN
        if found is not None:
            return Verdict(found, "its own words")
    if role == "link":
        try:
            scheme = urlsplit(str(address or "")).scheme.lower()
        except ValueError:
            scheme = ""
        if scheme in _WEB_SCHEMES:
            acts = address_class(address)
            if acts is not None:
                return Verdict(acts, "its address names an action")
            return Verdict(OPEN, "a link with a web address")
        if phrase is None:
            return Verdict(UNKNOWN, "a link without a web address")
    if phrase in (PAGE, SEARCH) and (protected or (phrase is PAGE and fields > 0 and role != "link")):
        if protected == allow_all.MONEY:
            return Verdict(PAY, "the page is a checkout or payment page")
        if protected == allow_all.CREDENTIALS:
            return Verdict(ACCOUNT, "the page is a sign-in page")
        return Verdict(UNKNOWN, "it stands beside a form, so it may send it")
    if role == "tab":
        return Verdict(TAB, "a tab of the page")
    if role in _STATEFUL_ROLES and in_filters:
        return Verdict(FILTER, "it sits in the page's filters or sorting")
    if phrase is not None:
        return Verdict(phrase, "its words are exactly a harmless control's")
    if expands and role in ("button", "combobox", "menuitem", "row"):
        return Verdict(EXPAND, "it only opens and closes something")
    return Verdict(UNKNOWN, "nothing says what it does")


# The same control in five languages, so that "اضغط بحث" finds a page's "Search" button. Each line is one control.
_SAME: tuple[re.Pattern[str], ...] = tuple(_whole(*words, extra=1) for words in (
    ("search", "find", "بحث", "ابحث", "buscar", "rechercher", "chercher", "zoeken", "zoek"),
    ("close", "إغلاق", "أغلق", "cerrar", "fermer", "sluiten"),
    ("cancel", "إلغاء", "cancelar", "annuler", "annuleren"),
    ("next", "التالي", "siguiente", "suivant", "volgende"),
    ("previous", "prev", "السابق", "anterior", "précédent", "vorige"),
    ("back", "go back", "رجوع", "العودة", "atrás", "volver", "retour", "terug"),
    ("menu", "القائمة", "menú", "menu"),
    ("show more", "see more", "more", "load more", "المزيد", "عرض المزيد", "mostrar más", "ver más", "más",
     "afficher plus", "voir plus", "plus", "meer", "meer tonen", "toon meer"),
    ("show less", "see less", "less", "عرض أقل", "mostrar menos", "ver menos", "afficher moins", "voir moins",
     "minder tonen", "toon minder"),
    ("play", "تشغيل", "reproducir", "lire", "lecture", "afspelen"),
    ("pause", "إيقاف مؤقت", "pausar", "pausa", "pauzeren", "pauze"),
    ("sort", "sort by", "ترتيب", "ترتيب حسب", "فرز", "ordenar", "ordenar por", "trier", "trier par", "sorteren",
     "sorteer op"),
    ("filter", "filters", "تصفية", "فلتر", "فلاتر", "filtrar", "filtros", "filtrer", "filtres", "filteren"),
    ("accept", "accept all", "قبول", "قبول الكل", "موافق", "aceptar", "aceptar todo", "accepter", "tout accepter",
     "accepteren", "alles accepteren"),
    ("reject", "reject all", "decline", "رفض", "رفض الكل", "rechazar", "rechazar todo", "refuser", "tout refuser",
     "weigeren", "alles weigeren"),
    ("sign in", "log in", "login", "تسجيل الدخول", "دخول", "iniciar sesión", "acceder", "se connecter", "connexion",
     "inloggen", "aanmelden"),
    ("sign out", "log out", "logout", "تسجيل الخروج", "خروج", "cerrar sesión", "se déconnecter", "déconnexion",
     "uitloggen", "afmelden"),
    ("send", "إرسال", "أرسل", "enviar", "envoyer", "verzenden", "versturen"),
    ("save", "حفظ", "guardar", "enregistrer", "sauvegarder", "opslaan"),
    ("delete", "remove", "حذف", "إزالة", "eliminar", "borrar", "supprimer", "verwijderen"),
    ("add to cart", "add to basket", "add to bag", "أضف إلى السلة", "إضافة إلى السلة", "añadir al carrito",
     "agregar al carrito", "ajouter au panier", "in winkelwagen", "toevoegen aan winkelwagen"),
    ("buy", "buy now", "شراء", "اشتر", "اشتر الآن", "comprar", "acheter", "kopen", "nu kopen"),
    ("download", "تنزيل", "تحميل", "descargar", "télécharger", "downloaden"),
    ("share", "مشاركة", "شارك", "compartir", "partager", "delen"),
    ("settings", "الإعدادات", "إعدادات", "configuración", "ajustes", "paramètres", "instellingen"),
    ("add", "إضافة", "أضف", "añadir", "agregar", "ajouter", "toevoegen"),
    ("continue", "متابعة", "استمرار", "continuar", "continuer", "doorgaan", "verder"),
    ("ok", "okay", "حسنا", "موافق", "aceptar", "d'accord", "oké"),
))


def same_control(a: str, b: str) -> bool:
    """Are these the words of the same control, in two languages ("بحث" and "Search")? Both folded labels."""
    return any(p.match(a) and p.match(b) for p in _SAME)


# --------------------------------------------------------------------------- fields

# What a field is for, by the words of its label (or of the user's request for it).
PURPOSES: dict[str, re.Pattern[str]] = {
    "search": _inside("search", "search box", "search field", "search bar", "find", "query",
                      "بحث", "ابحث", "مربع البحث", "خانة البحث", "buscar", "búsqueda", "buscador",
                      "rechercher", "recherche", "chercher", "zoeken", "zoek", "zoekveld", "zoekbalk"),
    "email": _inside("email", "e-mail", "email address", "mail", "البريد الإلكتروني", "البريد", "الإيميل", "ايميل",
                     "correo", "correo electrónico", "courriel", "adresse e-mail", "e-mailadres", "mailadres"),
    "first name": _inside("first name", "given name", "forename", "الاسم الأول", "nombre", "prénom", "voornaam"),
    "last name": _inside("last name", "surname", "family name", "اسم العائلة", "الاسم الأخير", "apellido",
                         "apellidos", "nom de famille", "achternaam"),
    "name": _inside("name", "full name", "your name", "الاسم", "الاسم الكامل", "nombre completo", "nom",
                    "nom complet", "naam", "volledige naam"),
    "phone": _inside("phone", "phone number", "mobile", "telephone", "tel", "الهاتف", "رقم الهاتف", "الجوال",
                     "رقم الجوال", "teléfono", "móvil", "téléphone", "portable", "telefoon", "telefoonnummer", "mobiel"),
    "address": _inside("address", "street", "street address", "city", "town", "postcode", "postal code", "zip",
                       "zip code", "country", "state", "province", "العنوان", "المدينة", "الرمز البريدي", "الدولة",
                       "dirección", "calle", "ciudad", "código postal", "país", "adresse", "rue", "ville",
                       "code postal", "pays", "adres", "straat", "stad", "woonplaats", "postcode", "land"),
    "birth": _inside("date of birth", "birthday", "birth date", "dob", "تاريخ الميلاد", "fecha de nacimiento",
                     "date de naissance", "geboortedatum"),
    "message": _inside("message", "comment", "comments", "your message", "note", "notes", "feedback", "question",
                       "الرسالة", "رسالتك", "تعليق", "ملاحظات", "mensaje", "comentario", "comentarios", "nota",
                       "commentaire", "remarque", "bericht", "opmerking", "opmerkingen", "vraag"),
    "username": _inside("username", "user name", "login", "اسم المستخدم", "usuario", "nombre de usuario",
                        "identifiant", "nom d'utilisateur", "gebruikersnaam"),
    "date": _inside("date", "check in", "check-in", "check out", "check-out", "departure", "arrival",
                    "التاريخ", "تاريخ", "fecha", "datum"),
    "quantity": _inside("quantity", "qty", "amount", "number of", "الكمية", "العدد", "cantidad", "quantité",
                        "nombre de", "aantal", "hoeveelheid"),
}
_FULL_NAME = _inside("full name", "your name", "الاسم الكامل", "nombre completo", "nom complet", "volledige naam")
PERSONAL = frozenset({"email", "first name", "last name", "name", "phone", "address", "birth", "username"})

_SECRET_WORDS = _inside(
    "password", "passcode", "passphrase", "pin", "pin code", "otp", "one-time code", "one time code",
    "one-time password", "verification code", "security code", "authentication code", "auth code", "2fa", "code",
    "cvv", "cvc", "cvv2", "card number", "credit card", "debit card", "card", "expiry", "expiration", "iban",
    "account number", "routing number", "sort code", "ssn", "social security", "national id", "passport number",
    "secret", "secret answer", "security answer", "api key", "token", "recovery code", "seed phrase",
    "كلمة المرور", "كلمة السر", "الرقم السري", "رمز التحقق", "رمز الأمان", "كود التحقق", "رقم البطاقة", "الرمز",
    "رمز", "رقم الحساب", "رقم الهوية", "رقم جواز السفر",
    "contraseña", "clave", "código de verificación", "código de seguridad", "número de tarjeta", "tarjeta",
    "código", "número de cuenta",
    "mot de passe", "code de vérification", "code de sécurité", "numéro de carte", "code secret", "carte",
    "numéro de compte",
    "wachtwoord", "verificatiecode", "beveiligingscode", "kaartnummer", "pincode", "rekeningnummer")


def purposes(text: Any) -> set[str]:
    """What a field's label (or the user's words for a field) says it is for."""
    label = _label(str(text or ""))
    out = {name for name, pattern in PURPOSES.items() if label and pattern.search(label)}
    # The narrower purpose wins: "email address" is not a street, "last name" is not any name.
    if "email" in out:
        out.discard("address")
    if "birth" in out:
        out.discard("date")
    if "username" in out:
        out -= {"first name", "name"}
    if _FULL_NAME.search(label):
        out -= {"first name", "last name"}
    elif out & {"first name", "last name"}:
        out.discard("name")
    return out


# Codes anybody may know: a field for one of these is an ordinary field (a bare "code" stays a secret one).
_OPEN_CODES = _inside(
    "postal code", "post code", "zip code", "promo code", "promotional code", "discount code", "coupon code",
    "voucher code", "country code", "area code", "dialing code", "dialling code", "referral code", "product code",
    "الرمز البريدي", "رمز بريدي", "رمز الخصم", "كود الخصم", "رمز القسيمة", "رمز الدولة", "رمز البلد", "رمز المنطقة",
    "código postal", "código de descuento", "código promocional", "código de cupón", "código de país",
    "código del país", "código de área",
    "code postal", "code promo", "code promotionnel", "code de réduction", "code pays", "code du pays",
    "code de parrainage")


def secret_field(name: Any, automation_id: Any = "") -> bool:
    """Does this field hold a password, a code, a card or account number? Voxling never types into one."""
    if _SECRET_WORDS.search(_OPEN_CODES.sub(" ", _label(str(name or "")))):
        return True
    try:
        from voxling.win.uia import looks_secret

        return bool(looks_secret(str(name or ""), str(automation_id or "")))
    except Exception:  # noqa: BLE001 - not known here: the words above decide
        return False


def secret_text(text: Any) -> bool:
    """Is ``text`` itself a card number, a bank account number, a key or a password Voxling knows?"""
    return allow_all.text_category(str(text or "")) in (allow_all.MONEY, allow_all.CREDENTIALS)


_EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
_PHONE = re.compile(r"(?<!\d)\+?\d[\d\s().\-]{7,}\d(?!\d)")


def personal_text(text: Any) -> bool:
    text = str(text or "")
    return bool(_EMAIL.search(text) or _PHONE.search(text) or allow_all.text_category(text))


def classify_submit(field_name: str, text: str, *, searching: bool, page_url: str = "") -> Verdict:
    """The class of typing into a field and sending it. Only a search box's own search is harmless, and not on a
    checkout or sign-in page."""
    if searching and not allow_all.url_category(page_url) and not (purposes(field_name) & PERSONAL):
        return Verdict(SEARCH, "the site's own search box")
    return Verdict(FORM, "it sends a form" + (" with personal data" if personal_text(text) or
                                               purposes(field_name) & PERSONAL else ""))


# --------------------------------------------------------------------------- cookie banners

COOKIE_WORDS = _inside("cookie", "cookies", "consent", "gdpr", "privacy preferences", "privacy settings", "tracking",
                       "ملفات تعريف الارتباط", "الكوكيز", "كوكيز", "الخصوصية",
                       "consentimiento", "privacidad", "témoins", "consentement", "confidentialité",
                       "toestemming", "privacy", "privacyvoorkeuren")
# The private choices of a banner, the most private first.
REFUSALS: tuple[re.Pattern[str], ...] = (
    _whole("reject all", "reject", "decline all", "decline", "refuse all", "refuse", "deny all", "deny", "disagree",
           "do not accept", "don't accept", "reject cookies", "reject all cookies", "decline cookies",
           "reject optional cookies", "reject non-essential", "reject non-essential cookies", "do not consent",
           "رفض", "رفض الكل", "أرفض", "عدم القبول", "رفض ملفات تعريف الارتباط",
           "rechazar", "rechazar todo", "rechazar todas", "denegar", "no aceptar",
           "refuser", "tout refuser", "refuser tout", "ne pas accepter",
           "weigeren", "alles weigeren", "afwijzen", "alles afwijzen", "niet accepteren", extra=1),
    _whole("necessary only", "only necessary", "essential only", "only essential", "required only", "only required",
           "use necessary cookies only", "necessary cookies only", "strictly necessary", "strictly necessary only",
           "allow necessary only", "accept necessary only", "accept only necessary", "only essential cookies",
           "essential cookies only", "accept only essential", "allow essential only",
           "الضرورية فقط", "الضروري فقط", "ملفات تعريف الارتباط الضرورية فقط",
           "solo necesarias", "solo las necesarias", "solo esenciales", "aceptar solo necesarias",
           "uniquement les nécessaires", "nécessaires uniquement", "cookies essentiels uniquement",
           "alleen noodzakelijke", "alleen noodzakelijk", "alleen essentiële", "alleen functionele", extra=1),
    _whole("continue without accepting", "continue without agreeing", "continue without consent",
           "المتابعة بدون قبول", "المتابعة دون قبول", "continuar sin aceptar", "continuer sans accepter",
           "doorgaan zonder accepteren", "doorgaan zonder te accepteren"),
)
ACCEPTS = next(p for c, p in _SENSITIVE if c is TERMS)
# The user's own words: did they ask about a cookie banner, and did they say to accept?
ASKED_ABOUT_BANNER = _inside("cookie", "cookies", "banner", "popup", "pop-up", "pop up", "consent", "notice",
                             "cookiemelding", "cookiebanner", "cookiewall", "cookievenster", "cookiepopup",
                             "كوكيز", "الكوكيز", "ملفات تعريف الارتباط", "البانر", "النافذة", "الإشعار", "الرسالة",
                             "aviso", "ventana", "bandeau", "bannière", "fenêtre", "melding", "venster")
ASKED_TO_ACCEPT = _inside("accept", "allow", "agree", "اقبل", "قبول", "وافق", "موافق", "اسمح",
                          "acepta", "aceptar", "permite", "permitir", "accepte", "accepter", "autorise", "autoriser",
                          "accepteer", "accepteren", "toestaan", "akkoord")


def refusal_rank(name: str) -> int:
    """How private a banner's choice is: 0 the most private ("Reject all"), 1 "Necessary only", 2 "Continue
    without accepting"; -1 when it is not a refusal."""
    label = _label(name)
    return next((n for n, pattern in enumerate(REFUSALS) if pattern.match(label)), -1)


def asked(pattern: re.Pattern[str], request: Any) -> bool:
    return bool(pattern.search(_label(str(request or ""))))
