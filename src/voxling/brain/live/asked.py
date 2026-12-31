"""Did the user ask for this? Checked in code before the live model's jobs start.

Two failures of 22 Dec 2026 on ``gemini-4-live``. Asked only what it thought of Bitcoin's future, it handed the job
worker an older conversation's request: six news articles were opened, read and reported. Told "suggest a website
that we can take the news from, and then open the top six", it picked a site by itself and did everything. The
instruction says not to do either; nothing checked it.

``Asked`` sits in front of ``task`` (op delegate), ``screen_job`` (op start) and the live model's own steps (``act``,
``skill``). The job worker's steps are not checked again: its job was. In order:

1. **A choice first.** The words ask to suggest or recommend something the job needs ("suggest a website and then
   open..."), or ask for the news with no site named, none in front and none preferred: nothing starts. The model is
   told to offer two or three options and wait. The whole request is kept here (``Held``), so after the answer the
   job starts with all of it: how many, where to save, the format. When the request makes files and names no place
   for them, where to save is asked in that same question (24 Dec 2026: it was a second question, once the work
   had started), and the place in the answer counts ("BBC, desktop"). It is read only from what is left of the
   answer once the choice is taken out (``place_in_answer``): "the one open here" names a site, not a folder.
2. **Asked for.** ``judge`` compares the job's text with what the user said in this conversation and what Voxling
   offered: which things (news, a document, a tab, an email, a site...), how many, and whether their latest words ask
   for work at all or only ask a question. It knows the five languages and takes well under a millisecond. Only what
   it cannot tell goes to the decision model (``decide``, about 0.2 s, DECIDE_S at most); what that cannot tell
   either depends on what a mistake costs (``_undecided``).

What the user said counts, never what a page, a document, an old conversation or the model says.

It also knows which **piece of work** a line belongs to (``Work``, ``goes_on``). On 23 Dec 2026 a news site wanted to
check that the visitor is human, the user did that and said "I verified the access. Continue with your job.", and Voxling
asked a second time where to save: every line started a request of its own. An answer belongs to the work: while the
user has a failed, stopped or unfinished request go on, everything they settled for it holds, and the job that starts
gets all of it. A request of its own starts fresh, and never inherits a folder. One rule decides it, here.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from ...core.text import N_
from ...skills.counted import rest_of_sentence
from ..evidence import READ_ONLY_SKILLS
from . import job_worker
from .answers import YES, _words, answer_kind
from .prompt import spoken_language

log = logging.getLogger("voxling.live.asked")

RUN, ANSWER, UNSURE, ASK = "run", "answer", "unsure", "ask"
DECIDE_S = 1.2  # the longest an unclear job waits for the decision model
HEAR_S = 1.0  # the longest it waits for words of the user that are still being written out
CUT_S = 2.5  # a request that stops in the middle ("Show my calendar and then add.") waits this long for its rest, ...
CUT_SPEAKING_S = 8.0  # ... and this long while the user still speaks
BARE_S = 2.5  # a request that names no content while the user speaks on: this long for the first words to be written out
WRITTEN_S = 1.0  # ... and what they said is written out this soon after they stop
KEEP_S = 300.0  # a request held for the user's choice is kept this long
KEEP_LINES = 8  # of the user's lines, the ones compared with a job
WORK_S = 1800.0  # unfinished work can go on for this long
KEEP_WORKS = 4  # pieces of work kept
CUT_WORDS = 6  # Voxling said no more than this between two lines: it was cut off, and the user went on
GOING_ON_S = 30.0  # and no longer than this passed between them
PIECES_S = 4.0  # two lines this close with nothing said between them are one sentence

WHICH_ONE = N_("Which one would you like?")  # tr: beside the orb while Voxling offers the user two or three options and waits
WHICH_NEWS_SITE = N_("Which news site should Voxling open?")  # tr: beside the orb while Voxling waits for the user's choice of a news website
UNKNOWN_NEWS_SITE = N_("Voxling does not know where {site} is. What is its web address, or which other news site should it open?")  # tr: {site} is the name of a news site as the user said it
WHICH_SITE_AND_PLACE = N_("Which news site, and where should Voxling save the files?")  # tr: beside the orb while Voxling waits for the user's choice of a news website and of a folder for the files it will make


# =========================================================================== words

# Arabic writes "and", "the", "to", "with" onto the word: واقترح, الأخبار, للموقع, بالوورد.
_AR = r"(?<!\w)(?:[وف]?(?:ال|لل|بال|كال|[بلكسحته])?)"


def _any(latin: str = "", arabic: str = "") -> re.Pattern[str]:
    """Words of any of the five languages, folded as ``answers._words`` folds them (no accents, one alef)."""
    parts = []
    if latin:
        parts.append(rf"(?<!\w)(?:{latin})(?!\w)")
    if arabic:
        parts.append(rf"{_AR}(?:{arabic})(?:\w{{0,4}})(?!\w)")
    return re.compile("|".join(parts))


# What a job can be about, by one name in every language.
THINGS: dict[str, re.Pattern[str]] = {
    "news": _any(r"news|newsfeed|headlines?|noticias?|noticiero|actualites?|nouvelles|infos|nieuws\w*|journaux", "اخبار|خبر|نشره"),
    "article": _any(r"articles?|stories|story|articulos?|artikel\w*|berichten", "مقال|مقالات"),
    "site": _any(r"web ?sites?|sites?|web ?pages?|pages?|sitios?|paginas?|webs?|pagina s|site web|web", "موقع|مواقع|صفحه|صفحات|ويب"),
    "tab": _any(r"tabs?|pestanas?|onglets?|tabblad\w*", "تبويب|تاب|تابات|علامه تبويب"),
    "document": _any(r"documents?|docs?|docx|word|documentos?|documenten|text files?|cv|curriculum", "سيره ذاتيه|سيره الذاتيه|مستند|مستندات|وورد|وثيقه|وثائق|دوكيومنت"),
    "sheet": _any(r"excel|xlsx?|spread ?sheets?|work ?books?|sheets?|hojas? de calculo|hojas?|tableur|classeur|feuilles?|"
                  r"werkblad\w*|rekenblad\w*|csv", "اكسل|اكسيل|جدول|جداول|شيت"),
    "deck": _any(r"power ?points?|pptx?|decks?|slides?|presentations?|presentacion\w*|diapositivas?|diapos?|"
                 r"presentatie\w*|dia s", "بوربوينت|عرض تقديمي|عروض|شرائح|شريحه|سلايد|برزنتيشن|بريزنتيشن|بريزينتيشن"),
    "pdf": _any(r"pdfs?", "بي دي اف"),
    "mail": _any(r"e ?-?mails?|mails?|gmail|outlook|inbox|correos?|courriels?|messagerie|drafts?|borrador\w*|"
                 r"brouillons?|concept", "ايميل|ايميلات|بريد|جيميل|اوتلوك|مسوده|ميل"),
    "message": _any(r"messages?|whatsapp|telegram|teams|slack|mensajes?|bericht|sms|chat", "رساله|رسايل|رسائل|واتساب|واتس|تيليجرام"),
    "event": _any(r"calendars?|schedules?|events?|meetings?|appointments?|reminders?|calendario|eventos?|reunion\w*|citas?|"
                  r"recordatorio\w*|calendrier|agenda|evenements?|rendez ?-?vous|rappels?|afspra\w*|vergadering\w*|"
                  r"herinnering\w*", "تقويم|موعد|مواعيد|اجتماع|اجتماعات|حدث|تذكير|كالندر|ميتنج"),
    "file": _any(r"files?|folders?|downloads?|director\w*|zip|archivos?|carpetas?|descargas|fichiers?|dossiers?|"
                 r"telechargements|bestand\w*|mappen|map", "ملف|ملفات|فولدر|مجلد|مجلدات|تنزيلات|تحميلات"),
    "desktop": _any(r"desktop|escritorio|bureau|bureaublad", "سطح المكتب|ديسكتوب|ديسك توب"),
    "chart": _any(r"charts?|graphs?|plots?|diagrams?|grafic\w*|graphiques?|grafiek\w*", "رسم بياني|مخطط|شارت|رسوم"),
    "picture": _any(r"pictures?|images?|photos?|imagen\w*|fotos?|afbeelding\w*|screenshots?|drawings?|dibujos?|"
                    r"dessins?|tekening\w*", "صوره|صور|سكرين|رسمه"),
    "video": _any(r"videos?|youtube|clips?|movies?|films?|peliculas?", "فيديو|فيديوهات|يوتيوب|فيلم|مقطع"),
    "music": _any(r"music|songs?|spotify|playlists?|musica|cancion\w*|musique|chansons?|muziek|liedje\w*|liedjes",
                  "موسيقي|اغنيه|اغاني|سبوتيفاي"),
    "summary": _any(r"summar\w+|resum\w+|samenvat\w*", "ملخص|لخص|تلخيص|ملخصات"),
    "browser": _any(r"browsers?|chrome|edge|firefox|brave|opera|navegador\w*|navigateurs?", "متصفح|كروم|براوزر|ايدج"),
    "settings": _any(r"settings?|volume|brightness|wi ?-?fi|bluetooth|dark mode|light mode|theme|ajustes|volumen|brillo|"
                     r"parametres|luminosite|instellingen|helderheid", "اعدادات|الصوت|سطوع|واي فاي|بلوتوث|الوضع الداكن"),
    "app": _any(r"apps?|programs?|applications?|notepad|paint|calculator|terminal|aplicacion\w*|programas?|"
                r"applications?|logiciels?|programma\w*", "تطبيق|تطبيقات|برنامج|برامج|الحاسبه|الرسام"),
    "price": _any(r"prices?|bitcoin|btc|crypto\w*|stocks?|shares?|precios?|prix|prijs|prijzen|koers",
                  "سعر|اسعار|بيتكوين|عمله|عملات|اسهم|سهم"),
    "translation": _any(r"translat\w+|traduc\w+|tradui\w+|vertal\w+", "ترجم|ترجمه"),
}
# A job that makes, opens or sends one of these is work, not a look for an answer.
_WORK = frozenset({"news", "article", "tab", "document", "sheet", "deck", "pdf", "mail", "message", "event", "desktop",
                   "chart", "picture", "video", "music"})

# Named in "what do you think of Bitcoin from this chart?" without being anything to open or read.
_TALKED_ABOUT = frozenset({"price", "chart", "picture", "video", "music", "app", "settings", "desktop"})

# Doing something on the PC. The words of a request ("open", "put it in") and of a job's text.
_DO_EN = (
    "open launch start run close quit exit create make build write draft compose type fill add insert put place save "
    "store export send email mail forward reply share post publish upload download delete remove erase clear empty move "
    "copy paste rename change edit update fix correct replace convert translate sort filter format resize turn set "
    "switch play pause stop skip mute unmute install uninstall print attach zip unzip compress extract book order buy "
    "schedule reschedule cancel remind draw paint highlight select click press scroll drag prepare generate design "
    "organize organise clean tidy arrange align merge combine split group color colour bold increase decrease raise "
    "lower lock restart shut connect disconnect join record capture crop rotate finish redo undo repeat try use pick "
    "choose go visit navigate log sign refresh reload minimize maximize hide pin test improve shorten expand rewrite "
    "rephrase reword do take bring keep give enter submit subscribe follow unfollow comment block enable disable "
    "activate deactivate transfer separate enlarge shrink center underline italicize number pull push show drop "
    "hand leave let get grab sketch summarize summarise resume continue retry reopen reorder shuffle rewind apply adapt "
    "gather collect compile fetch label mark tag invite call dial message text notify eject scan outline ask execute"
).split()
_LOOK_EN = (
    "look find search see check read compare count list review research analyze analyse calculate compute google "
    "browse lookup investigate examine inspect measure verify proofread sum summarize summarise watch monitor scan "
    "identify locate explore"
).split()
_DO_LATIN = (
    # Spanish
    r"abr(?:e|ir|a|eme|elo|ela)|lanza\w*|inicia\w*|cierra\w*|cerrar|crea(?:r|me|lo|la)?|haz(?:me|lo|la|los|las)?|hacer(?:me|lo)?|"
    r"escrib\w+|redact\w+|anad\w+|agreg\w+|pon(?:er|me|lo|la|los|las|ga)?|guard\w+|envi\w+|mand(?:a|ar|ame|alo|e)\w*|"
    r"respond\w+|compart\w+|public(?:a|ar|alo)|sub(?:e|ir|elo)|descarg\w+|borr(?:a|ar|alo|ala|e)|elimin\w+|quit(?:a|ar|alo)|muev\w+|mover\w*|"
    r"copi(?:a|ar|alo|e)|peg(?:a|ar|alo)|cambi(?:a|ar|alo|ala|e)|edit(?:a|ar|alo)|actualiz\w+|arregl\w+|corrig\w+|"
    r"correg\w+|reemplaz\w+|convert\w+|conviert\w+|traduc\w+|orden(?:a|ar|alo)|reproduc\w+|paus(?:a|ar)|instal(?:a|ar|e|alo)|"
    r"imprim\w+|adjunt\w+|reserv(?:a|ar|ame)|compr(?:a|ar|ame)|program(?:a|ar|ame)|dibuj(?:a|ar|ame)|prepar(?:a|ar|ame)|"
    r"resum(?:e|ir|elo|eme)|sub(?:raya|rayar)|apag\w+|encend\w+|enciend\w+|sigue|continua|repit\w+|termin(?:a|ar)|usa(?:r)?|"
    # French
    r"ouvr\w+|lanc(?:e|er|ez)|demarr\w+|ferm(?:e|er|ez)|cre(?:e|er|ez)|fai(?:s|re|tes)|ecri(?:s|re|vez|ve)|redig\w+|"
    r"ajout(?:e|er|ez)|met(?:s|tre|tez)|enregistr\w+|sauvegard\w+|envo(?:ie|yer|yez)|repond(?:s|re|ez)|partag(?:e|er|ez)|"
    r"publi(?:e|er|ez)|telecharg\w+|supprim\w+|effac\w+|enlev\w+|deplac\w+|colle(?:r|z)?|renomm\w+|chang(?:e|er|ez)|"
    r"modifi(?:e|er|ez)|corrig(?:e|er|ez)|remplac\w+|convertis?\w*|tradui\w+|tri(?:e|er|ez)|jou(?:e|er|ez)|"
    r"install(?:e|er|ez)|imprim(?:e|er|ez)|joins|joindre|reserv(?:e|er|ez)|achet\w+|planifi\w+|dessin(?:e|er|ez)|"
    r"prepar(?:e|er|ez)|resum(?:e|er|ez)|etein\w+|allum\w+|continu(?:e|er|ez)|termin(?:e|er|ez)|utilis(?:e|er|ez)|"
    # Dutch
    r"open(?:en)?|start(?:en)?|sluit(?:en)?|maak|maken|schrijf|schrijven|voeg|zet|zetten|plaats(?:en)?|bewaar|bewaren|"
    r"opslaan|sla|stuur|sturen|verstuur|versturen|verzend\w*|beantwoord\w*|deel|delen|download(?:en)?|verwijder(?:en)?|"
    r"wis(?:sen)?|verplaats(?:en)?|kopieer|kopieren|plak(?:ken)?|hernoem\w*|wijzig(?:en)?|verander(?:en)?|bewerk(?:en)?|"
    r"vervang(?:en)?|vertaal|vertalen|sorteer|sorteren|speel|spelen|installeer|installeren|print(?:en)?|boek|boeken|"
    r"koop|kopen|bestel(?:len)?|plan(?:nen)?|teken(?:en)?|samenvatten|vat|doe|doen|ga|zoek(?:en)? op|stop(?:pen)?|gebruik(?:en)?"
)
_DO_AR = (
    "افتح|تفتح|فتح|نفتح|شغل|تشغل|اقفل|سكر|اغلق|اعمل|تعمل|نعمل|سوي|تسوي|ساوي|تساوي|اكتب|تكتب|انشئ|تنشئ|انشا|جهز|تجهز|صمم|"
    "اضف|تضيف|ضيف|زود|حط|تحط|ضع|تضع|خلي|تخلي|خليه|احفظ|تحفظ|حفظ|سيف|خزن|ابعت|تبعت|ابعث|ارسل|ترسل|رسل|دز|طرش|رد|شارك|"
    "انشر|حمل|تحمل|نزل|تنزل|احذف|تحذف|امسح|تمسح|شيل|تشيل|انقل|تنقل|حرك|انسخ|تنسخ|الصق|سمي|غير|تغير|عدل|تعدل|صلح|تصلح|"
    "صحح|بدل|تبدل|حول|تحول|ترجم|تترجم|رتب|ترتب|لخص|تلخص|وقف|ثبت|تثبت|اطبع|تطبع|ارفق|ترفق|احجز|تحجز|اشتر|اطلب|ذكرني|"
    "اكبس|تكبس|عبي|تعبي|ارسم|ترسم|لون|كبر|صغر|كمل|تكمل|اكمل|اجعل|اجعله|استخدم|جيب|هات|وزع|اضغط|اختار|اختر|روح|ادخل|اعد|عيد|اعتمد|نفذ"
)
_LOOK_LATIN = (
    r"busc\w+|encuentr\w+|encontr\w+|mir(?:a|ar|e)|revis(?:a|ar|e)|le(?:e|er|eme)|compar(?:a|ar|e)|cuent(?:a|ame)|cont(?:ar)|"
    r"comprueb\w+|investig\w+|analiz\w+|calcul(?:a|ar)|muestr\w+|cherch\w+|trouv\w+|regard\w+|verifi\w+|li(?:s|re|sez)|"
    r"compt(?:e|er)|analys(?:e|er)|calcul(?:e|er)|montr\w+|zoek(?:en)?|vind(?:en)?|kijk(?:en)?|controleer|lees|lezen|"
    r"vergelijk(?:en)?|tel(?:len)?|bereken(?:en)?|toon|laat zien"
)
_LOOK_AR = "ابحث|تبحث|دور|تدور|شوف|تشوف|اقرا|تقرا|قارن|تقارن|عد|احسب|تحسب|راجع|تراجع|حلل|تحلل|تاكد|لاقي|تلاقي|فرجيني|وريني"

_DO = _any(r"(?:" + "|".join(_DO_EN) + r")|" + _DO_LATIN, _DO_AR)
_DO_OTHER = _any(_DO_LATIN, _DO_AR)  # outside English a request's verb is told by its form, wherever it stands
_LOOK_OTHER = _any(_LOOK_LATIN, _LOOK_AR)
_DO_WORDS, _LOOK_WORDS = frozenset(_DO_EN), frozenset(_LOOK_EN)

# What a job does, by what a mistake costs.
_CHANGES = _any(
    r"creat\w*|mak(?:e|ing)|writ\w+|draft\w*|compos\w+|typ(?:e|ing)|fill\w*|add(?:ing)?|insert\w*|put|sav(?:e|ing)|"
    r"stor(?:e|ing)|export\w*|send\w*|e ?-?mail (?:to|it|them)|forward\w*|repl(?:y|ying)|shar(?:e|ing)|post|publish\w*|"
    r"upload\w*|download(?:ing)?|delet\w+|remov\w+|eras\w+|clear|empty|mov(?:e|ing)|copy|past(?:e|ing)|renam\w+|chang\w+|"
    r"edit\w*|updat\w+|fix\w*|replac\w+|convert\w*|install\w*|uninstall\w*|print\w*|attach\w*|zip|unzip|book|order|buy|"
    r"pay|schedul\w+|cancel\w*|draw\w*|turn (?:on|off)|set")
_OPENS = _any(r"open(?:s|ing)?|launch\w*|start|run|visit\w*|navigat\w+|go to|show|play\w*|bring up|abr\w+|ouvr\w+|openen",
              "افتح|تفتح|فتح|شغل|روح")

_NUMBERS = {
    "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12,
    "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10,
    "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "sept": 7, "huit": 8, "neuf": 9, "dix": 10,
    "twee": 2, "drie": 3, "vier": 4, "vijf": 5, "zes": 6, "zeven": 7, "acht": 8, "negen": 9, "tien": 10,
    "اثنين": 2, "اتنين": 2, "ثلاث": 3, "ثلاثه": 3, "تلات": 3, "تلاته": 3, "اربع": 4, "اربعه": 4, "خمس": 5, "خمسه": 5,
    "ست": 6, "سته": 6, "سبع": 7, "سبعه": 7, "ثمان": 8, "ثمانيه": 8, "تمانيه": 8, "تسع": 9, "تسعه": 9, "عشر": 10, "عشره": 10,
}
_COUNTED = re.compile(r"(?<![\w.:/-])(\d{1,2}|" + "|".join(map(re.escape, sorted(_NUMBERS, key=len, reverse=True)))
                      + r")(?![\w:/-]|\.\d| ?(?:am|pm|percent|%|o'clock))")
_DOMAIN = re.compile(r"(?<![\w@])(?:[a-z0-9-]+\.)+(?:com|org|net|co|io|gov|edu|tv|news|info|app|dev|ai|me|uk|es|fr|nl|be|"
                     r"de|it|eg|sa|ae|jo|lb|ma|ca|au)\b")
# News sites by the names people say. The addresses are ``web_links.KNOWN_NEWS``.
_NEWS_NAMES = _any(
    r"yahoo\w*|bbc|cnn|cnbc|msnbc|nbc|abc news|cbs|fox ?news|sky ?news|reuters|associated press|ap news|bloomberg|"
    r"al ?-?jazeera|al ?-?arabiya|the guardian|guardian|(?:new york|ny|la|los angeles|financial|irish|japan) times|"
    r"nytimes|washington post|wall street journal|wsj|usa today|politico|axios|npr|the economist|forbes|the verge|"
    r"techcrunch|wired|google news|msn|bing news|apple news|ground news|hacker news|reddit|euronews|france ?24|"
    r"deutsche welle|dw|daily mail|the independent|the telegraph|the sun|el pais|el mundo|la vanguardia|rtve|marca|"
    r"infobae|clarin|le monde|le figaro|liberation|franceinfo|france info|bfm\w*|le parisien|nos|nu nl|nu\.nl|telegraaf|"
    r"volkskrant|nrc|vrt|hln|rtl",
    "الجزيره|العربيه نت|قناه العربيه|سكاي نيوز|بي بي سي|سي ان ان|رويترز|ياهو|جوجل نيوز|اليوم السابع|الشرق الاوسط|"
    "فرانس 24|الاهرام|المصري اليوم|الشروق|روسيا اليوم")
_LITTLE = frozenset(
    "the a an and or of to for from with in on at by is are was were be been it its this that these those them they "
    "you your i my me we our us he she his her what which who how why when where do does did can could would will "
    "should have has had not no yes please then also just now so one all any some each every about into onto over up "
    "down out off as if than there here want need like user asked current latest top new first last voxling said "
    "make open go get put take tell give show let use thing things something el la los las un una de en y o que es "
    "por para con mi tu lo le les des du et ou est ce dans sur pour avec mon ma het een van op met voor mijn dat die "
    "في من على الى عن مع هذا هذه يا ما هو هي و او ثم كل لي انا انت".split())

_META = re.compile(  # nothing asked: about the conversation itself
    r"^(?:(?:please |can you |could you |why (?:are|do) you |i (?:said|want) |you (?:should|have to|must) |don't |do not |"
    r"stop )?(?:speak\w*|talk\w*|answer|reply|respond|habl\w+|parl\w+|spreek|praat|antwoord|احكي|تكلم|اتكلم|تحكي|تتكلم|جاوب|رد)\b.{0,40}"
    r"|(?:in|en|بال|ب)\s?(?:english|arabic|spanish|french|dutch|ingles|espanol|arabe|anglais|francais|engels|nederlands|"
    r"انجليزي|انجليزيه|عربي|عربيه)(?: please)?"
    r"|(?:hello|hey|hi|are you (?:there|listening|still there)|can you hear me|do you hear me|did you hear me|"
    r"you didn't answer.{0,30}|what about my question|سامعني|الو|هل تسمعني|انت معي)(?: voxling| فوكسلينج)?)$")

# --------------------------------------------------------------------------- what a line is

_LEAD = re.compile(  # before the verb of a request
    r"^(?:(?:ok|okay|so|now|then|and|or|but|also|please|just|first|second|next|well|alright|right|hey|hi|hello|voxling|no|nope|yes|yeah|"
    r"yep|sure|actually|maybe|perhaps|um|uh|uhm|hmm|oh|let's|lets|let us|again|after that|afterwards|finally|quickly|"
    r"instead|go ahead|go on|help me|try to|you can|you could|you should|you may|you need to|you have to|we can|we could|we should|"
    r"we need to|i want to|i wanna|i need to|i'd like to|i would like to|i'll need you to|to|"
    r"(?:do you think you (?:can|could|would)|(?:can|could|would|will|won't) you)(?: please| just| also| now| then| maybe| kindly)*|"
    r"(?:would you be|are you) able to|is it possible (?:for you )?to|"
    r"i(?:'d| would)? (?:want|need|like) you (?:now )?to|i'm asking you to|would you mind|do me a favor)[ ,]+)+")
_NOT_DOING = re.compile(r"(?:do (?:you|u|we|they|i|not)|let me (?:know|think|see|ask)|(?:give|get) me (?:your|an?) (?:\w+ )?(?:opinion|"
                        r"thoughts?|view|answer|explanation|idea|prediction|guess)|take a (?:look|guess)|go (?:deeper|into (?:more )?details?)|"
                        r"ask (?:you|me|yourself)|"
                        r"get back to|keep (?:answering|talking|speaking)|leave (?:it|that))(?!\w)")
_WANTS = re.compile(  # a request with a noun: "I want the news in Word", "I need a chart"
    r"(?<!\w)(?:i (?:want|need|would like|wanna have)|i'd like|we need|give me|get me|bring me|quiero|quisiera|necesito|"
    r"me gustaria|dame|je veux|je voudrais|j'aimerais|il me faut|donne moi|ik wil|ik heb .{0,30}nodig|geef me|graag)(?!\w)"
    r"(?! (?:to (?:know|ask|understand|hear|learn)|your (?:opinion|thoughts|view)|you to (?:tell|explain|answer)|"
    r"saber|preguntar|savoir|demander|weten|vragen))"
    r"|(?<!\w)(?:اريد|اريدك|بدي|بدنا|عايز|عايزه|عاوز|عاوزه|عايزك|ابغي|ابغا|ابي|ابيك|اعطيني|عطيني|اديني|ممكن|محتاج|محتاجه|ياريت|لو سمحت)(?!\w)"
    r"(?! (?:اعرف|اسال|افهم|تقول|تخبر|تشرح|رايك))")
_SEES = re.compile(  # "Can you see the news on the screen?" asks what Voxling sees, not to do anything with it
    r"^(?:ok |okay |so |and |now |but )*(?:can|could|do|did) you (?:\w+ )?(?:see|hear|remember|know|understand|notice|tell)(?!\w)")
_ASKING = re.compile(
    r"^(?:what|what's|whats|how|how's|why|when|where|where's|who|who's|whose|which|is|are|am|was|were|do|does|did|has|have|had|"
    r"should|shall|may|might|can (?:i|we|it|this|that|they|the)|could (?:i|we|it|this|that|they|the)|would (?:it|this|that|i|we|they|the)|will (?:it|this|that|i|we|they|the|he|she)|"
    r"tell me|explain|"
    r"que|cual|cuales|como|cuando|donde|quien|por que|cuanto\w*|hay|es|son|esta|dime|"
    r"quoi|quel\w*|comment|quand|ou est|qui|pourquoi|combien|est ce|qu'est|qu'en|que penses|dis moi|"
    r"wat|hoe|waarom|wanneer|waar|wie|welke?|hoeveel|is het|zijn|heb je|heeft|vertel|"
    r"ما|ماذا|شو|ايش|وش|ايه|كيف|ازاي|شلون|ليش|ليه|لماذا|متي|امتي|وين|فين|اين|مين|من هو|من هي|كم|قديش|هل|قلي|قولي|اخبرني|اشرح)(?!\w)")
_OPINION = re.compile(
    r"(?<!\w)(?:what (?:do|would|did) (?:you|u) (?:think|say|make of|expect|predict)|(?:do|would) (?:you|u) (?:think|say|believe|expect|reckon)|"
    r"what(?:'s| is| are) your (?:opinion|view|views|take|thoughts?|prediction|guess)|your (?:opinion|thoughts|prediction)|how do you feel about|"
    r"should i|is it worth|is it a good idea|"
    r"(?:que|qu') ?(?:opinas|piensas|te parece|crees)|crees que|tu opinion|deberia|"
    r"qu'en penses|que penses|penses tu|tu penses|tu crois|crois tu|ton avis|votre avis|devrais je|"
    r"wat (?:vind|denk) je|denk je|vind je|jouw mening|je mening|zou ik|moet ik|"
    r"(?:ما|شو|ايش|ايه|وش) رايك|رايك|برايك|توقعك|توقعاتك|هل تعتقد|تعتقد|تتوقع|تفتكر|هل تظن)(?!\w)")
_AUX = re.compile(r"(?<!\w)(?:do|does|did|would|will|can|could) (?:you|u|i|we|they|he|she|it)(?!\w)|(?<!\w)make of(?!\w)")
_HOW_TO = re.compile(r"^(?:how (?:do|can|could|would|should|to)|como (?:puedo|hago|se)|comment (?:faire|je|puis|on)|"
                     r"hoe (?:kan|moet|doe) ik|كيف (?:يمكن|اقدر|ممكن|اعمل|احفظ|افتح)|ازاي (?:اقدر|اعمل|احفظ|افتح))")
# "Yes", "do it", "again", "the same in Gmail", "you didn't open them": the job goes back to words said before.
_GO = re.compile(
    r"(?<!\w)(?:do (?:it|that|this|so|them)|go ahead|go on|go for it|continue|carry on|keep going|proceed|try again|once more|"
    r"one more time|you (?:didn't|did not|haven't|forgot|missed|stopped)|why (?:didn't|haven't|did) you (?:do|open|make|finish|stop|save|send)|"
    r"nothing happened|didn't (?:work|open|happen|save|send)|(?:not|isn't|aren't) (?:done|finished|working)|"
    r"i (?:already )?(?:requested|told you|asked (?:for|you to))|"
    r"hazlo|sigue|continua|otra vez|de nuevo|no (?:lo )?(?:has|hiciste)|adelante|"
    r"fais le|vas y|continue|encore une fois|recommence|tu n'as pas|"
    r"doe het|doe maar|ga door|ga verder|nog een keer|opnieuw|je hebt .{0,20}niet|"
    r"اعملها|اعمله|سويها|سويه|ساويها|كمل|كملي|كمله|استمر|واصل|مره تانيه|مره ثانيه|مره اخري|كمان مره|(?:ما|لم) (?:فتح|تفتح|عمل|تعمل|سوي|تسوي|حفظ|تحفظ|بعت|تبعت|كتب|تكتب|غير|تغير)\w*|معملت\w*|مفتحت\w*|محفظت\w*|طلبت\w*|قلتلك|قلت لك)(?!\w)")
_REMARK = re.compile(  # may be about the work before, or about anything else
    r"(?<!\w)(?:i (?:can't|cannot|can not|don't) see|(?:it|you|they) should|(?:not|isn't|aren't) there|i (?:wanted|meant)|"
    r"no (?:lo|la|los|las) veo|deberia\w*|je ne (?:le |la |les )?vois pas|devrait|ik zie .{0,20}niet|moet(?:en)?|مش شايف|ما بشوف|لازم)(?!\w)")
_BACK = re.compile(  # words that point at something said or made before
    r"(?<!\w)(?:it|that|this|them|those|these|same|again|instead|too|as well|another|other|others|the rest|"
    r"eso|esos|esas|esto|estos|estas|ese|esa|mismo|misma|tambien|otro|otra|otros|otras|"
    r"ca|cela|ceux|celles|ces|cette|meme|aussi|autre|autres|"
    r"dat|deze|dit|ze|hetzelfde|dezelfde|ook|andere|"
    r"هذا|هذه|هذي|هاي|هاد|هاده|ده|دي|دول|هدول|هذول|ذلك|تلك|نفس|نفسه|نفسها|كمان|برضو|ايضا|تاني|تانيه|غيره|غيرها)(?!\w)"
    r"|(?<!\w)\w{3,}(?:ها|هم|هن)(?!\w)")
_CORRECTS = re.compile(  # "not Word, PDF", "in Arabic", "longer", "the second one"
    r"^(?:no|nope|not|nee|niet|non|pas|لا|مش|مو|مب)(?!\w)|(?<!\w)(?:more|longer|shorter|bigger|smaller|better|less|rather|instead|"
    r"mas|menos|mejor|plus|moins|plutot|mieux|langer|korter|groter|kleiner|beter|liever|اكثر|اقل|اطول|اقصر|اكبر|اصغر|احسن|بدل)(?!\w)")
FRAGMENT_WORDS = 6  # this few words after a job are about it

# --------------------------------------------------------------------------- a choice the user asked for

_ASK_VERB = (r"suggest|recommend|propose|advise|sugier\w+|suger\w+|recomiend\w+|recomend\w+|propon\w*|suggere\w*|recommand\w+|"
             r"propos(?:e|ez|er)|conseill\w+|suggereer|adviseer|raad")
_CHOICE = re.compile(
    rf"(?:^|(?<!\w)(?:and|then|also|please|you|to|just|first|so|ok|okay|or|let's|maybe|y|e|luego|que|me|puedes|et|puis|ensuite|peux|tu|"
    rf"moi|en|dan|daarna|mij|voxling) )(?:{_ASK_VERB})(?: me| us| moi| nous| mij| ons|nos)?(?! (?:that|it|this|him|her|them) )(?!\w)"
    r"|(?<!\w)(?:what|which|any|some) (?:\w+ )?(?:options|choices|alternatives|suggestions|recommendations)(?!\w)"
    r"|(?<!\w)which (?:\w+ ){0,3}?(?:do you (?:think|recommend|suggest|prefer)|would you (?:pick|choose|recommend|suggest|use)|"
    r"should (?:we|i)|is (?:the )?(?:best|better))"
    r"|(?<!\w)what (?:\w+ ){0,2}?(?:do you|would you) (?:recommend|suggest)"
    r"|(?<!\w)(?:give|show|offer) me (?:some|a few|a couple of|two|three|2|3|the|my)?\s?(?:options|choices|ideas|suggestions|alternatives)"
    r"|(?<!\w)(?:help me|let me|let us|let's|we can|we will|we'll) (?:choose|pick|decide)(?!\w)|(?<!\w)ask me which(?!\w)"
    r"|(?<!\w)(?:que|cuales son las) opciones|(?<!\w)cual (?:\w+ ){0,2}?(?:recomiendas|sugieres|crees|prefieres|es mejor)|"
    r"(?<!\w)(?:ayudame a|dejame) elegir|(?<!\w)dame (?:unas |algunas |dos |tres )?(?:opciones|ideas|sugerencias)"
    r"|(?<!\w)quelles (?:sont les )?(?:options|possibilites)|(?<!\w)(?:lequel|laquelle|quel \w+|quelle \w+) (?:me |tu )?"
    r"(?:conseilles|recommandes|proposes|penses|preferes|est (?:le|la) meilleure?)|(?<!\w)aide moi a choisir|"
    r"(?<!\w)donne moi (?:des|quelques|deux|trois) (?:options|idees|choix|suggestions)"
    r"|(?<!\w)stel (?:\w+ ){1,8}?voor(?!\w)|(?<!\w)welke (?:\w+ )?(?:opties|raad je|zou je|vind je|denk je|is (?:het )?(?:beste|beter))|"
    r"(?<!\w)(?:help me|laat me) kiezen|(?<!\w)geef me (?:een paar |wat |twee |drie )?(?:opties|ideeen|suggesties)"
    rf"|{_AR}(?:اقترح|تقترح|رشح|ترشح|انصح|تنصح)(?:ي|لي|لنا|ني|نا|يلي|ولي)?(?!\w)"
    r"|(?<!\w)(?:شو|ايش|ما|ايه|وش) (?:هي )?(?:ال)?(?:خيارات|اختيارات|اقتراحات|اقتراحاتك)|(?<!\w)(?:اعطيني|عطيني|اديني|هات) (?:\w+ )?(?:خيارات|اختيارات|اقتراحات)|"
    r"(?<!\w)(?:ساعدني|خليني) (?:اختار|اختر|احدد)|(?<!\w)(?:اي|انهي) (?:\w+ ){0,2}?(?:افضل|احسن|تنصح|تقترح|برايك)(?!\w)")
_YOU_PICK = re.compile(
    r"(?<!\w)(?:you (?:pick|choose|decide)|your (?:choice|pick|call)|(?:pick|choose|decide|select) (?:one|any|whichever|whatever|the best|it yourself|"
    r"for me|yourself|a good one|the one you)|whichever (?:you|one you|is|works)|whatever you (?:like|want|think|prefer)|any (?:one|of them|site|website|app)? ?(?:is fine|will do|"
    r"works|you (?:like|want))|up to you|surprise me|doesn't matter|don't ask|without asking|"
    r"elige (?:tu|uno|una|el mejor|la mejor)|tu eliges|el que (?:quieras|prefieras)|la que (?:quieras|prefieras)|como quieras|no me preguntes|sin preguntar|da igual|"
    r"choisis (?:toi|un|une|le|la)|a toi de choisir|c'est toi qui choisis|celui que tu veux|celle que tu veux|comme tu veux|peu importe|sans demander|"
    r"kies (?:jij|zelf|er|maar|de beste)|jij mag kiezen|jij kiest|maakt niet uit|zonder te vragen|"
    r"(?:اختار|اختر|اختاري|حدد) (?:انت|انتي|واحد|وحده|الافضل|الاحسن|الانسب|لي)|انت (?:اختار|اختر|حدد)|علي كيفك|علي ذوقك|اي واحد|زي ما تحب|مثل ما تحب|"
    r"ما يهم|مش مهم|ما تفرق|بدون ما تسال|لا تسال)(?!\w)")
# Something the job needs before it can start, even when the words ask for it last ("open the news and suggest a site").
_SOURCE = _any(r"web ?sites?|sites?|sources?|pages?|apps?|programs?|browsers?|services?|stores?|shops?|platforms?|tools?|"
               r"templates?|themes?|folders?|places?|channels?|newspapers?|sitios?|paginas?|fuentes?|aplicacion\w*|tiendas?|"
               r"plantillas?|carpetas?|applications?|magasins?|modeles?|dossiers?|bronnen|bron|winkels?|sjablo\w+|mappen",
               "موقع|مواقع|مصدر|مصادر|صفحه|تطبيق|برنامج|متصفح|متجر|قالب|مجلد|مكان|قناه|جريده")
_WRITING = _any(r"e ?-?mails?|mails?|letters?|messages?|repl(?:y|ies)|notes?|posts?|correos?|cartas?|mensajes?|lettres?|"
                r"courriels?|brie(?:f|ven)|berichten?", "ايميل|رساله|رد|خطاب|منشور|بوست")

# --------------------------------------------------------------------------- the news

_THIS_PAGE = re.compile(
    r"(?<!\w)(?:(?:this|these|those|the current|that|the same|same) (?:\w+ )?(?:page|site|website|tab|news|articles?|stories|headlines|links?|ones?)|on (?:the|my) screen|"
    r"on (?:this|the) page|(?:at|on|from) (?:the )?top(?: of|,|$| you| there)|you (?:can )?see|here|in front of me|these|those|aqui|ici|"
    r"esta (?:pagina|web)|este sitio|estas|en (?:la )?pantalla|cette page|ce site|ces|a l'ecran|deze|op (?:het|mijn) scherm|"
    r"هنا|هون|هذه|هذا|هذي|هاي|هاد|هدول|هذول|دي|ده|دول|نفس|(?:علي|في|ب) ?(?:ال)?(?:شاشه|صفحه)|اللي (?:قدامي|مفتوح|مفتوحه))(?!\w)")
_NEWS_ABOUT = re.compile(
    r"(?<!\w)(?:news|headlines|articles?|stories|noticias|actualites?|nouvelles|infos|nieuws|artikelen) "
    r"(?:about|on|regarding|related to|concerning|of|sobre|acerca|de|del|sur|concernant|a propos|over) "
    r"(?!(?:the|my|a|each|every|it|them|this|that|separate|el|la|las|los|un|una|cada|le|les|hoy|aujourd\S*|vandaag|today|desktop|word|screen)(?!\w))\w"
    r"|(?:اخبار|مقالات) (?:عن|حول|بخصوص) \w")
_NEWS_FROM = re.compile(  # "the news from Daily Planet", "Daily Planet News": a site by a name not in the list
    r"(?<!\w)(?:news|headlines|articles|stories|noticias|actualites|nouvelles|nieuws) (?:from|at|on|in|desde|van|depuis) "
    r"(?!(?:the|my|a|an|each|every|it|them|this|that|there|here|separate|new|different|today|yesterday|around|all|word|tabs?|"
    r"documents?|excel|two|three|four|five|six|\d|one|which|where|what|any|some|el|la|las|los|un|una|le|les|de|het|een)(?!\w))\w{3,}")
_NAMED_NEWS = re.compile(r"\b(?!(?:Open|The|Top|Latest|Yes|And|Then|Six|Five|Some|My|Get|Show|Read|Today|Breaking|World|Local|Tech|"
                         r"Sports|Business|I|Daily|Morning|Good|Bad|Any|More|All|Put|Summarize|Take|Check|Find|Okay|Ok|Hey|Voxling|"
                         r"Current|Recent|Important|Main|Big|Major|International|Global|Other|Those|These)\b)"
                         r"[A-Z][a-z]+ (?:[A-Z][a-z]+ )?News\b")

_OWN_NEWS = re.compile(  # news the user writes, not reads
    r"(?<!\w)(?:create|make|write|design|build|draft|crea|escribe|cree|ecris|maak|schrijf) (?:me )?(?:a|an|my|our|un|una|une|een) "
    r"(?:\w+ ){0,3}?(?:news|noticias?|actualites?|nieuws\w*)(?!\w)|(?:اكتب|اعمل|انشئ) (?:لي )?(?:خبر|نشره)")

OFFERS = {
    "en": "BBC News, Reuters, Yahoo News", "ar": "Al Jazeera (الجزيرة), BBC News عربي, Sky News Arabia (سكاي نيوز عربية)",
    "es": "El País, BBC News Mundo, RTVE Noticias", "fr": "Le Monde, France 24, Franceinfo", "nl": "NOS, NU.nl, NRC",
}


def fold(text: str) -> str:
    return " ".join(_words(text))


def clauses(text: str) -> list[str]:
    """The parts of a line, folded: cut at its punctuation."""
    return [c for c in (fold(p) for p in re.split(r"[.,;:!?\n؟،؛]+", str(text or ""))) if c]


def things(folded: str) -> set[str]:
    return {name for name, words in THINGS.items() if words.search(folded)}


def counts(folded: str) -> set[int]:
    return {n for n in (int(w) if w.isdigit() else _NUMBERS[w] for w in _COUNTED.findall(folded)) if 2 <= n <= 50}


def sites(text: str) -> set[str]:
    """Web sites named: an address's own name, or a news site people know ("bbc", "yahoo")."""
    low = str(text or "").lower()
    found = {max(d.split(".")[:-1] or [d], key=len) for d in _DOMAIN.findall(low)}
    found |= {" ".join(m.split()) for m in _NEWS_NAMES.findall(fold(text))}
    return {re.sub(r"\W|news$|^the ", "", s) or s for s in found}


