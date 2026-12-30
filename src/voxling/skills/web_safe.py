"""What a press or a typed value on a web page may do, decided before it happens (``web.press``, ``web.type``).

These skills work in the user's own, signed-in browser. So the rule is strict, and it leans one way: a press or a
typed value runs without a question ONLY when everything agrees that it is harmless. Everything else asks.

Every press gets one **class** from ``CLASSES``. A class is either

* **harmless**: it only changes what the page shows and can be put back by pressing again or going back; or
* **asking**: it could pay, order, send, post, sign in or out, delete, save a setting, accept terms, download, send a
  form or put personal details into a page. It asks the user first, every time, with a permission kind
  (``core.standing``) that can never be allowed for good, and with a question kind the app asks in its own voice.

Anything this table cannot place is ``unknown``, which asks. There is no third way out: every function here returns
a member of ``CLASSES`` for whatever it is given.

A press is harmless only when ALL of this holds (``classify_press``):

a. **Its own words.** The control's name is wholly made of the words of one harmless control (``_TABLE``): one of
   its phrases ("show more", "sort by", "next page"), and around it only words that list knows ("show more
   reviews"). One word the list does not know ("Add 1 more", "Mute Dana", "Get latest version") and it is not
   harmless. Words that name something that asks ("Buy now", "Delete", "Sign out", "Accept all") give that class.
b. **Its role fits.** A checkbox called "Search" or a radio button called "Next" is not that control.
c. **The page's structure does not say otherwise, and confirms where the words alone are not enough.** A part of
   the page it sits in that is named for something that asks contradicts it. "Close" and "Cancel" are harmless
   only inside a dialog they close; "Play" and "Pause" only on a media player's own controls; a sort order
   ("Newest") only inside a part the page calls its sorting. Structure only ever confirms a harmless reading: it
   never makes one (a tab called "Approve" is not harmless because it is a tab).
d. **The page is known and not protected.** No address, a checkout, payment, transfer, sign-in, account, settings,
   admin or compose address, or a page with a card, amount, recipient or password field: everything asks. A page
   whose form holds text makes every button ask (any button of a form may send it), and "Next" beside anything
   that takes an answer asks.
e. **A link's address passes the gate ``web.pick`` uses** (``web_go._may_open``), is another page than this one,
   and names no action. The address must be that very link's, read from the page.

Words on the page never make a press harmless by saying so. A password, a code, a card or identity number is never
typed (``secret_field``, ``secret_text``, ``code_field``): the user types those.

Five languages: English, Arabic, Spanish, French and Dutch. Pure Python, no Qt, no machine access.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, Iterable
from urllib.parse import parse_qsl, unquote, urlsplit

from voxling.core import allow_all, safety, standing
from voxling.core.text import N_

from .web_page import _label

# --------------------------------------------------------------------------- the classes


@dataclass(frozen=True)
class PressClass:
    id: str
    harmless: bool
    does: str  # plain English for the model's result: what a press of this class does
    permission: str = ""  # asking only: the permission kind of its question (``standing.KINDS``; never allowable)
    area: str = ""  # asking only: the protected area that keeps it asking under "Allow everything" (``allow_all``)
    reason: str = ""  # asking only: the question's text, with {name} and {site}
    kind: str = ""  # asking only: the question's kind; every one is asked in the app's own voice (``app_voice``)


def _harmless(id_: str, does: str) -> PressClass:
    return PressClass(id_, True, does)


WEB = "privacy"  # the question kind of a step that sends, deletes, agrees or is not known: one of the kinds the
# app asks in its own voice (``app_voice.GUARDED``), and none that a setting skips (``runner.SKIPPABLE_KINDS``)

OPEN = _harmless("open", "opens a page")
EXPAND = _harmless("expand", "shows more or less of the page")
TAB = _harmless("tab", "switches a tab of the page")
SORT = _harmless("sort", "sorts what the page lists")
FILTER = _harmless("filter", "filters what the page lists")
MEDIA = _harmless("media", "plays, pauses or changes how a video or sound plays")
CLOSE = _harmless("close", "closes a box")
BANNER = _harmless("banner", "closes a cookie banner with its most private choice")
MENU = _harmless("menu", "opens a menu")
PAGE = _harmless("page", "goes to another page of the same list")
SEARCH = _harmless("search", "runs the site's own search")
FILL = _harmless("fill", "puts text into a field without sending it")

PAY = PressClass("pay", False, "may pay, order, book or add to a basket", standing.PAY.id, allow_all.MONEY,
                 N_('This presses "{name}" on {site}, which may pay, order, book or add to a basket.'),  # tr: a question before Voxling presses a button on a website
                 "pay")
SEND = PressClass("send", False, "may send, post or share something", standing.SEND.id, allow_all.SENSITIVE,
                  N_('This presses "{name}" on {site}, which may send, post or share something.'),  # tr: a question before Voxling presses a button on a website
                  WEB)
FORM = PressClass("form", False, "sends a form to the site", standing.SEND.id, allow_all.SENSITIVE,
                  N_('This sends "{text}" from the field "{name}" to {site}.'),  # tr: a question before Voxling submits a form on a website; {text} is what was typed, {name} the field's label
                  WEB)
DETAILS = PressClass("details", False, "puts personal details into a page", standing.SEND.id, allow_all.SENSITIVE,
                     N_('This types "{text}" into the field "{name}" on {site}.'),  # tr: a question before Voxling types personal details into a website; {name} is the field's label
                     WEB)
DELETE = PressClass("delete", False, "may delete or reset something", standing.DELETE.id, allow_all.SECURITY,
                    N_('This presses "{name}" on {site}, which may delete or reset something.'),  # tr: a question before Voxling presses a button on a website
                    WEB)
ACCOUNT = PressClass("account", False, "may sign in or out, or save a change to the account or its settings",
                     standing.SETTINGS.id, allow_all.SECURITY,
                     N_('This presses "{name}" on {site}, which may sign in or out, or change the account or its '
                        'settings.'),  # tr: a question before Voxling presses a button on a website
                     "credentials")
TERMS = PressClass("terms", False, "accepts terms or gives consent", standing.AGREE.id, allow_all.SECURITY,
                   N_('This presses "{name}" on {site}, which accepts terms or gives consent.'),  # tr: a question before Voxling presses a button on a website
                   WEB)
DOWNLOAD = PressClass("download", False, "may download or install a file", standing.INSTALL.id, allow_all.INSTALLS,
                      N_('This presses "{name}" on {site}, which may download or install a file.'),  # tr: a question before Voxling presses a button on a website
                      "install")
UNKNOWN = PressClass("unknown", False, "does something Voxling cannot tell from the page", standing.UNCLEAR.id,
                     allow_all.UNCLEAR,
                     N_('Voxling cannot tell what "{name}" on {site} does, so it asks first.'),  # tr: a question before Voxling presses a button on a website
                     WEB)

CLASSES: dict[str, PressClass] = {c.id: c for c in (
    OPEN, EXPAND, TAB, SORT, FILTER, MEDIA, CLOSE, BANNER, MENU, PAGE, SEARCH, FILL,
    PAY, SEND, FORM, DETAILS, DELETE, ACCOUNT, TERMS, DOWNLOAD, UNKNOWN)}

# A press of a button on a page whose form holds text: any button of a form may send it.
PRESS_FORM = N_('This presses "{name}" on {site}, which may send the form on the page.')  # tr: a question before Voxling presses a button on a website
# More of a question, said after its first sentence.
WHICH = N_('It is number {n} of the {count} controls on the page with these words, next to "{near}".')  # tr: part of a question before Voxling presses a button on a website
WHICH_PLAIN = N_("It is number {n} of the {count} controls on the page with these words.")  # tr: part of a question before Voxling presses a button on a website
IN_LIST = N_('It is an option of the list "{field}".')  # tr: part of a question before Voxling chooses an option on a website
HOLDS = N_("The form on the page holds: {fields}.")  # tr: part of a question before Voxling presses a button on a website; {fields} lists each field and what is typed in it


@dataclass(frozen=True)
class Verdict:
    cls: PressClass
    why: str = ""  # plain English: what decided it


def shown(text: Any, limit: int = 60) -> str:
    """A control's own words as a question may show them: one line, no control characters, no quotation marks (the
    question puts its own around them, and words from a page must not close those), cut where they are long."""
    flat = "".join(" " if unicodedata.category(c)[0] == "C" else c for c in str(text or ""))
    flat = re.sub("[\"\u201c\u201d\u201e\u201f\u00ab\u00bb\u2039\u203a`]+", "'", flat)
    flat = " ".join(flat.split())
    return flat if len(flat) <= limit else flat[:limit].rstrip() + "\u2026"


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
    """The label is one of the phrases, with at most ``extra`` more words after or before it."""
    more = r"(?:\s+\w+){0,%d}" % extra if extra else ""
    return re.compile(r"^(?P<a>(?:\w+\s+){0,%d})" % extra + _any(*phrases) + r"(?P<b>" + more + r")$" if extra
                      else r"^" + _any(*phrases) + r"$")


def _bare(token: str) -> str:
    return token[2:] if token.startswith("ال") and len(token) > 4 else token


def _toks(text: Any) -> tuple[str, ...]:
    """The words of a label, folded, an Arabic word without its article."""
    return tuple(_bare(t) for t in _label(str(text or "")).split())


def _set(*words: str) -> frozenset[str]:
    return frozenset(t for w in words for t in _toks(w))


# Words that may stand around a harmless control's phrase: small words, and the things a page lists.
_SMALL = _set(
    "the", "all", "of", "this", "these", "a", "an", "and", "in", "for", "by", "per", "to", "from", "on",
    "كل", "جميع", "هذا", "هذه", "من", "في", "حسب", "إلى", "و",
    "el", "la", "los", "las", "de", "del", "todo", "todos", "todas", "este", "esta", "por", "y", "en",
    "le", "les", "du", "des", "tout", "tous", "toutes", "ce", "cette", "par", "et",
    "het", "een", "alle", "alles", "van", "deze", "dit", "op")
_THINGS = _set(
    "results", "result", "items", "item", "products", "comments", "replies", "reviews", "posts", "articles",
    "stories", "news", "photos", "images", "videos", "pages", "details", "info", "information", "content",
    "contents", "description", "text", "list", "answers", "questions", "entries", "rows", "sections", "categories",
    "topics", "ratings", "specifications", "specs", "features", "table", "transcript", "summary", "jobs", "events",
    "songs", "episodes", "people", "links", "books", "recipes", "hotels", "flights", "listings",
    "نتائج", "نتيجة", "عناصر", "منتجات", "تعليقات", "ردود", "مراجعات", "تقييمات", "منشورات", "مقالات", "أخبار", "صور",
    "فيديوهات", "مقاطع", "صفحات", "تفاصيل", "معلومات", "محتوى", "وصف", "نص", "قائمة", "إجابات", "أسئلة", "أقسام",
    "فئات", "مواضيع", "ملخص",
    "resultados", "productos", "comentarios", "respuestas", "reseñas", "opiniones", "publicaciones", "artículos",
    "noticias", "fotos", "imágenes", "vídeos", "páginas", "detalles", "información", "contenido", "descripción",
    "texto", "lista", "preguntas", "secciones", "categorías", "temas", "resumen",
    "résultats", "produits", "commentaires", "réponses", "avis", "publications", "actualités", "vidéos", "détails",
    "informations", "contenu", "texte", "liste", "catégories", "sujets", "résumé",
    "resultaten", "producten", "reacties", "antwoorden", "beoordelingen", "berichten", "artikelen", "nieuws",
    "afbeeldingen", "informatie", "inhoud", "beschrijving", "tekst", "lijst", "vragen", "secties", "categorieën",
    "onderwerpen", "samenvatting")


@dataclass(frozen=True)
class _Words:
    """The words of one harmless control: its phrases, what may stand around them, and the roles it can have."""

    key: str
    cls: PressClass
    roles: frozenset[str]
    cores: tuple[tuple[str, ...], ...]
    extras: frozenset[str]
    letters: bool = False  # a single letter may stand around it (a player's "Play (k)")

    def reads(self, tokens: tuple[str, ...], more: frozenset[str] = frozenset()) -> bool:
        """Is ``tokens`` wholly this control: one of its phrases, and around it only words this list knows?"""
        for core in self.cores:
            k = len(core)
            for i in range(len(tokens) - k + 1):
                if tokens[i:i + k] != core:
                    continue
                rest = tokens[:i] + tokens[i + k:]
                if all(t.isdigit() or t in self.extras or t in _SMALL or t in more or (self.letters and len(t) == 1)
                       for t in rest):
                    return True
        return False


def _words(key: str, cls: PressClass, roles: tuple[str, ...], cores: tuple[str, ...],
           extras: frozenset[str] = frozenset(), letters: bool = False) -> _Words:
    made = sorted({_toks(c) for c in cores if _toks(c)}, key=lambda c: (-len(c), c))
    return _Words(key, cls, frozenset(roles), tuple(made), extras, letters)


_SHOWING = _set("show", "hide", "toggle", "view", "see", "full", "more", "less",
                "عرض", "إظهار", "إخفاء", "mostrar", "ocultar", "ver", "afficher", "masquer", "voir", "tonen",
                "verbergen", "bekijken")

# The harmless controls. A label must be WHOLLY one of these: a phrase, and around it only words the line knows.
_TABLE: tuple[_Words, ...] = (
    _words("filter", FILTER, ("button", "combobox", "menuitem", "tab"), (
        "filter", "filters", "filter by", "all filters", "more filters", "clear filters", "clear all filters",
        "reset filters", "remove filter", "remove filters", "clear search", "apply filters", "refine",
        "refine results", "show results",
        "تصفية", "فلتر", "فلاتر", "مسح الفلاتر", "تطبيق الفلاتر", "تصفية النتائج", "عرض النتائج",
        "filtrar", "filtros", "borrar filtros", "limpiar filtros", "aplicar filtros", "mostrar resultados",
        "filtrer", "filtres", "effacer les filtres", "appliquer les filtres", "afficher les résultats",
        "filteren", "filter wissen", "filters wissen", "filters toepassen", "resultaten tonen"),
        _THINGS | _SHOWING),
    _words("sort", SORT, ("button", "combobox", "menuitem", "tab"), (
        "sort", "sort by", "sorted by", "order by", "sort order",
        "ترتيب", "ترتيب حسب", "فرز", "فرز حسب",
        "ordenar", "ordenar por", "trier", "trier par", "sorteren", "sorteer op", "sorteren op"),
        _THINGS | _set("price", "date", "name", "rating", "popularity", "relevance", "newest", "oldest", "latest",
                       "low", "high", "first", "last", "ascending", "descending", "recent", "most", "popular", "top",
                       "rated", "best", "match", "new", "z",
                       "السعر", "التاريخ", "الاسم", "التقييم", "الأحدث", "الأقدم", "الأعلى", "الأقل", "الأكثر", "شيوعا",
                       "precio", "fecha", "nombre", "valoración", "relevancia", "recientes", "antiguos", "más",
                       "menor", "mayor", "populares",
                       "prix", "nom", "note", "pertinence", "récents", "anciens", "plus", "croissant", "décroissant",
                       "prijs", "datum", "naam", "beoordeling", "relevantie", "nieuwste", "oudste", "laag", "hoog",
                       "naar", "populairste")),
    # One order of a list ("Newest"): harmless only inside a part the page calls its sorting (``_confirmed``).
    _words("order", SORT, ("button", "menuitem", "radio", "row", "tab"), (
        "newest", "newest first", "oldest", "oldest first", "latest", "most recent", "most popular", "popular",
        "top rated", "best match", "relevance", "most relevant", "price low to high", "price high to low",
        "lowest price", "highest price", "a to z", "z to a",
        "الأحدث", "الأقدم", "الأكثر شيوعا", "الأكثر مشاهدة", "الأعلى تقييما", "السعر من الأقل إلى الأعلى",
        "السعر من الأعلى إلى الأقل", "الأكثر صلة",
        "más recientes", "más antiguos", "más populares", "relevancia", "mejor valorados",
        "precio de menor a mayor", "precio de mayor a menor",
        "plus récents", "plus anciens", "plus populaires", "pertinence", "mieux notés", "prix croissant",
        "prix décroissant",
        "nieuwste", "oudste", "populairste", "relevantie", "best beoordeeld", "prijs laag naar hoog",
        "prijs hoog naar laag"),
        _set("first", "price", "date", "sort", "by", "أولا", "primero", "d'abord", "eerst")),
    _words("expand", EXPAND, ("button", "tab"), (
        "show more", "see more", "view more", "read more", "load more", "more", "show less", "see less", "less",
        "show all", "see all", "view all", "expand", "expand all", "collapse", "collapse all", "details",
        "more details", "transcript", "more results", "continue reading", "more info", "more information",
        "learn more", "table of contents", "full text", "full description",
        "المزيد", "عرض المزيد", "إظهار المزيد", "اقرأ المزيد", "تحميل المزيد", "عرض الكل", "عرض أقل", "التفاصيل",
        "مزيد من التفاصيل", "توسيع", "طي", "مزيد من النتائج", "متابعة القراءة", "جدول المحتويات",
        "mostrar más", "ver más", "leer más", "cargar más", "más", "ver todo", "mostrar menos", "ver menos",
        "detalles", "más detalles", "más información", "más resultados", "seguir leyendo", "tabla de contenidos",
        "afficher plus", "voir plus", "lire la suite", "charger plus", "plus", "voir tout", "afficher moins",
        "voir moins", "détails", "plus de détails", "en savoir plus", "plus de résultats", "table des matières",
        "sommaire",
        "meer", "meer tonen", "toon meer", "lees meer", "meer laden", "alles bekijken", "alles tonen", "minder tonen",
        "toon minder", "meer details", "meer informatie", "meer resultaten", "verder lezen", "inhoudsopgave"),
        _THINGS | _SHOWING),
    _words("media", MEDIA, ("button",), (
        "play", "pause", "resume", "mute", "unmute", "replay", "rewind", "fast forward", "full screen", "fullscreen",
        "exit full screen", "captions", "subtitles", "skip ad", "skip ads", "skip intro", "theater mode",
        "cinema mode",
        "تشغيل", "إيقاف مؤقت", "استئناف", "كتم الصوت", "إلغاء كتم الصوت", "إعادة التشغيل", "ملء الشاشة",
        "تخطي الإعلان", "الترجمة",
        "reproducir", "pausar", "pausa", "reanudar", "silenciar", "activar sonido", "pantalla completa",
        "saltar anuncio", "omitir anuncio", "subtítulos",
        "lire", "lecture", "reprendre", "couper le son", "activer le son", "plein écran", "ignorer l'annonce",
        "passer l'annonce", "sous-titres",
        "afspelen", "pauzeren", "pauze", "hervatten", "dempen", "dempen opheffen", "volledig scherm",
        "advertentie overslaan", "ondertiteling"),
        _set("video", "audio", "sound", "الفيديو", "الصوت", "vídeo", "vidéo", "geluid"), letters=True),
    # What only shuts the box it stands in: harmless inside a dialog, a banner or a menu (``_confirmed``).
    _words("shut", CLOSE, ("button",), (
        "close", "dismiss", "x", "close dialog", "close menu", "close this", "close banner",
        "إغلاق", "أغلق", "cerrar", "fermer", "sluiten"),
        _set("dialog", "window", "popup", "panel", "menu", "banner", "this", "النافذة", "ventana", "fenêtre",
             "venster")),
    # What turns a dialog down: harmless only inside a dialog that says what it is and holds nothing typed.
    _words("decline", CLOSE, ("button",), (
        "cancel", "skip", "later", "not now", "no thanks", "no, thanks", "maybe later", "back", "go back",
        "ليس الآن", "لا شكرا", "لاحقا", "تخطي", "إلغاء", "رجوع", "العودة",
        "ahora no", "no gracias", "más tarde", "omitir", "cancelar", "atrás", "volver",
        "pas maintenant", "non merci", "plus tard", "ignorer", "passer", "annuler", "retour",
        "niet nu", "nee bedankt", "overslaan", "annuleren", "terug")),
    _words("menu", MENU, ("button", "menuitem", "tab"), (
        "menu", "main menu", "navigation", "navigation menu", "site navigation", "more options", "more actions",
        "categories", "all categories",
        "القائمة", "القائمة الرئيسية", "خيارات أخرى", "خيارات إضافية", "الفئات", "الأقسام", "كل الفئات",
        "menú", "más opciones", "categorías", "todas las categorías",
        "plus d'options", "catégories", "toutes les catégories",
        "meer opties", "categorieën", "alle categorieën"),
        _SHOWING | _set("open", "main", "site", "فتح", "abrir", "ouvrir", "openen")),
    _words("page", PAGE, ("button",), (
        "next", "previous", "prev", "next page", "previous page", "older", "newer", "older posts", "newer posts",
        "first page", "last page", "page",
        "التالي", "السابق", "الصفحة التالية", "الصفحة السابقة", "صفحة",
        "siguiente", "anterior", "página siguiente", "página anterior", "página",
        "suivant", "précédent", "page suivante", "page précédente",
        "volgende", "vorige", "volgende pagina", "vorige pagina", "pagina"),
        _THINGS | _set("go", "انتقل", "ir", "aller", "ga")),
    _words("search", SEARCH, ("button",), (
        "search", "find", "search button", "submit search", "start search",
        "بحث", "ابحث", "buscar", "búsqueda", "rechercher", "chercher", "recherche", "lancer la recherche",
        "zoeken", "zoek"),
        _set("site", "الموقع", "sitio", "website")),
    # What a page calls its tabs. Any other name on a tab is not known, and asks.
    _words("tab", TAB, ("tab",), (
        "overview", "description", "details", "reviews", "specifications", "specs", "features", "about", "comments",
        "questions", "answers", "faq", "photos", "images", "videos", "gallery", "related", "summary", "info",
        "information", "all", "news", "home", "popular", "latest", "top", "new", "trending", "discussion", "talk",
        "article", "read", "history", "contents", "shipping", "delivery", "returns", "size guide", "ingredients",
        "nutrition", "ratings", "posts", "media", "replies", "people", "general", "today", "week", "month", "year",
        "upcoming", "past", "recent", "map", "maps", "list", "grid", "table", "chart", "preview", "results", "web",
        "books", "shopping", "for you",
        "نظرة عامة", "الوصف", "التفاصيل", "المراجعات", "التقييمات", "المواصفات", "المميزات", "حول", "التعليقات",
        "الأسئلة", "الصور", "الفيديوهات", "الكل", "الأخبار", "الرئيسية", "الأحدث", "الأكثر شيوعا", "مقالة", "نقاش",
        "الخرائط", "النتائج", "ملخص", "معلومات",
        "resumen", "descripción", "detalles", "reseñas", "opiniones", "especificaciones", "características",
        "acerca de", "comentarios", "preguntas", "fotos", "imágenes", "vídeos", "todo", "todos", "noticias", "inicio",
        "popular", "reciente", "artículo", "discusión", "mapas", "resultados", "información",
        "aperçu", "détails", "avis", "caractéristiques", "spécifications", "à propos", "commentaires", "vidéos",
        "tout", "actualités", "accueil", "populaire", "récent", "cartes", "résultats", "informations",
        "overzicht", "beschrijving", "beoordelingen", "specificaties", "kenmerken", "over", "reacties", "vragen",
        "afbeeldingen", "alles", "nieuws", "populair", "artikel", "overleg", "kaarten", "resultaten",
        "informatie"), _THINGS),
)
_BY_KEY = {w.key: w for w in _TABLE}
_SORTING = (_BY_KEY["sort"], _BY_KEY["filter"])
# "Apply" alone shows a list again with its filters, where the page's own filters hold it; anywhere else it may save.
_APPLY = _words("apply", FILTER, ("button",), ("apply", "done", "update results", "see results", "تطبيق", "تم",
                                               "aplicar", "ver resultados", "appliquer", "voir les résultats",
                                               "toepassen"))

# What a harmless verb must not stand beside ("Close account", "Cancel order", "Hide payment details"), and what a
# part of the page must not be named for.
_NOT_HARMLESS_THINGS = _inside(
    "account", "order", "orders", "subscription", "membership", "booking", "reservation", "payment", "payments",
    "card", "password", "notifications", "cart", "basket", "bag", "plan", "appointment", "meeting", "event", "profile",
    "terms", "cookies", "all cookies", "consent", "permission", "permissions", "ticket", "tickets", "trial",
    "checkout", "transfer", "invitation", "invite", "access", "position", "positions", "spam",
    "حساب", "طلب", "اشتراك", "عضوية", "حجز", "دفع", "بطاقة", "كلمة المرور", "الإشعارات", "السلة", "موعد", "اجتماع",
    "الشروط", "ملفات تعريف الارتباط", "تذكرة", "دعوة",
    "cuenta", "pedido", "suscripción", "membresía", "reserva", "pago", "tarjeta", "contraseña", "notificaciones",
    "carrito", "cesta", "cita", "reunión", "términos", "invitación",
    "compte", "commande", "abonnement", "adhésion", "réservation", "paiement", "carte", "mot de passe",
    "notifications", "panier", "rendez-vous", "réunion", "conditions", "invitation",
    "bestelling", "abonnement", "lidmaatschap", "boeking", "reservering", "betaling", "kaart", "wachtwoord",
    "meldingen", "winkelwagen", "winkelmand", "afspraak", "vergadering", "voorwaarden", "uitnodiging")

# Words that name something that asks, anywhere in a label (beyond the safety gate's own: pay, delete, send, sign in).
_SENSITIVE: tuple[tuple[PressClass, re.Pattern[str]], ...] = (
    (PAY, _inside(
        "add to cart", "add to basket", "add to bag", "buy now", "buy", "book", "book now", "reserve", "order", "rent",
        "upgrade", "get premium", "go premium", "start free trial", "start trial", "free trial", "bid", "place bid",
        "tip", "top up", "redeem", "cart", "basket", "checkout", "sell", "donate", "trade", "withdraw", "deposit",
        "أضف إلى السلة", "إضافة إلى السلة", "أضف للسلة", "احجز", "حجز", "اطلب", "اطلب الآن", "ترقية", "السلة", "بيع",
        "تبرع",
        "añadir al carrito", "agregar al carrito", "añadir a la cesta", "reservar", "pedir", "alquilar", "mejorar",
        "vender", "donar",
        "ajouter au panier", "réserver", "louer", "essai gratuit", "vendre",
        "in winkelwagen", "toevoegen aan winkelwagen", "in winkelmand", "reserveren", "boeken", "huren", "upgraden",
        "bestel", "bestellen", "verkopen", "doneren")),
    (DELETE, _inside(
        "clear", "clear all", "reset", "archive", "block", "unblock", "unfriend", "leave", "leave group", "revoke",
        "wipe", "trash", "move to trash", "cancel subscription", "cancel order", "cancel booking",
        "cancel membership", "remove access", "empty",
        "مسح الكل", "إعادة تعيين", "أرشفة", "حظر", "مغادرة", "إلغاء الاشتراك", "إلغاء الطلب", "إلغاء الحجز",
        "limpiar", "restablecer", "archivar", "bloquear", "abandonar", "cancelar suscripción", "cancelar pedido",
        "réinitialiser", "archiver", "bloquer", "vider", "quitter", "annuler l'abonnement", "annuler la commande",
        "wissen", "resetten", "archiveren", "blokkeren", "verlaten", "abonnement opzeggen", "bestelling annuleren")),
    (SEND, _inside(
        "share", "comment", "reply", "tweet", "repost", "retweet", "message", "contact", "contact seller", "apply now",
        "rsvp", "invite", "like", "dislike", "upvote", "downvote", "follow", "unfollow", "react", "rate", "review",
        "write a review", "report", "flag", "vote", "join", "join now", "going", "interested", "ask", "request",
        "approve", "reject", "publish", "submit", "transfer ownership", "mark all as read",
        "مشاركة", "شارك", "تعليق", "علق", "رد", "إعجاب", "أعجبني", "متابعة", "تابع", "تقييم", "قيم", "إبلاغ", "تصويت",
        "صوت", "انضم", "انضمام", "دعوة", "راسل", "تواصل", "نشر",
        "compartir", "comentar", "responder", "me gusta", "seguir", "valorar", "denunciar", "reportar", "votar",
        "unirse", "invitar", "contactar", "solicitar", "aprobar", "publicar",
        "partager", "commenter", "répondre", "j'aime", "suivre", "noter", "signaler", "voter", "rejoindre",
        "inviter", "contacter", "demander", "approuver", "publier",
        "delen", "reageren", "beantwoorden", "vind ik leuk", "volgen", "beoordelen", "melden", "stemmen",
        "deelnemen", "uitnodigen", "contact opnemen", "aanvragen", "plaatsen", "goedkeuren", "publiceren")),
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

# What a page calls a media player, a dialog or a banner (the name of a part a control sits in).
_PLAYER_PART = _inside("player", "video player", "audio player", "media player", "video", "مشغل", "مشغل الفيديو",
                       "reproductor", "reproductor de vídeo", "lecteur", "lecteur vidéo", "speler", "videospeler")
_DIALOG_WORDS = ("dialog", "modal", "popup", "pop-up", "banner", "notification", "alert", "toast", "overlay",
                 "lightbox", "حوار", "نافذة", "تنبيه", "diálogo", "ventana emergente", "aviso",
                 "dialogue", "fenêtre", "bannière", "venster", "melding")
_DIALOG_PART = _inside(*_DIALOG_WORDS)  # a box over the page that asks or tells something
_BOX_PART = _inside(*_DIALOG_WORDS, "menu")  # ... or a menu: what "Close" may close
# Parts of a page that take their name from what stands in them say nothing about what they are.
_NAMED_BY_CONTENT = frozenset({"row", "cell", "link", "button", "text", "image", "tab", "menuitem", "checkbox",
                               "radio", "field"})
_BOX_ROLES = frozenset({"window", "dialog", "menu"})
_WEB_SCHEMES = ("http", "https")


def _sensitive_in(label: str, role: str) -> PressClass | None:
    """The asking class the words of ``label`` name, or None. Terms come before the account words they hold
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


