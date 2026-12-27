"""The news site a request names, and the address of its front page.

27 Dec 2026: "open the top six news articles on Yahoo News, ... a separate Word document" was started with the browser on a
cloud console. The skill read whatever page was in front, found no stories there and stopped: nobody had turned "Yahoo News"
into a page to open. Words only: nothing is read or opened here (``chains`` does that).

A name counts where it says where the news comes from. "News about Reuters", "not Yahoo" and "email it to CNN" name none, and
short names that are words too ("nos", "wired") count only after "on", "from" and the like, or alone in an answer.
"""
from __future__ import annotations

import re
from typing import Iterable

from .chart_wishes import fold

# (the names people say, on folded words; the front page). The longer names first.
_SITES: tuple[tuple[str, str], ...] = (
    (r"yahoo(?: (?:news|noticias|actualites?|nieuws))?|ياهو(?: نيوز)?", "https://www.yahoo.com/news/"),
    (r"bbc (?:arabic|عربي)|بي بي سي(?: عربي)?", "https://www.bbc.com/arabic"),
    (r"bbc (?:news )?mundo", "https://www.bbc.com/mundo"),
    (r"bbc(?: news)?|bbc co uk", "https://www.bbc.com/news"),
    (r"cnn(?: news)?|سي ان ان", "https://edition.cnn.com/"),
    (r"cnbc", "https://www.cnbc.com/"), (r"nbc(?: news)?", "https://www.nbcnews.com/"),
    (r"abc news", "https://abcnews.go.com/"), (r"cbs(?: news)?", "https://www.cbsnews.com/"),
    (r"fox ?news", "https://www.foxnews.com/"),
    (r"sky ?news arabia|سكاي نيوز(?: عربيه)?", "https://www.skynewsarabia.com/"), (r"sky ?news", "https://news.sky.com/"),
    (r"reuters|رويترز", "https://www.reuters.com/"), (r"associated press|ap news", "https://apnews.com/"),
    (r"bloomberg", "https://www.bloomberg.com/"),
    (r"(?:ال)?جزيره(?: نت)?", "https://www.aljazeera.net/"), (r"al ?jazeera(?: english)?", "https://www.aljazeera.com/"),
    (r"العربيه نت|قناه العربيه", "https://www.alarabiya.net/"), (r"al ?arabiya", "https://english.alarabiya.net/"),
    (r"(?:the )?guardian", "https://www.theguardian.com/international"),
    (r"(?:the )?(?:new york|ny) times|nytimes", "https://www.nytimes.com/"),
    (r"(?:the )?(?:new york|ny) post|nypost", "https://nypost.com/"),
    (r"(?:the )?washington post", "https://www.washingtonpost.com/"),
    (r"(?:the )?wall street journal|wsj", "https://www.wsj.com/"), (r"usa today", "https://www.usatoday.com/"),
    (r"politico", "https://www.politico.com/"), (r"axios", "https://www.axios.com/"), (r"npr", "https://www.npr.org/"),
    (r"the economist", "https://www.economist.com/"), (r"the verge", "https://www.theverge.com/"),
    (r"techcrunch", "https://techcrunch.com/"), (r"engadget", "https://www.engadget.com/"),
    (r"ars technica", "https://arstechnica.com/"), (r"google news|جوجل نيوز", "https://news.google.com/"),
    (r"hacker news", "https://news.ycombinator.com/"), (r"arab news", "https://www.arabnews.com/"),
    (r"euronews", "https://www.euronews.com/"), (r"france ?24|فرانس 24", "https://www.france24.com/"),
    (r"deutsche welle", "https://www.dw.com/"), (r"(?:the )?daily mail", "https://www.dailymail.co.uk/"),
    (r"el pais", "https://elpais.com/"), (r"el mundo", "https://www.elmundo.es/"), (r"la vanguardia", "https://www.lavanguardia.com/"),
    (r"rtve(?: noticias)?", "https://www.rtve.es/noticias/"), (r"infobae", "https://www.infobae.com/"), (r"clarin", "https://www.clarin.com/"),
    (r"le monde", "https://www.lemonde.fr/"), (r"le figaro", "https://www.lefigaro.fr/"), (r"le parisien", "https://www.leparisien.fr/"),
    (r"france ?info", "https://www.franceinfo.fr/"), (r"nu(?: |\.)nl", "https://www.nu.nl/"), (r"(?:de )?telegraaf", "https://www.telegraaf.nl/"),
    (r"(?:de )?volkskrant", "https://www.volkskrant.nl/"),
    (r"اليوم السابع", "https://www.youm7.com/"), (r"الشرق الاوسط", "https://aawsat.com/"),
    (r"المصري اليوم", "https://www.almasryalyoum.com/"),
    # words too, in one of the languages: only where they are said as a source
    (r"!nos", "https://nos.nl/"), (r"!nrc", "https://www.nrc.nl/"), (r"!vrt", "https://www.vrt.be/vrtnws/nl/"), (r"!hln", "https://www.hln.be/"),
    (r"!wired", "https://www.wired.com/"), (r"!the independent", "https://www.independent.co.uk/"),
    (r"!the telegraph", "https://www.telegraph.co.uk/"), (r"!msn", "https://www.msn.com/"), (r"!liberation", "https://www.liberation.fr/"),
)
_NAMES = re.compile("(?<!\\w)(?:[وبلف](?=[\u0621-\u064a]))?(?:" + "|".join(
    f"(?P<s{i}>{names.lstrip('!')})" for i, (names, _url) in enumerate(_SITES)) + r")(?!\w)")
