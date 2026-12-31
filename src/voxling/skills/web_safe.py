"""What a press or a typed value on a web page may do, decided before it happens (``web.press``, ``web.type``).

These skills work in the user's own, signed-in browser. The rule fits in one line:

    NAVIGATING AND READING RUN AT ONCE; ANYTHING THAT CHANGES SOMETHING ASKS.

Every press gets one **class** from ``CLASSES``. The classes that run without a question are few, and they are the
whole list (``web.scroll`` beside them, which only moves the page):

1. **Opening a link** (``open``): its own words name nothing that asks, the link ITSELF gives its address (never a
   neighbour's), the address passes the gate ``web.pick`` uses (``web_go._may_open``), leads to another page than
   this one, and does not act (``address_class``: no sign-out, delete, buy, vote or download in its path, its query
   or what follows its "#").
2. **Showing more, a menu, a tab, another page of a list, a sort order** (``expand``, ``menu``, ``tab``, ``page``,
   ``sort``): a button or a tab whose WHOLE name is one of the listed phrases (``_TABLE``), with around it only
   words that list knows. And only on a page that is known and not protected (``page_area``), and that holds no
   form state: no field with text in it or whose text cannot be read, no ticked box, no chosen option, no list
   with a choice, no field without a name, and nothing left unread (``web_act._around``).
3. **Typing into the site's own search box** (``search``), with or without Enter: the field's OWN label is wholly
   search words ("Search", "Search Wikipedia"; not "Search people to invite"). Text that holds a person's details
   asks, unless the user named the site by its registered name.

Everything else asks, every time, with a permission kind that can never be allowed for good and a question kind the
app asks in its own voice: every press on a cookie notice, "Close", "Cancel", "Skip", "Later", "Dismiss", "Hide",
"Play", "Pause", "Mute", every checkbox, radio button, slider, menu item and list choice, every value typed into a
field that is not the search box, and whatever this table cannot place (``unknown``).

What a control sits in can only make it MORE suspicious (a part of the page named for an order, an account or a
payment), never less: no dialog, banner, menu or player makes a press harmless. Words on the page never make a
press harmless by saying so.

A password, a code, a card, account or identity number is never typed, question or not (``secret_field``,
``secret_text``, ``short_secret``): the user types those.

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
SORT = _harmless("sort", "opens or sets how the page's list is sorted")
MENU = _harmless("menu", "opens a menu")
PAGE = _harmless("page", "goes to another page of the same list")
SEARCH = _harmless("search", "types into or runs the site's own search")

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
CHANGE = PressClass("change", False, "changes something on the page (closes, cancels or skips something, plays or "
                    "stops a video or a sound, ticks a box, picks an option, filters a list)", standing.UNCLEAR.id,
                    allow_all.UNCLEAR,
                    N_('This presses "{name}" on {site}, which changes something on the page.'),  # tr: a question before Voxling presses a button on a website
                    WEB)
BANNER = PressClass("banner", False, "answers the page's cookie notice", standing.UNCLEAR.id, allow_all.UNCLEAR,
                    N_('This presses "{name}" in the cookie notice on {site}.'),  # tr: a question before Voxling presses a button of a cookie banner on a website
                    WEB)
FILL = PressClass("fill", False, "puts text into a field of the page", standing.UNCLEAR.id, allow_all.UNCLEAR,
                  N_('This types "{text}" into the field "{name}" on {site}.'),  # tr: a question before Voxling types personal details into a website; {name} is the field's label
                  WEB)
UNKNOWN = PressClass("unknown", False, "does something Voxling cannot tell from the page", standing.UNCLEAR.id,
                     allow_all.UNCLEAR,
                     N_('Voxling cannot tell what "{name}" on {site} does, so it asks first.'),  # tr: a question before Voxling presses a button on a website
                     WEB)

CLASSES: dict[str, PressClass] = {c.id: c for c in (
    OPEN, EXPAND, TAB, SORT, MENU, PAGE, SEARCH,
    PAY, SEND, FORM, DETAILS, FILL, CHANGE, BANNER, DELETE, ACCOUNT, TERMS, DOWNLOAD, UNKNOWN)}

# A press of a button on a page whose form holds text: any button of a form may send it.
PRESS_FORM = N_('This presses "{name}" on {site}, which may send the form on the page.')  # tr: a question before Voxling presses a button on a website
# More of a question, said after its first sentence.
WHICH = N_('It is number {n} of the {count} controls on the page with these words, next to "{near}".')  # tr: part of a question before Voxling presses a button on a website
WHICH_PLAIN = N_("It is number {n} of the {count} controls on the page with these words.")  # tr: part of a question before Voxling presses a button on a website
IN_LIST = N_('It is an option of the list "{field}".')  # tr: part of a question before Voxling chooses an option on a website
HOLDS = N_("The form on the page holds: {fields}.")  # tr: part of a question before Voxling presses a button on a website; {fields} lists each field and what is typed in it
HOLDS_MORE = N_("The form on the page holds: {fields}, and {n} more that are filled in.")  # tr: part of a question before Voxling presses a button on a website; {fields} lists each field and what is typed in it, {n} is a number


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

# The harmless controls: the whole list. A label must be WHOLLY one of these: a phrase, and around it only words
# the line knows. Showing more, a menu, another page of a list, a sort order, a tab. Nothing else.
_TABLE: tuple[_Words, ...] = (
    _words("sort", SORT, ("button", "tab"), (
        "sort", "sort by", "sorted by", "order by", "ordered by", "sort order",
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
    _words("menu", MENU, ("button", "tab"), (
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
_SORTING = (_BY_KEY["sort"],)

# Controls whose words are known and which change something: they ask, with a question that says so. No part of the
# page they stand in (a dialog, a banner, a menu, a media player) makes any of them harmless.
_CHANGING: tuple[_Words, ...] = (
    _words("filter", CHANGE, (), (
        "filter", "filters", "filter by", "all filters", "more filters", "clear filters", "clear all filters",
        "reset filters", "remove filter", "remove filters", "clear search", "apply filters", "refine",
        "refine results", "show results", "apply", "done", "update results", "see results",
        "تصفية", "فلتر", "فلاتر", "مسح الفلاتر", "تطبيق الفلاتر", "تصفية النتائج", "عرض النتائج", "تطبيق", "تم",
        "filtrar", "filtros", "borrar filtros", "limpiar filtros", "aplicar filtros", "mostrar resultados",
        "aplicar", "ver resultados",
        "filtrer", "filtres", "effacer les filtres", "appliquer les filtres", "afficher les résultats",
        "appliquer", "voir les résultats",
        "filteren", "filter wissen", "filters wissen", "filters toepassen", "resultaten tonen", "toepassen"),
        _THINGS | _SHOWING),
    _words("order", CHANGE, (), (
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
    _words("media", CHANGE, (), (
        "play", "pause", "resume", "mute", "unmute", "replay", "rewind", "fast forward", "full screen", "fullscreen",
        "exit full screen", "captions", "subtitles", "skip ad", "skip ads", "skip intro", "theater mode",
        "cinema mode", "stop",
        "تشغيل", "إيقاف مؤقت", "استئناف", "كتم الصوت", "إلغاء كتم الصوت", "إعادة التشغيل", "ملء الشاشة",
        "تخطي الإعلان", "الترجمة",
        "reproducir", "pausar", "pausa", "reanudar", "silenciar", "activar sonido", "pantalla completa",
        "saltar anuncio", "omitir anuncio", "subtítulos",
        "lire", "lecture", "reprendre", "couper le son", "activer le son", "plein écran", "ignorer l'annonce",
        "passer l'annonce", "sous-titres",
        "afspelen", "pauzeren", "pauze", "hervatten", "dempen", "dempen opheffen", "volledig scherm",
        "advertentie overslaan", "ondertiteling"),
        _set("video", "audio", "sound", "الفيديو", "الصوت", "vídeo", "vidéo", "geluid"), letters=True),
    _words("shut", CHANGE, (), (
        "close", "dismiss", "hide", "x", "close dialog", "close menu", "close this", "close banner", "got it",
        "cancel", "skip", "later", "not now", "no thanks", "no, thanks", "maybe later", "back", "go back",
        "إغلاق", "أغلق", "إخفاء", "ليس الآن", "لا شكرا", "لاحقا", "تخطي", "إلغاء", "رجوع", "العودة",
        "cerrar", "ocultar", "ahora no", "no gracias", "más tarde", "omitir", "cancelar", "atrás", "volver",
        "fermer", "masquer", "pas maintenant", "non merci", "plus tard", "ignorer", "passer", "annuler", "retour",
        "sluiten", "verbergen", "niet nu", "nee bedankt", "overslaan", "annuleren", "terug"),
        _set("dialog", "window", "popup", "panel", "menu", "banner", "this", "النافذة", "ventana", "fenêtre",
             "venster")),
    _words("search", CHANGE, (), (
        "search", "find", "search button", "submit search", "start search",
        "بحث", "ابحث", "buscar", "búsqueda", "rechercher", "chercher", "recherche", "lancer la recherche",
        "zoeken", "zoek"),
        _set("site", "الموقع", "sitio", "website")),
)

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

# Parts of a page that take their name from what stands in them say nothing about what they are.
_NAMED_BY_CONTENT = frozenset({"row", "cell", "link", "button", "text", "image", "tab", "menuitem", "checkbox",
                               "radio", "field"})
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


def _readings(name: Any) -> list[_Words]:
    """The harmless controls whose words the name wholly is, in the table's order."""
    tokens = _toks(name)
    return [w for w in _TABLE if tokens and w.reads(tokens)]