def _readings(name: Any, more: frozenset[str] = frozenset()) -> list[_Words]:
    """The harmless controls whose words the name wholly is, in the table's order."""
    tokens = _toks(name)
    return [w for w in _TABLE if tokens and w.reads(tokens, more if w.key == "search" else frozenset())]


def _says_sorting(name: Any) -> bool:
    tokens = _toks(name)
    return bool(tokens) and any(w.reads(tokens) for w in _SORTING)


# --------------------------------------------------------------------------- addresses

# A link to a program, a script, an installer or an archive: opening it downloads the file.
_PROGRAM_FILE = re.compile(r"\.(?:exe|msi|msix|msixbundle|appx|appxbundle|appinstaller|bat|cmd|ps1|vbs|js|jse|wsf|scr|"
                           r"com|jar|apk|dmg|pkg|deb|rpm|iso|img|reg|lnk|hta|zip|rar|7z|tar|gz|tgz|bz2|xz|cab|torrent)$")
# What a part of an address says it DOES. A part counts when all of its words are such words (``_OBJECTS`` may
# stand beside them): "/accept-invite", "/cart/add", "?action=DeleteAll", "#/logout"; never "/share-prices-fall".
_ACTIONS: dict[str, PressClass] = {}
for _cls, _names in (
        (ACCOUNT, "logout signout logoff unsubscribe optout disconnect deactivate subscribe signup register login "
                  "signin oauth authorize authorise sso verify confirm activate enable disable save update"),
        (DELETE, "delete remove destroy trash cancel clear empty reset purge revoke ban block unblock kick archive "
                 "unarchive erase wipe"),
        (PAY, "addtocart buy buynow purchase checkout pay payment donate bid redeem placeorder"),
        (SEND, "vote upvote downvote like unlike follow unfollow share report rsvp publish send submit approve "
               "reject accept decline invite join leave apply mark flag react retweet repost reply"),
        (DOWNLOAD, "download export install")):
    for _name in _names.split():
        _ACTIONS[_name] = _cls
