"""Where Voxling saves the files it makes: one place every saving skill goes through.

The user chooses in Settings > General:

* ``save_folder``: where new files go ("" = ``Documents\\Voxling``);
* ``save_ask``: ask where to save each time (on by default).

A job (one user request: ``DraftTracker.save``) decides its folder once, and it holds for as long as the request goes on
(``brain.live.asked``: "I signed in, continue" is still the same request). The first file it saves settles it:

1. the user named a place in the request ("on the desktop", "in D:\\Notes", "the Projects folder on D",
   "same folder as the Excel file"): that place, without asking;
2. the user already answered "where should I save it?" in this job: that answer;
3. ``save_ask`` on (or a private conversation): the call is not run; it returns status ``asking`` with the
   question, the model asks once, and the next call uses the answer;
4. otherwise the folder from the settings.

Every later file of the same job goes to the same folder, so a five-picture deck asks once. One exception: a call
that names a folder the user's own words name is used as given, whatever an earlier file settled ("in my Documents,
Voxling demo folder": pictures went to Documents first, and the deck must still reach Voxling demo). A file that
already exists is never replaced silently: the new one gets " (2)" (Office saves over an existing file the
model named still ask, as before). Windows, program and other users' folders are refused with a plain
sentence.

How a skill plugs in (hand-over for skills written elsewhere):

* register it in ``SAVERS`` (``SAVERS["office.word_new"] = Saver("path", ...)``): the skill runner settles the
  path argument before the skill sees it, so the skill only ever gets the final path; or
* call ``resolve(ctx, raw, ...)`` inside the skill and turn ``NeedPlace`` into ``asking_result(exc)``;
  ``PlaceRefused`` carries a sentence for the user.
"""
from __future__ import annotations

import contextvars
import logging
import ntpath
import os
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any, Callable

from .text import N_, fmt, join

log = logging.getLogger("voxling.save_place")

# What Voxling asks, by voice and beside the orb, when it does not know where to save.
QUESTION = N_("Where should I save it: your Voxling folder, the desktop, or somewhere else?")  # tr: Voxling asks this before saving a file it made; "your Voxling folder" is the folder chosen in Settings
WHICH_FOLDER = N_("Which folder should I save it in?")  # tr: after the user said "somewhere else" to where to save a file
WHICH_FILE = N_("I could not tell which file you mean. Which folder should I save it in?")  # tr: the user said "the same folder as that file" and Voxling could not find it
ASK_AGAIN = N_("Sorry, I didn't catch where. Should I save it on the desktop, or in your Voxling folder?")  # tr: Voxling asked where to save a file and did not understand the answer; it asks once more, plainly
MUST_SAVE = N_("This one can only be made as a file, so it has to be saved somewhere. Should I save it on the desktop, or in your Voxling folder?")  # tr: the user said "don't save it", but the thing Voxling makes is a file (a document, a text file)
SAVE_FOLDER_NAME = "Voxling"  # Documents\Voxling by default
ASKING = "asking"  # the runner's status for a call that waits for the user's answer (nothing was done)
NO_FILE = "none"  # Place.kind: "don't save it", "no need to save", "just draw it"
# The user said twice not to save something that can only be made as a file: not done, and not asked again.
NOT_WITHOUT_A_FILE = ("it can only be made as a saved file, and the user said not to save it. Tell them that in "
                      "one short sentence; do not ask where to save it again")
NOT_PLACED = "no place to save it was chosen, so nothing was saved. Tell the user, and ask them to say a folder"


class NeedPlace(Exception):
    """Voxling must ask the user where to save before it saves anything. ``question`` is for the user;
    ``again``: it was already asked in this request and the user has not answered yet."""

    def __init__(self, question: str = QUESTION, *, again: bool = False) -> None:
        super().__init__(question)
        self.question = question
        self.again = again