def _changing(name: Any, more: frozenset[str] = frozenset()) -> _Words | None:
    """The known control that changes something whose words the name wholly is ("Close", "Play", "Filter")."""
    tokens = _toks(name)
    return next((w for w in _CHANGING if tokens and w.reads(tokens, more if w.key == "search" else frozenset())), None)


def _says_sorting(name: Any) -> bool:
    tokens = _toks(name)
    return bool(tokens) and any(w.reads(tokens) for w in _SORTING)


def _host_words(page_url: Any) -> frozenset[str]:
    """The words of the page's own host ("wikipedia" of en.wikipedia.org): a search box may be named for its site."""
    try:
        host = (urlsplit(str(page_url or "")).hostname or "").lower()
    except ValueError:
        return frozenset()
    return frozenset(w for w in re.split(r"[^a-z0-9]+", host) if len(w) >= 4)


def search_button(role: Any, name: Any, page_url: Any = "") -> bool:
    """Is this the button that sends a search box: a button whose WHOLE name is search words ("Search", "Find")?
    Pressing it by itself asks; ``web.type`` uses it to send its own search where Enter cannot be sent."""
    found = _changing(name, _host_words(page_url))
    return str(role or "") == "button" and found is not None and found.key == "search"


# --------------------------------------------------------------------------- addresses

# A link to a program, a script, an installer, an archive or a document that runs macros: opening it downloads it.
_PROGRAM_FILE = re.compile(r"\.(?:exe|msi|msix|msixbundle|appx|appxbundle|appinstaller|bat|cmd|ps1|vbs|js|jse|wsf|scr|"
                           r"com|jar|apk|dmg|pkg|deb|rpm|iso|img|reg|lnk|hta|zip|rar|7z|tar|gz|tgz|bz2|xz|cab|torrent|"
                           r"docm|dotm|xlsm|xltm|xlam|xlsb|pptm|potm|ppam|sldm|one|chm|cpl|dll|sys|vbe|ws|wsh|msp|msc|"
                           r"scf|url|website|library-ms|search-ms|application|gadget|pif)$")
_PAGE_FILE = re.compile(r"\.(?:php\d?|phtml|html?|xhtml|aspx?|ashx|jspx?|jsf|do|action|cgi|pl|py|rb|cfm)$")
# What a part of an address says it DOES. ``_STRONG`` words act wherever they stand in a short part
# ("/logout.php", "/users/sign_out", "/delete-item": a part of three words at most); the other words act when the whole part is
# such words and what they are done to ("/accept-invite", "/cart/add", "/mark-all-as-read"), which a headline never
# is ("/share-prices-fall-again").
_ACTIONS: dict[str, PressClass] = {}
for _cls, _names in (
        (ACCOUNT, "logout signout logoff signoff unsubscribe optout optin disconnect deactivate reactivate subscribe "
                  "signup register login signin oauth authorize authorise sso verify confirm activate enable disable "
                  "save update impersonate sudo restart reboot shutdown merge rollback deploy grant"),
        (DELETE, "delete remove destroy trash cancel clear empty reset purge revoke ban unban block unblock kick "
                 "unarchive erase wipe unfriend terminate uninstall discard"),
        (PAY, "addtocart buy buynow purchase checkout pay payment donate bid redeem placeorder reorder upgrade "
              "downgrade renew withdraw topup sell"),
        (SEND, "vote upvote downvote like unlike follow unfollow share report rsvp publish unpublish send submit "
               "approve reject accept decline invite join leave apply mark flag react retweet repost reply resend"),
        (DOWNLOAD, "download export install dl attachment attachments getfile")):
    for _name in _names.split():
        _ACTIONS[_name] = _cls