_OBJECTS = frozenset(
    "all as read unread to my the account cart basket bag item items order subscription invite invitation email user "
    "post comment now me in out up on off from list request membership newsletter session id".split())
_ACTION_KEYS = frozenset("action do cmd op task method intent".split())  # "?action=...": the address names an action
_READS = frozenset("view show read history list search info raw print render".split())  # ... one that only shows
_ONE_TIME = frozenset("token nonce csrf xsrf signature sig key code otp".split())  # a link that works once


def _address_words(text: str) -> list[str]:
    return re.findall(r"[a-z]+", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text).lower())


def _acts(words: list[str]) -> PressClass | None:
    """The class of a part of an address whose words all say an action (with what it is done to), or None."""
    doing = [w for w in words if w in _ACTIONS]
    if not doing or any(w not in _ACTIONS and w not in _OBJECTS for w in words):
        if "add" in words and {"cart", "basket", "bag"} & set(words) and all(
                w in _OBJECTS or w in ("add",) for w in words):
            return PAY
        return None
    return _ACTIONS[doing[0]]


def address_class(address: str) -> PressClass | None:
    """What opening ``address`` does when the address itself names an action (sign out, delete, approve, add to a
    basket, a download), in its path, its query or what follows its "#". None when it names none."""
    try:
        parts = urlsplit(str(address or ""))
    except ValueError:
        return UNKNOWN
    path = unquote(parts.path)
    if _PROGRAM_FILE.search(path.lower()):
        return DOWNLOAD
    segments = [s for s in re.split(r"/+", path + "/" + unquote(parts.fragment)) if s]
    for at, segment in enumerate(segments):
        words = _address_words(segment)
        found = _acts(words)
        if found is None and words == ["add"] and at and {"cart", "basket", "bag"} & set(_address_words(segments[at - 1])):
            found = PAY  # "/cart/add"
        if found is not None:
            return found
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        keys, values = _address_words(key), _address_words(value)
        found = _acts(keys) or (_acts(values) if set(keys) & _ACTION_KEYS else None)
        if found is not None:
            return found
        if set(keys) & _ONE_TIME or (set(keys) & _ACTION_KEYS and not (values and set(values) <= _READS)):
            return UNKNOWN
    return None