def content(folded: str) -> set[str]:
    """The words that say what it is about."""
    out = set()
    for w in folded.split():
        if w in _LITTLE or w.isdigit() or len(w) < 3:
            continue
        w = re.sub(r"^(?:وال|بال|لل|ال|و)(?=\w{3})", "", w)
        out.add(w[:6] if len(w) > 6 else w.removesuffix("s"))
    return out


REQUEST, LOOK, GO, QUESTION, META, TALK = "request", "look", "go", "question", "meta", "talk"


def kind_of(line: str) -> str:
    """What the user's words are: a request for work on the PC, a request only to look something up, an answer or a
    word that goes on with what was said before, a question, words about the conversation itself, or talk."""
    whole = fold(line)
    if not whole:
        return TALK
    if _META.match(whole):
        return META
    looks = asks = False
    for part in clauses(line):
        # "open the news and suggest a site then open six": every part after an "and" can hold the verb
        for piece in re.split(r" (?:and then|and also|and|then|after that|also) ", f" {part} ".replace("  ", " ")):
            piece = piece.strip()
            if _SEES.match(piece):
                asks = True
                continue
            lead = _LEAD.match(piece + " ")
            bare = piece[lead.end():].strip() if lead else piece
            first = bare.split(" ", 1)[0] if bare else ""
            if first in _DO_WORDS and not _NOT_DOING.match(bare):
                return REQUEST
            if first in _LOOK_WORDS:
                looks = True
            if _ASKING.match(piece):
                asks = True
            elif _WANTS.search(piece) or (_DO_OTHER.search(piece) and not _is_english(piece)):
                return REQUEST
            elif _LOOK_OTHER.search(piece) and not _is_english(piece):
                looks = True
    if looks:
        return LOOK
    words = whole.split()
    if answer_kind(line, "") == YES or (_GO.search(whole) and not _OPINION.search(whole)):
        return GO
    if asks or _OPINION.search(whole) or re.search(r"[?؟]\s*$", str(line or "")):
        return QUESTION
    if _CORRECTS.search(whole) and len(words) <= 14 or (_REMARK.search(whole) and len(words) <= 8):
        return GO
    return TALK