_STRONG = frozenset(
    "logout signout logoff signoff unsubscribe optout deactivate delete destroy remove trash purge revoke ban unban "
    "kick erase wipe unfriend terminate uninstall addtocart buynow purchase placeorder reorder upvote downvote "
    "unfollow unlike rsvp retweet repost unblock unarchive unpublish restart reboot shutdown merge rollback "
    "impersonate sudo upgrade downgrade renew withdraw topup resend dl getfile".split())
_OBJECTS = frozenset(
    "all as read unread to my the account cart basket bag item items order subscription invite invitation email user "
    "post comment now me in out up on off from list request membership newsletter session id again click one this "
    "it your our plan trial pro premium friend group member file files".split())
# Two words that are one ("sign_out", "LogOff", "add-to-cart").
_JOINED = {("sign", "out"): "signout", ("log", "out"): "logout", ("log", "off"): "logoff", ("sign", "off"): "signoff",
           ("sign", "in"): "signin", ("log", "in"): "login", ("sign", "up"): "signup", ("opt", "out"): "optout",
           ("opt", "in"): "optin", ("check", "out"): "checkout", ("place", "order"): "placeorder",
           ("buy", "now"): "buynow", ("top", "up"): "topup", ("un", "subscribe"): "unsubscribe",
           ("un", "follow"): "unfollow", ("re", "order"): "reorder", ("get", "file"): "getfile"}
# What acts when it follows the thing it is done to: "/session/end", "/trial/start", "/subscription/stop".
_AFTER = {"end": ("session", "sessions", "subscription", "membership", "trial"),
          "start": ("trial", "subscription", "membership", "checkout", "payment"),
          "stop": ("subscription", "membership", "server", "service"),
          "close": ("account", "session"), "new": ("order", "payment", "transfer")}
_ACTION_KEYS = frozenset("action do cmd op task method intent act".split())  # "?action=...": the address names an action
_SOFT_KEYS = frozenset("mode type a".split())  # ... and these do when what they hold is an action ("?mode=logout")
_WORD_KEYS = frozenset("q query search s k keyword keywords text term terms search_query title name p".split())  # the user's own words
_READS = frozenset("view show read history list search info raw print render".split())  # ... one that only shows
_ONE_TIME = frozenset("token nonce csrf xsrf signature sig key code otp".split())  # a link that works once


def _address_words(text: str) -> list[str]:
    """The words of a part of an address: split at capitals and at whatever is no letter, two words that are one
    joined ("sign_out", "LogOff")."""
    words = re.findall(r"[a-z]+", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text).lower())
    out: list[str] = []
    for word in words:
        if out and (out[-1], word) in _JOINED:
            out[-1] = _JOINED[(out[-1], word)]
        elif len(out) >= 2 and (out[-2], out[-1], word) == ("add", "to", "cart"):
            out[-2:] = ["addtocart"]
        else:
            out.append(word)
    return out


def _acts(words: list[str]) -> PressClass | None:
    """The class of a part of an address that says an action, or None."""
    doing = [w for w in words if w in _ACTIONS]
    if not doing:
        return None
    strong = next((w for w in doing if w in _STRONG), "")
    if strong and len(words) <= 3:
        return _ACTIONS[strong]
    if all(w in _ACTIONS or w in _OBJECTS for w in words):
        return _ACTIONS[doing[0]]
    return None


def _part(segment: str) -> str:
    """A part of a path without what a server hangs on it: ";jsessionid=..." and a page's ".php"."""
    return _PAGE_FILE.sub("", segment.split(";", 1)[0].strip())


def _opaque(segment: str) -> bool:
    """Is this part of an address an id and not words ("dQw4w9WgXcQ")? Letters of both cases with digits among
    them, or capitals scattered through it: read as words, such a part would now and then spell one by chance."""
    if len(segment) < 8:
        return False
    upper, lower = any(c.isupper() for c in segment), any(c.islower() for c in segment)
    if upper and lower and any(c.isdigit() for c in segment):
        return True
    return len(re.findall(r"(?<=[a-z])[A-Z]", segment)) >= 3


def _parts_act(segments: list[str]) -> PressClass | None:
    before: list[str] = []
    for segment in segments:
        if _PROGRAM_FILE.search(segment.split(";", 1)[0].strip().lower()):
            return DOWNLOAD
        if _opaque(_part(segment)):
            before = []
            continue
        words = _address_words(_part(segment))
        found = _acts(words)
        if found is None and words == ["add"] and {"cart", "basket", "bag"} & set(before):
            found = PAY  # "/cart/add"
        if found is None and len(words) == 1 and set(_AFTER.get(words[0], ())) & set(before):
            found = ACCOUNT if words[0] in ("end", "close", "stop") else PAY  # "/session/end", "/trial/start"
        if found is not None:
            return found
        before = words or before
    return None


def _split(text: str) -> list[str]:
    return [p for p in re.split(r"[/\\]+", text) if p]


def _query_acts(pairs: list[tuple[str, str]]) -> PressClass | None:
    for key, value in pairs:
        keys, values = _address_words(key), _address_words(value)
        low = key.strip().lower()
        found = _acts(keys)
        if found is None and low not in _WORD_KEYS and not low.startswith("utm_"):
            if set(keys) & (_ACTION_KEYS | _SOFT_KEYS):
                found = next((_ACTIONS[w] for w in values if w in _ACTIONS), None)
            if found is None and "/" in unquote(value):  # "?next=/logout": where it leads on to
                found = _parts_act(_split(unquote(value)))
        if found is not None:
            return found
        if set(keys) & _ONE_TIME or (set(keys) & _ACTION_KEYS and not (values and set(values) <= _READS)):
            return UNKNOWN
    return None