class PlaceRefused(ValueError):
    """A folder Voxling will not save into; ``message`` is a plain sentence for the user."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


# =========================================================================== understanding the user's words


def fold(text: str) -> str:
    """Lower case, no accents or Arabic marks, one kind of alef and quote: what the patterns below match."""
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.casefold().replace("\u0640", "").replace("\u0649", "\u064a")  # tatweel; alef maqsura -> ya
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("`", "'")
    return " ".join(text.split())


@dataclass(frozen=True)
class Place:
    """What the user said about where to save.

    kind: ``default`` (the Voxling folder, "wherever you like"), ``known`` (``value`` = Desktop, Documents,
    Downloads, Pictures, Music or Videos), ``path`` (a folder written out), ``same_as`` (``value`` = excel,
    word, powerpoint, pdf or "" for "the same folder as that file"), ``here`` (the folder open in File
    Explorer), ``named`` (``value`` = a folder's name, ``drive`` = its drive letter or "", ``inside`` = the known
    folder it is in: "in my Documents, Work folder", "Documents\\Work"), ``elsewhere``
    ("somewhere else": Voxling still needs the folder), ``none`` (``NO_FILE``: "don't save it").
    """

    kind: str
    value: str = ""
    drive: str = ""
    inside: str = ""


_KNOWN_WORDS: dict[str, tuple[str, ...]] = {
    "Desktop": ("desktop", "the desktop", "سطح المكتب", "الديسكتوب", "الدسكتوب", "ديسكتوب", "escritorio",
                "bureau", "bureaublad"),
    "Downloads": ("downloads", "download folder", "downloads folder", "التنزيلات", "التحميلات", "التنزيل",
                  "التحميل", "descargas", "telechargements", "telechargement"),
    "Documents": ("documents", "my documents", "documents folder", "المستندات", "مستنداتي", "الوثائق",
                  "documentos", "mis documentos", "mes documents", "documenten", "mijn documenten"),
    "Pictures": ("pictures", "my pictures", "photos", "الصور", "صوري", "imagenes", "mis imagenes", "fotos",
                 "images", "mes images", "afbeeldingen", "foto's", "fotos"),
    "Music": ("music", "my music", "الموسيقى", "موسيقى", "musica", "musique", "muziek"),
    "Videos": ("videos", "my videos", "الفيديوهات", "الفيديو", "مقاطع الفيديو", "video's", "videos", "videos"),
}
_KNOWN_LOOKUP: dict[str, str] = {}
for _name, _words in _KNOWN_WORDS.items():
    for _w in _words:
        _KNOWN_LOOKUP.setdefault(fold(_w), _name)

_DEFAULT_PHRASES = tuple(fold(p) for p in (
    # English
    "wherever", "anywhere", "you choose", "you decide", "your choice", "up to you", "doesn't matter",
    "does not matter", "don't care", "do not care", "default", "the usual", "usual place", "your folder",
    "voxling folder", "voxling's folder", "the voxling folder", "in voxling", "same as always", "you pick",
    "vayke folder", "the vayke folder",  # the app's old name
    # Arabic
    "اي مكان", "على راحتك", "براحتك", "زي ما تحب", "زي ما تحبي", "كما تريد", "كما تحب", "مثل ما تحب",
    "حيث تريد", "المكان الافتراضي", "الافتراضي", "مجلد فوكسلينغ", "مجلد فايك", "مجلد voxling", "مجلدك", "مش مهم", "مو مهم",
    "لا يهم", "انت اختار", "انت اختر", "اختار انت", "اختر انت", "على كيفك", "عادي",
    # Spanish
    "donde quieras", "donde sea", "donde tu quieras", "me da igual", "da igual", "tu eliges", "tu decides",
    "lo que quieras", "por defecto", "carpeta de voxling", "la carpeta de voxling", "tu carpeta",
    "en cualquier sitio", "en cualquier lugar", "cualquier sitio", "cualquier lugar",
    # French
    "ou tu veux", "ou vous voulez", "n'importe ou", "peu importe", "comme tu veux", "comme vous voulez",
    "par defaut", "dossier voxling", "dossier de voxling", "le dossier de voxling", "ton dossier", "votre dossier",
    "a toi de choisir", "a vous de choisir", "ca m'est egal", "c'est egal",
    # Dutch
    "waar je wilt", "waar jij wilt", "maakt niet uit", "maakt me niet uit", "het maakt niet uit", "kies jij maar",
    "kies maar", "jij kiest", "standaard", "voxling map", "voxling-map", "de voxling-map", "map van voxling",
    "jouw map", "je map", "boeit niet", "zoals je wilt",
))
# In a request only phrases about saving count ("the default chart" or "anywhere" there is no answer).
_DEFAULT_IN_REQUEST = tuple(fold(p) for p in (
    "voxling folder", "the voxling folder", "voxling's folder", "your folder", "usual place", "wherever you like",
    "wherever you want", "vayke folder", "مجلد فوكسلينغ", "مجلد فايك", "مجلدك", "المكان الافتراضي", "carpeta de voxling", "tu carpeta", "donde quieras",
    "dossier voxling", "dossier de voxling", "ton dossier", "votre dossier", "ou tu veux", "ou vous voulez", "voxling map",
    "voxling-map", "map van voxling", "jouw map", "waar je wilt",
))
_ELSEWHERE_PHRASES = tuple(fold(p) for p in (
    "somewhere else", "another folder", "a different folder", "different folder", "elsewhere", "another place",
    "other place", "someplace else", "مكان اخر", "مكان ثاني", "مكان تاني", "مجلد اخر", "مجلد ثاني", "مجلد تاني",
    "otro sitio", "otro lugar", "otra carpeta", "en otra parte", "a otro sitio", "ailleurs", "autre part",
    "un autre dossier", "autre dossier", "autre endroit", "un autre endroit", "ergens anders", "andere map",
    "een andere map", "andere plek", "een andere plek", "elders",
))
_HERE_PHRASES = tuple(fold(p) for p in (
    "here", "this folder", "the current folder", "current folder", "the open folder", "the folder that's open",
    "هنا", "هذا المجلد", "المجلد هذا", "المجلد الحالي", "المجلد المفتوح", "aqui", "esta carpeta",
    "la carpeta actual", "carpeta actual", "ici", "ce dossier", "le dossier actuel", "dossier actuel",
    "le dossier ouvert", "hier", "deze map", "de huidige map", "huidige map", "de open map",
))
# "Don't save it": no file at all. In a request or as the answer to "where should I save it?".
_NO_FILE_PHRASES = tuple(fold(p) for p in (
    # English
    "don't save", "dont save", "do not save", "don't save it", "no need to save", "no need to save it",
    "don't need to save", "do not need to save", "you don't need to save", "there's no need to save",
    "no need to keep it", "without saving", "not save it", "no saving", "don't keep it", "don't keep a copy",
    "no file", "no need for a file", "don't want it saved", "do not want it saved", "don't make a file",
    "don't store it", "never mind saving", "skip saving", "no need for saving",
    # Arabic
    "لا تحفظ", "لا تحفظه", "لا تحفظها", "لا تحفظو", "ما تحفظ", "ما تحفظه", "ما تحفظها", "ماتحفظ", "متحفظش",
    "ماتحفظهاش", "متحفظهاش", "بدون حفظ", "من غير حفظ", "بلاش تحفظ", "بلاش حفظ", "بلاش تحفظه", "مش لازم تحفظ",
    "مش لازم تحفظه", "مش لازم تحفظها", "مو لازم تحفظ", "مو لازم تحفظه", "ما يحتاج تحفظ", "ما يحتاج حفظ",
    "لا داعي للحفظ", "لا داعي لحفظه", "لا داعي لحفظها", "لا داعي تحفظ", "لا حاجة للحفظ", "لا حاجة لحفظه",
    "ما في داعي تحفظ", "مافي داعي للحفظ", "لا اريد حفظه", "لا اريد حفظها", "ما بدي احفظه", "مش عايز احفظه",
    # Spanish
    "no lo guardes", "no la guardes", "no los guardes", "no guardes", "no hace falta guardar",
    "no hace falta guardarlo", "no hace falta guardarla", "no hace falta que lo guardes", "no es necesario guardar",
    "no es necesario guardarlo", "no hay que guardarlo", "sin guardar", "sin guardarlo", "no quiero guardarlo",
    "no lo quiero guardar", "no lo guardes en ningun sitio",
    # French
    "ne l'enregistre pas", "ne l'enregistrez pas", "ne le sauvegarde pas", "ne le sauvegardez pas",
    "ne la sauvegarde pas", "n'enregistre pas", "n'enregistrez pas", "ne sauvegarde pas", "ne sauvegardez pas",
    "pas besoin de l'enregistrer", "pas besoin d'enregistrer", "pas besoin de le sauvegarder",
    "pas besoin de sauvegarder", "pas la peine de l'enregistrer", "pas la peine d'enregistrer", "sans enregistrer",
    "sans sauvegarder", "sans l'enregistrer", "je ne veux pas l'enregistrer",
    # Dutch
    "niet opslaan", "sla het niet op", "sla niet op", "sla het nergens op", "hoeft niet opgeslagen",
    "hoeft niet te worden opgeslagen", "je hoeft het niet op te slaan", "hoeft niet op te slaan", "niet bewaren",
    "bewaar het niet", "zonder op te slaan", "zonder opslaan", "niet op te slaan",
))
# Arabic writes "and" on the word: "ولا تحفظها" ("and don't save it").
_NO_FILE_PHRASES += tuple("\u0648" + p for p in _NO_FILE_PHRASES if "\u0600" <= p[:1] <= "\u06ff")
# Only as the answer to the question ("just draw it" in a request is not about saving).
_NO_FILE_ANSWERS = tuple(fold(p) for p in (
    "just draw", "just draw it", "only draw", "just draw the", "just draw them", "nowhere", "no need",
    "not at all", "no thanks", "no thank you",
    "بس ارسم", "ارسم بس", "ارسمها بس", "ارسمه بس", "فقط ارسم", "ارسم فقط", "ولا مكان", "لا مكان", "مش لازم",
    "مو لازم", "لا داعي", "لا شكرا",
    "solo dibuja", "solo dibujalo", "solo dibujala", "solo dibujalos", "solamente dibuja", "en ningun sitio",
    "en ninguna parte", "no hace falta", "no gracias",
    "dessine juste", "dessine-le juste", "dessine-les juste", "dessine simplement", "juste dessiner", "nulle part",
    "pas besoin", "pas la peine", "non merci",
    "teken het gewoon", "teken gewoon", "teken ze gewoon", "alleen tekenen", "teken het alleen", "nergens",
    "hoeft niet", "niet nodig", "nee dank je", "nee bedankt",
))
# A whole answer that is just "no": to "where should I save it?" that means no file.
_NO_WORDS = {fold(w) for w in ("no", "nope", "none", "nah", "don't", "dont", "لا", "لأ", "non", "nee")}
# Words that ask for a file ("draw a cat and save it", "export it as a PNG"), read after the "don't save" ones
# are taken out.
_SAVE_WORDS = re.compile(
    r"(?<!\w)(?:save|saved|saving|export|exported|keep a copy|store it|as a (?:png|jpe?g|file|picture file|"
    r"image file)|to a file|into a file|"
    r"guarda\w*|exporta\w*|como (?:archivo|imagen|png)|en un archivo|"
    r"enregistre\w*|sauvegarde\w*|exporte\w*|en fichier|dans un fichier|en (?:png|image)|"
    r"opslaan|opgeslagen|bewaar\w*|exporteer\w*|als (?:bestand|png|afbeelding)|sla\s+(?:\w+\s+){0,3}op)(?!\w)|"
    r"حفظ|خزن|تصدير|صدره|صدرها|كملف|كصوره")

_APP_WORDS: dict[str, tuple[str, ...]] = {
    "excel": ("excel", "xlsx", "xls", "csv", "spreadsheet", "workbook", "sheet", "اكسل", "الاكسل", "اكسيل",
              "الاكسيل", "hoja", "hoja de calculo", "libro", "classeur", "tableur", "werkblad", "werkmap",
              "spreadsheetbestand"),
    "word": ("word", "docx", "doc", "document", "وورد", "الوورد", "ورد", "documento", "documentos", "document",
             "documento de word", "document word", "document", "documentje"),
    "powerpoint": ("powerpoint", "power point", "pptx", "ppt", "presentation", "deck", "slides", "بوربوينت",
                   "البوربوينت", "باوربوينت", "العرض", "عرض", "presentacion", "diapositivas", "presentation",
                   "diaporama", "presentatie", "dia's"),
    "pdf": ("pdf", "الpdf", "ملف pdf", "بي دي اف"),
}


def _app_of(words: str) -> str:
    text = fold(words)
    for app, names in _APP_WORDS.items():
        for n in names:
            if re.search(r"(?<!\w)" + re.escape(fold(n)) + r"(?!\w)", text):
                return app
    return ""


# Prepositions and articles before a place, per language (folded).
_PREP = (r"(?:in|into|inside|to|onto|on|at|under|"  # en
         r"في|علي|الى|ع|ل|"  # ar (folded: على is written علي)
         r"en|a|al|dentro de|"  # es
         r"sur|dans|au|aux|"  # fr
         r"op|naar)")  # nl
_ARTICLE = r"(?:(?:the|my|your|el|la|los|las|mi|mis|tu|tus|le|les|l'|mon|ma|mes|ton|ta|tes|het|de|mijn|je|jouw)\s*)?"
_FOLDER_WORD = r"(?:folder|directory|map|carpeta|dossier|repertoire|مجلد|فولدر)"
_DRIVE = (r"(?:(?:on|in|at|في|علي|en|el|del|sur|dans|le|op|in)\s+)?(?:the\s+|el\s+|la\s+|le\s+|de\s+|het\s+)?"
          r"(?:(?:drive|disk|disco|unidad|disque|lecteur|schijf|station|القرص|الدرايف|درايف|البارتشن|بارتشن)\s+)?"
          r"([a-z])(?::|\s+(?:drive|disk|schijf)|(?=\s*(?:$|[.,;!?]|please|por favor|s'il|alsjeblieft|لو سمحت)))")

_PATH_RE = re.compile(r"(?<![\w])([a-z]:[\\/][^\"<>|?*\n]*|~[\\/][^\"<>|?*\n]*|[a-z]:)(?=$|[\s\"'.,;!?)])",
                      re.IGNORECASE)
# Words after a path that are not part of it: "save it to D:\\Work please", "... D:\\Notes and open it"
_PATH_TAIL = re.compile(r"\s+(?:please|pls|thanks|thank you|por favor|gracias|s'il (?:te|vous) pla[iî]t|merci|"
                        r"alsjeblieft|aub|bedankt|لو سمحت|من فضلك|and|then|y|et|و)(?:\s.*|$)", re.IGNORECASE)
_SAME_RE = re.compile(  # "the same folder as the Excel file", in a request or an answer
    r"(?:same (?:folder|place|directory|location) (?:as|like|with)(?: the| my| that)?|"
    r"(?:في )?نفس (?:مجلد|المجلد|مكان|المكان)(?: (?:مثل|مع|تبع|حق|اللي فيه|الذي فيه|زي))?|"
    r"(?:en )?(?:la )?misma carpeta (?:que|del|de)(?: el| la| mi)?|"
    r"(?:dans )?(?:le )?meme dossier (?:que|du|de)(?: le| la| l'| mon| ma)?|"
    r"(?:in )?dezelfde map (?:als|van)(?: het| de| mijn)?)\s*"
    r"([^.,;!?]{1,60})")
_NEXT_RE = re.compile(  # "next to the Excel file": only as an answer ("next to the title" in a request is no place)
    r"(?:next to(?: the| my| that)?|beside(?: the| my| that)?|where (?:the|my|that) |with the (?=\S+ file)|"
    r"جنب|بجانب|مع ملف|junto (?:a|al)(?: la| mi)?|donde esta(?: el| la| mi)?|a cote d[eu](?: la| l')?|"
    r"(?:la )?ou (?:est|se trouve) (?:le|la|l'|mon|ma)?|naast(?: het| de| mijn)?|waar (?:het|de|mijn) )\s*"
    r"([^.,;!?]{1,60})")
_NAMED_RES = (
    # "the Projects folder on D", "my School folder"
    re.compile(r"(?:the |my |a |your )?([\w][\w .&'-]{0,40}?)\s+(?:sub-?(?=(?:folder|directory)\b))?(?:folder|directory)(?:\s+" + _DRIVE + r")?"),
    # "the folder Projects on D", "folder called Projects", "مجلد المشاريع على القرص D", "la carpeta Proyectos en D"
    re.compile(r"(?:(?:the|a|my|el|la|mi|le|mon|de|het|mijn)\s+)?(?<!sub)(?<!sub-)" + _FOLDER_WORD +
               r"\s+(?:called |named |llamada |llamado |nomme |appele |genaamd |اسمه |باسم |يسمي )?"
               r"[\"']?([\w][\w .&'-]{0,40}?)[\"']?"
               r"(?:\s+" + _DRIVE + r"|(?=$|[.,;!?]|\s+(?:and|then|y|et|en|و)\s))"),
)
# The folder word before a known folder: "la carpeta de descargas", "le dossier téléchargements", "مجلد التنزيلات"
_THE_FOLDER = r"(?:" + _FOLDER_WORD + r"\s+(?:(?:de|des|du|van|of)\s+)?" + _ARTICLE + ")?"
_BARE_DRIVE = re.compile(r"(?:^|\s)" + _DRIVE)
_NOT_NAMES = {fold(w) for w in (
    "same", "this", "that", "the", "a", "my", "your", "another", "other", "different", "current", "open", "new",
    "voxling", "voxling's", "vayke", "vayke's", "default", "usual", "a new", "which", "what", "some", "any", "that", "هذا", "نفس", "اخر",
    "ثاني", "فوكسلينغ", "فايك", "otra", "otro", "esta", "este", "misma", "mismo", "autre", "ce", "meme", "andere", "deze",
    "dezelfde", "huidige", "save", "it", "files", "file", "on", "in", "at", "to", "op", "en", "sur", "dans", "a",
    "naar", "في", "علي", "الى", "el", "la", "le", "de", "het",
)}


_KNOWN_ANY = "(?:" + "|".join(re.escape(w) for w in sorted(_KNOWN_LOOKUP, key=len, reverse=True)) + ")"
_OF = r"(?:of|de|del|du|des|van|من)"
# "in my Documents, |Voxling demo folder", "in Documents in the folder called |Work": the end of the text before a name
_KNOWN_BEFORE = re.compile(
    r"(?<!\w)" + _PREP + r"\s*" + _ARTICLE + _THE_FOLDER + "(" + _KNOWN_ANY + r")(?:\s+" + _FOLDER_WORD + r")?\s*[,،:]?\s*"
    r"(?:" + _PREP + r"\s+)?" + _ARTICLE + r"(?:" + _FOLDER_WORD +
    r"\s+(?:called |named |llamada |llamado |nomme |appele |genaamd |اسمه |باسم |يسمي )?)?[\"']?$")
# "the Voxling demo folder| in my Documents": the start of the text after it
_KNOWN_AFTER = re.compile(r"^[\"']?\s*,?\s*(?:" + _PREP + "|" + _OF + r")\s*" + _ARTICLE + "(" + _KNOWN_ANY + r")(?!\w)")
_KNOWN_TAIL = re.compile(r"^(.+?)\s+(?:" + _PREP + "|" + _OF + r")\s*" + _ARTICLE + "(" + _KNOWN_ANY + r")$")
# "the notes from the Cats folder on the desktop": where something comes from, not where it goes
_COMES_FROM = re.compile(r"(?<!\w)(?:from|desde|depuis|vanuit|uit|من)\s+" + _ARTICLE + r"(?:" + _FOLDER_WORD + r"\s+)?$")
# "save it in Documents\\Voxling demo", "to Documents > Work > 2026"
_KNOWN_PATH = re.compile(r"(?<![\w\\/])(" + _KNOWN_ANY + r")(?:\s+folder)?\s*[\\/>]\s*([^\"<|?*:,;!\n،؛؟]+)")
_NAME_ENDS = re.compile(r"\s+(?:as|under|called|named|with|como|llamad[oa]|sous|comme|als|genaamd|باسم)\s.*$")
_OWN_FOLDER = {fold(w) for w in ("voxling", "voxling's", "vayke", "vayke's", "فوكسلينغ", "فايك")}

# "in my Documents folder this time": the folder word is that of the known folder, and what follows it is no name
_ITS_OWN_WORD = re.compile(_KNOWN_ANY + r"(?:(?<=folder)|\s+(?:folder|directory|map))\s+")
# "on the desktop, in a separate folder", "una carpeta nueva": what kind of folder, not what it is called
_KIND_OF_FOLDER = {fold(w) for w in (
    "separate", "single", "own", "dedicated", "empty", "special", "new", "fresh", "nueva", "nuevo", "separada", "aparte",
    "nouveau", "separe", "vide", "special", "nieuwe", "aparte", "lege", "جديد", "منفصل", "خاص", "واحد", "فارغ")}


def _inside_of(t: str, start: int, end: int) -> str:
    """The known folder that the folder named at ``t[start:end]`` (its folder word included) is said to be in, or ""."""
    if t[start:end].split()[0] in _KIND_OF_FOLDER:
        return ""
    before = _KNOWN_BEFORE.search(t[:start])
    if before:
        return "" if _ITS_OWN_WORD.fullmatch(t[before.start(1):start]) else _KNOWN_LOOKUP[before.group(1)]
    after = _KNOWN_AFTER.match(t[end:])
    return _KNOWN_LOOKUP[after.group(1)] if after and not _COMES_FROM.search(t[:start]) else ""


def _spelled(name: str, original: str) -> str:
    """``name`` (folded) as the user wrote it."""
    m = re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", original, re.IGNORECASE)
    return m.group(0) if m else name


def _known_paths(t: str, original: str) -> list[Place]:
    """Folders written as a path from a known one: "Documents\\Voxling demo", "Documents/Work/2026"."""
    out: list[Place] = []
    for m in _KNOWN_PATH.finditer(t):
        rest = re.sub(r"\.(?=\s|$).*$", "", _PATH_TAIL.sub("", m.group(2))).strip(" '\"")
        parts = [p.strip() for p in re.split(r"[\\/>]+", rest) if p.strip()]
        if parts and re.search(r"\.[a-z][a-z0-9]{1,4}$", parts[-1]):
            parts.pop()  # "Documents\Work\plan.docx": the file's own name
        if parts and fold(parts[0]) not in _KNOWN_LOOKUP:  # "in pictures/photos" is two words for one folder
            out.append(Place("named", "\\".join(_spelled(p, original) for p in parts), inside=_KNOWN_LOOKUP[m.group(1)]))
    return out


# What people add after a place, at the end of what they say about it: "in my Downloads folder this time", "carpeta
# Trabajo por favor". It is no part of a folder's name.
_SAID_AFTER = re.compile(r"(?:\s+(?:" + "|".join(sorted((re.escape(fold(w)) for w in (
    "this time", "instead", "again", "please", "pls", "now", "right now", "for now", "too", "as well", "thanks", "thank you",
    "esta vez", "en su lugar", "en cambio", "otra vez", "de nuevo", "por favor", "ahora", "también", "gracias",
    "cette fois", "cette fois-ci", "à la place", "plutôt", "encore", "encore une fois", "à nouveau", "de nouveau",
    "s'il te plaît", "s'il vous plaît", "stp", "svp", "maintenant", "aussi", "merci",
    "deze keer", "dit keer", "in plaats daarvan", "opnieuw", "nog een keer", "weer", "alsjeblieft", "alstublieft", "aub",
    "graag", "nu", "ook", "bedankt",
    "هذه المرة", "هالمرة", "المرة دي", "المرة هاي", "بدلا من ذلك", "بدل ذلك", "بدالها", "مرة أخرى", "مرة ثانية", "مرة تانية",
    "كمان مرة", "من جديد", "من فضلك", "لو سمحت", "الآن", "هلق", "دلوقتي", "أيضا", "كمان", "شكرا")), key=len, reverse=True))
    + r"))+(?=\s*(?:$|[.,;!?،؛؟]|(?:and|then|but|y|pero|et|puis|mais|en|dan|maar|ثم)\s|و))")


def _without_after(raw: str) -> str:
    """``raw`` (as written) without such words at its end."""
    m = _SAID_AFTER.search(" " + fold(raw))
    return " ".join(raw.split()[:-len(m.group(0).split())]) if m and m.end() == len(fold(raw)) + 1 else raw


def _named_value(raw: str) -> str:
    """A folder's name as the user said it, without a leading verb phrase ("save it in the Projects")."""
    name = raw.strip(" '\"")
    name = re.sub(r"^(?:.*\s)?(?:in|into|to|on|onto|at|inside|the|my|your|en|a|al|dans|sur|op|naar|in de|in het)\s+",
                  "", name)
    name = re.sub(r"^(?:the|my|your|el|la|mi|le|la|mon|ma|de|het|mijn)\s+", "", name)
    return name.strip(" '\"")


