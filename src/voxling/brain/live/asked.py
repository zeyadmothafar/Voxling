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
   job starts with all of it: how many, where to save, the format.
2. **Asked for.** ``judge`` compares the job's text with what the user said in this conversation and what Voxling
   offered: which things (news, a document, a tab, an email, a site...), how many, and whether their latest words ask
   for work at all or only ask a question. It knows the five languages and takes well under a millisecond. Only what
   it cannot tell goes to the decision model (``decide``, about 0.2 s, DECIDE_S at most); what that cannot tell
   either depends on what a mistake costs (``_undecided``).

What the user said counts, never what a page, a document, an old conversation or the model says.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from ...core.text import N_
from ..evidence import READ_ONLY_SKILLS
from . import job_worker
from .answers import YES, _words, answer_kind
from .prompt import spoken_language

log = logging.getLogger("voxling.live.asked")

RUN, ANSWER, UNSURE, ASK = "run", "answer", "unsure", "ask"
DECIDE_S = 1.2  # the longest an unclear job waits for the decision model
HEAR_S = 1.0  # the longest it waits for words of the user that are still being written out
KEEP_S = 300.0  # a request held for the user's choice is kept this long
KEEP_LINES = 8  # of the user's lines, the ones compared with a job
CUT_WORDS = 6  # Voxling said no more than this between two lines: it was cut off, and the user went on
GOING_ON_S = 30.0  # and no longer than this passed between them
PIECES_S = 4.0  # two lines this close with nothing said between them are one sentence

WHICH_ONE = N_("Which one would you like?")  # tr: beside the orb while Voxling offers the user two or three options and waits
WHICH_NEWS_SITE = N_("Which news site should Voxling open?")  # tr: beside the orb while Voxling waits for the user's choice of a news website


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


def is_news_page(title: str) -> bool:
    """A browser window's title shows a news site or a news page (not a search, a mailbox or a video)."""
    folded = fold(title)
    if re.search(r"(?<!\w)(?:google search|youtube|gmail|outlook|inbox|bing search|new tab)(?!\w)", folded):
        return False
    return bool(_NEWS_NAMES.search(folded) or THINGS["news"].search(folded))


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


# Voxling asked or offered something. Words it was cut off in ("Since you") are neither.
_OFFERED = re.compile(r"[?؟]|(?<!\w)(?:which one|which would|prefer|let me know|tell me|cual|prefieres|dime|lequel|laquelle|"
                      r"preferez|preferes|dites moi|dis moi|welke|liever|laat me weten|تفضل|تحب|اختار|احكيلي|قل لي)(?!\w)")


def _offered(said: str) -> bool:
    return bool(_OFFERED.search(str(said or "")) or _OFFERED.search(fold(said)))


def _answers(text: str) -> bool:
    """Their words can be the answer to the options, not only a question about them."""
    return kind_of(text) != QUESTION or bool(_PICKS.search(fold(text)) or sites(text))


# What the user calls one whole job, and what the live model can start as a single skill call.
_WHOLE_JOBS = frozenset({"web.articles_to_docs", "web.mail_with_files", "office.word_many", "office.excel_to_word"})
# These change nothing, and may be how the options are found: never held.
_LOOKS = READ_ONLY_SKILLS | {"files.find_and_read", "web.links", "web.search"}
_STOPPED = re.compile(r"(?<!\w)(?:never ?mind|forget (?:it|about it)|cancel|leave it|not now|no thanks|dejalo|olvidalo|"
                      r"laisse tomber|oublie|laat maar|vergeet het|خلاص|انسي|بلاش|لا شكرا|الغي)(?!\w)")
_PICKS = re.compile(r"(?<!\w)(?:how about|what about|maybe|let's (?:go with|use|take)|go with|i(?:'ll| will)? (?:take|prefer|choose|pick|like)|que tal|"
                    r"mejor|prefiero|plutot|je prefere|prends|liever|doe maar|neem|خلينا|خلي|بفضل|افضل|خذ|خد)(?!\w)")