_ENGLISH = frozenset("the a an and is are was to of in on for it that this you i my me we what how do does did can will "
                     "with from about at have has not be if or so".split())


def _is_english(folded: str) -> bool:
    """Spanish, French and Dutch verbs that are English words too ("open", "plan", "start") decide nothing here."""
    words = folded.split()
    return folded.isascii() and sum(w in _ENGLISH for w in words) * 5 >= len(words)


def asks_choice(line: str) -> bool:
    """The user wants to be offered a choice before the work goes on: "suggest a website and then open the top six".

    Not when the suggestion is itself the result ("open my CV and suggest improvements", "write an email and suggest
    Thursday"), when there is no work beside it ("suggest a good film"), or when Voxling is to choose ("suggest one
    and pick it yourself")."""
    text = " | ".join(clauses(line))
    if _YOU_PICK.search(text):
        return False
    for m in _CHOICE.finditer(text):
        before, after = text[:m.start()], text[m.end():]
        then = re.split(r"(?:\||(?<!\w)(?:and|then|after that|so that|that we can|so we can|y|luego|despues|et|puis|ensuite|en|dan|daarna)(?!\w)|"
                        r"(?<!\w)(?:و(?=\w{3})|وبعدين|بعدين|ثم)\s?)", after, maxsplit=1)
        chosen = then[0]
        more = kind_of(then[1].replace("|", ".")) == REQUEST or bool(_DO.search(then[1])) if len(then) > 1 else False
        works = kind_of(before.replace("|", ".")) == REQUEST or bool(_DO.search(before)) if before.strip(" |") else False
        in_writing = bool(_WRITING.search(before.rsplit("|", 1)[-1]))
        if more and not in_writing:
            return True
        if (works or more) and _SOURCE.search(m.group(0) + " " + chosen):
            return True
    return False


def news_without_site(line: str) -> bool:
    """The user asks to open or collect the news and says nothing about where from: no site, no page in front of
    them, no subject to search for."""
    folded = fold(line)
    about = things(folded)
    if "news" not in about or kind_of(line) != REQUEST:
        return False
    if sites(line) or _THIS_PAGE.search(folded) or _NEWS_ABOUT.search(folded) or _NEWS_FROM.search(folded):
        return False
    if _NAMED_NEWS.search(str(line or "")) or _YOU_PICK.search(folded) or _OWN_NEWS.search(folded):
        return False
    return bool(_OPENS.search(folded) or counts(folded) or about & {"tab", "document", "deck", "sheet", "mail"})


def preferred_news(settings: Any, spec: str) -> list[str]:
    """The lines of the saved preferences that name a news site. None at all unless ``memory.allowed`` lets the model ``spec``
    be told of them: not with memory off, not with sharing off for an online model, never in a private conversation."""
    from ..memory import allowed, read_preferences

    if not allowed(settings, spec):
        return []
    return [line for line in read_preferences().splitlines()
            if sites(line) and (_NEWS_NAMES.search(fold(line)) or "news" in things(fold(line)))]


def is_news_page(title: str) -> bool:
    """A browser window's title shows a news site or a news page (not a search, a mailbox or a video)."""
    folded = fold(title)
    if re.search(r"(?<!\w)(?:google search|youtube|gmail|outlook|inbox|bing search|new tab)(?!\w)", folded):
        return False
    return bool(_NEWS_NAMES.search(folded) or THINGS["news"].search(folded))


# --------------------------------------------------------------------------- does it go on with the same work?

_NOW = r"(?: (?:now|again|then|already|please|ahora|ya|otra vez|maintenant|nu|weer|الان|هلا|هلق|دلوقتي|تاني|ثاني))*"
# "Continue", "try again", "do the rest": said outright.
_GO_ON = re.compile(
    r"(?<!\w)(?:continue|carry on|keep (?:going|at it|working)|resume|proceed|retry|"
    r"go (?:on|ahead)(?= ?(?:$|with|and|then|please|now|voxling|again|continue|try|finish))|"
    r"try (?:it |that |this |them |once )?(?:again|more|one more time|now)|give it another (?:try|go|shot)|"
    r"(?:do|run|make|start|redo) (?:it|that|them|this) (?:all )?(?:again|over|once more|one more time)|start (?:again|over)|"
    r"pick up (?:from )?where|(?:finish|complete|do) (?:the (?:rest|others?|remaining\w*|job|work|task|request)|it|that|them|"
    r"your (?:job|work|task)|what (?:you|i|is|was)\w*)|(?:get )?back to (?:it|work|the (?:job|work|task)|your (?:job|work|task))|"
    r"once more|one more time|"
    r"sig(?:ue|an|as|amos)|continua(?:r|lo|la)?|continuemos|prosigue|adelante|reanud\w+|retom\w+|intenta(?:lo|r|rlo)? (?:de nuevo|otra vez|ahora|nuevamente)|"
    r"prueba(?:lo)? (?:de nuevo|otra vez|ahora)|vuelve a (?:intent|prob|hac)\w+|otra vez|de nuevo|nuevamente|"
    r"(?:termina|acaba|completa)(?:lo|la|los|las)?(?: (?:el|lo que) (?:trabajo|resto|falta\w*))?|haz(?:lo|la|los|las| el resto| lo que falta)|"
    r"continue[rzs]?|continuons|reprends?|reprenez|reprendre|poursuis|poursuivez|vas y|allez y|re ?essa(?:ie|ye)\w*|retente\w*|"
    r"essa(?:ie|ye)\w* (?:encore|a nouveau|de nouveau|maintenant)|encore une fois|(?:a|de) nouveau|recommence\w*|refais\w*|"
    r"(?:finis|termine)(?: le (?:travail|reste))?|fais le(?: reste|(?= ?$))|"
    r"ga (?:maar |nu |gewoon )?(?:door|verder)|doorgaan|verdergaan|hervat\w*|probeer (?:het |maar )?(?:opnieuw|nog (?:een keer|eens)|nu|weer)|"
    r"opnieuw|nog (?:een keer|eens)|maak (?:het|ze|de rest) af|doe (?:de rest|het(?: nog een keer)?)|"
    r"[تن]?كمل(?:ي|ها|ه|هم|وا)?|[تا]كمل(?:ي|ها|ه|هم)?|[تا]?تابع(?:ي)?|[تا]?واصل(?:ي)?|[تا]?ستمر(?:ي)?|استمر|"
    r"(?:جرب|جربي|جربها|حاول|حاولي|عيدها|اعيدها|اعملها|سويها|ارجع) (?:مره )?(?:تاني\w*|ثاني\w*|اخري|كمان مره|مجددا|من جديد|الان|هلا|هلق|دلوقتي)|"
    r"(?:اعد|عيد|اعيد|كرر) (?:ال)?(?:محاوله|كره)|مره (?:تانيه|ثانيه|اخري)|كمان مره|من جديد|خلص(?:ها|ه|هم| الشغل| الباقي)|"
    r"(?:اعمل|سوي|خلص) (?:ال)?(?:باقي|بقيه))(?!\w)")
# ... of which these ask for finished work once more, and "the same for the BBC" for the same work with something else.
_ONCE_MORE = re.compile(
    r"(?<!\w)(?:again|over|once more|one more time|retry|otra vez|de nuevo|nuevamente|encore une fois|nouveau|recommence\w*|refais\w*|"
    r"re ?essa\w+|opnieuw|nog (?:een keer|eens)|تاني\w*|ثاني\w*|اخري|كمان مره|من جديد|مجددا|محاوله)(?!\w)")
_THE_SAME = re.compile(
    r"(?<!\w)(?:the same(?: thing| work| job)?|lo mismo|(?:la )?meme chose|hetzelfde|(?:نفس|ذات) (?:ال)?(?:شي|شيء|شغله|حاجه|عمل|امر)) "
    r"(?:again|for|with|from|on|para|con|de|pour|avec|voor|met|van|ل\w*|مع|من|علي|ب\w*)(?!\w)")
# The user did what was in the way ("I passed the check", "it works now"): that counts while the work is unfinished.
_IS_CLEAR = re.compile(
    r"(?<!\w)(?:(?:i|we|i've|we've|i have|we have|just|already)(?: (?:have|just|already|also|now|it|finally|manually|successfully))* "
    r"(?:did|done|passed|verified|completed|solved|finished|confirmed|proved|proven|checked|clicked|accepted|allowed|approved|signed|logged|"
    r"closed|unlocked|unblocked|fixed|opened|connected|installed|entered|granted|gave|given|cleared|removed|enabled|dismissed|answered)|"
    r"(?:it|it's|that|that's|this|everything|everything's|he|she|they|the (?:\w+ ){1,3}?)(?: ?(?:is|are|has been|have been|should be|should|does|did))?"
    r"(?: (?:now|all|already|finally))* (?:works?|worked|working|done|open|opened|ready|fixed|unlocked|unblocked|cleared|passed|verified|loaded|"
    r"accepted|gone|signed in|logged in|through|good|ok|okay|fine|accessible|available|back)|"
    r"(?:i'm|i am|we're|we are)(?: (?:now|all|already|finally))* (?:in|logged in|signed in|done|through|verified|ready|not a robot|human)|"
    r"you (?:should be able to|can (?:access|read|open|see|use|enter|get in)|have access)|(?:access|permission) (?:is |was )?(?:granted|verified|given)|"
    r"(?:ya |lo |la |los |las |me |acabo de |ya lo |ya la )+(?:he )?(?:hice|hecho|hacer\w*|pase|pasado|pasar\w*|verifique|verificado|verificar\w*|acepte|aceptado|complete|"
    r"completado|resolvi|resuelto|cerre|cerrado|abri|abierto|confirme|confirmado|entre|entrado|arregle|arreglado|inicie|iniciado|iniciar|"
    r"registrado|registre)|he (?:hecho|pasado|verificado|aceptado|completado|resuelto|cerrado|abierto|confirmado|entrado|arreglado|iniciado)|"
    r"(?:inicie|iniciado|iniciar) (?:la )?sesion|(?:verifique|pase|supere|acepte|complete) (?:el|la|los|las) \w+|"
    r"(?:ya|ahora)(?: (?:si|ya|todo))* (?:esta|funciona|va|puedes|se puede|abre|anda)\w*|"
    r"(?:j'ai|on a|nous avons|c'est|je suis|je me suis|elle est|il est|tout est)(?: (?:deja|bien|tout|maintenant|juste))* "
    r"(?:fait|passe|verifie|valide|connecte\w*|accepte|confirme|termine|resolu|ferme|ouvert|fini|regle|repare|bon|ok|pret|debloque|autorise)|"
    r"(?:ca|cela) (?:marche|fonctionne|y est)|la (?:page|verification) est (?:ouverte|passee|faite|validee|debloquee)|"
    r"(?:ik heb|ik ben|het is|dat is|'t is|alles is|de \w+ is)(?: (?:het|al|nu|de|ze|net|weer|\w+))* "
    r"(?:gedaan|gelukt|geverifieerd|bevestigd|ingelogd|aangemeld|geaccepteerd|klaar|opgelost|gesloten|geopend|voltooid|doorstaan|open|goed|"
    r"in orde|binnen|toegestaan)|(?:het|hij|dat|alles) (?:werkt|doet het|lukt)|"
    r"(?:خلصت|خلصتها|خلصته|عملتها|عملته|عملت|سويتها|سويته|سويت|تحققت|اتحققت|دخلت|وافقت|قبلت|اكدت|فتحت|فتحتها|فتحته|سكرت|سكرتها|اغلقت|حليت|حليتها|"
    r"حليته|اجتزت|تجاوزت|عديت|صلحت|صلحتها|سجلت (?:ال)?دخول\w*|عملت تسجيل)|"
    r"(?:صار|صارت|بقي|هلا|هلق|الان|دلوقتي|كده|هو|هي|الموقع|الصفحه)(?: (?:الان|هلا|هلق|دلوقتي|صار|صارت|بقي))* "
    r"(?:بيشتغل|بتشتغل|يشتغل|تشتغل|شغال\w*|اشتغل\w*|يعمل|تعمل|جاهز\w*|تمام|مفتوح\w*|زبط\w*))(?!\w)"
    r"|^(?:ok |okay |yes |so |bueno |bien |oui |ja |si |طيب |اوكي )*(?:done|all done|all set|ready|finished|passed|verified|solved|fixed|logged in|signed in|"
    r"there you go|listo|lista|hecho|arreglado|fait|c'est bon|pret|voila|termine|klaar|gedaan|gelukt|gefixt|in orde|تم|تمام|جاهز|خلصت)"
    + _NOW + r"$")