def _find(text: str, phrases: tuple[str, ...]) -> bool:
    return any(re.search(r"(?<!\w)" + re.escape(p) + r"(?!\w)", text) for p in phrases)


def _known_in(text: str, *, bare: bool) -> list[str]:
    """Known folders mentioned in ``text``: after a preposition (requests), or anywhere (``bare``: answers)."""
    found: list[str] = []
    for word, name in sorted(_KNOWN_LOOKUP.items(), key=lambda kv: -len(kv[0])):
        w = re.escape(word)
        if bare:
            pattern = r"(?<!\w)" + w + r"(?!\w)"
        else:
            pattern = (r"(?<!\w)" + _PREP + r"\s+" + _ARTICLE + _THE_FOLDER + w + r"(?:\s+" + _FOLDER_WORD + r")?(?!\w)|"
                       r"(?<!\w)" + w + r"\s+" + _FOLDER_WORD + r"(?!\w)")
            if "\u0600" <= word[:1] <= "\u06ff":  # Arabic writes "on the" as a prefix: "عالتنزيلات", "للتنزيلات"
                pattern += r"|(?<!\w)(?:عال|لل|بال|في ال)" + re.escape(word[2:] if word.startswith("ال") else word) \
                           + r"(?!\w)"
            if name == "Desktop" and word in ("سطح المكتب",):
                pattern += r"|" + w  # nobody says it about anything else
        if re.search(pattern, text) and name not in found:
            found.append(name)
    return found