class Asked:
    """One conversation's check (``LiveTools.asked``)."""

    def __init__(self, tools: Any) -> None:
        self.tools = tools
        self.lines: list[Line] = []
        self.heard_n = 0  # lines heard; a sentence heard in two pieces counts twice
        self.held: Held | None = None
        self.news_site = ""  # what the user answered when asked which news site: not asked again
        self.unsure_asked = -1  # the line whose unclear job the user was asked about
        self.unfinished: tuple[str, float] | None = None  # a job that ended with something left, and when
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
        self.heard_n += 1
        last = self.lines[-1] if self.lines else None
        if last is not None and not said and now - last.at <= PIECES_S:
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

    def job_ended(self, job: str, *, finished: bool) -> None:
        self.unfinished = None if finished else (job, self.tools.h.clock())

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
            return None
        now = self.lines[-1]
        if now.used:
            return None  # the steps of a request that is under way
        held = await self._choice(now.text)
        if held is not None:
            if held.answers:  # the model asked by itself, and this is the answer
                self._answered(held)
                return None
            return self._waiting(held, first=True)
        if skill in _WHOLE_JOBS or (skill == "web.open" and _several(args)):
            describe = getattr(self.tools.skills, "describe", None)
            sentence = describe(skill, inner) if callable(describe) else ""
            verdict = judge(f"{skill.replace('.', ' ').replace('_', ' ')}. {sentence}", self.lines)
            if verdict.what == ANSWER:
                return self._refused(verdict, step=True)
        now.used = True
        return None

    def _hands_over(self) -> bool:
        return bool(self.tools.job_brain or self.tools.lean)

    # ------------------------------------------------------------------ before a job

    async def before_job(self, job: str, *, answers: bool = False) -> tuple[str, dict | None]:
        """(the job's text, what the model is told instead of starting it or None). ``answers``: a job waits for
        the answer to its own question, and this text goes to it: only a plain question of the user's stops it."""
        if job_worker.IN_WORKER.get():
            return job, None
        started = time.perf_counter()
        if not self.lines or self.lines[-1].used:
            await self._more_words()  # called before their words were written out: the line before must not decide
        if not self.lines:
            return job, None
        if answers:
            verdict = judge(job, self.lines)
            return job, self._refused(verdict) if verdict.what == ANSWER else None
        held = self._held_now()
        if held is not None:
            return (job, self._waiting(held)) if self._undecided_yet(held) else (self._whole(held, job), None)
        held = await self._choice(job)
        if held is not None:
            return (self._whole(held, job), None) if held.answers else (job, self._waiting(held, first=True))
        if self.lines[-1].used:  # nothing new was said: the same work again, or the rest of it?
            again = getattr(self.tools.h, "already_done", None)
            note = await again(job) if callable(again) else ""
            if note:
                self.checks.append(("already done", "", time.perf_counter() - started))
                return job, {"started": False, "status": "already_done", "note": note}
        verdict = Verdict(RUN, "the rest of the job that just ended") if self._carries_on(job) else judge(job, self.lines)
        if verdict.what != RUN and await self._more_words():
            verdict = judge(job, self.lines)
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
        return job, None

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
        """No answer yet: nothing said since, a question about the options, or another "suggest"."""
        if held.heard == self.heard_n:
            return True
        answer = " ".join(held.answers)
        again = asks_choice(answer)
        if again or not _answers(answer):
            if again:
                held.request = f"{held.request} {answer}"
            held.heard, held.answers, held.offered = self.heard_n, [], ""
            return True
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
        log.info("asked: held until the user chooses (%s)", "options asked for" if by_name else "which news site")
        self.tools._show_question(WHICH_ONE if by_name else WHICH_NEWS_SITE)
        return held

    def _front_page(self) -> str:
        """The title of the browser window in front, "" for any other window."""
        window = self.tools.h.deps.shell.foreground()
        return window.title if window is not None and str(window.app).lower() in _BROWSERS else ""

    def _news_known(self) -> bool:
        """The news page to use is already in front, or the saved preferences name one."""
        from ..memory import LIVE_SPEC, allowed, read_preferences

        try:
            if is_news_page(self._front_page()):
                return True
        except Exception:  # noqa: BLE001 - a window that cannot be read is not a news page
            log.debug("asked: the window in front could not be read", exc_info=True)
        if not allowed(self.tools.settings, LIVE_SPEC):
            return False
        return any(sites(line) and (_NEWS_NAMES.search(fold(line)) or "news" in things(fold(line)))
                   for line in read_preferences().splitlines())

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
        elif not held.site:
            note = ("Nothing has started: the user asked you to suggest first. Now offer two or three options that fit, "
                    "each with a reason of a few words, ask which one they want, and stop there. Your answer ends with "
                    "that question: never pick one yourself or say you'll open or start anything. Do no step of the job "
                    "before they answer.")
        else:
            note = ("Nothing has started: the user named no news site. Ask which one they want, offering two or three "
                    "with a reason of a few words each, and stop there. Do no step of the job before they answer.")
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
        self.tools.skills.drafts = DraftTracker(f"{held.request} {answer}".strip())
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


__all__ = ["ANSWER", "ASK", "RUN", "UNSURE", "Asked", "Held", "Line", "asks_choice", "is_news_page", "judge", "kind_of",
           "news_without_site"]