_NOT = re.compile(r"(?<!\w)(?:not|never|don't|do not|didn't|did not|can't|cannot|couldn't|won't|haven't|hasn't|isn't|aren't|doesn't|"
                  r"no longer|still (?:not|no)|no|nunca|tampoco|todavia no|aun no|ne|n'\w+|pas|jamais|niet|nooit|geen|"
                  r"لا|لم|لن|ما|مش|مو|مب|لسه|بلاش|بدون ما)(?!\w)")
_WHY_NOT = re.compile(r"^(?:ok |okay |so |but |and |then )*(?:why (?:don't|didn't|not|haven't|do|did)|por que no|pourquoi|waarom|ليش|ليه|لماذا)(?!\w)")
_LATER_ON = re.compile(r"^ ?(?:it |that )?(?:later|tomorrow|tonight|another time|some other time|in (?:a|an|\d+) (?:\w+ )?(?:minutes?|hours?|while|bit)|"
                       r"mas tarde|luego|manana|plus tard|demain|straks|later|morgen|بعدين|لاحقا|بكره|بكرا|غدا)(?!\w)")
_LEAVE_IT = re.compile(
    r"(?<!\w)(?:stop|cancel|abort|drop it|leave it there|(?<=^)enough|that's enough|para|detente|basta|cancela\w*|arrete\w*|annule\w*|stoppen|annuleer|"
    r"وقف|توقف|بطل|بس خلاص|كفايه)(?: (?:it|that|this|everything|now|please|the (?:job|work|task)|ya|todo|tout|maar|nu))*$")
# "Save it", "put them", "make it five": the request's verb has nothing of its own, only what was talked about.
_ON_IT = re.compile(
    r"^(?:\w+ ){0,1}?\w+ (?:it|them|those|these|the (?:first|second|third|last|other|others|rest|same)(?: ones?)?)(?!\w)|"
    r"^\w{3,}(?:lo|la|los|las)(?!\w)(?<!\bla)|^\w+ (?:los|las|le|les|eso|ze|het|die|ca)(?!\w)(?= (?:en|in|on|op|sur|dans|a|au|aan|naar|por|para|$)|$)|"
    r"^(?:\w+ )?\w{2,}(?:ها|هم|هن)(?!\w)")
_INSTEAD = re.compile(r"(?<!\w)(?:instead|rather|this time|en vez|en lugar|mejor|esta vez|plutot|a la place|cette fois|in plaats|liever|deze keer|"
                      r"بدل\w*|احسن|هالمره|المره دي|هذه المره)(?!\w)")
_MORE_OF_IT = re.compile(r"^(?:(?:and|then|also|plus|after that|y|e|luego|despues|tambien|ademas|et|puis|ensuite|aussi|en|dan|daarna|ook|"
                         r"و|ثم|وبعدين|بعدين|وكمان|كمان)(?!\w)|و(?=\w{3}))")
_FILLER = frozenset("ok okay so now then and but please just well yes yeah yep sure the your my this that it with job work task request thing "
                    "rest from where you stopped were left off for me voxling all of doing what i asked bueno ya pues por favor con el la "
                    "tu trabajo tarea bien oui alors maintenant avec le ton votre travail s'il te plait ja nu met de je werk taak "
                    "طيب يلا خلص الشغل شغلك العمل عملك من مع في الان لو سمحت".split())

SAYS_SO, ANSWERS, SAID_AGAIN, CHANGES, PART_OF_IT = "says so", "answers", "said again", "changes it", "part of it"
NEW, RUNNING, OPEN, DONE = "new", "running", "open", "done"


def _said_outright(text: str) -> tuple[int, str, bool]:
    """(+1 it goes on, -1 it does not, 0 nothing said; what else the line says; whether finished work is asked for once
    more). The last word counts: "Stop. No wait, continue." goes on, "don't continue" and "try again later" do not."""
    verdict, rest, more = 0, [], False
    for part in clauses(text):
        found = list(_GO_ON.finditer(part))
        go = next((m for m in reversed(found) if not _LATER_ON.match(part[m.end():])
                   and (_WHY_NOT.match(part) or not _NOT.search(part[max(0, m.start() - 14):m.start()]))
                   and not re.search(r"^ (?:pas|niet)(?!\w)", part[m.end():])), None)
        if go is not None and go.start() and _ASKING.match(part) and not _WHY_NOT.match(part):
            go, found = None, []  # "did you continue?", "should I try again?"
        if go is not None:
            verdict, more = 1, more or bool(_ONCE_MORE.search(part))
            left = f"{part[:go.start()]} {part[go.end():]}"
            clear = _IS_CLEAR.search(left)
            rest.append(left[clear.end():] if clear else left)
        elif found or _STOPPED.search(part) or _LEAVE_IT.search(part):
            verdict = -1
            rest.append(_STOPPED.sub(" ", part) if not found else "")
        else:
            rest.append(part)
    return verdict, " . ".join(r for r in (" ".join(x.split()) for x in rest) if r), more


def _cleared(text: str) -> tuple[bool, str]:
    """(the user did what was in the way, what else the line says)."""
    rest, clear = [], False
    for part in clauses(text):
        m = _IS_CLEAR.search(part)
        if m is not None and not _NOT.search(part[:m.end()]) and not _ASKING.match(part):
            clear = True
            after = part[m.end():]
            joined = re.search(r"(?<!\w)(?:so|and|now|asi que|y|donc|et|dus|en|ف|و) (?=\w)", after)
            rest.append(after[joined.end():] if joined else "")
        else:
            rest.append(part)
    return clear, " . ".join(r for r in (" ".join(x.split()) for x in rest) if r)


def _bare(text: str) -> str:
    """A request from its verb on, without "okay, now please"."""
    folded = " ".join(text.split())
    lead = _LEAD.match(folded + " ")
    return folded[lead.end():].strip() if lead else folded


def _its_own(text: str, words: str, *, weak: bool = False) -> bool:
    """A request (or a look-up) of its own, not one more word about the work ``words`` asks for. ``weak``: nothing
    said outright that the work goes on."""
    folded = fold(text)
    if not [w for w in folded.split() if w not in _FILLER]:
        return False
    if any(_ON_IT.match(_bare(c)) for c in clauses(text)[:1]) and not _THIS_PAGE.search(folded):
        return bool(weak and (things(folded) & _WORK) - things(fold(words)) - {"desktop"})
    named, known = (things(folded) - {"site", "desktop"}) | sites(text), things(fold(words)) | sites(words)
    mine, theirs = _details(folded), _details(fold(words))
    share = len(mine & theirs) / len(mine) if mine else float(bool(named) and named <= known)
    if not _THIS_PAGE.search(folded) and (share >= 0.5 or not weak and named & known):
        return False
    if not named and not sites(text) and len(folded.split()) <= FRAGMENT_WORDS and not weak:
        return False
    return True


# "Continue (with) the letter ...": what is named right after "continue", unless it is only another word for the job, or the
# start of a sentence ("continue the access is fine now").
_THE_OBJECT = re.compile(
    r"^ (?:with |on with |con |avec |met |aan |op )?(?:the|my|our|that|this|el|la|los|las|mi|mis|le|les|l|mon|ma|mes|de|het|mijn|onze) "
    r"(?!(?:job|work|task|request|process|thing|things|rest|same|one|ones|other|others|next|last|first|second|trabajo|tarea|resto|"
    r"proceso|pedido|mismo|misma|travail|tache|reste|suite|demande|meme|werk|taak|opdracht|zelfde)(?!\w))"
    r"(?P<it>\w+)(?! (?:\w+ ){0,2}(?:is|are|was|works?|has|opened|esta|estan|es|funciona|est|sont|marche|fonctionne|werkt|staat)(?!\w))")


def _continues_other_work(text: str, words: str) -> bool:
    """ "Continue the letter to the bank" (or "with" it), when the work is about something else. Only what comes right after
    "continue" says that: "it sent me an email with a code, continue" is still about the work."""
    if _cleared(text)[0]:
        return False
    for part in clauses(text):
        for m in list(_GO_ON.finditer(part))[-1:]:
            left = part[m.end():]
            named, known = things(left) - {"site", "desktop"}, things(fold(words))
            mine, before = _details(left), set(fold(words).split())
            if mine & _details(fold(words)):
                continue
            it = _THE_OBJECT.match(f" {left.strip()}")
            if not named:
                if it is not None and _details(it["it"]) and it["it"] not in before:
                    return True
                continue
            new = [w for w in left.split() if any(p.search(w) for k, p in THINGS.items() if k in named) and w not in before]
            if not named & known or mine and new:  # another kind of thing, or a letter where documents were asked for
                return True
    return False


def _said_again(text: str, words: str) -> bool:
    """The same request once more in the user's words, perhaps with what was missing: "the top six from Reuters, a Word
    document each" after it failed. Its own details must come back; another event or another letter is another request."""
    folded, before = fold(text), fold(words)
    about, asked = things(folded), things(before)
    if not about & asked & (_WORK | {"file", "app", "summary", "translation"}) or (about - asked) & _WORK - {"desktop"}:
        return False
    here, there = sites(text) - {"google", "gmail", "outlook"}, sites(words) - {"google", "gmail", "outlook"}
    if here and there and not here & there or (_THIS_PAGE.search(folded) and not _THIS_PAGE.search(before)):
        return False
    details = _details(before) | {str(n) for n in counts(before)}
    return len(details & (_details(folded) | {str(n) for n in counts(folded)})) * 2 >= len(details)


def _details(folded: str) -> set[str]:
    """What is a request's own: not what is done or made ("create a Word document"), but about what ("cats")."""
    return content(" ".join(w for w in folded.split() if w not in _GENERIC and not w.isdigit() and w not in _NUMBERS
                            and not _DO_OTHER.fullmatch(w) and not _LOOK_OTHER.fullmatch(w)
                            and not any(p.search(w) for p in THINGS.values())))


# In a request without being a detail of it: what is done, and words around it.
_GENERIC = frozenset(fold(w) for w in (
    *_DO_EN, *_LOOK_EN, "first", "second", "third", "next", "other", "others", "same", "one", "ones", "more", "after", "before", "want", "called", "named", "name", "sure", "okay", "each", "separate", "quiero", "quisiera", "necesito",
    "creas", "crees", "cree", "hagas", "haga", "abras", "pongas", "escribas", "guardes", "envies", "busques", "veux", "voudrais", "fasses",
    "wil", "graag", "nouveau", "nouvelle", "nuevo", "nueva", "nieuw", "nieuwe", "اريد", "بدي", "عايز", "اريدك", "جديد", "جديده"))


# Where the rest of a sentence puts a thing, and how: no thing of its own.
_WHERE = content(fold("على سطح المكتب منفصل منفصلة منفصلين لحاله لوحده separado separada separados separadas séparé séparée séparés séparées apart aparte "
                      "afzonderlijk afzonderlijke propio propre eigen"))


def goes_on(text: str, words: str, state: str, *, said: str = "", cut: bool = False) -> str:
    """Does a line go on with the work ``words`` asked for? "" when it is something else, else how: SAYS_SO, ANSWERS
    Voxling's question, SAID_AGAIN, CHANGES it, or PART_OF_IT. Finished work goes on only when they say so, or answer
    what Voxling asked about it.

    ``state``: NEW (nothing started yet), RUNNING, OPEN (failed, stopped, or waiting for the user) or DONE. ``said``: what
    Voxling said just before the line; ``cut``: the line before was the same sentence, cut in two."""
    folded = fold(text)
    if not folded:
        return ""
    verdict, rest, _more = _said_outright(text)
    unfinished = state != DONE
    if verdict < 0:
        return ""
    if _THE_SAME.search(folded):
        return SAYS_SO
    if verdict > 0 or (unfinished and _cleared(text)[0]):
        clear, left = _cleared(rest if verdict > 0 else text)
        rest = left if clear else rest
        if _its_own(rest, words) if kind_of(rest) in (REQUEST, LOOK) else _continues_other_work(text, words):
            return ""
        return SAYS_SO
    kind, asks = kind_of(text), _offered(said)
    if state == RUNNING and not asks and not cut and (
            _elsewhere(folded, words) if kind in (REQUEST, LOOK) else kind in (TALK, GO) and not about_it(text, words, loose=True)):
        return ""  # a job is on its way, and this is something else, or a remark
    if not unfinished:  # "Shall I save it as well?" - "Yes": still about that work
        return ANSWERS if asks and kind in (GO, META, TALK) and len(folded.split()) <= FRAGMENT_WORDS \
            and not (things(folded) & _WORK) - things(fold(f"{words} {said}")) else ""
    if kind in (REQUEST, LOOK):
        if cut and (_MORE_OF_IT.match(folded) or not _its_own(text, words, weak=True)):
            return PART_OF_IT  # "and then attach this file": the rest of a sentence the service cut in two
        if _said_again(text, words):
            return SAID_AGAIN
        if asks and (_BACK.search(folded) or not (things(folded) - {"site", "desktop"}) and len(folded.split()) <= FRAGMENT_WORDS + 2) \
                and not (things(folded) & _WORK) - things(fold(f"{words} {said}")) and not _NEGATES.match(folded):
            return ANSWERS
        if len(folded.split()) <= 14 and (_ON_IT.match(_bare(clauses(text)[0])) or _INSTEAD.search(folded)) \
                and not _THIS_PAGE.search(folded) \
                and not (things(folded) - {"site", "file", "desktop"}) - things(fold(words)):
            return CHANGES
        if _MORE_OF_IT.match(folded) and not _its_own(text, words, weak=True):
            return PART_OF_IT
        return PART_OF_IT if state in (NEW, RUNNING) and _tells_how(folded, words) else ""
    if kind == QUESTION and not (asks and _PICKS.search(folded)) or (
            kind == GO and _ASKING.match(folded) and not _WHY_NOT.match(folded)):  # "did you continue?"
        return ""
    if asks:
        return ANSWERS
    if rest_of_sentence(text) and things(folded) and (cut or state in (NEW, RUNNING) and not _details(folded) - _WHERE):
        return PART_OF_IT  # "in a Word document on my desktop": the user paused before it (23 Dec 2026)
    if len(folded.split()) > 4 and _said_again(text, words):
        return SAID_AGAIN
    if kind in (GO, META) or cut or len(folded.split()) <= FRAGMENT_WORDS:
        return "" if (things(folded) & _WORK) - things(fold(f"{words} {said}")) else PART_OF_IT
    return PART_OF_IT if state in (NEW, RUNNING) and _tells_how(folded, words) else ""


# How a thing of the work is to be: "the information should be inside the pictures", "I want each picture to fill the
# slide". On 31 Dec 2026 such lines came 4 and 16 s after a job had begun, and the job never heard them.
_SHOULD = re.compile(
    r"(?<!\w)(?:should|must|has to|have to|needs?|ought to|shall|supposed to|i want|i need|i'd like|i would like|i mean|i meant|make sure|"
    r"make|put|use|keep|set|write|fill|have|let|add|include|"
    r"deben?|deberian?|tienen? que|quiero|quisiera|necesito|que (?:sea|sean|este|esten|vaya|vayan|ocupe|ocupen)|pon|haz|usa|"
    r"doit|doivent|devrait|devraient|il faut|je veux|je voudrais|mets|fais|utilise|"
    r"moet|moeten|ik wil|zorg|zet|gebruik|"
    r"لازم|بدي|اريد|عايز|عاوز|ابغي|ابي|يكون|تكون|يكونوا|تاخذ|تاخد|تملا|تعبي|خلي\w*|حط\w*|يجب|ضع|استخدم)(?!\w)")
_DEFINITE = re.compile(
    r"(?<!\w)(?:the|each|every|all|both|its|their|these|those|this|that|el|la|los|las|cada|todas?|todos?|le|les|l|chaque|tous|toutes|"
    r"de|het|elke?|alle|iedere?|كل|كلها|كلهم|جميع)(?: \w+)? $|(?<!\w)l'$")
_ANOTHER = re.compile(
    r"(?<!\w)(?:another|new|second|different|separate|otr[oa]s?|nuev[oa]s?|segund[oa]|autres?|nouve\w+|deuxieme|ander|andere|nieuwe?|tweede|"
    r"جديد\w*|تاني\w*|ثاني\w*|اخري|اخر)(?!\w)")
# ... but not to do something else with it: open it, send it, delete it.
_ACTS_ON = re.compile(
    r"^(?:open|close|send|email|mail|share|print|upload|download|delete|remove|erase|play|find|search|show|move|copy|rename|export|"
    r"abre|abrir|cierra|envia\w*|manda\w*|borra\w*|busca\w*|ouvre|ouvrir|ferme|envoie|envoyer|supprime|cherche|sluit|stuur|verstuur|verwijder|zoek|"
    r"افتح\w*|سكر\w*|اغلق|ابعت\w*|ارسل\w*|احذف\w*|امسح|دور|ابحث)(?!\w)")