_SOURCE = re.compile(  # right before a name: this is where it comes from
    r"(?<!\w)(?:on|from|at|in|open|visit|use|using|via|go to|over to|switch to|en|de|del|desde|abre|usa|sur|depuis|ouvre|op|van|uit|naar|open|gebruik|"
    r"من|في|علي|افتح|عبر)(?: (?:the|la|el|le|de|het|site|website|page|sitio|موقع|صفحه))*$")
_NOT_IT = re.compile(  # ... and this one is no source
    r"(?<!\w)(?:about|regarding|concerning|sobre|acerca de|a propos de|over|عن|حول|not|no|except|without|instead of|rather than|and not|sin|en vez de|"
    r"en lugar de|pas|sauf|au lieu de|niet|behalve|in plaats van|مش|مو|بدون|بدل|غير|(?:e ?mail|send|post|share|forward)(?: (?!and|then)\w+){0,4} to)"
    r"(?: (?:from|on|the|de|desde|sur|van|op|من|في))*$")
_ENDS_THERE = re.compile(r"^(?: ,|$| (?:news|nieuws|site|website|and|then|y|et|en|puis|dan|please|today|homepage|\. nl)(?!\w))")  # "de nos articles"
_OF_ANOTHER_KIND = re.compile(r"^ (?:mail|e ?mail|finance|calendar|search|account|bookmark|correo|بريد|ايميل)(?!\w)")
_DOMAIN = re.compile(r"(?<![\w@./-])(?:https?://)?((?:[a-z0-9-]+\.)+(?:com|org|net|co|io|tv|news|info|co\.uk|uk|es|fr|nl|be|de|it|eg|sa|ae|ca|au))"
                     r"(/[^\s,;\"'<>)]*)?(?![\w@])", re.I)
_TYPED = re.compile(r'\(you asked: ".*?" the user answered: "(.*)"\)\s*$', re.I | re.S)  # ``controller``: a typed answer
ANSWER_WORDS = 8  # a line this short that names a site is an answer: "BBC please", "nos, on the desktop"


def _in(line: str) -> list[str]:
    """The front pages one line names as a source, in its order, each once."""
    found: list[tuple[int, str]] = []
    low = re.sub(r"[^\s,;<>()\"]+@[^\s,;<>()\"]+", " ", str(line or "").casefold())  # "send it to bob@example.com"
    low = re.sub(r" (?:dot|punto|point|punt|نقطة|دوت) (?=(?:com|org|net|co|io|tv|news|info|uk|es|fr|nl|be|de)\b)", ".", low)  # as it is spoken
    for m in _DOMAIN.finditer(low):
        known = next((url for names, url in reversed(_SITES) if url.split("/")[2].removeprefix("www.") == m[1].removeprefix("www.")), "")
        if not _NOT_IT.search(fold(low[:m.start()])):
            found.append((m.start(), f"https://{m[1]}{m[2]}" if m[2] and len(m[2]) > 1 else known or f"https://{m[1]}/"))
    words = fold(_DOMAIN.sub(lambda m: " " * len(m[0]), low))
    short = len(words.replace(",", " ").split()) <= ANSWER_WORDS
    for m in _NAMES.finditer(words):
        names, url = _SITES[int(str(m.lastgroup)[1:])]
        before = words[:m.start()].rstrip()
        if _NOT_IT.search(before) or _OF_ANOTHER_KIND.match(words[m.end():]):
            continue
        if names.startswith("!") and (not _ENDS_THERE.match(words[m.end():]) or not _SOURCE.search(before) and not (
                short and before.split()[-1:] in ([], [","]))):
            continue
        found.append((m.start(), url))
    return list(dict.fromkeys(url for _at, url in sorted(found)))