# Addresses of pages where a press changes something of the user's: beyond checkout, payment and sign-in pages
# (``allow_all.url_category``), by a whole part of the path.
_MONEY_PARTS = frozenset(
    "checkouts buy order-review place-order transfer transfers send-money sendmoney donate donation reserve "
    "reservation upgrade bid trade trading positions portfolio withdraw deposit topup top-up pay-bill".split())
_CHANGING_PARTS = frozenset(
    "account accounts my-account myaccount settings preferences admin administrator wp-admin manage compose submit "
    "edit security permissions sharing subscription subscriptions notifications signup register registration "
    "unsubscribe delete deactivate mail inbox messages confirm confirmation".split())
_ORDER_STEPS = frozenset("review confirm confirmation checkout new place payment".split())
_CHANGING_HOSTS = re.compile(r"^(?:mail|admin|my|bank|banking|online|secure)\.")
_MONEY_FIELD = _inside(
    "amount", "recipient", "payee", "beneficiary", "iban", "card number", "cvv", "cvc", "expiry", "sort code",
    "routing number", "account number", "name on card",
    "المبلغ", "المستفيد", "رقم البطاقة", "رقم الحساب",
    "importe", "monto", "destinatario", "beneficiario", "número de tarjeta", "número de cuenta",
    "montant", "bénéficiaire", "destinataire", "numéro de carte", "numéro de compte",
    "bedrag", "ontvanger", "begunstigde", "kaartnummer", "rekeningnummer")