def understand(text: str, *, answer: bool = False) -> list[Place]:
    """Every place ``text`` names, most specific first. ``answer``: the line answers "where should I save it?",
    so a bare "desktop" counts; in a request a place needs its preposition ("on the desktop")."""
    t = fold(text)
    if not t:
        return []
    if _find(t, _NO_FILE_PHRASES):
        return [Place(NO_FILE)]  # "don't save it (on the desktop)": no file, whatever place it names
    if answer and t.strip(" .,!?;:") in _NO_WORDS:
        return [Place(NO_FILE)]
    t = _SAID_AFTER.sub(" ", t).strip()
    out: list[Place] = []

    def add(p: Place) -> None:
        if p not in out:
            out.append(p)

    original = str(text or "")
    for m in _PATH_RE.finditer(original):
        raw = _without_after(_PATH_TAIL.sub("", m.group(1)).strip().rstrip(" .,;"))
        if len(raw) == 2:  # "D:" alone is a drive, handled below
            continue
        # In a request, "summarize D:\\docs\\report.pdf" names a file to read, not a place to save:
        # a place has its word before it ("save it to", "in", "as", "احفظه في", "en", "dans", "naar").
        before = fold(original[max(0, m.start() - 24):m.start()])
        if not answer and not re.search(r"(?:to|in|into|as|under|at|save|store|put|في|الى|علي|en|a|como|"
                                        r"dans|sous|vers|op|naar|als)\s*$", before):
            continue
        add(Place("path", raw))
    same = _SAME_RE.search(t) or (_NEXT_RE.search(t) if answer else None)
    if same:
        add(Place("same_as", _app_of(same.group(1))))
    known = _known_in(t, bare=False)
    within: list[Place] = []  # folders said to be in a known one: one place, not two
    said_in = ("(?:^|" if answer else "(?:") + r"(?<!\w)(?:to|in|into|as|under|at|save|store|put|في|الي|علي|en|a|como|dans|sous|vers|op|naar|als)" \
        r")\s*" + _ARTICLE + "$"
    for m, place in ((m, p) for m in _KNOWN_PATH.finditer(t) for p in _known_paths(m.group(0), original)[:1]):
        if re.search(said_in, t[:m.start()]) and place not in within:
            within.append(place)
    named: list[Place] = []
    for rx in _NAMED_RES:
        for m in rx.finditer(t):
            raw = m.group(1)  # (the folder word comes first in the second pattern: only there is a known folder after it)
            tail = _KNOWN_TAIL.match(raw.strip(" '\"")) if rx is _NAMED_RES[1] else None
            if tail and not _COMES_FROM.search(t[:m.start()]):  # "dossier Travail dans mes documents"
                name = _named_value(tail.group(1))
                if name and name.split()[0] not in _KIND_OF_FOLDER and fold(name) not in _NOT_NAMES - _OWN_FOLDER and fold(name) not in _KNOWN_LOOKUP \
                        and len(name.split()) <= 4:
                    within.append(Place("named", _spelled(name, original), inside=_KNOWN_LOOKUP[tail.group(2)]))
                    continue
            name = _named_value(raw)
            inside = _inside_of(t, t.rfind(name, 0, m.end(1)), m.end()) if name and not (
                m.lastindex and m.lastindex >= 2 and m.group(2)) else ""
            if inside and fold(name) in _OWN_FOLDER:  # "in my Documents, Voxling folder"
                within.append(Place("named", _spelled(name, original), inside=inside))
                continue
            drive = (m.group(2) or "").upper() if m.lastindex and m.lastindex >= 2 else ""
            if not name or fold(name) in _NOT_NAMES or fold(name) in _KNOWN_LOOKUP or _app_of(name) and same:
                continue
            if len(name.split()) > 4 or fold(name.split()[-1]) in _NOT_NAMES:
                continue  # "create a folder ...": "a" is no folder's name
            if inside:
                within.append(Place("named", _spelled(name, original), inside=inside))
            else:
                named.append(Place("named", _spelled(name, original), drive))
    for place in within:
        add(place)
    for name in known:
        if not any(p.inside == name for p in within):
            add(Place("known", name))
    for place in named:
        add(place)
    if _find(t, _HERE_PHRASES) and (answer or re.search(r"(?<!\w)(?:save|put|keep|store|احفظ|حط|ضع|guarda|"
                                                         r"pon|enregistre|mets|range|sla|zet|bewaar)\b.*"
                                                         r"(?<!\w)(?:here|this folder|هنا|هذا المجلد|aqui|"
                                                         r"esta carpeta|ici|ce dossier|hier|deze map)(?!\w)", t)):
        add(Place("here"))
    if _find(t, _DEFAULT_PHRASES if answer else _DEFAULT_IN_REQUEST) and not any(
            fold(p.value) in _OWN_FOLDER for p in within):
        add(Place("default"))
    if answer:
        for name in _known_in(t, bare=True):
            if not any(p.inside == name for p in within):
                add(Place("known", name))
        if _find(t, _ELSEWHERE_PHRASES) and not out:
            add(Place("elsewhere"))
        if not out:
            drive = _BARE_DRIVE.search(t)
            if drive and len(t.split()) <= 6:
                add(Place("path", drive.group(1).upper() + ":\\"))
        if not out and _find(t, _NO_FILE_ANSWERS):
            add(Place(NO_FILE))  # "just draw it", "nowhere" ("no need, on the desktop" names a place)
    return out