def address_class(address: str) -> PressClass | None:
    """What opening ``address`` does when the address itself names an action (sign out, delete, approve, add to a
    basket, a download): in any part of its path, in any key or value of its query, or in what follows its "#".
    None when it names none. ``web.press`` asks before such a link; ``web.pick`` does not open one."""
    try:
        parts = urlsplit(str(address or ""))
        query = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return UNKNOWN
    fragment = unquote(parts.fragment).lstrip("!")
    after, _, asked = fragment.partition("?")
    found = _parts_act(_split(unquote(parts.path))) or _query_acts(query)
    if found is None and fragment:
        found = _parts_act(_split(after if "=" not in after else ""))
        if found is None:
            try:
                found = _query_acts(parse_qsl(asked or (after if "=" in after else ""), keep_blank_values=True))
            except ValueError:
                found = UNKNOWN
    return found


# Addresses of pages where a press changes something of the user's: beyond checkout, payment and sign-in pages
# (``allow_all.url_category``), by a word of a part of the path that is one or two words long, of what follows the "#", or of what a
# "route=", "page=" or "view=" holds. In five languages.
_MONEY_WORDS = frozenset(
    "checkout checkouts buy order orders cart basket bag transfer transfers sendmoney donate donation reserve "
    "reservation booking upgrade bid trade trading positions portfolio withdraw deposit topup billing invoice "
    "invoices payment payments pay purchase premium subscribe wallet "
    "pedido pedidos carrito cesta pago pagos pagar compra comprar reserva "
    "commande commandes panier paiement paiements payer achat caisse "
    "winkelwagen winkelmand winkelwagentje bestellen bestelling bestellingen afrekenen betalen betaling kassa "
    "الدفع السلة طلب الطلب حجز".split())
_CHANGING_WORDS = frozenset(
    "account accounts myaccount settings preferences admin administrator manage compose submit edit security "
    "permissions sharing subscription subscriptions notifications signup register registration unsubscribe delete "
    "deactivate mail inbox messages confirm confirmation dashboard profile console panel cpanel "
    "cuenta ajustes configuracion perfil compte parametres reglages profil instellingen profiel beheer "
    "الحساب الإعدادات".split())
_HELD_IN_WORD = ("checkout", "onepage")  # "/onepagecheckout", "/securecheckout"
_ROUTE_KEYS = frozenset("route page view r controller module section tab path screen step".split())
_CHANGING_HOSTS = re.compile(r"^(?:mail|admin|my|bank|banking|online|secure|account|accounts|pay|checkout)\.")
_MONEY_FIELD = _inside(
    "amount", "recipient", "payee", "beneficiary", "iban", "card number", "cvv", "cvc", "expiry", "sort code",
    "routing number", "account number", "name on card",
    "المبلغ", "المستفيد", "رقم البطاقة", "رقم الحساب",
    "importe", "monto", "destinatario", "beneficiario", "número de tarjeta", "número de cuenta",
    "montant", "bénéficiaire", "destinataire", "numéro de carte", "numéro de compte",
    "bedrag", "ontvanger", "begunstigde", "kaartnummer", "rekeningnummer")