_ACTS_ON_AT = re.compile(rf"(?<!\w)(?:to |and |then |please |you )?{_ACTS_ON.pattern[1:]}")
# How a hand-over says that something is to be so, in the live model's words: nothing new in itself.
_APPLIES = content(fold("ensure sure update change adjust modify set apply user users wants wanted requested asked request currently running job work task "
                        "current existing itself themselves way include place placed put keep"))
# Said about the work, or to Voxling, and asks nothing of it: "nice, that looks good", "hold on".
_ONLY_SAYS = re.compile(
    r"(?<!\w)(?:nice|good|great|cool|beautiful|perfect|lovely|amazing|awesome|wonderful|interesting|funny|wow|haha|bonito|bien|genial|joli|beau|"
    r"super|mooi|leuk|حلو\w*|جميل\w*|رائع\w*|ممتاز\w*)(?!\w)"
    r"|^(?:ok |okay |just |please )*(?:wait|hold on|hang on|one (?:moment|second|sec|minute)|give me a (?:moment|second|minute)|espera\w*|un momento|attends|"
    r"attendez|un instant|wacht\w*|een moment|momentje|استن\w*|لحظه|دقيقه)(?!\w)")


def _of_the_work(folded: str, names: Iterable[str]) -> bool:
    """One of these things is spoken of as one that is there: "the pictures", "each slide"."""
    return any(_DEFINITE.search(folded[:m.start()]) or re.match(r"[وف]?(?:ال|لل|بال|كال)", m.group())
               for name in names for m in THINGS[name].finditer(folded))


def _tells_how(folded: str, words: str) -> bool:
    """The line says how a thing the work already has is to be, or asks for one more part of it, and names no other work."""
    known, named = things(fold(words)), things(folded)
    if not named & known or (named & _WORK) - known or sites(folded) - sites(words) or _ANOTHER.search(folded) \
            or not _SHOULD.search(folded) or _ACTS_ON.match(_bare(folded)):
        return False
    if _of_the_work(folded, named & known):
        return True
    return bool(re.match(r"(?:add|include|anade|agrega|incluye|ajoute|voeg|اضف|ضيف|زيد)(?!\w)", _bare(folded)))


# What a document, a deck, an email, an event or a sheet has, besides the ``THINGS``: a line that says how one of these is to be
# is about the work.
_PARTS = _any(
    r"titles?|headings?|headlines?|subtitles?|subjects?|bod(?:y|ies)|texts?|fonts?|tones?|colou?rs?|backgrounds?|styles?|themes?|layouts?|designs?|sizes?|"
    r"paragraphs?|sections?|chapters?|bullets?|bullet points?|points|tables?|columns?|rows?|cells?|totals?|numbers?|names?|dates?|times?|places?|guests?|languages?|"
    r"words?|sentences?|greetings?|signatures?|attachments?|logos?|footers?|headers?|information|info|details?|facts|content|sources|captions?|notes|animations?|"
    r"margins?|borders?|introduction|intro|conclusion|ending|end|beginning|order|length|agenda|location|description|"
    r"titulos?|encabezados?|asunto|cuerpo|textos?|letras?|tono|color(?:es)?|fondo|estilo|diseno|tamano|parrafos?|secciones?|tablas?|columnas?|filas?|numeros?|"
    r"nombres?|fechas?|horas?|lugar|invitados|idioma|palabras?|frases?|saludo|firma|adjuntos?|informacion|detalles?|datos|contenido|fuentes|notas|"
    r"titres?|objet|corps|textes?|polices?|ton|couleurs?|fond|taille|paragraphes?|tableaux?|colonnes?|lignes?|nombre|noms?|dates?|heure|lieu|invites|langue|mots?|"
    r"phrases?|salutations?|signature|pieces? jointes?|informations?|contenu|sources|"
    r"titels?|onderwerp|tekst(?:en)?|lettertype|toon|kleur(?:en)?|achtergrond|stijl|grootte|alinea s?|tabel(?:len)?|kolom(?:men)?|rij(?:en)?|getallen|naam|namen|"
    r"datum|tijd|plaats|gasten|taal|woorden|zin(?:nen)?|begroeting|handtekening|bijlagen?|informatie|inhoud|bronnen",
    "عنوان|عناوين|موضوع|نص|نصوص|كتابه|خط|لون|الوان|خلفيه|ستايل|تصميم|حجم|فقره|فقرات|جدول|عمود|رقم|ارقام|اسم|اسماء|تاريخ|وقت|مكان|ضيوف|لغه|كلمات|جمله|تحيه|توقيع|مرفق|معلومات|"
    "معلومه|تفاصيل|محتوي|مصادر")
_IT = re.compile(r"(?<!\w)(?:it|its|them|they|(?:make|do|write|want|need|like|keep|put) (?:this|that|these|those)|(?:haz|pon|escribe|quiero|deja|cambia)\w*(?:lo|la|los|las)|"
                 r"lo quiero|la quiero|(?:le|la|les) (?:veux|voudrais)|fais (?:le|la|les)|mets (?:le|la|les)|(?:maak|zet|doe|wil) (?:het|ze|die|dat)|"
                 r"\w{2,}(?:ها|هم)|خلي(?:ه|ها|هم))(?!\w)")
# The user's own doing: "I should call the bank", "I have to go now", "I'll be there in a minute".
_OWN_DOING = re.compile(
    r"(?<!\w)(?:i|we|he|she)(?: just| really| also| still)? (?:should|must|have to|has to|had to|need to|needs to|got to|gotta|ought to|will|am going to|can't|cannot)(?! (?:have|see|get|be able)(?!\w))(?!\w)|"
    r"(?<!\w)(?:i'll|we'll|i've got to|i'm going to|i'm|we're|he's|she's)(?!\w)|(?<!\w)(?:tengo que|tenemos que|debo|voy a|vamos a|estoy|je dois|je vais|je suis|on doit|il faut que je|"
    r"ik moet|ik ga|ik ben|we moeten|لازم (?:اروح|اطلع|احكي|اتصل|انام|امشي|نروح)|رايح|رايحه|رح (?:اروح|اطلع)|انا)(?!\w)")
# What a text is to say: "tell them it is late", "mention the deadline", "say thank you at the end".
_TO_SAY = re.compile(r"^(?:and |also |then |please |y |et |en |ook |و)*(?:tell (?:them|him|her|\w+ (?:that|to))|say|mention|ask|write|sign|thank|explain|invite|call it|name it|"
                     r"di(?:les|le)?|menciona|pregunta\w*|escribe|firma|agradece|dis (?:leur|lui)|mentionne|demande|ecris|signe|remercie|"
                     r"zeg|vermeld|vraag|schrijf|bedank|قول\w*|احكي\w*|اذكر|اسال\w*|اكتب\w*)(?!\w)")
# Something is wrong with a part of the work: "the pictures are too dark".
_AMISS = re.compile(r"(?<!\w)(?:too|wrong|missing|not (?:right|enough)|demasiado\w*|mal|falta\w*|trop|manque\w*|te (?:klein|groot|donker|licht|lang|kort)|fout|ontbre\w+|كتير|غلط|ناقص\w*)(?!\w)")
_STATES = re.compile(
    r"(?<!\w)(?:is|are|was|were|am|isn't|aren't|has|have|had|it's|that's|there's|he's|she's|they're|wants?|took|takes|calls|called|comes|came|loves?|likes?|"
    r"es|esta|estan|son|hay|tiene|quiere|llama|llego|est|sont|etait|a|ont|il y a|appelle|arrive|zijn|heeft|belt|komt|staat|بيتصل|عم|اجا|اجت|وصل\w*)(?!\w)")
_BEGINS_WITH_WHERE = re.compile(r"^(?:and |but |also )*(?:in|on|at|with|without|for|to|about|by|from|as|en|con|sin|para|sobre|de|dans|avec|sans|pour|sur|a|met|zonder|voor|over|op|"
                                r"مع|بدون|عن|علي|في|من|ل\w{2,}|ب\w{2,})(?!\w)")

# Somewhere else on the PC, or no work on it at all: an alarm, a wallpaper, a post.
_ELSEWHERE = _any(
    r"alarms?|timers?|stop ?watch|wall ?papers?|screen ?savers?|lock screen|(?:take|make|grab) (?:me )?(?:a |another )?screen ?shots?|remind (?:me|us)|instagram|insta|facebook|tik ?tok|twitter|linkedin|snapchat|pinterest|"
    r"(?:my |the )?phones?|alarmas?|temporizador\w*|fondo de (?:pantalla|escritorio)|recuerdame|telefono|movil|celular|alarmes?|minuteur|reveil|fond d'ecran|"
    r"rappelle moi|telephone|portable|wekkers?|herinner me|telefoon|mobiel|bureaubladachtergrond|achtergrond van (?:mijn|het) (?:scherm|bureaublad|pc)",
    "منبه|موقت|خلفيه (?:ال|لل)?(?:شاشه|جهاز|كمبيوتر|سطح)|ذكرني|ذكريني|فكرني|انستغرام|انستا|انستقرام|فيسبوك|تيك توك|تويتر|تلفون|موبايل|جوال")
_MY_TARGET = re.compile(r"(?<!\w)(?:to|onto|into|as|on|in|a|en|como|sur|comme|dans|op|als|in|naar|aan) (?:my|our|mi|mis|mon|ma|mes|mijn|onze) (?P<it>(?:\w+ ?){1,2})")
_OTHER_ONE = re.compile(r"(?<!\w)(?:other|old|otra|otro|autre|ancien\w*|andere|oude) (?=(?P<it>\w+))(?!(?:slides?|pages?|sheets?|diapo\w*|hojas?|dia s)(?!\w))")


def _elsewhere(folded: str, words: str) -> bool:
    """A request that uses the name of something the work has, for something that is no part of it: "put the picture of my cat as
    my wallpaper", "add a picture to my Instagram post", while a deck with pictures is made."""
    known = fold(words)
    if any(m.group().split()[-1] not in known.split() for m in _ELSEWHERE.finditer(folded)):
        return True
    has = things(known)
    for m in _MY_TARGET.finditer(folded):
        target = m["it"]
        if not things(target) & (has | {"desktop", "file"}) and not _PARTS.search(target) and not content(target) & content(known):
            return True
    return any(things(m["it"]) & _FILLED for m in _OTHER_ONE.finditer(folded))


def about_it(text: str, words: str, *, loose: bool = False) -> bool:
    """A line said while the work ``words`` asked for is being done is about that work: it says how something of it is to be, or
    what goes into it. "Dinner is ready" and "my mom is calling" are not, and the job was told them as the user's wishes (review
    of 31 Dec 2026). ``loose``: the job is about to ask something, so a few words with no sentence in them count ("Sam Reed")."""
    folded = fold(text)
    if _elsewhere(folded, words):
        return False
    if rest_of_sentence(text):
        return True
    if _OWN_DOING.search(folded) or _ONLY_SAYS.search(folded) and not _SHOULD.search(folded):
        return False
    kind = kind_of(text)
    part = bool(things(folded) & things(fold(words)) or _PARTS.search(folded))
    if _TO_SAY.match(folded) or kind in (REQUEST, LOOK):
        return True  # (``goes_on`` has said that it is no request of its own)
    if _SHOULD.search(folded) or _AMISS.search(folded):
        return part or bool(_IT.search(folded))
    if _STATES.search(folded):
        return False
    return (part or loose or bool(re.search(r"\d", folded) or counts(folded) or _CORRECTS.search(folded) or _BEGINS_WITH_WHERE.match(folded)
                                  or _META.match(folded))) and len(folded.split()) <= FRAGMENT_WORDS + 4


_THANKS = frozenset(fold("eso es todo tout alles okay thanks thank great good nice cool perfect fine alright gracias genial vale merci super parfait bedankt "
                         "dank prima goed شكرا تمام ممتاز حلو").split())


def _says_something(text: str) -> bool:
    """More than "okay, thanks": there is something in it to do."""
    folded = fold(text)
    return bool(things(folded) or sites(text) or re.search(r"\d", folded) or len(
        [w for w in folded.split() if w not in _LITTLE and w not in _THANKS and w not in _FILLER]) >= 2)


_NEGATES = re.compile(r"^(?:no|nope|nee|non|لا)(?!\w) (?:just |now |i want |can you |please )*(?!it|them)\w")


# =========================================================================== the judgement


@dataclass
class Line:
    """What the user said, a sentence cut in two joined again."""

    text: str
    at: float
    said: str = ""  # what Voxling had said just before it (an offer, a question)
    used: bool = False  # a job started on it


_IS_OPEN = re.compile(r"(?<!\w)(?:the|this|that|these|two|three|both|an|user's|currently|already) (?:\w+ )?open (?=\w)(?!(?:the|a|up|it|each|all) )")


def _harm(job: str) -> int:
    """0: the job only reads; 1: it opens things; 2: it makes, changes or sends something."""
    folded = _IS_OPEN.sub(" ", fold(job))
    if spoken_language(job) in ("", "en"):
        return 2 if _CHANGES.search(folded) else 1 if _OPENS.search(folded) else 0
    return 2 if _DO_OTHER.search(_OPENS.sub(" ", folded)) else 1 if _OPENS.search(folded) else 0


@dataclass(frozen=True)
class Verdict:
    what: str  # RUN | ANSWER | UNSURE
    why: str = ""  # for the log: never any of the words
    kind: str = ""


def judge(job: str, lines: list[Line]) -> Verdict:
    """Did the user ask for ``job``? ``lines``: theirs in this conversation, oldest first."""
    if not lines:
        return Verdict(RUN, "nothing was heard to compare with")
    now = lines[-1]
    kind = kind_of(now.text)
    text, said, earlier = now.text, now.said, lines[:-1]
    if kind == META and earlier:  # "in English, please": what they asked before that is still the request
        text, said = f"{earlier[-1].text} {text}", earlier[-1].said
        kind, earlier = kind_of(earlier[-1].text), earlier[:-1]
    wants, heard = fold(job), fold(text)
    if kind == TALK and earlier and earlier[-1].used and len(heard.split()) <= FRAGMENT_WORDS:
        kind = GO  # "in Arabic", "the second one", "for Dana": the job before it, changed
    asked_things, asked_counts, asked_sites = things(wants), counts(wants), sites(job)
    fresh = " ".join(x.text for x in earlier if not x.used)  # asked for, and nothing was started for it yet
    known = fold(" ".join([text, said, *(x.text for x in earlier), *(x.said for x in earlier[-2:])]))

    def shares(folded: str) -> bool:
        return bool(asked_things & things(folded) or content(wants) & content(folded)
                    or asked_sites & sites(folded))

    theirs = spoken_language(text)  # "" when it can't be told; the live model writes a job in English or in theirs
    other = bool(theirs) and theirs != (spoken_language(job) or "en")  # their words can't be compared with the job's
    does = _harm(job)
    new = ((asked_things & _WORK) - things(heard), asked_counts - counts(heard), asked_sites - sites(text))
    foreign = any(new)
    if kind == LOOK and does and foreign and not other:
        return Verdict(UNSURE, "asked to look, and the job does more", kind)
    if kind in (REQUEST, LOOK):
        if shares(heard) or not (asked_things or asked_sites):
            return Verdict(RUN, "asked for", kind)
        if _BACK.search(heard) or _GO.search(heard) or shares(fold(fresh)):
            return Verdict(RUN, "goes back to what was said", kind)
        if other and kind == REQUEST:
            return Verdict(RUN, "a request in another language than the job's text", kind)
        return Verdict(UNSURE, "a request, about something else", kind)
    if kind == GO:
        if shares(known) or not (asked_things or asked_sites) or other:
            return Verdict(RUN, "a yes or a follow-up", kind)
        return Verdict(UNSURE, "a follow-up, about something never said", kind)
    if kind == TALK and re.search(r"[?؟]\s*\S{0,3}$", said.strip()):
        return Verdict(RUN, "the answer to Voxling's question", kind)
    if fresh and kind_of(fresh) in (REQUEST, LOOK) and shares(fold(fresh)):
        return Verdict(RUN, "asked for just before", kind)

    remark = kind == TALK or (_REMARK.search(heard) and not _OPINION.search(heard))
    if remark and earlier and shares(heard) and not (asked_things & _WORK) - things(known) \
            and not asked_sites - sites(" ".join(x.text for x in lines)):
        return Verdict(RUN, "a remark about the work, and so is the job", kind)

    # They only asked a question, or talked.
    if _OPINION.search(heard):
        if not does and not foreign and (asked_things & things(heard)) - _TALKED_ABOUT:
            return Verdict(RUN, "reads what they want an opinion on", kind)
        if shares(heard) and does and not foreign and _DO.search(_AUX.sub(" ", heard)):
            return Verdict(UNSURE, "an opinion asked, with the job's own words", kind)
        return Verdict(ANSWER, "their opinion was asked, nothing else", kind)
    if not does:
        return Verdict(RUN, "looks up the answer", kind)
    far = does == 2 or bool(new[1] or new[2]) or len(new[0]) > 1  # it makes something, or names more than one new thing
    if foreign and far and kind == QUESTION and not other and (not shares(heard) or _SEES.match(heard)):
        return Verdict(ANSWER, "a question, and the job is about something else", kind)
    if foreign or _HOW_TO.match(heard) or kind == TALK or (does == 2 and not _DO.search(_AUX.sub(" ", heard))):
        return Verdict(UNSURE, "a question, and the job does more", kind)
    return Verdict(RUN, "a question the job answers", kind)


# =========================================================================== in the conversation


@dataclass
class Held:
    """A request that waits for the user's choice."""

    request: str  # all they said for it
    job: str  # the live model's words for it
    heard: int  # how many lines had been heard
    at: float
    news: bool = False  # about the news: news sites are offered
    site: bool = False  # no choice was asked for: only the news site is missing
    answers: list[str] = field(default_factory=list)
    offered: str = ""
    place: bool = False  # the request makes files and names no place: where to save is asked in the same question
    where: str = ""  # what they said about where to save, before they chose


@dataclass
class Work:
    """One piece of work: a request, and everything the user settled for it since. It goes on through as many jobs as it
    takes; ``goes_on`` says which later lines belong to it."""

    drafts: Any  # its ``DraftTracker``: where to save, how many, what was asked for
    words: str  # the request, in the user's words
    at: float
    state: str = NEW
    later: list[tuple[str, str]] = field(default_factory=list)  # (what Voxling said before it, what they said for it)
    why: str = ""  # how its last job ended
    dropped: bool = False  # "stop", "never mind": only words that say so outright take it up again
    steps: list[Any] = field(default_factory=list)  # what its jobs did (``end_state.Step``), for the look at the end

    def all_words(self) -> str:
        return " ".join([self.words, *(text for _said, text in self.later)])