def page_area(page_url: Any, fields: Iterable[tuple[str, str]] = ()) -> str:
    """The protected area of the page a press happens on, or "": money (checkout, payment, transfer, trading),
    credentials (sign-in), security (an account, settings, admin, compose or mail page), or unclear when the page's
    address is not known. Told by the address and by the page's own fields (``(name, id)`` of each)."""
    text = str(page_url or "").strip()
    try:
        parts = urlsplit(text)
    except ValueError:
        return allow_all.UNCLEAR
    if parts.scheme.lower() not in _WEB_SCHEMES or not parts.hostname:
        return allow_all.UNCLEAR  # not known is not harmless
    area = allow_all.url_category(text)
    if area:
        return area
    segments = [s for s in unquote(parts.path).lower().split("/") if s]
    segments = [s.rsplit(".", 1)[0] if s.endswith((".html", ".htm", ".php", ".aspx", ".jsp")) else s for s in segments]
    if any(s in _MONEY_PARTS for s in segments) or any(
            a in ("order", "orders") and b in _ORDER_STEPS for a, b in zip(segments, segments[1:])):
        return allow_all.MONEY
    names = [(str(n or ""), str(i or "")) for n, i in fields]
    if any(_MONEY_FIELD.search(_label(n)) for n, _i in names):
        return allow_all.MONEY
    if any(secret_field(n, i) for n, i in names):
        return allow_all.CREDENTIALS
    if any(s in _CHANGING_PARTS for s in segments) or _CHANGING_HOSTS.search(parts.hostname.lower()):
        return allow_all.SECURITY
    return ""