def _page_words(parts: Any) -> list[list[str]]:
    """The words of every short part of a page's address that says where on the site it is: its path, what follows
    its "#", and what a "route=", "page=" or "view=" holds."""
    texts = _split(unquote(parts.path)) + _split(unquote(parts.fragment).lstrip("!").partition("?")[0])
    try:
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            if key.strip().lower() in _ROUTE_KEYS:
                texts += _split(unquote(value))
    except ValueError:
        pass
    out = []
    for text in texts:
        words = re.findall(r"[^\W\d_]+", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", _part(text)).lower())
        if 0 < len(words) <= 2:  # "/secure-checkout", "/billing-settings"; never a headline or an article's name
            out.append(words)
    return out


def page_area(page_url: Any, fields: Iterable[tuple[str, str]] = (), secure: int = 0) -> str:
    """The protected area of the page a press happens on, or "": money (checkout, basket, order, payment, transfer,
    trading), credentials (sign-in, or a page that has a password box), security (an account, settings, admin,
    compose or mail page, a page on this PC or the local network), or unclear when the page's address is not
    known. Told by the address and by the page's own fields (``(name, id)`` of each); ``secure``: how many
    password boxes the page has (they are never among its listed fields)."""
    text = str(page_url or "").strip()
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
    except ValueError:
        return allow_all.UNCLEAR
    if parts.scheme.lower() not in _WEB_SCHEMES or not host:
        return allow_all.UNCLEAR  # not known is not harmless
    area = allow_all.url_category(text)
    if area:
        return area
    words = _page_words(parts)
    flat = {w for part in words for w in part}
    if flat & _MONEY_WORDS or any(held in w for w in flat for held in _HELD_IN_WORD):
        return allow_all.MONEY
    names = [(str(n or ""), str(i or "")) for n, i in fields]
    if any(_MONEY_FIELD.search(_label(n)) for n, _i in names):
        return allow_all.MONEY
    if secure or any(secret_field(n, i) for n, i in names):
        return allow_all.CREDENTIALS
    if flat & _CHANGING_WORDS or _CHANGING_HOSTS.search(host):
        return allow_all.SECURITY
    try:
        from .web import is_local_address

        if is_local_address(host):
            return allow_all.SECURITY  # a router, a printer, a local app: a visit alone may act there
    except Exception:  # noqa: BLE001 - not known is not harmless
        return allow_all.UNCLEAR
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


def link_leads(address: str, page_url: str = "", gate: Callable[[str], str] | None = None) -> Verdict:
    """A link by its own address alone: where it leads, and whether going there acts (a link of a cookie notice,
    whose words are those of a refusal, goes through this)."""
    return _link("", str(address or ""), str(page_url or ""), gate)


def classify_press(role: str, name: str, *, address: str = "", parents: Iterable[tuple[str, str]] | None = (),
                   page_url: str = "", fields: Iterable[tuple[str, str]] = (), form: int = 0, state: str = "",
                   secure: int = 0, gate: Callable[[str], str] | None = None) -> Verdict:
    """The class of one press. It runs without a question only as the module's text says: a link that only opens
    a page, or a button or tab whose whole name is a listed harmless phrase, on a page that is known, not
    protected, and holds no form state.

    ``role`` and ``name`` are the control's own. ``address``: a link's own address, "" when the page did not give
    that very link's. ``parents``: the (role, name) of what it sits in below the page itself, nearest first; None
    when that could not be read. What it sits in can only make the press more suspicious. ``page_url``: the page's
    address. ``fields``: (name, id) of the page's fields. ``form``: how many things on the page take an answer
    (fields that are not its search box, lists, radio buttons, checkboxes). ``state``: why the page holds form
    state ("" when it holds none): something typed, ticked or chosen, a field that cannot be read or has no name.
    ``secure``: how many password boxes the page has."""
    role = str(role or "").lower()
    label = _label(name)
    if not label:
        return Verdict(UNKNOWN, "it has no words")
    readings = _readings(name)
    if not readings:
        found = _sensitive_in(label, role)
        if found is not None:
            return Verdict(found, "its own words")
    area = page_area(page_url, fields, secure)
    if area:
        return _of_area(area)
    if parents is None:
        return Verdict(UNKNOWN, "what it sits in could not be read")
    for parent_role, parent_name in ((str(r or ""), str(n or "")) for r, n in parents):
        if parent_role in _NAMED_BY_CONTENT or not parent_name:
            continue
        inside = _label(parent_name)
        if not _says_sorting(parent_name) and (_sensitive_in(inside, "button") is not None
                                               or _NOT_HARMLESS_THINGS.search(inside)):
            return Verdict(UNKNOWN, "it sits in a part of the page that is named for something that is not harmless")
    if role == "link":
        return _link(label, str(address or ""), str(page_url or ""), gate)
    if role not in ("button", "tab"):
        return Verdict(CHANGE, f"it is a {role or 'thing'} of the page: pressing it changes what is chosen or set")
    if state:
        return Verdict(FORM, f"the page holds something filled in or chosen ({state}), and any button of a page "
                             "may send that")
    if not readings:
        known = _changing(name, _host_words(page_url))
        if known is not None:
            return Verdict(CHANGE, {"filter": "it filters what the page lists", "order": "it sets an order",
                                    "media": "it plays, stops or changes a video or a sound",
                                    "shut": "it closes, cancels, skips or hides something",
                                    "search": "it sends the page's search"}[known.key])
        if _NOT_HARMLESS_THINGS.search(label):
            return Verdict(UNKNOWN, "its words name something that is not harmless")
        return Verdict(UNKNOWN, "its words are not those of a control known to only show more of the page")
    fitting = [w for w in readings if role in w.roles]
    if not fitting:
        return Verdict(UNKNOWN, f"its words are a harmless control's, but it is a {role or 'thing'} and not that "
                                "control")
    words = fitting[0]
    if words.key == "page" and form:
        return Verdict(UNKNOWN, "it stands beside something that takes an answer, so it may send it")
    cls = TAB if role == "tab" else words.cls
    return Verdict(cls, f"its whole name says it only {cls.does}, on an ordinary page with nothing filled in")


def classify_option(list_name: str, option: str, *, page_url: str = "", fields: Iterable[tuple[str, str]] = (),
                    secure: int = 0) -> Verdict:
    """The class of choosing ``option`` in the list box ``list_name``: it always asks. An option or a list whose
    words name something that asks is that; on a protected page it is the page's; any other choice changes
    something on the page."""
    label = _label(option)
    if not label:
        return Verdict(UNKNOWN, "the option has no words")
    found = _sensitive_in(label, "menuitem")
    if found is None and not _says_sorting(list_name):
        found = _sensitive_in(_label(list_name), "combobox")
    if found is not None:
        return Verdict(found, "the option's own words, or the list's")
    area = page_area(page_url, fields, secure)
    if area:
        return _of_area(area)
    return Verdict(CHANGE, "choosing an option of a list changes what the page shows or holds")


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
    "licence number", "license number", "identity number", "id number", "passkey", "pass key", "recovery key",
    "backup code", "wallet seed", "seed", "mnemonic", "word phrase", "private key", "passport", "passport no",
    "national insurance", "ni number", "nino", "driving licence", "driving license", "drivers license",
    "driver license", "exp date", "exp", "expires", "expiry date", "valid until", "valid to", "good thru",
    "security number", "account no", "acct number", "acct no", "acct", "bank account", "two factor", "two step",
    "2 step", "2 factor", "mfa", "sms code", "curp", "rfc", "cpf", "cedula", "cédula", "kennwort", "passwort",
    "kontonummer", "konto", "geheimzahl",
    "كلمة المرور", "كلمة السر", "الرقم السري", "رمز التحقق", "رمز الأمان", "كود التحقق", "رقم البطاقة", "الرمز",
    "رمز", "رقم الحساب", "رقم الهوية", "رقم جواز السفر", "رقم الآيبان", "الآيبان", "آيبان", "الرقم القومي",
    "الرقم الوطني", "تاريخ الانتهاء", "سؤال الأمان", "كود", "كود التفعيل", "رمز التفعيل", "جواز السفر",
    "رخصة القيادة", "صالحة حتى",
    "contraseña", "clave", "código de verificación", "código de seguridad", "número de tarjeta", "tarjeta",
    "código", "número de cuenta", "respuesta de seguridad", "pregunta de seguridad", "fecha de caducidad",
    "fecha de vencimiento", "nip", "dni", "nie", "nif", "mm aa",
    "mot de passe", "code de vérification", "code de sécurité", "numéro de carte", "code secret", "carte",
    "numéro de compte", "réponse secrète", "question secrète", "numéro de sécurité sociale", "date d'expiration",
    "wachtwoord", "verificatiecode", "beveiligingscode", "kaartnummer", "pincode", "rekeningnummer",
    "antwoord op beveiligingsvraag", "beveiligingsvraag", "vervaldatum", "herstelcode", "bsn",
    "burgerservicenummer", "mm jj", "activatiecode", "controlecode", "smscode", "geldig tot", "paspoortnummer",
    "rijbewijs", "rijbewijsnummer", "cuenta bancaria", "pasaporte", "permis de conduire", "passeport",
    "valable jusqu", "válido hasta", "caducidad",
    # (Second review, 31 Dec 2026: the name on a card stands beside its number, and is asked for with it.)
    "cardholder", "kaarthouder", "naam op kaart", "naam op de kaart", "karteninhaber", "حامل البطاقة",
    "titular de la tarjeta", "titulaire de la carte")