# Voxling asked or offered something. Words it was cut off in ("Since you") are neither.
_OFFERED = re.compile(r"[?؟]|(?<!\w)(?:which one|which would|prefer|let me know|tell me|cual|prefieres|dime|lequel|laquelle|"
                      r"preferez|preferes|dites moi|dis moi|welke|liever|laat me weten|تفضل|تحب|اختار|احكيلي|قل لي)(?!\w)")


def _offered(said: str) -> bool:
    return bool(_OFFERED.search(str(said or "")) or _OFFERED.search(fold(said)))


# A request ends in the middle: on a word that something has to follow ("... and", "... an", "... called"), or on "and then add"
# with nothing to create. Words that also end a whole request ("do it then", "ouvre-le", "doe het", "resume cada una") are left out.
_OPEN_END = re.compile(
    r"(?:^| )(?:and|an|a|the|called|named|my|and then|y|llamad[oa]|y luego|y despues|et|nommee?|appelee?|et puis|et ensuite|"
    r"genaamd|en dan|و|ثم|اسمه|اسمها)$|"
    r"(?:^| )(?:crea|crear|anade|anadir|haz|cree|creer|ajoute|ajouter|fais|maak) (?:un|una|une|een)$|"
    r"(?:^| )(?:and|then|to|y|luego|et|puis|ensuite|en|dan|ثم|و) (?:create|make|add|schedule|write|draft|crea|crear|anade|anadir|"
    r"programa|programar|cree|creer|ajoute|ajouter|planifie|planifier|maak|انشئ|اعمل|اضف|اكتب)$")


def cut_off(line: str) -> bool:
    """The service wrote down the first half of a request only. On 27 Dec 2026 such a half started a job,
    which opened Teams and ended as failed; the user had said the event's name, day and time, and was asked for them."""
    return kind_of(line) in (REQUEST, LOOK) and _OPEN_END.search(fold(line)) is not None


def bare(line: str) -> bool:
    """A request to make something that says nothing of what goes in it: "I want you to write an email". "Open Teams" is
    whole, so is "save the document", and so is anything with a name, a subject, a number or a site in it."""
    folded = fold(line)
    return (kind_of(line) == REQUEST and bool(things(folded) & _FILLED) and not _WHOLE.match(_bare(folded))
            and not _of_the_work(folded, things(folded) & _FILLED) and not _details(folded) - {"hey", "hello", "voxling"} and not re.search(r"\d", folded) and not counts(folded) and not sites(folded)
            and re.search(r"(?<!\w)(?:this|that|these|those|it|them|same|esta?|est[eo]s?|ese|esa|lo|ce|cette|ces|cela|ca|"
                          r"dit|dat|deze|die|هاد|هاي|هذا|هذه|نفس)(?!\w)", folded) is None)


# Done to a thing that is there: nothing more has to be said.
_WHOLE = re.compile(
    r"^(?:open|close|print|save|delete|remove|erase|find|search|show|move|copy|export|download|upload|undo|stop|abre|abrir|cierra|guarda|borra\w*|busca\w*|"
    r"ouvre|ouvrir|ferme|enregistre|supprime|cherche|sluit|bewaar|verwijder|zoek|افتح\w*|سكر\w*|اغلق|احفظ\w*|احذف\w*|امسح|ابحث)(?!\w)")

# What a request fills with something: a name, a subject, a day.
_FILLED = frozenset({"document", "sheet", "deck", "pdf", "mail", "message", "event"})


def _answers(text: str) -> bool:
    """Their words can be the answer to the options, not only a question about them."""
    return kind_of(text) != QUESTION or bool(_PICKS.search(fold(text)) or sites(text))


# What the user calls one whole job, and what the live model can start as a single skill call.
_WHOLE_JOBS = frozenset({"web.articles_to_docs", "web.mail_with_files", "office.word_many", "office.excel_to_word"})
# These change nothing, and may be how the options are found: never held.
_LOOKS = READ_ONLY_SKILLS | {"files.find_and_read", "web.links", "web.search"}
_STOPPED = re.compile(r"(?<!\w)(?:never ?mind|forget (?:it|about it)|cancel|leave it|not now|no thanks|dejalo|olvidalo|"
                      r"laisse tomber|oublie|laat maar|vergeet het|خلاص|انسي|بلاش|لا شكرا|الغي)(?!\w)")
# "Never mind", "stop", "no, cancel that": the whole of a sentence, or how the line begins. "To cancel my appointment" is what an
# email is about, and "stop the music" is a request of its own: neither is one.
_OFF = (r"(?:never ?mind|forget (?:about )?it|forget that|scratch that|drop it|leave it(?: there)?|stop|cancel|abort|enough|"
        r"(?:do not|don't)(?: (?:do|write|make|send|start|create|bother)(?: it| that| anything)?)?|"
        r"para|parate|basta|detente|cancela(?:lo|la)?|dejalo|dejala|olvidalo|olvidala|olvidate|no lo hagas|no hagas nada|"
        r"stoppe|arrete|arretez|annule|annulez|laisse(?:z)? tomber|oublie(?:z)?|ne (?:le|la) fais pas|ne fais rien|"
        r"stop maar|annuleer|laat maar|vergeet (?:het|maar)|hou(?:d)? (?:maar )?op|doe (?:het )?maar niet|"
        r"خلاص|خلص|بطل|بطلت|وقف|وقفي|اوقف|توقف|بلاش|انسي|انساها|انساه|الغي\w{0,3}|الغ|لا تعمل\w{0,3}|لا تكتب\w{0,3}|ما تعمل\w{0,3}|ما بدي)")
_OFF_WITH = (r"(?:no|nope|nee|non|لا|ok|okay|oh|ah|well|actually|sorry|wait|please|just|now|then|voxling|thanks|thank you|for now|"
             r"it|this|that|that's|thats|everything|all of it|the (?:whole )?(?:thing|job|task|request)|"
             r"mejor|espera|perdon|por favor|ya|todo|eso|esto|gracias|vale|bueno|"
             r"en fait|attends|pardon|s'il te plait|s'il vous plait|ca|cela|tout|merci|bon|finalement|"
             r"wacht|toch|eigenlijk|dat|dit|het|alles|alsjeblieft|bedankt|maar|sorry|"
             r"استني|لحظه|لو سمحت|من فضلك|شكرا|كل شي|كلشي|هذا|هاد|هاي|هذه|طيب|اوكي)")
_IS_OFF = re.compile(rf"^(?:{_OFF_WITH} )*(?:{_OFF}(?: {_OFF_WITH})*(?: |$))+$")
_ONLY_NO = re.compile(r"^(?:(?:ok|okay|oh|ah|well|actually|sorry|wait|please|voxling|perdon|espera|en fait|attends|wacht|eigenlijk|طيب) )*"
                      r"(?:(?:no|nope|nee|non|لا)(?: |$))+(?:(?:thanks|thank you|please|sorry|gracias|merci|bedankt|شكرا)(?: |$))*$")
_ARTICLES = frozenset("the my that this a an el la un una mi le l les une mon ma de het een mijn".split())
_OFF_FIRST = re.compile(rf"^(?:{_OFF_WITH} )*(?:never ?mind|forget it|scratch that|dejalo|olvidalo|laisse tomber|laat maar|vergeet het|خلاص|بلاش)(?!\w)"
                        r"(?! (?:the|about|my|that|if|el|la|les?|de|het|ال\w+)(?!\w))")


def calls_off(text: str, request: str = "") -> bool:
    """A line that takes back the request still being started: nothing of it is to be done. "Cancel the email" is one too, when
    ``request`` is that email."""
    parts = clauses(text)
    if not parts or _said_outright(text)[0] > 0:  # "stop. No wait, continue"
        return False
    mine = [THINGS[name] for name in things(fold(request))]
    for i, part in enumerate(parts):
        rest = part
        for pattern in mine:
            rest = pattern.sub(" ", rest)
        if rest != part:
            rest = " ".join(w for w in rest.split() if w not in _ARTICLES)
        if _IS_OFF.match(rest) or i == 0 and _OFF_FIRST.match(part):
            return True
    return _ONLY_NO.match(" ".join(parts)) is not None


def _after_off(text: str) -> bool:
    """A line that takes a request back asks for something else as well: "never mind, open YouTube"."""
    left = [_OFF_FIRST.sub("", p).strip() for p in clauses(text) if not calls_off(p)] + [
        _OFF_FIRST.sub("", p).strip() for p in clauses(text) if calls_off(p) and not _IS_OFF.match(p) and _OFF_FIRST.match(p)]
    return any(_says_something(p) and kind_of(p) in (REQUEST, LOOK, QUESTION) for p in left)


_PICKS = re.compile(r"(?<!\w)(?:how about|what about|maybe|let's (?:go with|use|take)|go with|i(?:'ll| will)? (?:take|prefer|choose|pick|like)|que tal|"
                    r"mejor|prefiero|plutot|je prefere|prends|liever|doe maar|neem|خلينا|خلي|بفضل|افضل|خذ|خد)(?!\w)")