def _of_area(area: str) -> Verdict:
    if area == allow_all.MONEY:
        return Verdict(PAY, "the page is a checkout, payment or money page")
    if area == allow_all.CREDENTIALS:
        return Verdict(ACCOUNT, "the page is a sign-in page or asks for a secret")
    if area == allow_all.UNCLEAR:
        return Verdict(UNKNOWN, "the page's address is not known")
    return Verdict(UNKNOWN, "the page is one where things of the user's are changed (an account, settings, admin "
                            "or compose page)")


def _gate(address: str) -> str:
    """Why ``web.pick`` would not open this address without a question ("" when it would): the one gate for both."""
    from .web_go import _may_open

    return str(_may_open(address) or "")


def _link(label: str, address: str, page_url: str, gate: Callable[[str], str] | None) -> Verdict:
    """A link: harmless only when its own address, read from the page, passes the gate ``web.pick`` uses, leads to
    another page than this one, and names no action."""
    if not address:
        return Verdict(UNKNOWN, "the link's own address could not be read from the page")
    try:
        parts = urlsplit(address)
        scheme = parts.scheme.lower()
    except ValueError:
        return Verdict(UNKNOWN, "the link's address cannot be read")
    if scheme not in _WEB_SCHEMES:
        return Verdict(UNKNOWN, "the link does not lead to a web page (it starts a program or a script)")
    acts = address_class(address)
    if acts is not None:
        return Verdict(acts, "the link's address names an action")
    try:
        refused = (gate or _gate)(address)
    except Exception:  # noqa: BLE001 - a gate that fails is a gate that says no
        refused = "the address could not be checked"
    if refused:
        return Verdict(UNKNOWN, f"the link is not opened without a question: {refused}")
    from .web_links import page_key

    if page_key(address) == page_key(page_url):
        return Verdict(UNKNOWN, "the link leads to this same page, so what it does is the page's own script")
    return Verdict(OPEN, "a link whose own address leads to another web page and names no action")


def _confirmed(words: _Words, role: str, parents: list[tuple[str, str]], *, form: int, filled: int,
               search_field: bool) -> str:
    """Why the page's structure does not bear out this harmless reading ("" when it does)."""
    named = [(r, _label(n)) for r, n in parents if r not in _NAMED_BY_CONTENT]
    if words.key == "media":
        if not any(n and _PLAYER_PART.search(n) for _r, n in named):
            return "it is not among a media player's own controls"
    elif words.key in ("shut", "decline"):
        box = next(((r, n) for r, n in named if r in _BOX_ROLES or (n and _BOX_PART.search(n))), None)
        if box is None:
            return "it is not inside a dialog, banner or menu that it closes"
        if words.key == "decline":
            # "Cancel", "Skip", "Not now": only what turns a dialog down. In a menu (of an order, a booking, a
            # message) the same word is an act of its own.
            box = next(((r, n) for r, n in named if r in ("dialog", "window") or (n and _DIALOG_PART.search(n))), None)
            if box is None:
                return "it is not inside a dialog that it turns down"
            if not box[1]:
                return "the dialog it stands in does not say what it is"
            if filled:
                return "the page holds something typed, which this may throw away or send"
    elif words.key == "order":
        if not any(n and _says_sorting(n) for _r, n in [(r, n) for r, n in parents]):
            return "it is not inside a part the page calls its sorting or its filters"
    elif words.key == "apply":
        if not any(n and _says_sorting(n) for _r, n in parents):
            return "it is not inside the page's own filters"
    elif words.key == "page":
        if form:
            return "it stands beside something that takes an answer, so it may send it"
    elif words.key == "search":
        if not search_field:
            return "the page has no search box of its own"
    return ""