# A field whose WHOLE name is the bare word for a number: beside a card's or an account's other fields that is the
# number itself, and nothing here says it is not ("Number of guests" and "Phone number" say what they are).
_BARE_NUMBER = frozenset({"number", "nummer", "numero", "número", "numéro", "رقم", "الرقم"})
# What a field's id says, where its label says nothing: one of its words, or two of them as one ("cc-number",
# "cardExpiry", "exp-month", "securityAnswer2", "user_pass", "nationalId").
_SECRET_IDS = frozenset(
    "cc ccnum ccnumber ccexp cardnumber cardexpiry cardexp expiry expmonth expyear expdate exp cvc cvv csc iban ssn "
    "totp otp pin password passwd pwd pass userpass passphrase passkey secret token tan securityanswer securitycode "
    "securitynumber verificationcode code accountnumber acctnumber accountno acctno routing routingnumber sortcode "
    "nationalid nationalinsurance passport passportnumber mnemonic seed seedphrase recoverykey recoverycode "
    "privatekey apikey twofactor mfa smscode digit digits creditcard debitcard cardholder pan acct".split())
_TWO_FA = re.compile(r"(?<![a-z0-9])2fa(?![a-z])|two_?fa(?![a-z])")  # (an id's words are read without its digits)
_OPEN_CODE_IDS = frozenset("postal zip post promo coupon discount voucher country area referral product".split())
# A field that takes a code somebody was sent: a short number is never typed into one.
_CODE_FIELD = _inside("code", "digit", "digits", "sms", "text message", "authenticator", "verify", "verification",
                      "confirm your", "رمز", "كود", "أرقام", "código", "dígitos", "chiffres", "cijfers")
# One box of several that together take a code: "Digit 1", "First digit", "Character 3", "Box 2", "Part 1".
_PIECE = re.compile(
    r"(?<!\w)(?:digit|digits|character|char|box|part|cell|position|number|letter|field|input|"
    r"خانة|رقم|حرف|dígito|digito|carácter|caracter|casilla|parte|chiffre|caractère|caractere|case|partie|"
    r"cijfer|teken|vakje|deel)(?!\w)")
_COUNTING = re.compile(
    r"(?<!\w)(?:\d{1,2}|first|second|third|fourth|fifth|sixth|seventh|eighth|last|next|"
    r"الأول|الثاني|الثالث|الرابع|الخامس|السادس|primero|primer|segundo|tercero|tercer|cuarto|quinto|sexto|"
    r"premier|deuxième|deuxieme|troisième|troisieme|quatrième|cinquième|sixième|"
    r"eerste|tweede|derde|vierde|vijfde|zesde)(?!\w)")
# Germanic languages write such fields as one word: "Activatiecode", "Controlecode", "Kontonummer", "Rijbewijsnummer".
_OPEN_COMPOUNDS = frozenset(
    "postcode zipcode landcode kortingscode promocode couponcode actiecode barcode productcode artikelcode "
    "vouchercode cadeaucode kleurcode qrcode netnummer telefoonnummer huisnummer ordernummer bestelnummer "
    "klantnummer artikelnummer mobielnummer volgnummer kamernummer vluchtnummer hausnummer telefonnummer "
    "bestellnummer kundennummer".split())
# Fields that take a small number anybody may know: a short number goes into one of these as into any field.
_NUMBER_FIELD = _words("number", UNKNOWN, (), (
    "quantity", "qty", "amount", "number of", "how many", "count", "age", "year", "month", "day", "guests", "adults",
    "date", "date of birth", "birth date", "birthday", "start date", "end date", "check in", "check out", "departure",
    "return", "arrival", "time",
    "children", "kids", "infants", "rooms", "nights", "passengers", "travellers", "travelers", "people", "persons",
    "size", "weight", "height", "width", "length", "floor", "house number", "street number", "apartment", "unit",
    "page", "go to page", "min", "max", "minimum", "maximum", "from", "price", "budget", "servings", "copies",
    "postal code", "post code", "postcode", "zip", "zip code",
    "الكمية", "العدد", "العمر", "السنة", "الشهر", "اليوم", "الضيوف", "البالغين", "الأطفال", "الغرف", "الليالي",
    "الرمز البريدي", "السعر",
    "cantidad", "número de", "edad", "año", "mes", "día", "huéspedes", "adultos", "niños", "habitaciones", "noches",
    "código postal", "precio", "página",
    "quantité", "nombre de", "âge", "année", "mois", "jour", "invités", "adultes", "enfants", "chambres", "nuits",
    "code postal", "prix",
    "aantal", "hoeveelheid", "leeftijd", "jaar", "maand", "dag", "gasten", "volwassenen", "kinderen", "kamers",
    "nachten", "huisnummer", "prijs", "pagina"),
    _THINGS | _set("number", "no", "total", "value", "enter", "select", "your", "per", "price", "عدد", "numero",
                   "número", "nombre", "aantal"))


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


# The site's own search box: its label is WHOLLY these words ("Search", "Search Wikipedia", "Search this site",
# "Type to search"). One word more that this list does not know ("Search people to invite", "Search contacts",
# "Find an account to transfer to") and it is a field like any other, which asks.
_SEARCH_BOX = _words("searchbox", SEARCH, (), (
    "search", "search for", "search box", "search field", "search bar", "search query", "search term",
    "search terms", "site search", "find", "look up", "query", "keyword", "keywords",
    "بحث", "ابحث", "ابحث عن", "مربع البحث", "خانة البحث", "البحث في الموقع",
    "buscar", "búsqueda", "buscador", "buscar en",
    "rechercher", "recherche", "chercher", "rechercher sur",
    "zoeken", "zoek", "zoekveld", "zoekbalk", "zoekopdracht", "zoekterm"),
    _set("site", "website", "web", "here", "store", "shop", "catalog", "catalogue", "products", "items", "articles",
         "docs", "documentation", "help", "wiki", "library", "news", "videos", "images", "recipes", "books", "music",
         "songs", "anything", "everything", "entire", "whole", "type", "enter", "input", "text", "box", "field",
         "bar", "your", "our", "start", "typing", "what", "are", "you", "looking", "encyclopedia", "dictionary",
         "forum", "blog", "archive", "collection", "pages", "topics", "questions", "courses", "movies", "games",
         "الموقع", "هنا", "المنتجات", "الفهرس", "الموسوعة", "المكتبة", "المقالات", "الأخبار", "المتجر",
         "sitio", "tienda", "productos", "aquí", "catálogo", "enciclopedia", "biblioteca", "artículos", "noticias",
         "boutique", "produits", "ici", "encyclopédie", "bibliothèque", "actualités",
         "winkel", "producten", "hier", "catalogus", "encyclopedie", "bibliotheek", "artikelen", "nieuws"))