class Asked:
    """One conversation's check (``LiveTools.asked``)."""

    def __init__(self, tools: Any) -> None:
        self.tools = tools
        self.lines: list[Line] = []
        self.heard_n = 0  # lines heard; a sentence heard in two pieces counts twice
        self.same_line = False  # the piece heard last went into the line before it
        self.piece = ""  # what was heard last, without the line it went into
        self.held: Held | None = None
        self.news_site = ""  # what the user answered when asked which news site: not asked again
        self.cut_told = -1  # the line that stops in the middle of which the model was told
        self.unsure_asked = -1  # the line whose unclear job the user was asked about
        self.unfinished: tuple[str, float] | None = None  # a job that ended with something left, and when
        self.works: list[Work] = []  # the user's pieces of work, the latest last
        self.on: tuple[Work, str, int] | None = None  # the newest line goes on with this work: how, and which line
        self.taken = -1  # the line a job took up by itself: while it runs (``rest_for``), or about to end (``newer_words``)
        self._taken_for: Work | None = None  # ... and the work it is part of
        self.off = 0  # how often a hand-over that had not started yet was to be called off (``call_off``)
        self.handing = 0  # hand-overs that wait or are judged now
        self.listening = False  # ... and one of them waits for the rest of the user's words
        self.taken_words = ""  # ... and what that line says
        self.checks: list[tuple[str, str, float]] = []  # (verdict, why, seconds) of each job, for tests and probes

    # ------------------------------------------------------------------ what is said

    def _spoken(self) -> str:
        """What Voxling said since the user's last line (the session keeps it until the next request)."""
        host = self.tools.h
        said = f"{getattr(host, '_job_said', '') or ''} {getattr(host, '_out_line', '') or ''}"
        return " ".join(said.split())[-600:]

    def heard(self, text: str) -> None:
        text = " ".join(str(text or "").split())[:1500]
        if not text:
            return
        now, said = self.tools.h.clock(), self._spoken()
        self.heard_n, self.piece = self.heard_n + 1, text
        last = self.lines[-1] if self.lines else None
        self.same_line = last is not None and not said and now - last.at <= PIECES_S
        if self.same_line:
            last.text, last.at, last.used = f"{last.text} {text}"[-2000:], now, False
        else:
            self.lines.append(Line(text, now, said))
            del self.lines[:-KEEP_LINES]
        held = self.held
        if held is None:
            return
        if (now - held.at > KEEP_S or self._another_request(held, text)
                or (_STOPPED.search(fold(text)) and len(text.split()) <= 8)):
            log.info("asked: no answer but something else; the held request is dropped")
            self.held = None
            for line in self.lines[:-1]:
                line.used = True
            return
        held.answers.append(text)
        held.offered = held.offered or (said if _offered(said) else "")

    def job_ended(self, job: str, *, finished: bool, work: Work | None = None, why: str = "") -> None:
        self.unfinished = None if finished else (job, self.tools.h.clock())
        if work is not None:
            work.state, work.why = DONE if finished else OPEN, " ".join(why.split())[:400]
            work.at = self.tools.h.clock()

    # ------------------------------------------------------------------ which work a line belongs to

    def line_for(self, text: str) -> bool:
        """The user's line, just heard: the request it belongs to is the one that counts from now on
        (``SkillRunner.drafts``). True: it only answered "where should I save it?".

        A line that goes on with unfinished work keeps everything settled for it; any other line is a request of its
        own, which knows nothing of the folder or the counts of the one before."""
        from ...skills.runner import DraftTracker

        skills, now = self.tools.skills, self.tools.h.clock()
        skills.heard = text  # the newest line, also while a job runs that it is no part of
        self.on = None
        self.works = [w for w in self.works if now - w.at <= WORK_S or w.state == RUNNING][-KEEP_WORKS:]
        said = self.lines[-1].said if self.lines else ""
        before = skills.drafts
        if before.save.hear(text):  # "on the desktop": the same request goes on
            before.said(text)  # "BBC, on the desktop" answers both halves of "which news site, and where?"
            work = self._work_of(before)
            if work is not None:
                self._joined(work, ANSWERS, before.save.question or said, text, before)
            return True
        for work in reversed(self.works):  # ... also with another line said in between ("what's the weather?")
            if work.drafts is not before and not work.dropped and work.drafts.save.hear(text):
                work.drafts.said(text)
                self._joined(work, ANSWERS, work.drafts.save.question or said, text, work.drafts)
                return True
        work, how = self._belongs(text, said)
        if work is not None and work.state == DONE:  # "do it again": the same work once more, from the start
            drafts = DraftTracker(text)
            drafts.save = work.drafts.save.again()
            drafts.save.go_on(text)
            work = Work(drafts, work.words, now, later=list(work.later))
            self._keep(work)
            self._joined(work, how, said, text, drafts)
            return False
        if work is not None:
            save, open_question = work.drafts.save, work.drafts.save.waiting
            if work.state == RUNNING:
                work.drafts.save.go_on(text, rest=rest_of_sentence(text))  # the job that runs saves there from now on
                drafts = work.drafts
            else:
                last = getattr(skills, "last_doc", None) or {}
                drafts = work.drafts.goes_on(text, made_document=last.get("request") is work.drafts)
            if open_question and save.waiting:  # it was no answer to "where should I save it?" ("what?")
                drafts.save = save.after_unanswered(text)
            self._joined(work, how, said, text, drafts)
            return False
        drafts = DraftTracker(text)
        if before.save.waiting:
            # Voxling asked "where should I save it?" and this line was no answer ("what?"): the request still
            # stands, and the next question is plainer (then it is settled, never asked in a loop).
            drafts.save = before.save.after_unanswered(text)
        skills.drafts = drafts
        if kind_of(text) in (REQUEST, LOOK):
            self._keep(Work(drafts, " ".join(text.split()), now))
        return False

    def _belongs(self, text: str, said: str) -> tuple[Work | None, str]:
        """The work a line goes on with, and how. Words that say so outright ("continue", "I passed the check") take up
        what is unfinished before what is done; anything else can only be about the latest work, unless it asks for an
        earlier one all over again."""
        if not self.works:
            return None, ""
        cut = self._cut_in_two(said)
        latest = self.works[-1]
        verdict, _rest, more = _said_outright(text)
        if verdict < 0:
            for work in self.works:
                work.dropped = work.dropped or (work is latest and work.state != RUNNING)
            return None, ""
        order = [w for w in reversed(self.works) if w.state != DONE] + [w for w in reversed(self.works) if w.state == DONE]
        started = [w for w in order if w.state != NEW]
        if verdict > 0 and (more or _THE_SAME.search(fold(text))) and latest.state == DONE:
            order = [latest, *(w for w in order if w is not latest)]
        elif verdict > 0 and started and not (latest.state == NEW and _offered(said)):
            order = started + [w for w in order if w.state == NEW]
        for work in order:
            how = goes_on(text, work.all_words(), work.state, said=said, cut=cut and work is latest)
            if how and (how == SAYS_SO or not work.dropped and (work is latest or how == SAID_AGAIN)):
                return work, how
        return None, ""

    def _cut_in_two(self, said: str) -> bool:
        """The line before was the first half of this one: nothing (or a word or two) was said in between."""
        if self.same_line or len(self.lines) < 2:
            return self.same_line
        a, b = self.lines[-2:]
        return b.at - a.at <= GOING_ON_S and len(said.split()) <= CUT_WORDS and not _offered(said)

    def _work_of(self, drafts: Any) -> Work | None:
        return next((w for w in reversed(self.works) if w.drafts is drafts), None)

    def _keep(self, work: Work) -> None:
        self.works = [w for w in self.works if w is not work and not (w.state == NEW and work.state == NEW)] + [work]
        del self.works[:-KEEP_WORKS]

    def _joined(self, work: Work, how: str, said: str, text: str, drafts: Any) -> None:
        """A line belongs to this work: it is the one the user talks about now."""
        work.later = [*work.later, (said if _offered(said) else "", " ".join(text.split())[:600])][-8:]
        work.drafts, work.dropped = drafts, False
        self.tools.skills.drafts = drafts
        self.on = (work, how, self.heard_n)
        if work.state != NEW:
            log.info("asked: the line goes on with the work before it (%s, %s)", how, work.state)

    def _on_now(self) -> tuple[Work, str] | None:
        """The work the newest line goes on with, while nothing was started for that line."""
        on = self.on
        return on[:2] if on is not None and on[2] == self.heard_n and self.lines and not self.lines[-1].used else None

    def started(self) -> Work:
        """A job or a step starts for the user's request now."""
        drafts, now = self.tools.skills.drafts, self.tools.h.clock()
        work = self._work_of(drafts)
        if work is None:
            work = Work(drafts, self.lines[-1].text if self.lines else drafts.request, now)
        self._keep(work)
        work.state, work.at, work.dropped = RUNNING, now, False
        return work

    def step_ended(self, out: dict) -> None:
        """A step of the live model's own ended: the work goes on from there when it failed, or asked something."""
        work = self._work_of(self.tools.skills.drafts)
        if work is not None and work.state == RUNNING and isinstance(out, dict):
            work.state = OPEN if out.get("ok", "error" not in out) is False else DONE
            work.at = self.tools.h.clock()

    def stopped(self) -> None:
        """The user stopped everything: what they say next answers no question of before, and only "continue" and the
        like takes the work up again."""
        for work in self.works:
            work.dropped = True
            work.drafts.save.asked = False
        # ... and what a skill kept doing behind its question ends (the stories read while "where should I save
        # them?" was open): nobody waits for it any more.
        end = getattr(self.tools.skills, "stop_meanwhile", None)
        if callable(end):
            end("the user stopped")

    def something_else(self) -> bool:
        """The newest line is a request of its own, although a job waits for an answer."""
        work = self._work_of(self.tools.skills.drafts)
        return bool(self.lines) and not self.lines[-1].used and self.on is None and (
            work is not None and work.state == NEW and kind_of(self.lines[-1].text) == REQUEST)

    def also(self, work: Work) -> None:
        """More was asked for while ``work``'s job runs, and it does that too: the newest line is part of it now."""
        drafts = self.tools.skills.drafts
        line = self.piece or (self.lines[-1].text if self.lines else "")
        if drafts is not work.drafts:
            self.works = [w for w in self.works if w.drafts is not drafts]
            work.later = [*work.later, ("", line[:600])][-8:]
            self.tools.skills.drafts = work.drafts
        if line:
            work.drafts.add(line)

    def newer_words(self, work: Work) -> str:
        """What the user said since ``work``'s job began that goes on with it, and nothing has taken up: the job does
        that before it ends. "" when there is nothing, or when it is something else."""
        on = self._on_now()
        text = self.piece
        if on is None or on[0] is not work or (on[1] == PART_OF_IT and not (
                _says_something(text) and about_it(text, work.words, loose=True))):
            return ""
        self._taken_up(work, text)
        log.info("asked: the user said more while the job was ending (%s): it does that too", on[1])
        return text

    def rest_for(self, work: Work | None) -> str:
        """The newest line goes on with ``work`` while its job runs, and asks something of it: the rest of its sentence ("in
        a Word document on my desktop"), or how it is to be ("each picture should fill the slide"). The job needs that
        now, not when it ends. "" when the line is anything else.

        31 Dec 2026: only the rest of a sentence was passed on. "The information should be inside the pictures" was
        logged as part of the work and kept in ``Work.later``, and the job made the deck without it. The newest piece
        alone counts: two pieces said close together are one ``Line``, which starts with the request the job has."""
        on = self._on_now()
        text = self.piece
        if on is None or on[0] is not work or not text:
            return ""
        if not self._asks_of(work, on[1], text):
            log.info("asked: it asks nothing new of the job that runs: not passed on")
            return ""
        self._taken_up(work, text)
        log.info("asked: the user said more while the job runs (%s): it hears it now", on[1])
        return text

    def _taken_up(self, work: Work, text: str) -> None:
        """The job that runs does this too: no other job starts for it."""
        for line in self.lines:
            line.used = True
        self.taken, self.taken_words, self._taken_for = self.heard_n, text, work
        work.drafts.add(text)

    @staticmethod
    def _asks_of(work: Work, how: str, text: str) -> bool:
        """Is there something in a line that goes on with ``work`` for the job that is doing it now? A remark is not
        passed on, and neither are "continue" and the same request once more with nothing new in it."""
        folded = fold(text)
        if rest_of_sentence(text):
            return True
        if how == SAYS_SO:
            rest = _said_outright(text)[1]
            return _says_something(_cleared(rest)[1] if rest else "")
        if how == SAID_AGAIN:
            before = fold(" ".join([work.words, *(t for _said, t in work.later[:-1])]))
            return bool(_details(folded) - _details(before) or counts(folded) - counts(before) or things(folded) - things(before))
        return about_it(text, " ".join([work.words, *(t for _said, t in work.later[:-1])])) and bool(
            _says_something(text) or [w for w in folded.split() if w not in _LITTLE and w not in _THANKS and w not in _FILLER])

    def has_already(self, job: str) -> bool:
        """The live model hands over ``job``, and the job that runs took the user's newest line up by itself: is ``job`` that
        line and nothing else? The model hands a new request over a moment before its words are written out; until then the
        newest line is still the one that was taken, and "Open YouTube" was answered "Added" and done by nobody (review of
        31 Dec 2026). So only what can be compared word by word counts: anything new in it (a word, a number, another thing,
        "don't", another language) goes on as a hand-over. Told twice, the worker does it once (``JobWorker._added``)."""
        line, work = self.taken_words, self._taken_for
        if self.taken != self.heard_n or not line or (spoken_language(job) or "en") != (spoken_language(line) or "en"):
            return False
        a, b = fold(job), fold(line)
        whole = fold(work.words) if work is not None else ""
        if set(re.findall(r"\d+", a)) - set(re.findall(r"\d+", f"{b} {whole}")) or bool(_NOT.search(a)) != bool(_NOT.search(b)):
            return False
        if any(p.search(a) and not p.search(b) for p in (_ACTS_ON_AT, _ANOTHER)) or things(b) - things(a):
            return False
        mine, theirs = content(a) - _APPLIES, content(b)
        if work is not None and content(whole) and len(content(whole) & mine) * 3 >= len(content(whole)) * 2:
            return not mine - theirs - content(whole)  # the whole request once more, with the line
        inside = " ".join(m.group() for name in things(whole) & _FILLED for m in THINGS[name].finditer(a))  # "in the presentation"
        return bool(mine & theirs) and not mine - theirs - content(inside)

    def did_that(self, job: str) -> bool:
        """The job that took the newest line up has ended, and it did it. Is ``job`` that work (told in any words), or something
        of its own, which only its hand-over has told so far?"""
        if self.taken != self.heard_n or not self.did_it():
            return False
        return not self._names_new(job)

    def _names_new(self, job: str) -> bool:
        """The hand-over names a thing or a site that the work of the newest line knows nothing of, or shares no word with it
        ("turn the volume up"); in another language only things and sites can be compared."""
        work = self._taken_for
        known = " ".join([self.taken_words, work.all_words() if work is not None else ""])
        a, b = fold(job), fold(known)
        if (things(a) & _WORK) - things(b) or sites(job) - sites(known):
            return True
        mine = content(a) - _APPLIES
        return bool(mine) and (spoken_language(job) or "en") == (spoken_language(known) or "en") and not mine & content(b)

    def nothing_since(self, since: float) -> bool:
        """Nothing has been heard since ``since``: the user's words may still be on their way."""
        return not self.lines or self.lines[-1].at <= since

    def same_again(self, work: Work | None) -> bool:
        """The newest line is about the very thing ``work``'s job does ("the same event, on Friday at 7"), not one more."""
        return (work is not None and self.on is not None and self.on[0] is work and self.on[2] == self.heard_n
                and self.on[1] in (SAYS_SO, ANSWERS, SAID_AGAIN))

    def did_it(self) -> bool:
        """The work the newest line belongs to is done."""
        return self.on is not None and self.on[2] == self.heard_n and self.on[0].state == DONE

    def said_since(self, work: Work | None) -> str:
        """For the note about a job that did not work: the user has said more for it since, and that counts."""
        on = self._on_now()
        if work is None or on is None or on[0] is not work:
            return ""
        quoted = self.lines[-1].text[:400].replace('"', "'")
        return (f' But since that job began the user has said: "{quoted}". That counts now: call task with op delegate '
                "and do it, and don't tell them about the earlier try or ask for anything they have said.")

    def _carries_on(self, job: str) -> bool:
        """The rest of a job that ended unfinished after the user's latest words (a question asked while it ran)."""
        left = self.unfinished
        if left is None or left[1] < self.lines[-1].at:
            return False
        a, b = fold(left[0]), fold(job)
        return bool(things(a) & things(b) or content(a) & content(b))

    @staticmethod
    def _another_request(held: Held, text: str) -> bool:
        """The line is a request of its own, not the answer to the options."""
        if kind_of(text) != REQUEST or _PICKS.search(fold(text)) or sites(text):
            return False
        said, folded = things(fold(held.request)), fold(text)
        about = things(folded) - {"site"}
        return bool(about) and not about & said

    # ------------------------------------------------------------------ before the live model's own step

    async def before_step(self, name: str, args: dict) -> dict | None:
        """The live model's own ``act`` or ``skill`` call: its answer when it must wait for the user, else None."""
        if job_worker.IN_WORKER.get() or not self.lines:
            return None
        skill = str(args.get("name") or "") if name == "skill" else ""
        inner = _inner(args) if name == "skill" else None
        opens = isinstance(inner, dict) and inner.get("open") or isinstance(inner, str) and '"open"' in inner
        if skill in _LOOKS and not opens:
            return None
        held = self._held_now()
        if held is not None:
            if self._undecided_yet(held):
                return self._waiting(held)
            if self._hands_over():
                return {"ok": False, "status": "not_started", "error": (
                    "Not done here: Voxling kept the user's whole request while they chose. Call task with op delegate "
                    "and text: their answer; it does all of it.")}
            self._answered(held)
            self.started()
            return None
        now = self.lines[-1]
        on = self._on_now()
        if now.used or (on is not None and on[0].state in (OPEN, DONE)):
            now.used = True
            self.started()
            return None  # the steps of a request that is under way
        held = await self._choice(now.text)
        if held is not None:
            if held.answers:  # the model asked by itself, and this is the answer
                self._answered(held)
                self.started()
                return None
            return self._waiting(held, first=True)
        if skill in _WHOLE_JOBS or (skill == "web.open" and _several(args)):
            describe = getattr(self.tools.skills, "describe", None)
            sentence = describe(skill, inner) if callable(describe) else ""
            verdict = judge(f"{skill.replace('.', ' ').replace('_', ' ')}. {sentence}", self.lines)
            if verdict.what == ANSWER:
                return self._refused(verdict, step=True)
        now.used = True
        self.started()
        return None

    def _hands_over(self) -> bool:
        return bool(self.tools.job_brain or self.tools.lean)

    # ------------------------------------------------------------------ before a job

    async def before_job(self, job: str, *, answers: bool = False) -> tuple[str, dict | None]:
        """(the job's text, what the model is told instead of starting it or None). ``answers``: a job waits for
        the answer to its own question, and this text goes to it: only a plain question of the user's stops it."""
        if job_worker.IN_WORKER.get():
            return job, None
        off = self.off
        self.handing += 1
        try:
            text, instead = await self._judged(job, answers)
        finally:
            self.handing -= 1
        return (job, self.called_off()) if self.off != off else (text, instead)

    def call_off(self) -> bool:
        """The user stops: a hand-over that waits for the rest of their words, or is still judged, starts nothing. Was there one?"""
        self.off += 1
        return self.handing > 0

    def called_off(self) -> dict:
        """What the live model is told instead of starting a request the user has just taken back."""
        last = self.lines[-1] if self.lines else None
        said = _after_off(self.piece)
        for line in self.lines:
            line.used = line is not last or not said
        for work in self.works:
            work.dropped = work.dropped or work.state == NEW and (not said or work.drafts is not self.tools.skills.drafts)
        log.info("asked: the request was called off before it started")
        self.checks.append(("called off", "", 0.0))
        quoted = self.piece[:300].replace('"', "'")
        return {"started": False, "status": "called_off", "note": (
            "Nothing was started: the user took this request back before it began. Do not start it, and do not ask about it. "
            + (f'They said: "{quoted}". Do what else they ask for in it now, and nothing of the request before it.' if said
               else "Say in a word or two that it is off."))}

    async def _judged(self, job: str, answers: bool) -> tuple[str, dict | None]:
        started, off = time.perf_counter(), self.off
        if not self.lines or self.lines[-1].used:
            await self._more_words()  # called before their words were written out: the line before must not decide
        if not self.lines:
            return job, None
        if not answers and self.tools.job_running and self.has_already(job):
            return job, None  # the job that runs has these words already: ``task`` says so
        if answers:
            verdict = judge(job, self.lines)
            if verdict.what == ANSWER:
                return job, self._refused(verdict)
            for line in self.lines:  # the job that waited has their words now
                line.used = True
            return job, None
        if not self.lines[-1].used and cut_off(self.lines[-1].text) and not self._heard_more(job):
            job, instead = await self._listen(self._rest_of_it(job))
            if instead is not None:
                self.checks.append(("cut off", "", time.perf_counter() - started))
                return job, instead
        elif not self.lines[-1].used and self._speaks_on() and bare(self.lines[-1].text) and not self._heard_more(job):
            job, another = await self._listen(self._speaking_on(job))
            if self.off != off:
                return job, None
            if another:  # the line is a request of its own, and the live model hands that one over itself
                self.checks.append((RUN, "bare, then another request", time.perf_counter() - started))
                return job, None
        held = self._held_now()
        if held is not None:
            return (job, self._waiting(held)) if self._undecided_yet(held) else (self._whole(held, job), None)
        held = await self._choice(job)
        if held is not None:
            return (self._whole(held, job), None) if held.answers else (job, self._waiting(held, first=True))
        on = self._on_now()
        if on is None and self.lines[-1].used:  # nothing new was said: the same work again, or the rest of it?
            again = getattr(self.tools.h, "already_done", None)
            note = await again(job) if callable(again) else ""
            if note:
                self.checks.append(("already done", "", time.perf_counter() - started))
                return job, {"started": False, "status": "already_done", "note": note}
        if self._asked_to_go_on(on):
            verdict = Verdict(RUN, f"goes on with the work before it: {on[1]}", GO)
        elif self._carries_on(job):
            verdict = Verdict(RUN, "the rest of the job that just ended")
            left = next((w for w in reversed(self.works) if w.state == OPEN), None)
            if left is not None:  # a question asked meanwhile is not the request the rest is for
                self.tools.skills.drafts = left.drafts
        else:
            verdict = judge(job, self.lines)
        if verdict.what != RUN and await self._more_words():
            on = self._on_now()
            verdict = Verdict(RUN, f"goes on with the work before it: {on[1]}", GO) if (
                self._asked_to_go_on(on)) else judge(job, self.lines)
        if verdict.what != RUN and self.taken == self.heard_n and self.tools.job_running and not self._names_new(job):
            verdict = Verdict(RUN, "about the work of the job that runs", verdict.kind)  # their newest line, in other words
        if verdict.what == UNSURE:
            verdict = await self._decide(job, verdict)
        took = time.perf_counter() - started
        self.checks.append((verdict.what, verdict.why, took))
        log.info("asked: %s (%s; their words: %s), %.0f ms", verdict.what, verdict.why, verdict.kind or "none", took * 1000)
        if verdict.what == ANSWER:
            return job, self._refused(verdict)
        if verdict.what == ASK:
            self.unsure_asked = self.heard_n
            return job, {"started": False, "status": "asking", "note": (
                "Nothing has started: it is not clear that the user asked for this. Ask them now, in one short sentence, "
                "whether they want it, and wait. If they say yes, call task again with the same text.")}
        for line in self.lines:
            line.used = True
        if on is not None and on[0].state == OPEN and (on[1] not in (ANSWERS, PART_OF_IT) or self._about(job, on[0])):
            job = self._all_of(on[0], job)
        return job, None

    @staticmethod
    def _asked_to_go_on(on: tuple[Work, str] | None) -> bool:
        """Their words take up work that ended: "continue" is asked for, "okay, thanks" is judged like any line."""
        return on is not None and on[0].state in (OPEN, DONE) and on[1] != PART_OF_IT

    @staticmethod
    def _about(job: str, work: Work) -> bool:
        """The job's text is about this work, or is in another language than its words."""
        words = work.all_words()
        a, b = fold(job), fold(words)
        return bool(things(a) & things(b) or content(a) & content(b) or sites(job) & sites(words)
                    or (spoken_language(words) or "en") != (spoken_language(job) or "en"))

    def _all_of(self, work: Work, job: str) -> str:
        """The job for work that goes on: the whole request, what the user settled since, and how the try before
        ended. The live model hands over "continue", and the worker would know neither the six articles nor the folder."""
        *earlier, (_said, now) = work.later or [("", self.lines[-1].text)]
        parts = [f'The user\'s whole request, in their words: "{work.words[:1500]}"']
        for said, text in earlier:
            parts.append(f'Voxling said: "{said[-240:]}" They answered: "{text}"' if said else f'Then they said: "{text}"')
        parts.append(f"An earlier try did not finish it{': ' + work.why if work.why else '.'}")
        parts.append(f'Now they say: "{now}"')
        if fold(job) != fold(now) and self._about(job, work):
            parts.append(f"In short: {job[:600]}")
        parts.append("Go on with this same work now and do all of it that is not there yet; do nothing twice. Everything "
                     "they said above still holds (where to save, how many, the format, the site, the app, the calendar): "
                     "never ask about it again. Where two of their lines differ, the later one counts.")
        return "\n".join(parts)[:4000]

    def _heard_more(self, job: str) -> bool:
        """The model hears the user itself, and its text of the job can hold more than the line that was written down."""
        mine, line = fold(job), fold(self.lines[-1].text)
        numbers = set(re.findall(r"\d+", mine)) - set(re.findall(r"\d+", line))
        return bool(numbers) or len(_details(mine) - _details(line)) >= 2

    async def _listen(self, waits: Any) -> Any:
        self.listening = True
        try:
            return await waits
        finally:
            self.listening = False

    async def _rest_of_it(self, job: str) -> tuple[str, dict | None]:
        """The user's line stops in the middle: (the job with the rest of it, None), or what the model is told instead
        of starting half a request. Told once: a job for the same line after that runs."""
        n, line, began, off = self.heard_n, self.lines[-1], time.monotonic(), self.off
        hearing = getattr(self.tools, "_hearing_user", None)
        while self.heard_n == n and self.cut_told != n and self.off == off:
            waited = time.monotonic() - began
            if waited >= CUT_SPEAKING_S or waited >= CUT_S and not (callable(hearing) and hearing(line.at)):
                self.cut_told = n
                log.info("asked: the request stops in the middle, and no more of it came in %.1f s: nothing was started", waited)
                return job, {"started": False, "status": "asking", "note": (
                    f'Nothing has started: only the first half of the request was written down ("{line.text[-160:]}"). If you '
                    "heard the rest of it yourself, call again now with all of it (the name, the day, the time, what goes "
                    "in it), and do not ask the user for what they said. Else ask, in one short sentence, only for what is "
                    "missing. Do not open the app meanwhile.")}
            await asyncio.sleep(0.05)
        if self.heard_n != n and calls_off(self.piece, job):
            self.off += 1
        elif self.heard_n != n:
            rest = self.lines[-1].text if self.lines[-1] is not line else line.text
            log.info("asked: the request stopped in the middle; its rest came after %.1f s", time.monotonic() - began)
            job = f'{job}\nThe rest of what the user said: "{rest[:1200]}"'
        return job, None

    def _speaks_on(self) -> bool:
        """The user speaks again after the newest line. Only a sure sign counts: words being written out, the service's own
        word for it, or a start of speech after the line (the local detector stays on for a moment after every line, and
        a whole request must never wait for that)."""
        h = self.tools.h
        try:
            if str(getattr(h, "_in_line", "") or "").strip():
                return True
            talking = getattr(h, "_talking", None)
            if not callable(talking) or not talking(quiet=True):
                return False
            return bool(getattr(h, "_activity", False)) or float(getattr(h, "_speech_at", 0.0) or 0.0) > self.lines[-1].at
        except Exception:  # noqa: BLE001 - a host without these: nothing to wait for
            return False

    async def _speaking_on(self, job: str) -> tuple[str, bool]:
        """"I want you to write an email" was said, the user goes on ("to Sam, about the invoice"), and the job was handed over
        after the first clause (31 Dec 2026: an empty draft was opened, and the rest cost a second job). (The job with
        what they said meanwhile, whether that was another request instead.) With nobody speaking, nothing waits."""
        n, began, quiet, off, request = self.heard_n, time.monotonic(), 0.0, self.off, self.lines[-1].text
        drafts, more = self.tools.skills.drafts, []
        work = self._work_of(drafts)
        while (now := time.monotonic()) - began < CUT_SPEAKING_S and self.off == off:
            if self.heard_n != n:
                n, quiet = self.heard_n, now
                if calls_off(self.piece, request):  # not one more word of the request, and not another request beside it
                    self.off += 1
                    break
                if not self.same_line and self._on_now() is None:
                    self.tools.skills.drafts = drafts  # the job that starts now is for the line before
                    if work is not None:
                        self._keep(work)
                    for old in self.lines[:-1]:
                        old.used = True
                    log.info("asked: the user went on with another request; the first one starts as it is")
                    return self._with_rest(job, more), True
                more.append(self.piece)
            if self._speaks_on():
                quiet = 0.0
                if not more and now - began >= BARE_S and not str(getattr(self.tools.h, "_in_line", "") or "").strip():
                    break  # sound, and no words: the room
            elif not quiet:
                quiet = now
            elif now - quiet >= WRITTEN_S:
                break
            await asyncio.sleep(0.05)
        log.info("asked: a request that names no content, and the user spoke on: waited %.1f s, %d more piece(s)",
                 time.monotonic() - began, len(more))
        return self._with_rest(job, more), False

    @staticmethod
    def _with_rest(job: str, more: list[str]) -> str:
        return f'{job}\nThe rest of what the user said: "{" ".join(more)[:1200]}"' if more else job

    async def _more_words(self) -> bool:
        """The service hears the user before it has written their words out: wait for a line that is on its way."""
        hearing = getattr(self.tools, "_hearing_user", None)
        n, until = self.heard_n, time.monotonic() + HEAR_S
        since = self.lines[-1].at if self.lines else 0.0
        while callable(hearing) and hearing(since) and time.monotonic() < until:
            await asyncio.sleep(0.05)
            if self.heard_n != n:
                return True
        return self.heard_n != n

    # ------------------------------------------------------------------ unclear

    async def _decide(self, job: str, verdict: Verdict) -> Verdict:
        backend = self.tools.decision_backend()
        answers = None
        if backend is not None:
            from ..decide import ask_or_none

            try:
                answers = await asyncio.wait_for(ask_or_none(backend, None, talk(job, self.lines), [question()]), DECIDE_S)
            except asyncio.TimeoutError:
                log.info("asked: the decision model took too long")
        a = (answers or {}).get("asked")
        yes = None if a is None or a.refused else a.yes
        if yes is not None and yes >= 0.55:
            return Verdict(RUN, f"decision model {yes:.2f}: {verdict.why}", verdict.kind)
        if yes is not None and yes <= 0.35:
            return Verdict(ANSWER, f"decision model {yes:.2f}: {verdict.why}", verdict.kind)
        return self._undecided(job, verdict)

    def _undecided(self, job: str, verdict: Verdict) -> Verdict:
        """Nobody can tell. Reading for nothing costs a moment, so it runs. Opened tabs are easy to close, so they
        open for words that asked for something, and are asked about after a question. What would be written, changed
        or sent is asked about first, once: a question too many costs less than a file or an email nobody wanted."""
        harm = _harm(job)
        agreed = verdict.kind == GO and self.unsure_asked >= 0 and self.heard_n - self.unsure_asked <= 2
        if harm == 0 or (harm == 1 and verdict.kind in (REQUEST, LOOK, GO)) or agreed:
            return Verdict(RUN, f"undecided, {('it only reads', 'it only opens', 'asked about')[harm]}", verdict.kind)
        return Verdict(ASK, "undecided, " + ("it opens" if harm == 1 else "it makes or changes"), verdict.kind)

    # ------------------------------------------------------------------ a choice first

    def _held_now(self) -> Held | None:
        if self.held is not None and self.tools.h.clock() - self.held.at > KEEP_S:
            self.held = None
        return self.held

    def _undecided_yet(self, held: Held) -> bool:
        """No answer yet: nothing said since, a question about the options, another "suggest", or only where to save."""
        if held.heard == self.heard_n:
            return True
        answer = " ".join(held.answers)
        again = asks_choice(answer)
        only_where = held.place and _only_place(answer)  # "on the desktop": half of the answer, kept; the site is still open
        if again or only_where or not _answers(answer):
            if again:
                held.request = f"{held.request} {answer}"
            if only_where:
                held.where = answer
            held.heard, held.answers, held.offered = self.heard_n, [], ""
            return True
        return False

    def _asks_place(self, request: str) -> bool:
        """The request makes files of its own (a document for each of several, or one it says to save), names no
        place for them, and the user is asked where to save (the setting): so it is asked now, in the same question,
        and not as a second question once the work has started (24 Dec 2026: two questions, one after the other)."""
        from ...core import save_place
        from ...skills.runner import DraftTracker

        try:
            if not save_place.asks(self.tools.settings):
                return False
            drafts = DraftTracker(request)
            if drafts.save.places():
                return False  # a place, or "don't save it"
            if int((drafts.asked or {}).get("documents", 0)) >= 2:
                return True
            # "save" or "export" alone makes no file ("suggest a site where I can export my photos"): only with a
            # document, a PDF, a sheet or a file named does the request make one
            return bool(things(fold(request)) & _FILE_THINGS) and drafts.save.wants_file()
        except Exception:  # noqa: BLE001 - then the skill asks, as before
            log.debug("asked: could not tell whether the request saves files", exc_info=True)
            return False

    async def _choice(self, job: str) -> Held | None:
        """The request waits for the user's choice (the module docstring's 1), or its options were offered and
        answered already without a tool call in between (``answers``). None: nothing to choose."""
        at = next((i for i in range(len(self.lines) - 1, -1, -1) if self.lines[i].used or asks_choice(self.lines[i].text)
                   or news_without_site(self.lines[i].text)), None)
        if at is None or self.lines[at].used:
            return None
        line, later = self.lines[at], self.lines[at + 1:]
        by_name = asks_choice(line.text)  # else: the news, and no site named
        now = self.tools.h.clock()
        held = Held(line.text, job, self.heard_n, now, news="news" in things(fold(line.text)), site=not by_name)
        if now - line.at > KEEP_S:
            return None
        for i, x in enumerate(later):  # they moved on to something else, unless it is the rest of the same words
            going_on = not any(_offered(y.said) for y in later[:i + 1]) and x.at - self.lines[at + i].at <= GOING_ON_S
            if not going_on and self._another_request(held, x.text):
                return None
        for before in reversed(self.lines[:at]):  # "I want you to open the news." and then "Suggest a website..."
            if before.used or kind_of(before.text) != REQUEST or len(line.said.split()) > CUT_WORDS or _offered(line.said):
                break
            held.request, line = f"{before.text} {held.request}", before
        while later and not _offered(later[0].said):  # they said on: Voxling has offered nothing yet
            held.request = f"{held.request} {later.pop(0).text}"
        if not by_name and (self.news_site or sites(held.request) or await asyncio.to_thread(self._news_known)):
            return None
        answer = " ".join(x.text for x in later)
        if later and _answers(answer):
            held.offered, held.answers = later[0].said, [answer]
            log.info("asked: the user chose from what Voxling offered by itself")
            return held
        self.held = held
        held.place = self._asks_place(held.request)
        log.info("asked: held until the user chooses (%s%s)", "options asked for" if by_name else "which news site",
                 ", and where to save" if held.place else "")
        self.tools._show_question(WHICH_ONE if by_name else WHICH_SITE_AND_PLACE if held.place else WHICH_NEWS_SITE)
        return held

    def _front_page(self) -> str:
        """The title of the browser window in front, "" for any other window."""
        window = self.tools.h.deps.shell.foreground()
        return window.title if window is not None and str(window.app).lower() in _BROWSERS else ""

    def _news_known(self) -> bool:
        """The news page to use is already in front, or the saved preferences name one."""
        try:
            if is_news_page(self._front_page()):
                return True
        except Exception:  # noqa: BLE001 - a window that cannot be read is not a news page
            log.debug("asked: the window in front could not be read", exc_info=True)
        return bool(preferred_news(self.tools.settings, self.tools.memory_spec()))

    def options_note(self) -> str:
        """Good options for the request that waits, when Voxling knows some; for a correction (``done_claim``)."""
        request = self.held.request if self.held is not None else self.lines[-1].text if self.lines else ""
        if "news" not in things(fold(request)):
            return ""
        return f"Good ones: {OFFERS.get(spoken_language(request) or 'en', OFFERS['en'])}."

    def choosing(self) -> bool:
        """The user is to choose first and has not: their latest words ask for suggestions, or a request is held for
        them. True from those words on, before any tool call: the live model may announce a pick without one."""
        if self.held is not None:
            return not self.held.answers
        line = self.lines[-1] if self.lines else None
        return (line is not None and not line.used and self.tools.h.clock() - line.at <= KEEP_S
                and asks_choice(line.text))

    def _waiting(self, held: Held, *, first: bool = False) -> dict:
        lang = spoken_language(held.request) or "en"
        some = f" Good ones: {OFFERS.get(lang, OFFERS['en'])}." if held.news else ""
        if not first:
            note = ("Still nothing started: the user has not chosen yet. Answer what they just said, if anything, then "
                    "ask in one short sentence which option they want, and wait. Do no step of it before that.")
            if held.where:
                note += " They told you where to save: do not ask that again."
        elif not held.site:
            note = ("Nothing has started: the user asked you to suggest first. Now offer two or three options that fit, "
                    "each with a reason of a few words, ask which one they want, and stop there. Your answer ends with "
                    "that question: never pick one yourself or say you'll open or start anything. Do no step of the job "
                    "before they answer.")
        else:
            note = ("Nothing has started: the user named no news site. Ask which one they want, offering two or three "
                    "with a reason of a few words each, and stop there. Do no step of the job before they answer.")
        if first and held.place:
            note += (" They also named no place for the files this makes: ask where to save them in the SAME question "
                     "(\"Which one, and where should I save them?\"). One question, never a second one later.")
        after = (" When they answer, call task with op delegate and text: their answer. Voxling keeps the whole request "
                 "(how many, where to save, the format): ask for none of that again."
                 if self._hands_over() else " When they answer, do the whole request with it, and ask for nothing they "
                                            "already told you.")
        return {"ok": False, "started": False, "status": "asking", "note": note + some + after}

    def _answered(self, held: Held) -> None:
        """The choice is made: the request goes on as one, so its counts and its place to save still hold."""
        from ...skills.runner import DraftTracker

        self.held = None
        answer = " ".join(held.answers)
        if held.news and answer and not _YOU_PICK.search(fold(answer)):
            self.news_site = answer[:200]
        drafts = DraftTracker(f"{held.request} {answer}".strip())
        if held.place and not drafts.save.places():
            # The place was asked with the site, so a bare "BBC, desktop" names it, as it does after "where should I
            # save it?". Said on its own line before the choice ("on the desktop", then "BBC"), it counts too. Only
            # what is left of the answer once the choice is taken out can be a place ("the one open here" is none).
            place = place_in_answer(answer) or place_in_answer(held.where)
            if place is not None:
                drafts.save.heard = place
                log.info("asked: the answer also says where to save")
        self.tools.skills.drafts = drafts
        self.on = None
        self._keep(Work(drafts, held.request, self.tools.h.clock(), later=[(held.offered, answer)] if answer else []))
        for line in self.lines:
            line.used = True

    def _whole(self, held: Held, job: str) -> str:
        """The job to run after the answer: everything the user asked for, and their choice."""
        self._answered(held)
        answer = " ".join(held.answers)
        log.info("asked: the user chose; the whole request starts")
        parts = [f'The user\'s whole request, in their words: "{held.request}"']
        if held.offered:
            parts.append(f'Voxling offered: "{held.offered}"')
        parts.append(f'They answered: "{answer}"')
        if fold(job) != fold(answer):
            parts.append(f"In short: {job}")
        parts.append("Do all of the request now with what they chose (when they left it to you, the first one offered). "
                     "Everything they said in it still holds: how many, where to save, the format. Never ask about it "
                     "or suggest again.")
        return "\n".join(parts)[:4000]

    # ------------------------------------------------------------------ not asked for

    def _refused(self, verdict: Verdict, *, step: bool = False) -> dict:
        now = self.lines[-1].text
        if step:
            log.info("asked: a step was not run (%s)", verdict.why)
        quoted = now[:300].replace('"', "'")
        offer = ("If the work seems to be what they need, ask in one short sentence whether they want it; otherwise "
                 "don't mention it." if verdict.kind == TALK else "Don't offer the work, and don't mention this note.")
        return {"started": False, "status": "not_asked", "note": (
            "Nothing was started: the user did not ask for this work in this conversation. Their latest words: "
            f'"{quoted}". Answer those now, from what you see and know (a quick search of your own is fine for a '
            f"current fact). {offer}")}