def named(lines: Iterable[str]) -> list[str]:
    """The front pages the user named for this request: those of the newest line that names one ("no, the BBC")."""
    for line in reversed([str(x or "") for x in lines]):
        typed = _TYPED.search(line)  # the question names sites too ("BBC News, Reuters or Yahoo News?"): no words of the user's
        for part in ((typed[1], line[:typed.start()]) if typed else (line,)):
            found = _in(part)
            if found:
                return found
    return []


def chosen_otherwise(lines: Iterable[str]) -> bool:
    """Their last words choose without a name: "the second one", "you pick"."""
    last = next((x for x in reversed([str(x or "") for x in lines]) if x.strip()), "")
    typed = _TYPED.search(last)
    words = " ".join(fold(typed[1] if typed else last).split()[-8:])
    return bool(re.search(
        r"(?<!\w)(?:the )?(?:first|second|third|last|1st|2nd|3rd)(?: one)?(?: please)?$|(?<!\w)(?:you (?:pick|choose|decide)|your choice|up to you|"
        r"any(?: one| of them)?|whichever\w*|(?:el|la) (?:primer[oa]|segund[oa]|tercer[oa]|ultim[oa])|elige tu|(?:le|la) (?:premiere?|deuxieme|"
        r"second|seconde|troisieme|derniere?)|a toi de choisir|de (?:eerste|tweede|derde|laatste)|kies jij|(?:ال)?(?:اول|اولي|ثاني|ثانيه|ثالث|ثالثه)|"
        r"اختار انت|انت اختار|علي كيفك)(?: (?:one|please|por favor|graag))?$", words))


def shown_in(title: str, url: str) -> bool:
    """Does a browser window's title show this site ("Yahoo News - Latest headlines")?"""
    return url in _in(title) or any(_SITES[int(str(m.lastgroup)[1:])][1] == url for m in _NAMES.finditer(fold(title)))


_PAGE = re.compile(
    r"(?<!\w)(?:(?:this|that|the (?:current|open|same)|same|esta|este|cette|ce|deze|dit|dezelfde) (?:\w+ )?(?:page|site|website|tab|pagina|sitio|web|"
    r"onglet|tabblad|pestana)|(?:on|at the top of|from) (?:the|my) (?:page|screen|tab)|in front of me|(?:that|which) (?:is|are) open|(?:i have|i ve got) open|"
    r"here|aqui|ici|hier|en (?:la )?pantalla|a l ecran|op (?:het|mijn) scherm|هنا|هون|(?:هذه|هذا|هاي|هاد|نفس) (?:ال)?(?:صفحه|موقع)|"
    r"(?:علي|في) (?:ال)?(?:شاشه|صفحه)|قدامي)(?!\w)")


def speaks_of_the_page(line: str) -> bool:
    """"The six stories on this page": the page in front is the one they mean, whatever is on it."""
    return bool(_PAGE.search(fold(line)))


_GENERAL = frozenset(  # "open the latest tech news" names no site
    "the a an my your our some any all each every this that these those new top best latest last current recent today todays tonight yesterday breaking "
    "daily weekly morning evening world local national international global regional foreign tech technology sports sport business science health "
    "politics political finance financial economic economy entertainment culture weather travel climate important main major biggest big good bad more "
    "other different separate six five four three two seven eight nine ten one and or then of in on from for to read get take find show open las los "
    "la el ultimas ultimos principales les des du de dernieres het laatste belangrijkste nieuwste".split())
_LIKE_A_PAPER = re.compile(
    r"(?<!\w)(?:open|visit|from|on|at|abre|desde|ouvre|sur|depuis|van|op) (?:the |el |la |le |de |het )?"
    r"((?:\w+ ){1,2}(?:news|noticias|nieuws|gazette|post|herald|tribune|times|journal|chronicle|observer|courier))(?!\w)")


def unknown_name(line: str) -> str:
    """A news site by a name that is not in the list ("open Example News"), as it was said; "" for none."""
    text = str(line or "")
    typed = _TYPED.search(text)
    for m in _LIKE_A_PAPER.finditer(fold(text[:typed.start()] if typed else text)):
        words = m[1].split()
        while words and words[0] in _GENERAL:
            words.pop(0)
        if len(words) > 1 and not any(w in _GENERAL or w.isdigit() for w in words[:-1]):
            return " ".join(w.capitalize() for w in words)
    return ""


def in_title(title: str, name: str) -> bool:
    """Does a browser window's title show the site of this name?"""
    return bool(name) and fold(name) in fold(title)