def search_field(name: Any, automation_id: Any = "", page_url: Any = "") -> bool:
    """Is this field the site's own search box? Only its OWN label says so, and the label is wholly search words,
    the site's own name among them ("Search Wikipedia" on wikipedia.org). Its id may only say it is something
    else (a message, a person's details); an id never makes a field a search box."""
    tokens = _toks(name)
    if not tokens or not _SEARCH_BOX.reads(tokens, _host_words(page_url)):
        return False
    return not (purposes(id_text(automation_id)) & (PERSONAL | {"message"}))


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


def _id_words(automation_id: Any) -> set[str]:
    """A field's id as the words it may be read as: each word of it, two words that follow each other as one, and
    all of it as one ("cardExpiry" is card, expiry, cardexpiry; "exp-month" also expmonth)."""
    words = re.findall(r"[a-z\u0600-\u06ff]+", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(automation_id or "")).lower())
    return set(words) | {a + b for a, b in zip(words, words[1:])} | ({"".join(words)} if words else set())


# What stands beside a box that is named only "Number" where that number is a card's (words of a label, words of an id).
_CARD_SIGNS = _inside(
    "card", "credit card", "debit card", "cvv", "cvc", "cvn", "security code", "expiry", "expiry date", "expiration",
    "expiration date", "expires", "valid thru", "valid until", "mm/yy", "mm / yy", "cardholder",
    "kaart", "creditcard", "vervaldatum", "beveiligingscode", "kaarthouder", "geldig tot",
    "tarjeta", "caducidad", "vencimiento", "fecha de caducidad", "código de seguridad", "titular",
    "carte", "date d'expiration", "expiration", "cryptogramme", "code de sécurité", "titulaire",
    "بطاقة", "البطاقة", "تاريخ الانتهاء", "رمز الأمان", "حامل البطاقة")
_CARD_IDS = frozenset({"card", "cc", "ccnumber", "cardnumber", "creditcard", "cvv", "cvc", "cvn", "exp", "expiry",
                       "expiration", "expmonth", "expyear", "cardholder", "ccname", "ccexp", "cccsc"})


def card_beside(near: Iterable[tuple[Any, Any]] | None) -> bool:
    """Do the fields beside a box (their (name, id)) show that this is where a card is typed in?"""
    for name, ident in near or ():
        if _CARD_SIGNS.search(_label(str(name or ""))) or _id_words(ident) & _CARD_IDS:
            return True
    return False


def secret_field(name: Any, automation_id: Any = "", near: Iterable[tuple[Any, Any]] | None = None) -> bool:
    """Does this field hold a password, a code, a card, account or identity number, or the answer to a security
    question? Voxling never types into one.

    ``near``: (name, id) of the other fields of the form or page it stands in. A box whose whole name is "Number"
    is a card's only where one of those shows it (a card, its security code, its expiry): by itself it is the house
    number of an address form in Dutch, Spanish, French and Arabic (third review, 31 Dec 2026)."""
    label = _OPEN_CODES.sub(" ", _label(str(name or "")))
    if _SECRET_WORDS.search(label):
        return True
    for word in label.split():  # one word for it, as Dutch and German write it: "Activatiecode", "Kontonummer"
        if word in _OPEN_COMPOUNDS:
            continue
        if len(word) > 5 and word.endswith(("code", "wachtwoord", "passwort", "password", "kennwort")):
            return True
        if len(word) > 8 and word.endswith(("kontonummer", "rekeningnummer", "kaartnummer", "kartennummer",
                                            "paspoortnummer", "rijbewijsnummer", "ausweisnummer", "cardnummer",
                                            "pasnummer")):
            return True
    if label.strip(" :*.") in _BARE_NUMBER and card_beside(near):
        return True
    ident = str(automation_id or "")
    low = _id_words(ident)
    if low & _SECRET_IDS and not (low & _OPEN_CODE_IDS and not low & (_SECRET_IDS - {"code"})):
        return True
    if _TWO_FA.search(ident.lower()):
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
    """Is ``text`` a short number, as a code somebody was sent is, or one digit of it (1 to 8 digits)?"""
    return bool(re.fullmatch(r"\d{1,8}", re.sub(r"[\s\-]", "", str(text or ""))))


# A date as these skills are told to write one (YYYY-MM-DD): not a code, unless the field's own label asks for one.
_ISO_DATE = re.compile(r"(?:19|20)\d\d-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])")


def piece_field(name: Any, automation_id: Any = "") -> bool:
    """Is this one box of several that together take a code: "Digit 1", "First digit", "Character 3", "Box 2",
    "Part 1", an id such as "digit-1" or "otp_3"?"""
    label = _label(str(name or ""))
    if _PIECE.search(label) and (_COUNTING.search(label) or len(label.split()) == 1):
        return True
    ident = str(automation_id or "")
    words = _id_words(ident)
    return bool(words & {"digit", "digits", "otp", "pin", "code", "char", "character"}) and bool(re.search(r"\d", ident))


def number_field(name: Any) -> bool:
    """Is this field's label WHOLLY that of a small number anybody may know (a quantity, an age, a year, a postal
    code)?"""
    tokens = _toks(name)
    return bool(tokens) and _NUMBER_FIELD.reads(tokens)


def code_field(name: Any, automation_id: Any = "") -> bool:
    """Could this field be one for a code that was sent? Every field is, unless its label is wholly that of a small
    number anybody may know, or of a postal, promo or country code. (A search box is told apart by the caller.)"""
    whole = _label(str(name or ""))
    label = _OPEN_CODES.sub(" ", whole).strip()
    if piece_field(name, automation_id) or _CODE_FIELD.search(label):
        return True
    if label != whole:
        return False  # a postal, promo or country code: anybody's
    return not number_field(name)


def short_secret(name: Any, automation_id: Any, text: Any, *, searching: bool = False, in_a_row: bool = False) -> str:
    """Why this short text is never typed into this field ("" when it may be): it may be a code somebody was sent,
    or one digit or letter of it. ``in_a_row``: the field is one of a row of short fields of the same shape."""
    text = str(text or "").strip()
    bare = re.sub(r"[\s\-]", "", text)
    if searching or not bare:
        return ""
    short = len(bare) <= 8 and bare.isalnum()
    if short and (piece_field(name, automation_id) or in_a_row):
        return "the field is one box of several that together take a code"
    says_code = piece_field(name, automation_id) or bool(_CODE_FIELD.search(_label(str(name or ""))))
    if code_text(text) and code_field(name, automation_id) and (says_code or not _ISO_DATE.fullmatch(text)):
        return "a short number into a field that is not plainly for a quantity, a date or a postal code may be a " \
               "code somebody sent"
    return ""


_EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
_PHONE = re.compile(r"(?<!\d)\+?\d[\d\s().\-]{7,}\d(?!\d)")


def personal_text(text: Any) -> bool:
    text = str(text or "")
    return bool(_EMAIL.search(text) or _PHONE.search(text) or allow_all.text_category(text))


def personal(field_name: Any, text: Any, automation_id: Any = "") -> bool:
    """Does this put a person's details into the page: by what the field is for, or by what the text is?"""
    about = purposes(field_name) | purposes(id_text(automation_id))
    return bool(about & PERSONAL) or personal_text(text)


# Words that are the name of many sites and of none: saying one of them does not name a site.
_ORDINARY = frozenset(
    "search find people books book shop store mail news maps home info online web site page pages portal world "
    "global group data cloud help support docs music video videos photos photo jobs travel food health money bank "
    "pay games game sports sport weather live today daily best free direct express market plus hub link links tech "
    "media press blog forum community social chat talk friends family kids school work office business shopping "
    "deals sale order orders account login secure mobile digital city local life love time open easy quick fast "
    "smart cars auto house homes rent hotel hotels flights tickets events movies film films radio".split())


def site_named(request: Any, page_url: Any) -> bool:
    """Did the user's own request name this site by its registered name ("search wikipedia for ...")? False when
    the request is not known, and for a name that is an ordinary word (search., find., people., books.)."""
    said = set(_label(str(request or "")).split())
    try:
        host = (urlsplit(str(page_url or "")).hostname or "").lower()
    except ValueError:
        return False
    from .web_links import site_of

    name = site_of(host).split(".")[0]
    return bool(said) and len(name) >= 4 and name not in _ORDINARY and name in said


def _for_a_person(field_name: Any, automation_id: Any) -> bool:
    """Does the field's own label or id say it takes a person's details or a message? Then it is no search box,
    whatever a caller took it for."""
    about = purposes(str(field_name or "")) | purposes(id_text(automation_id))
    return bool(about & (PERSONAL | {"message"}))


def classify_fill(field_name: str, text: str, *, automation_id: str = "", searching: bool = False,
                  page_url: str = "", fields: Iterable[tuple[str, str]] = (), named: bool = False,
                  secure: int = 0) -> Verdict:
    """The class of typing into a field without sending it. Only the site's own search box takes text without a
    question (``searching``: its own label is wholly search words), on a page that is known and not protected,
    and a person's details only on a site the user named. Every other field asks: filling it, writing over what
    it holds, and free text alike."""
    area = page_area(page_url, fields, secure)
    if area:
        return _of_area(area)
    if searching and not _for_a_person(field_name, automation_id) and not (personal_text(text) and not named):
        return Verdict(SEARCH, "the site's own search box")
    if personal(field_name, text, automation_id):
        return Verdict(DETAILS, "it puts a person's details into the page")
    return Verdict(FILL, "it puts text into a field of the page that is not its search box")


def classify_submit(field_name: str, text: str, *, automation_id: str = "", searching: bool = False,
                    page_url: str = "", fields: Iterable[tuple[str, str]] = (), named: bool = False,
                    secure: int = 0) -> Verdict:
    """The class of typing into a field and sending it. Only the site's own search box is harmless, on a page that
    is known and not protected, and with a person's details only on a site the user named."""
    area = page_area(page_url, fields, secure)
    if area:
        return _of_area(area)
    private = personal(field_name, text, automation_id) or personal_text(text)
    if searching and not _for_a_person(field_name, automation_id) and not (personal_text(text) and not named):
        return Verdict(SEARCH, "the site's own search box")
    return Verdict(FORM, "it sends a form" + (" with personal data" if private else ""))


# --------------------------------------------------------------------------- cookie notices

# Only the word itself marks a part of a page as its cookie notice ("consent", "tracking" and "privacy" stand on
# many other parts: a parcel's tracking, a consent to a recording, a data request).
COOKIE_WORDS = _inside("cookie", "cookies", "ملفات تعريف الارتباط", "الكوكيز", "كوكيز", "ملفات الارتباط",
                       "témoins de connexion")
# The private choices of a notice, the most private first.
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
# What else a cookie notice offers on its face: to choose which. A part of a page that mentions cookies and offers
# a refusal, but neither to accept nor to choose, is not taken for the notice.
NOTICE_SETTINGS = _inside(
    "settings", "cookie settings", "preferences", "manage", "manage cookies", "manage preferences", "customize",
    "customise", "options", "more options", "choices", "manage choices", "let me choose", "learn more",
    "الإعدادات", "إعدادات", "تفضيلات", "إدارة", "تخصيص", "خيارات",
    "configurar", "configuración", "preferencias", "gestionar", "personalizar", "opciones",
    "paramètres", "préférences", "gérer", "personnaliser", "options",
    "instellingen", "voorkeuren", "beheren", "aanpassen", "opties")
# The user's own words: did they speak of the cookie notice, and did they say to accept? ("Close the window" and
# "read the notice" are not about a cookie notice.)
ASKED_ABOUT_BANNER = _inside("cookie", "cookies", "cookie banner", "cookie notice", "cookie popup",
                             "cookiemelding", "cookiebanner", "cookiewall", "cookievenster", "cookiepopup",
                             "كوكيز", "الكوكيز", "ملفات تعريف الارتباط", "ملفات الارتباط")
ASKED_TO_ACCEPT = _inside("accept", "allow", "agree", "اقبل", "قبول", "وافق", "موافق", "اسمح",
                          "acepta", "aceptar", "permite", "permitir", "accepte", "accepter", "autorise", "autoriser",
                          "accepteer", "accepteren", "toestaan", "akkoord")


def refusal_rank(name: str) -> int:
    """How private a notice's choice is: 0 the most private ("Reject all"), 1 "Necessary only", 2 "Continue
    without accepting"; -1 when it is not a refusal."""
    label = _label(name)
    return next((n for n, pattern in enumerate(REFUSALS) if pattern.match(label)), -1)


def notice_choice(name: Any) -> bool:
    """Is this what a cookie notice offers beside a refusal: to accept, or to choose which cookies?"""
    label = _label(str(name or ""))
    return bool(label) and bool(ACCEPTS.search(label) or NOTICE_SETTINGS.search(label))


def asked(pattern: re.Pattern[str], request: Any) -> bool:
    return bool(pattern.search(_label(str(request or ""))))