_BROWSERS = frozenset("chrome msedge firefox brave opera vivaldi arc iexplore browser chromium zen librewolf".split())
ONLY_PLACE_WORDS = 4  # "on the desktop", "in my documents": an answer this short that names a folder and nothing else
_NTH = re.compile(r"\d|(?<!\w)(?:first|second|third|last|one|two|three|primer[oa]?|segund[oa]|tercer[oa]?|ultim[oa]|uno|dos|tres|"
                  r"premiere?|deuxieme|troisieme|derniere?|un|deux|trois|eerste|tweede|derde|laatste|een|twee|drie|"
                  r"الاول|الاولي|الثاني|الثانية|الثالث|الثالثة|الاخير|الاخيرة|واحد|اثنين|ثلاثة)(?!\w)")


_FILE_THINGS = frozenset({"document", "pdf", "sheet", "deck", "file"})  # what a request makes as a file
# Words that say which one by describing it ("the one open here", "the page with videos", "this one"): what comes
# with them tells the choice apart, it is no place to save in.
_REFERS = re.compile(r"(?<!\w)(?:one|ones|page|site|website|tab|window|this|that|these|those|which|"
                     r"pagina|sitio|web|pestana|ventana|este|esta|ese|esa|el que|la que|"
                     r"onglet|fenetre|celui|celle|ce|cette|tabblad|venster|deze|die|dat|degene|"
                     r"الصفحة|الموقع|التبويب|النافذة|هذا|هذه|هاد|هاي|ده|دي|اللي|الذي|التي)(?!\w)")
_FOLDER_WORD = re.compile(r"(?<!\w)(?:folders?|carpetas?|dossiers?|map|mappen|(?:ال)?مجلد\w*)(?!\w)")
# Folders people name with one word when asked where to save. "Videos", "Pictures" and "Music" also say what a site
# shows, and "here" what is in front: those count only said as a place ("in my videos", "save them here").
_BARE_FOLDERS = frozenset({"Desktop", "Documents", "Downloads"})


def place_in_answer(answer: str) -> Any:
    """Where to save, from an answer to "which one, and where should I save them?" (a ``save_place.Place``), or
    None when it names no place.

    The answer is two things in one line, so a word is not a place because it could be one: "the one open here" and
    "the one with videos" say which site. Each part of the answer (between commas and full stops) is read by itself:
    a part that describes the choice names no place unless it says to save; the choice itself (a site's name, "the
    second one", "you pick") is taken out; what is left is a place when it is said as one ("on the desktop", "save
    them here") or is the bare name of a folder people save in ("desktop", "my documents")."""
    from ...core import save_place

    found = None
    for part in re.split(r"[,;!?\n؟،؛]+|\.(?=\s|$)", str(answer or "")):
        t = fold(part)
        rest = " ".join(_PICKS.sub(" ", _YOU_PICK.sub(" ", _NEWS_NAMES.sub(" ", _DOMAIN.sub(" ", t)))).split())
        if not rest:
            continue
        folder = bool(_FOLDER_WORD.search(rest))
        if _REFERS.search(t) and not folder and not save_place.puts(part):
            continue
        places = [p for p in save_place.understand(part) if p.kind != save_place.NO_FILE]
        if places:
            found = save_place.in_full(places[0], answer)  # the last part that names one counts
            continue
        if len(rest.split()) > ONLY_PLACE_WORDS:
            continue
        bare = save_place.answer_of(rest)
        if bare is not None and (bare.kind == "known" and bare.value in _BARE_FOLDERS
                                 or folder and bare.kind in ("here", "named", "path")):
            found = bare
    return found


def _only_place(answer: str) -> bool:
    """The answer says where to save and nothing about which one: no site, no "the second one", no "you pick", no
    "the page here"."""
    t = fold(answer)
    if not t or len(t.split()) > ONLY_PLACE_WORDS or sites(answer) or _NTH.search(t) or _PICKS.search(t) or _YOU_PICK.search(t):
        return False
    return place_in_answer(answer) is not None


def _inner(args: dict) -> Any:
    extra = {k: v for k, v in args.items() if k not in ("name", "args")}
    return extra or args.get("args")


def _several(args: dict) -> bool:
    """A web.open call for two or more pages."""
    raw = _inner(args)
    if isinstance(raw, str):
        return len(re.findall(r"https?://", raw)) >= 2
    urls = raw.get("urls") if isinstance(raw, dict) else None
    return isinstance(urls, (list, tuple)) and len(urls) >= 2


# --------------------------------------------------------------------------- the decision model's question


def talk(job: str, lines: Iterable[Line]) -> str:
    """The conversation and the job, as the decision model reads them."""
    out = ["A user talks with an assistant on their Windows PC. What was said, oldest first:"]
    recent = list(lines)[-5:]
    for i, line in enumerate(recent):
        if line.said:
            out.append(f"Assistant: {line.said[-300:]}")
        done = " (the assistant already did this)" if line.used and i < len(recent) - 1 else ""
        out.append(f"User{' (latest)' if i == len(recent) - 1 else ''}: {line.text[:500]}{done}")
    out.append(f"\nThe assistant is about to do this work on the PC: {job[:700]}")
    return "\n".join(out)


def question() -> Any:
    from ..decide import Question

    return Question(
        "asked", "yes_no",
        "Did the user ask for this work, with their latest words or by accepting what the assistant offered?",
        yes_means="their latest words ask for it, in any language or wording, even indirectly, or it is a sensible way "
                  "to do or find out what they asked, or it goes on with what they asked before",
        no_means="their latest words only ask a question, give an opinion or talk, and this work is not needed to answer "
                 "them; or they asked for something else")


__all__ = ["ANSWER", "ASK", "RUN", "UNSURE", "Asked", "Held", "Line", "Work", "asks_choice", "goes_on", "is_news_page",
           "judge", "kind_of", "news_without_site"]