def classify_press(role: str, name: str, *, address: str = "", parents: Iterable[tuple[str, str]] | None = (),
                   page_url: str = "", fields: Iterable[tuple[str, str]] = (), form: int = 0, filled: int = 0,
                   search_field: bool = False, gate: Callable[[str], str] | None = None) -> Verdict:
    """The class of one press: harmless only when everything agrees (see the module's text).

    ``role`` and ``name`` are the control's own. ``address``: a link's own address, "" when the page did not give
    that very link's. ``parents``: the (role, name) of what it sits in below the page itself, nearest first; None
    when that could not be read. ``page_url``: the page's address. ``fields``: (name, id) of the page's fields.
    ``form``: how many things on the page take an answer (fields that are not its search box, lists, radio buttons,
    checkboxes). ``filled``: how many of its fields that are not its search box hold text. ``search_field``: the
    page has a search box of its own."""
    role = str(role or "").lower()
    label = _label(name)
    if not label:
        return Verdict(UNKNOWN, "it has no words")
    try:
        host_words = frozenset(w for w in re.split(r"[^a-z0-9]+", (urlsplit(str(page_url or "")).hostname or "").lower())
                               if len(w) >= 4)
    except ValueError:
        host_words = frozenset()
    readings = _readings(name, host_words)
    apply_alone = not readings and _APPLY.reads(_toks(name))
    if not readings and not apply_alone:
        found = _sensitive_in(label, role)
        if found is not None:
            return Verdict(found, "its own words")
    area = page_area(page_url, fields)
    if area:
        return _of_area(area)
    if parents is None:
        return Verdict(UNKNOWN, "what it sits in could not be read")
    parents = [(str(r or ""), str(n or "")) for r, n in parents]
    for parent_role, parent_name in parents:
        if parent_role in _NAMED_BY_CONTENT or not parent_name:
            continue
        inside = _label(parent_name)
        if not _says_sorting(parent_name) and (_sensitive_in(inside, "button") is not None
                                               or _NOT_HARMLESS_THINGS.search(inside)):
            return Verdict(UNKNOWN, "it sits in a part of the page that is named for something that is not harmless")
    if role == "link":
        return _link(label, str(address or ""), str(page_url or ""), gate)
    if filled and role not in ("tab", "combobox"):
        return Verdict(FORM, "the page's form holds text, and any button of a form may send it")
    if not readings and not apply_alone:
        if _NOT_HARMLESS_THINGS.search(label):
            return Verdict(UNKNOWN, "its words name something that is not harmless")
        return Verdict(UNKNOWN, "its words are not those of a control known to be harmless")
    fitting = [w for w in (readings or [_APPLY]) if role in w.roles]
    if not fitting:
        return Verdict(UNKNOWN, f"its words are a harmless control's, but it is a {role or 'thing'} and not that "
                                "control")
    why = ""
    for words in fitting:
        why = _confirmed(words, role, parents, form=form, filled=filled, search_field=search_field)
        if not why:
            cls = TAB if role == "tab" else words.cls
            return Verdict(cls, f"its words, its kind and where it stands all say it {cls.does}")
    if apply_alone:  # "Apply" outside the page's own filters: of a form, a coupon, a setting
        return Verdict(_sensitive_in(label, role) or UNKNOWN, why)
    return Verdict(UNKNOWN, why)


def classify_option(list_name: str, option: str, *, page_url: str = "", fields: Iterable[tuple[str, str]] = ()) -> Verdict:
    """The class of choosing ``option`` in the list box ``list_name``. Harmless only for an order of a list ("Newest")
    in a list the page calls its sorting; an option whose words name something that asks is that; every other
    option is not known, and asks."""
    label = _label(option)
    if not label:
        return Verdict(UNKNOWN, "the option has no words")
    order = _BY_KEY["order"].reads(_toks(option)) or _BY_KEY["sort"].reads(_toks(option))
    if not order:
        found = _sensitive_in(label, "menuitem") or _sensitive_in(_label(list_name), "combobox")
        if found is not None:
            return Verdict(found, "the option's own words, or the list's")
    area = page_area(page_url, fields)
    if area:
        return _of_area(area)
    if order and _says_sorting(list_name):
        return Verdict(SORT, "an order of a list, in a list the page calls its sorting")
    return Verdict(UNKNOWN, "what choosing this option does cannot be told from its words")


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
                       "reply", "post", "review", "write", "chat",
                       "الرسالة", "رسالتك", "تعليق", "ملاحظات", "اكتب", "mensaje", "comentario", "comentarios", "nota",
                       "escribe", "commentaire", "remarque", "écrire", "bericht", "opmerking", "opmerkingen", "vraag",
                       "schrijf"),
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
    "secret", "secret answer", "security answer", "security question", "api key", "token", "recovery code",
    "recovery phrase", "seed phrase", "authenticator", "tan", "memorable word", "maiden name", "digits we sent",
    "we sent you", "sent to your phone", "sent to your email", "valid thru", "mm yy", "mm yyyy", "tax id",
    "licence number", "license number", "identity number", "id number",
    "كلمة المرور", "كلمة السر", "الرقم السري", "رمز التحقق", "رمز الأمان", "كود التحقق", "رقم البطاقة", "الرمز",
    "رمز", "رقم الحساب", "رقم الهوية", "رقم جواز السفر", "رقم الآيبان", "الآيبان", "آيبان", "الرقم القومي",
    "الرقم الوطني", "تاريخ الانتهاء", "سؤال الأمان",
    "contraseña", "clave", "código de verificación", "código de seguridad", "número de tarjeta", "tarjeta",
    "código", "número de cuenta", "respuesta de seguridad", "pregunta de seguridad", "fecha de caducidad",
    "fecha de vencimiento", "nip", "dni", "nie", "nif", "mm aa",
    "mot de passe", "code de vérification", "code de sécurité", "numéro de carte", "code secret", "carte",
    "numéro de compte", "réponse secrète", "question secrète", "numéro de sécurité sociale", "date d'expiration",
    "wachtwoord", "verificatiecode", "beveiligingscode", "kaartnummer", "pincode", "rekeningnummer",
    "antwoord op beveiligingsvraag", "beveiligingsvraag", "vervaldatum", "herstelcode", "bsn",
    "burgerservicenummer", "mm jj")
# What a field's id says, where its label says nothing ("cc-number", "ccnum", "totp", "securityAnswer").
_SECRET_IDS = frozenset(
    "cc ccnum ccnumber ccexp cardnumber cvc cvv csc iban ssn totp otp pin password passwd pwd secret token tan "
    "securityanswer securitycode verificationcode code".split())
_OPEN_CODE_IDS = frozenset("postal zip post promo coupon discount voucher country area referral product".split())
# A field that takes a code somebody was sent: a short number is never typed into one.
_CODE_FIELD = _inside("code", "digit", "digits", "sms", "text message", "authenticator", "verify", "verification",
                      "confirm your", "رمز", "كود", "أرقام", "código", "dígitos", "chiffres", "cijfers")


def id_text(automation_id: Any) -> str:
    """A field's id as words: "searchInput", "cc-number" and "first_name" are "search input", "cc number", "first name"."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(automation_id or ""))
    return " ".join(re.split(r"[^A-Za-z0-9\u0600-\u06ff]+", spaced)).strip().lower()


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


def search_field(name: Any, automation_id: Any = "") -> bool:
    """Is this field the site's own search box? Its OWN label or id says so, and says nothing of a message, a
    comment or a person's details ("Find a colleague to message" is no search box)."""
    about = purposes(name) | purposes(id_text(automation_id))
    return "search" in about and not (about & (PERSONAL | {"message"}))


def sorting(name: Any) -> bool:
    """Is this the name of a page's own sorting or filtering ("Sort by", "Filters")?"""
    return _says_sorting(name)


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
    """Does this field hold a password, a code, a card, account or identity number, or the answer to a security
    question? Voxling never types into one."""
    if _SECRET_WORDS.search(_OPEN_CODES.sub(" ", _label(str(name or "")))):
        return True
    ident = str(automation_id or "")
    low = set(id_text(ident).split()) | {p.lower() for p in re.split(r"[^A-Za-z0-9]+", ident) if p} | {
        id_text(ident).replace(" ", "")}
    if low & _SECRET_IDS and not (low & _OPEN_CODE_IDS and not low & (_SECRET_IDS - {"code"})):
        return True
    try:
        from voxling.win.uia import looks_secret

        return bool(looks_secret(str(name or ""), ident))
    except Exception:  # noqa: BLE001 - not known here: the words above decide
        return False


_ID_SHAPES = re.compile(
    r"^(?:\d{3}-\d{2}-\d{4}"  # a US social security number
    r"|\d{9}"  # ... written without dashes, a Dutch citizen service number
    r"|\d{8}[A-Za-z]|[XYZxyz]\d{7}[A-Za-z]"  # a Spanish identity or foreigner number
    r"|[12]\d{12}(?:\d{2})?"  # a French social security number
    r"|\d{14})$")  # an Egyptian national number


