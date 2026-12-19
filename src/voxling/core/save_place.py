"""Where Voxling saves the files it makes: one place every saving skill goes through.

The user chooses in Settings > General:

* ``save_folder``: where new files go ("" = ``Documents\\Voxling``);
* ``save_ask``: ask where to save each time (on by default).

A job (one user request: ``DraftTracker.save``) decides its folder once. The first file it saves settles it:

1. the user named a place in the request ("on the desktop", "in D:\\Notes", "the Projects folder on D",
   "same folder as the Excel file"): that place, without asking;
2. the user already answered "where should I save it?" in this job: that answer;
3. ``save_ask`` on (or a private conversation): the call is not run; it returns status ``asking`` with the
   question, the model asks once, and the next call uses the answer;
4. otherwise the folder from the settings.

Every later file of the same job goes to the same folder, so a five-picture deck asks once. A file that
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

from .text import N_, fmt

log = logging.getLogger("voxling.save_place")

# What Voxling asks, by voice and beside the orb, when it does not know where to save.
QUESTION = N_("Where should I save it: your Voxling folder, the desktop, or somewhere else?")  # tr: Voxling asks this before saving a file it made; "your Voxling folder" is the folder chosen in Settings
WHICH_FOLDER = N_("Which folder should I save it in?")  # tr: after the user said "somewhere else" to where to save a file
WHICH_FILE = N_("I could not tell which file you mean. Which folder should I save it in?")  # tr: the user said "the same folder as that file" and Voxling could not find it
SAVE_FOLDER_NAME = "Voxling"  # Documents\Voxling by default
ASKING = "asking"  # the runner's status for a call that waits for the user's answer (nothing was done)


class NeedPlace(Exception):
    """Voxling must ask the user where to save before it saves anything. ``question`` is for the user."""

    def __init__(self, question: str = QUESTION) -> None:
        super().__init__(question)
        self.question = question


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
    Explorer), ``named`` (``value`` = a folder's name, ``drive`` = its drive letter or ""), ``elsewhere``
    ("somewhere else": Voxling still needs the folder).
    """

    kind: str
    value: str = ""
    drive: str = ""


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
    re.compile(r"(?:the |my |a |your )?([\w][\w .&'-]{0,40}?)\s+(?:folder|directory)(?:\s+" + _DRIVE + r")?"),
    # "the folder Projects on D", "folder called Projects", "مجلد المشاريع على القرص D", "la carpeta Proyectos en D"
    re.compile(r"(?:(?:the|a|my|el|la|mi|le|mon|de|het|mijn)\s+)?" + _FOLDER_WORD +
               r"\s+(?:called |named |llamada |llamado |nomme |appele |genaamd |اسمه |باسم |يسمي )?"
               r"[\"']?([\w][\w .&'-]{0,40}?)[\"']?"
               r"(?:\s+" + _DRIVE + r"|(?=$|[.,;!?]|\s+(?:and|then|y|et|en|و)\s))"),
)
_BARE_DRIVE = re.compile(r"(?:^|\s)" + _DRIVE)
_NOT_NAMES = {fold(w) for w in (
    "same", "this", "that", "the", "a", "my", "your", "another", "other", "different", "current", "open", "new",
    "voxling", "voxling's", "vayke", "vayke's", "default", "usual", "a new", "which", "what", "some", "any", "that", "هذا", "نفس", "اخر",
    "ثاني", "فوكسلينغ", "فايك", "otra", "otro", "esta", "este", "misma", "mismo", "autre", "ce", "meme", "andere", "deze",
    "dezelfde", "huidige", "save", "it", "files", "file", "on", "in", "at", "to", "op", "en", "sur", "dans", "a",
    "naar", "في", "علي", "الى", "el", "la", "le", "de", "het",
)}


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
            pattern = (r"(?<!\w)" + _PREP + r"\s+" + _ARTICLE + w + r"(?:\s+" + _FOLDER_WORD + r")?(?!\w)|"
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
    out: list[Place] = []

    def add(p: Place) -> None:
        if p not in out:
            out.append(p)

    original = str(text or "")
    for m in _PATH_RE.finditer(original):
        raw = _PATH_TAIL.sub("", m.group(1)).strip().rstrip(".")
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
    for name in _known_in(t, bare=False):
        add(Place("known", name))
    for rx in _NAMED_RES:
        for m in rx.finditer(t):
            name = _named_value(m.group(1))
            drive = (m.group(2) or "").upper() if m.lastindex and m.lastindex >= 2 else ""
            if not name or fold(name) in _NOT_NAMES or fold(name) in _KNOWN_LOOKUP or _app_of(name) and same:
                continue
            if len(name.split()) > 4 or fold(name.split()[-1]) in _NOT_NAMES:
                continue  # "create a folder ...": "a" is no folder's name
            spelled = re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", original, re.IGNORECASE)
            add(Place("named", spelled.group(0) if spelled else name, drive))
    if _find(t, _HERE_PHRASES) and (answer or re.search(r"(?<!\w)(?:save|put|keep|store|احفظ|حط|ضع|guarda|"
                                                         r"pon|enregistre|mets|range|sla|zet|bewaar)\b.*"
                                                         r"(?<!\w)(?:here|this folder|هنا|هذا المجلد|aqui|"
                                                         r"esta carpeta|ici|ce dossier|hier|deze map)(?!\w)", t)):
        add(Place("here"))
    if _find(t, _DEFAULT_PHRASES if answer else _DEFAULT_IN_REQUEST):
        add(Place("default"))
    if answer:
        for name in _known_in(t, bare=True):
            add(Place("known", name))
        if _find(t, _ELSEWHERE_PHRASES) and not out:
            add(Place("elsewhere"))
        if not out:
            drive = _BARE_DRIVE.search(t)
            if drive and len(t.split()) <= 6:
                add(Place("path", drive.group(1).upper() + ":\\"))
    return out


def answer_of(text: str) -> Place | None:
    """The place one line answering "where should I save it?" names, or None when it names none."""
    if len(fold(text).split()) > 20:
        return None
    places = understand(text, answer=True)
    return places[0] if places else None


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
    _places: list[Place] | None = None

    @property
    def waiting(self) -> bool:
        return self.asked and self.folder is None and self.heard is None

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
        self.heard = place
        return True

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


def asks(settings: Any) -> bool:
    """Ask where to save each time: the setting, and always in a private conversation (nothing is left on
    the PC that the user did not place)."""
    try:
        from . import private

        if private.active():
            return True
    except Exception:  # noqa: BLE001
        pass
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


def _named(name: str, drive: str, ctx: Any) -> Path:
    """The user's folder called ``name`` (on ``drive``): a direct child first, then one level deeper."""
    want = fold(name)
    if drive:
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
        folder = _named(place.value, place.drive, ctx)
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


def _settle_folder(job: SaveJob, ctx: Any, settings: Any, model_folder: Path | None, *, ask: bool) -> Path:
    """The job's folder, deciding it now when it is not settled yet (see the module docstring)."""
    if job.folder is not None:
        return job.folder
    if job.heard is not None:
        place, job.heard = job.heard, None
        try:
            job.folder = folder_for(place, job, ctx, settings)
        except NeedPlace:
            job.asked = True
            raise
        job.asked = False
        return job.folder
    places = job.places()
    resolved: list[Path] = []
    for place in places:
        try:
            folder = folder_for(place, job, ctx, settings)
        except NeedPlace:
            if len(places) == 1 and model_folder is None:
                job.asked = True
                raise
            continue
        if all(_key(folder) != _key(f) for f in resolved):
            resolved.append(folder)
    if len(resolved) == 1:
        job.folder = resolved[0]
        return job.folder
    if places and model_folder is not None:
        # The request names more than one place, or one Voxling can't find: the model's reading of it.
        check_folder(model_folder, ctx)
        job.folder = model_folder
        return job.folder
    if resolved:
        job.folder = resolved[0]
        return job.folder
    if ask:
        job.asked = True
        raise NeedPlace(QUESTION)
    job.folder = default_folder(settings, ctx)
    return job.folder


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


SAVERS: dict[str, Saver] = {
    "files.write": Saver("path", "file", replace_key="overwrite", makes_folder=True),
    "office.excel_save": Saver("path", "document", ("xlsx", "csv", "pdf"), "format", when=lambda a: bool(a.get("path")),
                               replace_ok=True),
    "office.word_save": Saver("path", "document", ("docx", "pdf"), "format", when=lambda a: bool(a.get("path")),
                              replace_ok=True),
    "office.ppt_save": Saver("path", "document", ("pptx", "pdf"), "format", when=lambda a: bool(a.get("path")),
                             replace_ok=True),
    "images.generate": Saver("path", "picture", ("png",), folder_only=True),
    "draw.picture": Saver("path", "picture", ("png",), folder_only=True),
    "clipboard.screenshot": Saver("path", "picture", ("png",), folder_only=True, makes_folder=True,
                                  when=lambda a: a.get("save", True) is not False),
}

def asking_result(question: str, name: str = "") -> dict[str, Any]:
    """The call's result while Voxling waits for "where should I save it?" (nothing was done)."""
    again = f"call {name} again with the same arguments" if name else "do the same call again"
    return {
        "ok": False,
        "summary": ("Not saved yet: Voxling needs to know where. Ask the user now, in their language, in one short "
                    f'question: "{question}" Then wait for the answer and {again}; Voxling puts the file where '
                    "they say. Ask only once for this request: every other file of it goes to the same place."),
        "error": question,
        "data": {"needs_place": True, "question": question},
    }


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
        return args, asking_result(exc.question, name)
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
    return out, None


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