def asks_to_save(text: str) -> bool:
    """Does ``text`` ask for a file ("draw a cat and save it", "export it as a PNG")? "Don't save it" does not."""
    t = fold(text)
    for phrase in _NO_FILE_PHRASES:
        t = re.sub(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", " ", t)
    return bool(_SAVE_WORDS.search(t))


_PICTURES = (r"(?:pictures?|images?|photos?|pngs?|imagen(?:es)?|fotos?|afbeelding(?:en)?|plaatjes?|foto's|"
             r"(?:ال|لل|بال)?صور(?:ة|ه)?)")
_SAVE_PICTURES = re.compile(
    r"(?:" + _SAVE_WORDS.pattern + r"|(?<!\w)(?:keep|conserva\w*|garde\w*|behoud\w*|houd)(?!\w)|احتفظ)\w*\s+(?:[^\s.,;:!?؟،]+\s+){0,3}?"
    + _PICTURES + r"(?!\w)|(?<!\w)(?:(?:picture|image|photo) files|archivos de (?:imagen|las imagenes)|"
    r"fichiers? (?:image|des images)|afbeeldingsbestanden)(?!\w)|ملفات الصور")
# "Save the presentation with its pictures" asks for the deck, not for the picture files.
_DECK_WORDS = re.compile(r"(?<!\w)(?:presentations?|power\s?points?|pptx?|decks?|slides?|slideshows?|presentacion(?:es)?|"
                         r"diapositivas?|diaporamas?|diapositives?|presentaties?|dia's|"
                         r"(?:ال|لل|بال)?(?:عرض|عرضا|عروض|بوربوينت|باوربوينت|برزنتيشن|بريزنتيشن|سلايدات|شرائح))(?!\w)")
SLIDE_PICTURES = "Slide pictures"  # in the folder from Settings: pictures made only to go into a presentation


def asks_for_pictures(text: str) -> bool:
    """Does ``text`` ask for the picture files themselves ("save the pictures on my desktop", "keep the images")?
    A deck with pictures that is to be saved does not: its pictures are in the deck."""
    t = fold(text)
    for phrase in _NO_FILE_PHRASES:
        t = re.sub(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", " ", t)
    return any(not _DECK_WORDS.search(m.group(0)) for m in _SAVE_PICTURES.finditer(t))


def answer_of(text: str) -> Place | None:
    """The place one line answering "where should I save it?" names, or None when it names none."""
    if len(fold(text).split()) > 20:
        return None
    places = understand(text, answer=True)
    return places[0] if places else None


# In a later line of the same request: words that put something somewhere ("save them in", "and put it on"), and words
# that say where something already is ("the file is in Downloads", "I put it on the desktop"), which name no place to save.
_PUTS = re.compile(
    r"(?<!\w)(?<!\bi )(?:save|store|export|keep|put|place|drop|write|"
    r"guarda(?:r|lo|la|los|las)?|pon(?:er|lo|la|los|las)?|mete\w*|deja(?:lo|la|los|las)|"
    r"enregistre\w*|sauvegarde\w*|mets|mettez|mettre|range(?:r|z)?|"
    r"bewaar|bewaren|opslaan|sla|zet|zetten|plaats(?:en)?|"
    r"احفظ\w*|تحفظ\w*|خزن\w*|حط(?:ه|ها|هم|و|وه|وها)?|ضع\w*|خلي\w*)(?!\w)")
_ALREADY_THERE = re.compile(
    r"(?<!\w)(?:is|are|was|were|it's|that's|they're|already|i (?:put|saved|moved|have|left|copied|downloaded)|i've|find|found|look|open|"
    r"read|from|esta|estan|estaba|es|son|ya|puse|guarde|movi|deje|abre|busca|desde|"
    r"est|sont|etait|se trouve\w*|j'ai|deja|ouvre\w*|cherche\w*|depuis|"
    r"staat|staan|stond|ik heb|al|zoek|vanuit|"
    r"موجود\w*|حطيت\w*|حفظت\w*|نقلت\w*|افتح\w*|دور\w*|من)(?!\w)")
PLACE_WORDS = 6  # a part of a line this short that names a folder is about where to save ("this time in Documents")


def puts(text: str) -> bool:
    """Do these words put something somewhere ("save them here", "and put it on the desktop")?"""
    return bool(_PUTS.search(fold(text)))


def later_place(line: str) -> Place | None:
    """The place a later line of the same request names to save in ("continue, but put them in Documents", "on the
    desktop instead"), or None. Where something already is ("the file is in Downloads, try again") is no such place."""
    found = None
    for part in re.split(r"[,;!?\n؟،؛]+|\.(?=\s|$)", str(line or "")):
        places = understand(part)
        if not places:
            continue
        t = fold(part)
        if places[0].kind == NO_FILE or _PUTS.search(t) or (
                not _ALREADY_THERE.search(t) and (asks_to_save(part) or len(t.split()) <= PLACE_WORDS)):
            found = places[0]  # the last one said counts
    return in_full(found, line)


def in_full(place: Place | None, line: str) -> Place | None:
    """``place``, read from one part of ``line``, with the folder it is in when the whole line says so: a comma parts
    "in my Documents, Voxling demo folder"."""
    if place is not None and not place.inside:
        for p in understand(line):
            if p.inside and (place == Place("known", p.inside) or place.kind == "named" and fold(place.value) == fold(p.value)):
                return p
    return place


_TYPED_ANSWER = re.compile(r'\(You asked: ".*?" The user answered: "(.*)"\)\s*$', re.DOTALL)


# =========================================================================== one job's choice


@dataclass
class SaveJob:
    """Where one request saves (``DraftTracker.save``). Thread-safe enough for one job's calls."""

    request: str = ""
    folder: Path | None = None  # settled: every later file of this job goes here
    asked: bool = False  # Voxling asked "where should I save it?" and no answer came yet
    heard: Place | None = None  # the answer to that question
    sources: list[Path] = field(default_factory=list)  # files this job opened or read ("the same folder as ...")
    office_folders: dict[str, Path] = field(default_factory=dict)  # app -> the folder of its open document
    literal: bool = False  # steps written out in full (quick commands, undo): their paths are used as written
    unanswered: int = 0  # times the question went unanswered (a line that was no answer) before this request
    declined: int = 0  # times the user said "don't save it" to a file that can only be made as a file
    question: str = ""  # the question Voxling asked last
    said: bool = False  # the user's own words chose ``folder`` (not the folder from Settings)
    named: list[Path] = field(default_factory=list)  # the folders the user's words name, once ``folder`` is settled
    unfound: list[Place] = field(default_factory=list)  # places they name that Voxling could not find
    words: str = ""  # the line that chose the place, when it came after the request ("" = the request itself)
    given: dict[str, str] = field(default_factory=dict)  # a settled path -> the other path its call gave
    _places: list[Place] | None = None

    @property
    def waiting(self) -> bool:
        return self.asked and self.folder is None and self.heard is None

    def _own_words(self) -> str:
        """The request without a typed answer to the question (the question itself says "save")."""
        typed = _TYPED_ANSWER.search(self.request or "")
        return self.request[:typed.start()] if typed else (self.request or "")

    def wants_file(self) -> bool:
        """Did the user ask for a file (to save or export it, or a place for it)? For skills that work without
        one (drawing in Paint): only then do they save, and only then is "where should I save it?" asked."""
        if self.heard is not None:
            return self.heard.kind != NO_FILE
        if self.declined:
            return False
        places = self.places()
        if any(p.kind == NO_FILE for p in places):
            return False
        return bool(places) or asks_to_save(self._own_words())

    def after_unanswered(self, line: str) -> "SaveJob":
        """The job for a new line said while this one still waited for "where should I save it?" and was no
        answer: the earlier request still counts ("save it" in it), and the next question is plainer."""
        return SaveJob(f"{self.request} {line}".strip(), sources=list(self.sources),
                       unanswered=self.unanswered + 1, declined=self.declined)

    def go_on(self, line: str, *, rest: bool = False) -> None:
        """The user said more for this request ("continue", "and put them in Documents"): what was settled stays, and
        a folder they name now wins over the one before. ``rest``: the line is only the end of their sentence ("in a Word
        document on my desktop"), so a place in it is where to save, however long it is."""
        if asks_to_save(line):  # "and save it as well": a file is wanted from now on (``wants_file``)
            self.request, self._places = f"{self.request} {line}".strip(), None
        place = later_place(line) or (next(iter(understand(line)), None) if rest else None)
        if place is None:
            return
        self.folder, self.heard, self.asked, self.said = None, place, False, False
        self.words = line
        self.unanswered = self.declined = 0

    def again(self) -> "SaveJob":
        """The same request once more ("try again" after it seemed finished): what was settled for it holds."""
        return SaveJob(self.request, folder=self.folder, heard=self.heard, sources=list(self.sources),
                       office_folders=dict(self.office_folders), declined=self.declined, said=self.said,
                       named=list(self.named), unfound=list(self.unfound), words=self.words)

    def places(self) -> list[Place]:
        """What the request said about where to save (a typed answer to the question counts)."""
        if self._places is None:
            typed = _TYPED_ANSWER.search(self.request or "")
            places: list[Place] = []
            if typed:
                answered = answer_of(typed.group(1))
                if answered is not None:
                    places.append(answered)
                places += [p for p in understand(self.request[:typed.start()]) if p not in places]
            else:
                places = understand(self.request or "")
            self._places = places
        return self._places

    def hear(self, text: str) -> bool:
        """A line the user said while Voxling waited for "where should I save it?": True when it answered."""
        if not self.waiting:
            return False
        place = answer_of(text)
        if place is None:
            return False
        self.heard, self.words = place, text
        return True

    def speaks_of(self, name: str) -> bool:
        """Do the words that chose the place name a folder called ``name``?"""
        typed = _TYPED_ANSWER.search(self.request or "")
        said = fold(self.words or f"{self._own_words()} {typed.group(1) if typed else ''}")
        return bool(fold(name)) and bool(re.search(r"(?<!\w)" + re.escape(fold(name)) + r"(?!\w)", said))

    def note_source(self, path: Any) -> None:
        try:
            p = Path(str(path))
        except (TypeError, ValueError):
            return
        if p.is_absolute() and p not in self.sources:
            self.sources.append(p)
            del self.sources[:-20]


JOB: contextvars.ContextVar[SaveJob | None] = contextvars.ContextVar("voxling_save_job", default=None)


def current_job() -> SaveJob | None:
    """The request the running call belongs to, or None outside one (a skill called directly, as in tests)."""
    job = JOB.get()
    if job is None or job.literal or not (job.request or job.folder is not None or job.heard is not None):
        return None
    return job


# =========================================================================== folders


def default_folder(settings: Any, ctx: Any) -> Path:
    """The folder from Settings (``Documents\\Voxling`` when none is set, or when the one set may not be used)."""
    chosen = str(getattr(settings, "save_folder", "") or "").strip()
    if chosen:
        try:
            folder = Path(os.path.expandvars(chosen)).expanduser()
            if folder.is_absolute():
                check_folder(folder, ctx)
                return folder
        except (PlaceRefused, OSError, ValueError):
            log.info("the save folder in Settings may not be used; using Documents\\Voxling")
    return Path(ctx.known_folder("Documents")) / SAVE_FOLDER_NAME


def _private() -> bool:
    try:
        from . import private

        return bool(private.active())
    except Exception:  # noqa: BLE001
        return False


def asks(settings: Any) -> bool:
    """Ask where to save each time: the setting, and always in a private conversation (nothing is left on
    the PC that the user did not place)."""
    if _private():
        return True
    return bool(getattr(settings, "save_ask", True))


def _system_roots() -> list[str]:
    env = os.environ
    drive = env.get("SystemDrive", "C:")
    roots = [env.get("SystemRoot"), env.get("WINDIR"), drive + "\\Windows", env.get("ProgramFiles"),
             env.get("ProgramFiles(x86)"), env.get("ProgramW6432"), drive + "\\Program Files",
             drive + "\\Program Files (x86)", env.get("ProgramData"), drive + "\\ProgramData",
             drive + "\\$Recycle.Bin", drive + "\\System Volume Information", drive + "\\Recovery"]
    return [r for r in dict.fromkeys(roots) if r]


def _key(path: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _within(path: Path | str, root: Path | str) -> bool:
    p, r = _key(path), _key(root)
    return p == r or p.startswith(r.rstrip("\\/") + os.sep)


def check_folder(folder: Path, ctx: Any) -> None:
    """Raise ``PlaceRefused`` unless ``folder`` is one of the user's own: never Windows, program folders, the
    top of a drive, AppData, another user's profile, a password store or Voxling's own data."""
    from ..skills.base import UnsafePath, check_path

    try:
        check_path(folder, allow_share=getattr(ctx, "home", None) is None)
    except UnsafePath as exc:
        raise PlaceRefused(exc.message) from None
    text = str(folder)
    for root in _system_roots():
        if _within(text, root):
            raise PlaceRefused(fmt('Voxling will not save into "{folder}": it is a Windows or program folder. '
                                   "Choose one of your own folders, such as Documents or the desktop.",
                                   folder=text))
    if PureWindowsPath(text).drive and _key(PureWindowsPath(text).anchor) == _key(text):
        raise PlaceRefused(fmt('Voxling saves into a folder, not straight onto "{folder}". Name a folder there.',
                               folder=text))
    try:
        from ..skills.files import area, is_secret_file

        kind = area(folder, ctx) or area(folder / "x", ctx)
    except Exception:  # noqa: BLE001 - the string checks above already ran
        return
    if kind == "system":
        raise PlaceRefused(fmt('Voxling will not save into "{folder}": it is a Windows or program folder. '
                               "Choose one of your own folders, such as Documents or the desktop.", folder=text))
    if kind == "root":
        raise PlaceRefused(fmt('Voxling saves into a folder, not straight onto "{folder}". Name a folder there.',
                               folder=text))
    if kind in ("user", "appdata") or is_secret_file(folder / "x"):
        raise PlaceRefused(fmt('Voxling will not save into "{folder}": it belongs to Windows, another app or '
                               "another user. Choose one of your own folders.", folder=text))


# Office's open documents, for "the same folder as the Excel file": tests replace this.
def _office_folder(app: str) -> Path | None:
    progids = {"excel": ("Excel.Application", "ActiveWorkbook"), "word": ("Word.Application", "ActiveDocument"),
               "powerpoint": ("PowerPoint.Application", "ActivePresentation")}
    if app not in progids or os.name != "nt":
        return None
    try:
        import pythoncom  # type: ignore
        import win32com.client  # type: ignore
    except Exception:  # noqa: BLE001
        return None
    progid, attr = progids[app]
    pythoncom.CoInitialize()
    try:
        try:
            office = win32com.client.GetActiveObject(progid)
        except Exception:  # noqa: BLE001 - not running
            return None
        doc = getattr(office, attr, None)
        folder = str(getattr(doc, "Path", "") or "") if doc is not None else ""
        return Path(folder) if folder else None
    except Exception:  # noqa: BLE001
        log.debug("reading the open %s document's folder failed", app, exc_info=True)
        return None
    finally:
        pythoncom.CoUninitialize()


OFFICE_FOLDER: Callable[[str], Path | None] = _office_folder

_SOURCE_TYPES = {"excel": (".xlsx", ".xlsm", ".xls", ".csv", ".xlsb"), "word": (".docx", ".doc", ".docm", ".rtf"),
                 "powerpoint": (".pptx", ".ppt", ".pptm"), "pdf": (".pdf",)}


def _same_as(app: str, job: SaveJob, ctx: Any) -> Path:
    wanted = _SOURCE_TYPES.get(app)
    for src in reversed(job.sources):
        if wanted is None or src.suffix.lower() in wanted:
            return src.parent if src.suffix else src
    if app in job.office_folders:
        return job.office_folders[app]
    if app in ("excel", "word", "powerpoint", ""):
        for name in ((app,) if app else ("excel", "word", "powerpoint")):
            try:
                found = OFFICE_FOLDER(name)
            except Exception:  # noqa: BLE001
                found = None
            if found is not None:
                job.office_folders[name] = found
                return found
    raise NeedPlace(WHICH_FILE)


_SEARCH_BUDGET_S = 2.0
DRIVE_ROOT: Callable[[str], Path] = lambda drive: Path(f"{drive}:\\")  # tests replace this


def _inside(place: Place, ctx: Any, settings: Any) -> Path:
    """The folder ``place.value`` in the known folder ``place.inside``; never another one of that name elsewhere."""
    base = folder = Path(ctx.known_folder(place.inside))
    for part in place.value.split("\\"):
        try:
            folder = _named(part, "", ctx, base=folder)
        except NeedPlace:
            short = _NAME_ENDS.sub("", _PATH_TAIL.sub("", part))  # "Documents/Work as Plan", "carpeta Work por favor"
            if short == part:
                if fold(part) in _OWN_FOLDER and _within(default_folder(settings, ctx), base):
                    return default_folder(settings, ctx)  # not made yet
                raise
            folder = _named(short, "", ctx, base=folder)
    return folder


def _named(name: str, drive: str, ctx: Any, *, base: Path | None = None) -> Path:
    """The user's folder called ``name`` (on ``drive``, or in ``base``): a direct child first, then one level deeper."""
    want = fold(name)
    if base is not None:
        roots = [base]
    elif drive:
        roots = [DRIVE_ROOT(drive)]
    else:
        roots = []
        for known in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"):
            try:
                roots.append(Path(ctx.known_folder(known)))
            except OSError:
                continue
        home = getattr(ctx, "home", None)
        roots.insert(0, Path(home) if home is not None else Path(os.environ.get("USERPROFILE") or Path.home()))
    deadline = time.monotonic() + _SEARCH_BUDGET_S
    level: list[Path] = roots
    for _depth in range(3):
        nxt: list[Path] = []
        for folder in level:
            try:
                children = sorted((e for e in os.scandir(folder) if e.is_dir(follow_symlinks=False)),
                                  key=lambda e: e.name.lower())
            except OSError:
                continue
            for entry in children:
                if fold(entry.name) == want:
                    return Path(entry.path)
                if not entry.name.startswith(("$", ".")) and fold(entry.name) not in ("windows", "appdata"):
                    nxt.append(Path(entry.path))
            if time.monotonic() > deadline:
                break
        level = nxt[:400]
        if time.monotonic() > deadline:
            break
    if drive:
        raise NeedPlace(fmt('I could not find a folder called "{name}" on {drive}:. Which folder should I save '
                            "it in?", name=name, drive=drive))
    raise NeedPlace(fmt('I could not find a folder called "{name}". Which folder should I save it in?', name=name))


def folder_for(place: Place, job: SaveJob, ctx: Any, settings: Any) -> Path:
    """The folder ``place`` means. ``NeedPlace`` when Voxling must ask again; ``PlaceRefused`` for a folder that is
    not the user's own."""
    if place.kind == "default":
        folder = default_folder(settings, ctx)
    elif place.kind == "known":
        folder = Path(ctx.known_folder(place.value))
    elif place.kind == "path":
        from ..skills.base import UnsafePath

        try:
            folder = ctx.resolve_path(place.value)
        except UnsafePath as exc:
            raise PlaceRefused(exc.message) from None
        except (ValueError, OSError):
            raise NeedPlace(WHICH_FOLDER) from None
        if folder.suffix and not folder.is_dir():
            folder = folder.parent  # "save it as D:\Notes\plan.txt": the folder part
    elif place.kind == "same_as":
        folder = _same_as(place.value, job, ctx)
    elif place.kind == "here":
        current = ctx.current_folder()
        if current is None:
            raise NeedPlace(WHICH_FOLDER)
        folder = Path(current)
    elif place.kind == "named":
        folder = _inside(place, ctx, settings) if place.inside else _named(place.value, place.drive, ctx)
    else:
        raise NeedPlace(WHICH_FOLDER)
    check_folder(folder, ctx)
    return folder


def unique(path: Path) -> Path:
    """``path``, or "name (2).ext", "name (3).ext"... when it is taken: an existing file is never replaced."""
    if not path.exists():
        return path
    for i in range(2, 10_000):
        candidate = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not candidate.exists():
            return candidate
    raise PlaceRefused(fmt('Could not find a free name next to "{path}".', path=str(path)))


def _ask(job: SaveJob, question: str) -> NeedPlace:
    job.asked, job.question = True, question
    return NeedPlace(question)


def _user_named(job: SaveJob, folder: Path, ctx: Any) -> bool:
    """Do the user's own words name ``folder``, the one a call gave? Yes for a place they name, for a folder there is
    inside such a place that their words name too ("in Documents in Voxling demo"), and for one Voxling could not find
    by the name they gave."""
    have, maybe = fold(folder.name), False
    for p in job.unfound:
        if p.kind != "named":
            continue
        root = Path(ctx.known_folder(p.inside)) if p.inside else None
        there = root is None or _within(folder, root) or _within(folder, root.resolve())
        want = fold(_NAME_ENDS.sub("", p.value.split("\\")[-1]))
        if have == want and not there:
            return False  # one of that name, in another place than they said
        if there and (have == want or folder.is_dir() and re.search(r"(?<!\w)" + re.escape(want) + r"(?!\w)", have)):
            maybe = True  # to be made, or there under a longer name ("the demo folder": Voxling demo)
    if maybe:
        return True
    for base in job.named:
        if _key(base) == _key(folder):
            return True
        root = next((r for r in (base, base.resolve()) if _within(folder, r)), None)
        if root is not None and folder.is_dir() and all(
                job.speaks_of(p) for p in Path(_key(folder)).relative_to(_key(root)).parts):
            return True
    return False


def _settle_folder(job: SaveJob, ctx: Any, settings: Any, model_folder: Path | None, *, ask: bool) -> Path:
    """The job's folder, deciding it now when it is not settled yet (see the module docstring)."""
    if job.folder is not None:
        if model_folder is not None and _key(model_folder) != _key(job.folder) and _user_named(job, model_folder, ctx):
            # An earlier file of this request settled another folder; this call names one the user named: as given.
            check_folder(model_folder, ctx)
            job.folder = model_folder
        return job.folder
    if job.heard is not None and job.heard.kind == NO_FILE:
        job.heard, job.asked = None, False
        job.declined += 1  # "don't save it", to something that can only be made as a file
    elif job.heard is not None:
        place, job.heard = job.heard, None
        try:
            job.folder = folder_for(place, job, ctx, settings)
        except NeedPlace as exc:
            raise _ask(job, exc.question) from None
        job.asked, job.said = False, True
        job.named, job.unfound = [job.folder], []
        if model_folder is not None and _user_named(job, model_folder, ctx):
            check_folder(model_folder, ctx)
            job.folder = model_folder
        return job.folder
    elif job.waiting:
        # Called again while the question is still unanswered: nothing new from the user, so no new question
        # either. Only the user's own words choose the place.
        raise NeedPlace(job.question or QUESTION, again=True)
    places = job.places()
    if not job.declined and any(p.kind == NO_FILE for p in places):
        job.declined = 1  # "make a note, don't save it": a note is a file
    if job.declined:
        if job.declined >= 2 or job.question == MUST_SAVE:
            raise PlaceRefused(NOT_WITHOUT_A_FILE)
        raise _ask(job, MUST_SAVE)
    places = [p for p in places if p.kind != NO_FILE]
    resolved: list[Path] = []
    unfound: list[Place] = []
    lost = ""  # the question about a folder that is not in the one the user named with it
    for place in places:
        try:
            folder = folder_for(place, job, ctx, settings)
        except NeedPlace as exc:
            if len(places) == 1 and model_folder is None:
                raise _ask(job, exc.question) from None
            unfound.append(place)
            lost = lost or (exc.question if place.inside else "")
            continue
        if all(_key(folder) != _key(f) for f in resolved):
            resolved.append(folder)
    job.named, job.unfound = resolved, unfound
    if model_folder is not None and _user_named(job, model_folder, ctx):
        check_folder(model_folder, ctx)
        job.folder, job.said = model_folder, True
        return job.folder
    if lost:
        raise _ask(job, lost)  # never another folder instead, and never the one around it
    if len(resolved) == 1:
        job.folder, job.said = resolved[0], True
        return job.folder
    if places and model_folder is not None:
        # The request names more than one place, or one Voxling can't find: the model's reading of it.
        check_folder(model_folder, ctx)
        job.folder = model_folder
        return job.folder
    if resolved:
        job.folder, job.said = resolved[0], True
        return job.folder
    if ask and job.unanswered < 2:
        # Asked once already and the answer was not understood: once more, plainly. After that it is settled.
        raise _ask(job, ASK_AGAIN if job.unanswered else QUESTION)
    if ask and _private():
        raise PlaceRefused(NOT_PLACED)  # a private conversation leaves nothing the user did not place
    if ask:
        log.info("the question where to save went unanswered twice; using the folder from Settings")
    job.folder = default_folder(settings, ctx)
    return job.folder


EARLIER_KEY = ("save_place.earlier",)  # in the conversation's memory: the folder the user last chose for a file


def note_earlier(memory: Any) -> None:
    """After a call: the folder the user's own words chose for this request, for ``as_earlier``."""
    job = JOB.get()
    if isinstance(memory, dict) and job is not None and job.said and job.folder is not None and not _private():
        memory[EARLIER_KEY] = job.folder


def as_earlier(memory: Any, settings: Any) -> None:
    """Before a document is saved only because an email needs it as a file: when this request names no place, the one
    the user chose earlier in this conversation is taken, and "where should I save it?" is not asked a second time.
    Never in a private conversation, and never against the user's words ("don't save it")."""
    job = current_job()
    folder = memory.get(EARLIER_KEY) if isinstance(memory, dict) else None
    if job is None or folder is None or not asks(settings) or _private():
        return
    if job.folder is not None or job.heard is not None or job.waiting or job.declined or job.places():
        return
    try:
        if not Path(folder).is_dir():
            return
    except OSError:
        return
    log.info("saving where the user chose to earlier in this conversation")
    job.folder = Path(folder)


def resolve(ctx: Any, raw: Any, *, settings: Any = None, kind: str = "file", exts: tuple[str, ...] = (),
            default_ext: str = "", folder_only: bool = False, replace_ok: bool = False,
            mode: str = "background") -> Path:
    """The final path for a new file the current job (``JOB``) saves; ``raw`` is the path the model gave
    (a file name, a folder, a full path or nothing).

    ``exts``: the file types the skill writes (``default_ext`` is added to a name without one);
    ``folder_only``: ``raw`` may be a folder and the skill names the file itself (pictures, screenshots), so a
    folder is returned when no file name was given; ``replace_ok``: the model's own existing file may be
    replaced (the skill asks first), so it is not renamed; ``mode``: Practice ("dry-run") never asks and
    creates nothing.

    Without a job (a skill called outside a request, as in tests), ``raw`` is resolved as it is.
    ``NeedPlace``: ask the user first; ``PlaceRefused``: a folder Voxling will not use.
    """
    settings = settings if settings is not None else getattr(ctx, "settings", None)
    text = str(raw or "").strip().strip("\"'")
    job = current_job()
    parent_raw, name = ntpath.split(text) if text else ("", "")
    if folder_only and name and not PureWindowsPath(name).suffix:
        parent_raw, name = text, ""  # "Desktop" or "D:\Pictures": a folder
    from ..skills.base import UnsafePath

    model_folder: Path | None = None
    if parent_raw:
        try:
            model_folder = ctx.resolve_path(parent_raw)
        except UnsafePath as exc:
            raise PlaceRefused(exc.message) from None
        except (ValueError, OSError):
            model_folder = None
    if job is None:
        folder = model_folder if model_folder is not None else (
            default_folder(settings, ctx) if not text or folder_only else Path(ctx.known_folder("Documents")))
        if model_folder is not None or not text:
            check_folder(folder, ctx)
        exact = False
    else:
        practice = mode in ("dry-run", "guide")
        folder = _settle_folder(job, ctx, settings, model_folder, ask=asks(settings) and not practice)
        exact = model_folder is not None and _key(model_folder) == _key(folder)
    if not name:
        return folder
    if PureWindowsPath(name).suffix.lower().lstrip(".") not in exts and default_ext and \
            not re.search(r"\.(?:xlsm|xltm|xlsb|xls|docm|dotm|doc|pptm|potm|ppt)$", name, re.IGNORECASE):
        if exts:
            name = f"{name}.{default_ext}"
    target = folder / name
    if replace_ok and exact and target.exists():
        return target  # the model's own path, kept: the skill asks before it replaces the file
    return unique(target)


# =========================================================================== the skills that save


@dataclass(frozen=True)
class Saver:
    """How a skill's arguments name the file it makes (``SAVERS``)."""

    key: str = "path"  # the argument with the path
    kind: str = "file"  # file | document | picture
    exts: tuple[str, ...] = ()  # file types it writes; the first is the default
    format_key: str = ""  # an argument that picks the type ("format")
    folder_only: bool = False  # the path may be a folder; the skill names the file
    makes_folder: bool = False  # the skill creates a missing folder itself (and its undo removes it again)
    when: Callable[[dict], bool] | None = None  # only calls for which this is true save a new file
    replace_key: str = ""  # an argument that asks to replace an existing file (the skill asks first)
    replace_ok: bool = False  # saving over the model's own existing path asks (Office), so it is kept
    # The call works without a file (drawing on Paint's canvas): it saves one only when the user asked for a file
    # (``SaveJob.wants_file``). Otherwise the path is dropped and ``_no_file`` is set; nothing is asked.
    optional: Callable[[dict], bool] | None = None
    # The files only serve something else Voxling is making (pictures for the slides of a deck): they go to
    # "Slide pictures" in the folder from Settings and nobody is asked where, unless the user's own words ask for
    # the files themselves (``asks_for_pictures``) or the conversation is private.
    quiet: Callable[[dict], bool] | None = None


SAVERS: dict[str, Saver] = {
    "files.write": Saver("path", "file", replace_key="overwrite", makes_folder=True),
    "office.excel_save": Saver("path", "document", ("xlsx", "csv", "pdf"), "format", when=lambda a: bool(a.get("path")),
                               replace_ok=True),
    "office.word_save": Saver("path", "document", ("docx", "pdf"), "format", when=lambda a: bool(a.get("path")),
                              replace_ok=True),
    "office.ppt_save": Saver("path", "document", ("pptx", "pdf"), "format", when=lambda a: bool(a.get("path")),
                             replace_ok=True),
    "images.generate": Saver("path", "picture", ("png",), folder_only=True, quiet=lambda a: bool(a.get("for_deck"))),
    # Drawn on Paint's canvas, opened in Paint or put on the clipboard, a drawing needs no file; "none" (only
    # save it) is a file.
    "draw.picture": Saver("path", "picture", ("png",), folder_only=True,
                          optional=lambda a: a.get("open_in", "paint_live") != "none"),
    "clipboard.screenshot": Saver("path", "picture", ("png",), folder_only=True, makes_folder=True,
                                  when=lambda a: a.get("save", True) is not False),
}

def asking_result(question: str, name: str = "", *, again: bool = False) -> dict[str, Any]:
    """The call's result while Voxling waits for "where should I save it?" (nothing was done). ``again``: the
    question was asked already and the user has not answered yet."""
    call = f"call {name} again with the same arguments" if name else "do the same call again"
    if again:
        summary = (f'Not saved yet, still waiting: you already asked the user "{question}" and they have not '
                   f"answered. Do not ask again and do not {call} until the user answers. Only the user's own "
                   "words choose the place: never choose one yourself, never say you will save it somewhere, and "
                   "never say the tool needs or insists on a place.")
    else:
        summary = ("Not saved yet: Voxling needs to know where. Ask the user now, in their language, in one short "
                   f'question: "{question}" Then wait for the answer and {call}; Voxling puts the file where '
                   "they say (\"don't save it\" is an answer too). Ask only once for this request: every other "
                   "file of it goes to the same place. Never choose a place yourself or say you did.")
    data: dict[str, Any] = {"needs_place": True, "question": question}
    if again:
        data["already_asked"] = True
    return {"ok": False, "summary": summary, "error": question, "data": data}


async def settle(name: str, args: dict, ctx: Any, *, settings: Any, mode: str) -> tuple[dict, dict | None]:
    """The runner's hook: ``(args with the final path, None)``, or ``(args, result)`` when the call must not
    run: ``result`` asks where to save (``needs_place``) or refuses a folder."""
    saver = SAVERS.get(name)
    if saver is None or not isinstance(args, dict):
        return args, None
    if saver.when is not None and not saver.when(args):
        return args, None
    if saver.replace_key and args.get(saver.replace_key):
        return args, None  # replacing a file the user named: the skill asks first, as before
    job = current_job()
    if job is None:
        return args, None  # not part of a request (tests, undo): the skill's own rules
    if saver.optional is not None and saver.optional(args) and not job.wants_file():
        # Drawing on a canvas with no file asked for: no file, no question, and no path of the model's own.
        out = {k: v for k, v in args.items() if k != saver.key}
        out["_no_file"] = True
        return out, None
    if saver.quiet is not None and saver.quiet(args) and not _private() and mode not in ("dry-run", "guide") \
            and not asks_for_pictures(job._own_words()):
        import asyncio

        folder = default_folder(settings if settings is not None else getattr(ctx, "settings", None), ctx) / SLIDE_PICTURES
        try:
            await asyncio.to_thread(check_folder, folder.parent, ctx)
            await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
        except (PlaceRefused, OSError):
            folder = None  # asked as usual
        if folder is not None:
            log.info("pictures for a presentation: saved in Voxling's folder, without asking where")
            return {**args, saver.key: str(folder)}, None
    exts = saver.exts
    default_ext = ""
    if exts:
        chosen = str(args.get(saver.format_key) or "").strip().lower().lstrip(".") if saver.format_key else ""
        default_ext = chosen if chosen in exts else exts[0]
    import asyncio

    try:
        target = await asyncio.to_thread(
            resolve, ctx, args.get(saver.key), settings=settings, kind=saver.kind, exts=exts,
            default_ext=default_ext, folder_only=saver.folder_only, replace_ok=saver.replace_ok, mode=mode)
    except NeedPlace as exc:
        return args, asking_result(exc.question, name, again=exc.again)
    except PlaceRefused as exc:
        return args, {"ok": False, "summary": f"Refused, not done: {exc.message}", "error": exc.message,
                      "data": {"refused_place": True}}
    folder = target if (saver.folder_only and not target.suffix) else target.parent
    if not saver.makes_folder and not await asyncio.to_thread(folder.is_dir):
        if mode in ("dry-run", "guide"):
            return args, None  # Practice creates nothing: it describes the call as the model wrote it
        try:
            await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
        except OSError:
            pass  # the skill reports a folder it cannot use
    out = dict(args)
    out[saver.key] = str(target)
    given = _given(ctx, args.get(saver.key), target, folder)
    job.given.pop(_key(target), None)
    if given is not None:
        job.given[_key(target)] = str(given)
        log.info("the file goes somewhere else than the call said")
    return out, None


def _given(ctx: Any, raw: Any, target: Path, folder: Path) -> Path | None:
    """The path the call gave, when the file goes somewhere else: another folder, or another name (" (2)")."""
    text = str(raw or "").strip().strip("\"'")
    if not text:
        return None
    parent, name = ntpath.split(text)
    if target == folder:  # the skill names the files: only the folder counts
        parent, name = (parent, "") if PureWindowsPath(name).suffix else (text, "")
    try:
        asked = Path(ctx.resolve_path(parent)) if parent else folder
    except (ValueError, OSError):
        return None
    if name and name.casefold() not in (target.name.casefold(), target.stem.casefold()):
        return asked / name
    return (asked / target.name if name else asked) if _key(asked) != _key(folder) else None


def note_result(name: str, args: Any, out: dict) -> None:
    """After a call: remember the files it read or opened ("the same folder as the Excel file")."""
    job = JOB.get()
    if job is None or not isinstance(args, dict) or not out.get("ok"):
        return
    if name in SAVERS:
        return
    data = out.get("data") if isinstance(out.get("data"), dict) else {}
    for value in (data.get("path"), args.get("path")):
        if isinstance(value, str) and PureWindowsPath(value).is_absolute() and PureWindowsPath(value).suffix:
            job.note_source(value)
            break


def saved_where(name: str, out: dict) -> str:
    """The file or folder a saving call wrote, for the reply ("" when it wrote none)."""
    if name not in SAVERS or not out.get("ok") or current_job() is None:
        return ""
    data = out.get("data") if isinstance(out.get("data"), dict) else {}
    paths = data.get("paths")
    if isinstance(paths, list) and paths and isinstance(paths[0], str):
        return paths[0] if len(paths) == 1 else str(Path(paths[0]).parent)
    value = data.get("path")
    return value if isinstance(value, str) else ""


def asked_instead(args: Any, where: str) -> str:
    """The path the call gave for the file now at ``where``, when it is another one ("" when it went where it said)."""
    job = current_job()
    if job is None or not where or not isinstance(args, dict):
        return ""
    return job.given.pop(_key(str(args.get("path") or "")), "") if args.get("path") else ""


# =========================================================================== the place in the closing sentence


def _folder_of(path: str) -> PureWindowsPath:
    p = PureWindowsPath(path)
    return p.parent if re.search(r"\.[a-z][a-z0-9]{1,4}$", p.name, re.IGNORECASE) else p


def _shown(folder: PureWindowsPath, home: Any = None) -> str:
    """``folder`` as people say it: "Documents\\Work", without the path to their own profile."""
    root = PureWindowsPath(str(home or os.environ.get("USERPROFILE") or Path.home()))
    try:
        return str(folder.relative_to(root)) if folder != root else str(folder)
    except ValueError:
        return str(folder)


def _spellings(folder: PureWindowsPath) -> list[str]:
    """Patterns for ``folder`` in a sentence: the whole path, then its last parts, down to its own name."""
    parts = [p.strip("\\/") for p in folder.parts]
    return [r"\s*[\\/>]\s*".join(re.escape(p) for p in parts[i:]) for i in range(len(parts)) if all(parts[i:])]


def note_place(elsewhere: list[tuple[str, str]], out: Any) -> None:
    """Keep where a call's file went when that is not where the call said (``data.asked_path``), for ``true_place``."""
    data = out.get("data") if isinstance(out, dict) and out.get("ok") else None
    if not isinstance(data, dict) or not isinstance(data.get("saved_to"), str):
        return
    where, asked = data["saved_to"], str(data.get("asked_path") or "")
    elsewhere[:] = [(a, w) for a, w in elsewhere if _key(a) != _key(where)]  # saved there after all
    if asked and (asked, where) not in elsewhere:
        elsewhere.append((asked, where))


def true_place(text: str, elsewhere: list[tuple[str, str]], home: Any = None) -> str:
    """The closing sentence with the places the files are really in. A model may write it together with the call that
    saves, before it knows the result: 27 Dec 2026, "saved in Documents\\Voxling demo" for a deck in Documents. A folder
    written out is put right, and a sentence that speaks of the wrong place or name gets the true one after it."""
    out = str(text or "")
    notes: list[tuple[str, dict[str, str]]] = []
    for asked, where in elsewhere:
        wrong, right = _folder_of(asked), _folder_of(where)
        if _key(str(wrong)) != _key(str(right)):
            bad, good = _spellings(wrong), _spellings(right)
            ways = sorted([(p, False) for p in bad] + [(p, True) for p in good if p not in bad], key=lambda x: -len(x[0]))
            rx = re.compile(r"(?<!\w)(?:" + "|".join(f"({p})" for p, _good in ways) + r")(?!\w)", re.IGNORECASE)
            hits = [ways[m.lastindex - 1][1] for m in rx.finditer(out)]
            if False not in hits:
                continue
            if True not in hits:
                out = rx.sub(lambda m: _shown(right, home) if re.search(r"[\\/>]", m.group(0)) else m.group(0), out)
            note = (IN_FOLDER, {"folder": _shown(right, home), "asked": _shown(wrong, home)})
        else:
            old, new = PureWindowsPath(asked).stem, PureWindowsPath(where)
            if new.stem.casefold() in out.casefold() or not re.search(
                    r"(?<!\w)" + re.escape(old) + r"(?!\w)", out, re.IGNORECASE):
                continue
            note = (AS_FILE, {"file": new.name, "folder": _shown(right, home)})
        if note not in notes:
            notes.append(note)
    if not notes:
        return text
    return join(*([out] if out.strip() else []), *(fmt(template, **values) for template, values in notes))


IN_FOLDER = N_("It was saved in {folder}, not in {asked}.")  # tr: after what Voxling did; {folder} and {asked} are folders, such as Documents\Work
AS_FILE = N_("It was saved as {file} in {folder}.")  # tr: after what Voxling did; {file} is a file name, {folder} a folder