def secret_text(text: Any) -> bool:
    """Is ``text`` itself a card number, a bank account number, an identity number, a key or a password Voxling
    knows?"""
    text = str(text or "").strip()
    if allow_all.text_category(text) in (allow_all.MONEY, allow_all.CREDENTIALS):
        return True
    return bool(_ID_SHAPES.match(re.sub(r"[\s.]", "", text)))


def code_text(text: Any) -> bool:
    """Is ``text`` a short number, as a code somebody was sent is (4 to 8 digits)?"""
    return bool(re.fullmatch(r"\d{4,8}", re.sub(r"[\s\-]", "", str(text or ""))))


def code_field(name: Any, automation_id: Any = "") -> bool:
    """Could this field be one for a code that was sent: it has no label of its own, or its label or id says code,
    digits or verification (and not a postal, promo or country code)?"""
    label = _OPEN_CODES.sub(" ", _label(str(name or ""))).strip()
    ident = set(id_text(automation_id).split())
    if label != _label(str(name or "")) and not _CODE_FIELD.search(label):
        return False  # a postal, promo or country code: anybody's
    if len(label) <= 2 or label.isdigit():
        return True
    if ident & _OPEN_CODE_IDS:
        return False
    return bool(_CODE_FIELD.search(label)) or bool(ident & {"code", "otp", "totp", "pin", "digit", "digits", "verify"})


_EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
_PHONE = re.compile(r"(?<!\d)\+?\d[\d\s().\-]{7,}\d(?!\d)")


def personal_text(text: Any) -> bool:
    text = str(text or "")
    return bool(_EMAIL.search(text) or _PHONE.search(text) or allow_all.text_category(text))


def personal(field_name: Any, text: Any, automation_id: Any = "") -> bool:
    """Does this put a person's details into the page: by what the field is for, or by what the text is?"""
    about = purposes(field_name) | purposes(id_text(automation_id))
    return bool(about & PERSONAL) or personal_text(text)


def site_named(request: Any, page_url: Any) -> bool:
    """Did the user's own request name this site ("search wikipedia for ...")? False when the request is not known."""
    said = set(_label(str(request or "")).split())
    try:
        host = (urlsplit(str(page_url or "")).hostname or "").lower()
    except ValueError:
        return False
    labels = [p for p in host.split(".") if len(p) >= 4 and p not in ("www", "shop", "store", "mail", "news")]
    return bool(said) and any(p in said for p in labels[:-1] or labels)


def classify_fill(field_name: str, text: str, *, automation_id: str = "", searching: bool = False,
                  page_url: str = "", fields: Iterable[tuple[str, str]] = (), named: bool = False) -> Verdict:
    """The class of typing into a field without sending it. Harmless unless the page is protected, or the text or
    the field is a person's details (those are harmless only in the search box of a site the user named)."""
    area = page_area(page_url, fields)
    if area:
        return _of_area(area)
    if personal(field_name, text, automation_id) and not (searching and named):
        return Verdict(DETAILS, "it puts a person's details into the page")
    return Verdict(FILL, "typing alone sends nothing, and this is nobody's details")


def classify_submit(field_name: str, text: str, *, automation_id: str = "", searching: bool = False,
                    page_url: str = "", fields: Iterable[tuple[str, str]] = (), named: bool = False) -> Verdict:
    """The class of typing into a field and sending it. Only the site's own search box is harmless (``searching``:
    its own label says so), on a page that is known and not protected, and with a person's details only on a site
    the user named."""
    area = page_area(page_url, fields)
    if area:
        return _of_area(area)
    private = personal(field_name, text, automation_id) or personal_text(text)
    if searching and not (private and not named):
        return Verdict(SEARCH, "the site's own search box")
    return Verdict(FORM, "it sends a form" + (" with personal data" if private else ""))


# --------------------------------------------------------------------------- cookie banners

COOKIE_WORDS = _inside("cookie", "cookies", "consent", "gdpr", "privacy preferences", "privacy settings", "tracking",
                       "ملفات تعريف الارتباط", "الكوكيز", "كوكيز", "ملفات الارتباط",
                       "consentimiento", "témoins", "consentement", "toestemming", "privacyvoorkeuren")
# The private choices of a banner, the most private first.
REFUSALS: tuple[re.Pattern[str], ...] = (
    _whole("reject all", "reject", "decline all", "decline", "refuse all", "refuse", "deny all", "deny", "disagree",
           "do not accept", "don't accept", "reject cookies", "reject all cookies", "decline cookies",
           "reject optional cookies", "reject non-essential", "reject non-essential cookies", "do not consent",
           "رفض", "رفض الكل", "أرفض", "عدم القبول", "رفض ملفات تعريف الارتباط",
           "rechazar", "rechazar todo", "rechazar todas", "denegar", "no aceptar",
           "refuser", "tout refuser", "refuser tout", "ne pas accepter",
           "weigeren", "alles weigeren", "afwijzen", "alles afwijzen", "niet accepteren", "cookies weigeren",
           "alle cookies weigeren", "rechazar cookies", "rechazar todas las cookies", "refuser les cookies",
           "refuser tous les cookies", "رفض جميع ملفات تعريف الارتباط"),
    _whole("necessary only", "only necessary", "essential only", "only essential", "required only", "only required",
           "use necessary cookies only", "necessary cookies only", "strictly necessary", "strictly necessary only",
           "allow necessary only", "accept necessary only", "accept only necessary", "only essential cookies",
           "essential cookies only", "accept only essential", "allow essential only",
           "الضرورية فقط", "الضروري فقط", "ملفات تعريف الارتباط الضرورية فقط",
           "solo necesarias", "solo las necesarias", "solo esenciales", "aceptar solo necesarias",
           "uniquement les nécessaires", "nécessaires uniquement", "cookies essentiels uniquement",
           "alleen noodzakelijke", "alleen noodzakelijk", "alleen essentiële", "alleen functionele",
           "alleen noodzakelijke cookies", "alleen functionele cookies", "solo cookies necesarias",
           "solo cookies esenciales", "cookies nécessaires uniquement", "uniquement les cookies nécessaires"),
    _whole("continue without accepting", "continue without agreeing", "continue without consent",
           "المتابعة بدون قبول", "المتابعة دون قبول", "continuar sin aceptar", "continuer sans accepter",
           "doorgaan zonder accepteren", "doorgaan zonder te accepteren"),
)
ACCEPTS = next(p for c, p in _SENSITIVE if c is TERMS)
# The user's own words: did they speak of the cookie banner, and did they say to accept? ("Close the window" and
# "read the notice" are not about a cookie banner.)
ASKED_ABOUT_BANNER = _inside("cookie", "cookies", "cookie banner", "cookie notice", "cookie popup", "gdpr",
                             "consent banner", "consent popup", "privacy banner",
                             "cookiemelding", "cookiebanner", "cookiewall", "cookievenster", "cookiepopup",
                             "كوكيز", "الكوكيز", "ملفات تعريف الارتباط", "ملفات الارتباط", "témoins")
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
