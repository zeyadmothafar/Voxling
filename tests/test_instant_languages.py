"""Instant commands in Arabic, Spanish, French and Dutch, and matching every language at once.

English has its own table in ``test_instant.py``; this file checks the other languages the same
way: phrases with the lines they must give, and requests that must still go to the model. Nothing
here touches the real volume, windows or files: the matcher only returns command lines, and the
loop test runs them against the fakes of ``test_brain_loop``.
"""
from __future__ import annotations

import pytest

from voxling.core.commands import parse_line
from voxling.core.instant import (
    LANGUAGES, LINE_REPEATS, InstantState, _LINE_TEXT, describe_instant, match_instant, normalise,
)
from voxling.core.instant_phrases import MAXIMIZE, MINIMIZE, RESTORE
from voxling.core.safety import SafetyGate

from .test_brain_loop import make, run

VOL_UP = ["press volumeup"] * LINE_REPEATS["press volumeup"]
VOL_DOWN = ["press volumedown"] * LINE_REPEATS["press volumedown"]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# --------------------------------------------------------------------------- every table


@pytest.mark.parametrize("code", sorted(LANGUAGES))
def test_every_phrase_of_every_language_matches_its_own_command(code):
    """Alone and with every other language at once: no phrase means two things anywhere."""
    for line, phrases in LANGUAGES[code].commands.items():
        parse_line(line)
        want = [line] * LINE_REPEATS.get(line, 1)
        for phrase in phrases:
            assert match_instant(phrase, language=code) == want, (code, phrase)
            assert match_instant(phrase) == want, (code, phrase, "with every language")


def test_every_language_knows_every_command():
    lines = set(LANGUAGES["en"].commands)
    for code, lang in LANGUAGES.items():
        assert set(lang.commands) == lines, code


def test_every_command_has_translatable_step_text():
    for line in LANGUAGES["en"].commands:
        assert line in _LINE_TEXT, line
        assert describe_instant(line) == _LINE_TEXT[line]


# --------------------------------------------------------------------------- Arabic


@pytest.mark.parametrize("said, lines", [
    # open: MSA and dialects, local app names mapped to the names Windows knows
    ("افتح كروم", ['open "chrome"']),
    ("افتح جوجل كروم", ['open "chrome"']),
    ("فتح لي المفكرة", ['open "notepad"']),
    ("افتحلي الحاسبة", ['open "calculator"']),
    ("افتح الآلة الحاسبة", ['open "calculator"']),
    ("شغل الوورد", ['open "word"']),
    ("شغّل لي سبوتيفاي", ['open "spotify"']),
    ("افتح مجلد التنزيلات", ['open "downloads"']),
    ("افتح المستندات", ['open "documents"']),
    ("افتح الإعدادات", ['open "settings"']),
    ("افتح مستكشف الملفات", ['open "file explorer"']),
    ("افتح مدير المهام", ['open "task manager"']),
    ("افتح يوتيوب", ['open "youtube.com"']),
    ("افتح Chrome", ['open "Chrome"']),
    ("افتح visual studio code", ['open "visual studio code"']),
    ("افتح youtube.com", ['open "youtube.com"']),
    ("ممكن تفتح الحاسبة؟", ['open "calculator"']),
    ("لو سمحت افتح كروم", ['open "chrome"']),
    ("عايزك تفتح كروم", ['open "chrome"']),  # Egyptian
    ("ابيك تفتح كروم", ['open "chrome"']),  # Gulf
    ("بدي ياك تفتح كروم", ['open "chrome"']),  # Levantine
    ("افتح كروم من فضلك", ['open "chrome"']),
    # close and lock
    ("سكّر التاب", ["press ctrl+w"]),
    ("سكرلي التاب", ["press ctrl+w"]),
    ("اقفل التاب", ["press ctrl+w"]),
    ("أغلق علامة التبويب", ["press ctrl+w"]),
    ("سكر النافذة", ["press alt+f4"]),
    ("اقفل الشباك", ["press alt+f4"]),
    ("قفل الشاشة", ["press win+l"]),
    # tabs and windows
    ("التاب الجاي", ["press ctrl+tab"]),
    ("روح للتاب اللي بعده", ["press ctrl+tab"]),
    ("التبويب السابق", ["press ctrl+shift+tab"]),
    ("افتح تاب جديد", ["press ctrl+t"]),
    ("رجع التاب اللي سكرته", ["press ctrl+shift+t"]),
    ("نافذة جديدة", ["press ctrl+n"]),
    ("صغر النافذة", [MINIMIZE]),
    ("تكبير", [MAXIMIZE]),
    ("رجع النافذة لحجمها", [RESTORE]),
    ("وريني سطح المكتب", ["press win+d"]),
    ("بدل النافذة", ["press alt+tab"]),
    ("افتح قائمة ابدأ", ["press win"]),
    # volume
    ("ارفع الصوت", VOL_UP),
    ("علّي الصوت", VOL_UP),
    ("على الصوت", VOL_UP),
    ("زوّد الصوت", VOL_UP),
    ("وطّي الصوت", VOL_DOWN),
    ("اخفض الصوت", VOL_DOWN),
    ("نزل الصوت", VOL_DOWN),
    ("اكتم الصوت", ["press mute"]),
    ("كتم الصوت", ["press mute"]),
    ("اقفل الصوت", ["press mute"]),
    # screenshot
    ("خذ لقطة شاشة", ["press win+printscreen"]),
    ("خد سكرين شوت", ["press win+printscreen"]),
    ("صوّر الشاشة", ["press win+printscreen"]),
    ("التقط لقطة شاشة", ["press win+printscreen"]),
    # editing
    ("انسخ", ["press ctrl+c"]),
    ("انسخه", ["press ctrl+c"]),
    ("انسخ ده", ["press ctrl+c"]),
    ("الصق", ["press ctrl+v"]),
    ("الصق هنا", ["press ctrl+v"]),
    ("قص", ["press ctrl+x"]),
    ("تراجع", ["press ctrl+z"]),
    ("حدد الكل", ["press ctrl+a"]),
    ("احفظ", ["press ctrl+s"]),
    ("احفظ الملف", ["press ctrl+s"]),
    ("ابحث في الصفحة", ["press ctrl+f"]),
    ("حدث الصفحة", ["press f5"]),
    ("ارجع", ["press alt+left"]),
    ("روح لقدام", ["press alt+right"]),
    ("كبر الصفحة", ["press ctrl+plus"]),
    ("صغر الخط", ["press ctrl+-"]),
    # pointer
    ("اضغط", ["click"]),
    ("دوس هنا", ["click"]),
    ("دبل كليك", ["double"]),
    ("انقر مرتين", ["double"]),
    ("كليك يمين", ["click right"]),
    ("انقر بالزر الأيمن", ["click right"]),
    # scroll
    ("انزل", ["scroll 0 3"]),
    ("انزل شوية", ["scroll 0 1"]),
    ("انزل لتحت", ["scroll 0 3"]),
    ("انزل ٥", ["scroll 0 5"]),
    ("انزل خمس مرات", ["scroll 0 5"]),
    ("انزل كتير", ["scroll 0 10"]),
    ("اطلع لفوق", ["scroll 0 -3"]),
    ("اطلع لفوق شوي", ["scroll 0 -1"]),
    ("مرر للأسفل", ["scroll 0 3"]),
    ("مرر لليمين", ["scroll 3 0"]),
    ("سكرول تحت ٣", ["scroll 0 3"]),
    ("اطلع لأول الصفحة", ["press ctrl+home"]),
    ("انزل لآخر الصفحة", ["press ctrl+end"]),
    ("صفحة لتحت", ["press pagedown"]),
    # keys
    ("اضغط انتر", ["press enter"]),
    ("اضغط على إنتر", ["press enter"]),
    ("اضغط كنترول s", ["press ctrl+s"]),
    ("اضغط كنترول زائد شيفت زائد t", ["press ctrl+shift+t"]),
    ("دوس مسافة", ["press space"]),
    ("اضغط سهم لتحت", ["press down"]),
    ("اضغط على مفتاح الكتم", ["press mute"]),
    ("اضغط ctrl+c", ["press ctrl+c"]),
    # type: the text is kept exactly as written
    ("اكتب مرحبا", ['type "مرحبا"']),
    ("اكتبلي صباح الخير", ['type "صباح الخير"']),
    ("اكتب مَرْحَبًا", ['type "مَرْحَبًا"']),
    ("اكتب انا جاي بعد ٥ دقايق", ['type "انا جاي بعد ٥ دقايق"']),
    ('اكتب "رسالة لأحمد"', ['type "رسالة لأحمد"']),
    ("اكتب «السلام عليكم»", ['type "السلام عليكم"']),
])
def test_arabic(said, lines):
    assert match_instant(said) == lines
    for line in lines:
        parse_line(line)


@pytest.mark.parametrize("said", [
    "افتح الملف ولخصه", "افتح كروم وروح ليوتيوب", "افتح الملف", "افتح الرابط", "افتح أول نتيجة", "افتح الايميل",
    "افتح برنامج", "افتح المجلد اللي فيه الصور", "افتح ملف التقرير الشهري", "شغل الموسيقى", "شغل أغنية",
    "اكتب رسالة لأحمد", "اكتب مرحبا واضغط انتر", "اكتب مرحبا في خانة البحث", "اكتب مرحبا وبعدين ابعتها",
    "اكتب السلام عليكم", "اكتب ردا على الإيميل", "اكتب اسمي",
    "سكر التاب وافتح جديد", "انسخ النص والصقه في الوورد", "صور الشاشة وابعتها لأحمد", "ارفع الصوت وافتح يوتيوب",
    "انزل لحد ما تشوف التعليقات", "انزل لفوق", "اطلع", "نزل كروم", "حدث الويندوز",
    "اكتب لي", "افتح لي", "كتم", "اكتم", "اضغط كتم", "اضغط زر الإرسال", "اضغط هوم", "اضغط ٣ مرات",
    "قفلها", "اقفل هذا", "اقفل الجهاز", "اقفل الكمبيوتر", "سكر الكل", "كمان", "شوية كمان",
])
def test_arabic_requests_that_go_to_the_model(said):
    assert match_instant(said) is None


# --------------------------------------------------------------------------- Spanish


@pytest.mark.parametrize("said, lines", [
    ("abre el bloc de notas", ['open "notepad"']),
    ("abre la calculadora", ['open "calculator"']),
    ("abre la carpeta de descargas", ['open "downloads"']),
    ("abre mis documentos", ['open "documents"']),
    ("abre Spotify", ['open "Spotify"']),
    ("abrir chrome", ['open "chrome"']),
    ("¿puedes abrir el explorador de archivos?", ['open "file explorer"']),
    ("cierra la pestaña", ["press ctrl+w"]),
    ("cerrar pestaña", ["press ctrl+w"]),
    ("siguiente pestaña", ["press ctrl+tab"]),
    ("ve a la pestaña anterior", ["press ctrl+shift+tab"]),
    ("abre una pestaña nueva", ["press ctrl+t"]),
    ("cierra la ventana", ["press alt+f4"]),
    ("minimiza la ventana", [MINIMIZE]),
    ("muestra el escritorio", ["press win+d"]),
    ("sube el volumen", VOL_UP),
    ("baja el volumen", VOL_DOWN),
    ("silencia el sonido", ["press mute"]),
    ("haz una captura de pantalla", ["press win+printscreen"]),
    ("bloquea la pantalla", ["press win+l"]),
    ("copia", ["press ctrl+c"]),
    ("cópialo", ["press ctrl+c"]),
    ("pega aquí", ["press ctrl+v"]),
    ("deshacer", ["press ctrl+z"]),
    ("selecciona todo", ["press ctrl+a"]),
    ("guarda el archivo", ["press ctrl+s"]),
    ("recarga la página", ["press f5"]),
    ("vuelve atrás", ["press alt+left"]),
    ("haz clic", ["click"]),
    ("doble clic", ["double"]),
    ("clic derecho", ["click right"]),
    ("desplázate hacia abajo", ["scroll 0 3"]),
    ("desplazate hacia abajo 5 veces", ["scroll 0 5"]),
    ("desplázate a la derecha", ["scroll 3 0"]),
    ("baja un poco", ["scroll 0 1"]),
    ("sube mucho", ["scroll 0 -10"]),
    ("ve arriba del todo", ["press ctrl+home"]),
    ("pulsa intro", ["press enter"]),
    ("presiona la tecla escape", ["press escape"]),
    ("pulsa control más c", ["press ctrl+c"]),
    ("pulsa flecha abajo", ["press down"]),
    ("escribe hola", ['type "hola"']),
    ("escribe ¿qué tal?", ['type "¿qué tal?"']),
    ("por favor, abre la calculadora", ['open "calculator"']),
    ("cierra la pestaña, gracias", ["press ctrl+w"]),
])
def test_spanish(said, lines):
    assert match_instant(said) == lines


@pytest.mark.parametrize("said", [
    "abre el archivo y resúmelo", "abre el archivo", "abre el enlace", "abre el primer resultado", "abre un archivo",
    "abre chrome y ve a youtube", "escribe un correo a Juan", "escribe hola y pulsa intro",
    "escribe hola en el buscador", "escribe algo gracioso", "cierra todas las pestañas", "pulsa el botón enviar",
    "pulsa inicio", "bloquea esto", "baja", "sube la foto", "baja el archivo", "copia esto en un documento nuevo",
    "guarda como informe.pdf", "busca vuelos baratos", "desplázate hacia abajo hasta los comentarios",
    "silencio", "otra vez",
])
def test_spanish_requests_that_go_to_the_model(said):
    assert match_instant(said) is None


# --------------------------------------------------------------------------- French


@pytest.mark.parametrize("said, lines", [
    ("ouvre le bloc-notes", ['open "notepad"']),
    ("ouvre la calculatrice", ['open "calculator"']),
    ("ouvre l'explorateur de fichiers", ['open "file explorer"']),
    ("ouvre le dossier des téléchargements", ['open "downloads"']),
    ("ouvre Spotify", ['open "Spotify"']),
    ("ouvre l'appli Spotify", ['open "Spotify"']),
    ("lance chrome", ['open "chrome"']),
    ("peux-tu ouvrir les paramètres ?", ['open "settings"']),
    ("ferme l'onglet", ["press ctrl+w"]),
    ("Ferme l’onglet", ["press ctrl+w"]),
    ("fermer l'onglet", ["press ctrl+w"]),
    ("onglet suivant", ["press ctrl+tab"]),
    ("nouvel onglet", ["press ctrl+t"]),
    ("rouvre l'onglet fermé", ["press ctrl+shift+t"]),
    ("ferme la fenêtre", ["press alt+f4"]),
    ("réduis la fenêtre", [MINIMIZE]),
    ("affiche le bureau", ["press win+d"]),
    ("monte le son", VOL_UP),
    ("baisse le volume", VOL_DOWN),
    ("coupe le son", ["press mute"]),
    ("fais une capture d'écran", ["press win+printscreen"]),
    ("verrouille l'écran", ["press win+l"]),
    ("copie", ["press ctrl+c"]),
    ("colle ici", ["press ctrl+v"]),
    ("coupe", ["press ctrl+x"]),
    ("défais", ["press ctrl+z"]),
    ("sélectionne tout", ["press ctrl+a"]),
    ("enregistre le fichier", ["press ctrl+s"]),
    ("actualise la page", ["press f5"]),
    ("reviens en arrière", ["press alt+left"]),
    ("clique", ["click"]),
    ("double-clique", ["double"]),
    ("clic droit", ["click right"]),
    ("défile vers le bas", ["scroll 0 3"]),
    ("fais défiler vers le haut", ["scroll 0 -3"]),
    ("défile vers le bas de 5 crans", ["scroll 0 5"]),
    ("descends un peu", ["scroll 0 1"]),
    ("va tout en haut", ["press ctrl+home"]),
    ("appuie sur entrée", ["press enter"]),
    ("appuie sur la touche échap", ["press escape"]),
    ("appuie sur contrôle plus s", ["press ctrl+s"]),
    ("tape bonjour", ['type "bonjour"']),
    ("écris je suis en retard", ['type "je suis en retard"']),
    ("tape « bonjour »", ['type "bonjour"']),
    ("ferme l'onglet s'il te plaît", ["press ctrl+w"]),
])
def test_french(said, lines):
    assert match_instant(said) == lines


@pytest.mark.parametrize("said", [
    "ouvre le fichier et résume-le", "ouvre le fichier", "ouvre le lien", "ouvre le premier résultat",
    "ouvre chrome puis va sur youtube", "tape une réponse à Marie", "tape bonjour et appuie sur entrée",
    "tape bonjour dans la barre de recherche", "ferme tous les onglets", "appuie sur le bouton envoyer",
    "appuie sur début", "verrouille ça", "annule", "descends", "copie ça dans un nouveau document",
    "défile vers le bas jusqu'aux commentaires", "monte le son et ouvre YouTube", "enregistre sous rapport.pdf",
    "encore",
])
def test_french_requests_that_go_to_the_model(said):
    assert match_instant(said) is None


# --------------------------------------------------------------------------- Dutch


@pytest.mark.parametrize("said, lines", [
    ("open kladblok", ['open "notepad"']),
    ("open de rekenmachine", ['open "calculator"']),
    ("open de map downloads", ['open "downloads"']),
    ("open de downloads map", ['open "downloads"']),
    ("open Spotify", ['open "Spotify"']),
    ("kladblok openen", ['open "notepad"']),
    ("kun je even de instellingen openen?", ['open "settings"']),
    ("sluit het tabblad", ["press ctrl+w"]),
    ("tabblad sluiten", ["press ctrl+w"]),
    ("volgend tabblad", ["press ctrl+tab"]),
    ("open een nieuw tabblad", ["press ctrl+t"]),
    ("sluit het venster", ["press alt+f4"]),
    ("minimaliseer het venster", [MINIMIZE]),
    ("toon het bureaublad", ["press win+d"]),
    ("zet het geluid harder", VOL_UP),
    ("zachter", VOL_DOWN),
    ("demp het geluid", ["press mute"]),
    ("maak een screenshot", ["press win+printscreen"]),
    ("vergrendel het scherm", ["press win+l"]),
    ("kopieer", ["press ctrl+c"]),
    ("plak het hier", ["press ctrl+v"]),
    ("ongedaan maken", ["press ctrl+z"]),
    ("selecteer alles", ["press ctrl+a"]),
    ("opslaan", ["press ctrl+s"]),
    ("vernieuw de pagina", ["press f5"]),
    ("ga terug", ["press alt+left"]),
    ("klik", ["click"]),
    ("dubbelklik", ["double"]),
    ("rechtsklik", ["click right"]),
    ("scroll omlaag", ["scroll 0 3"]),
    ("scroll naar beneden", ["scroll 0 3"]),
    ("scroll omhoog 4", ["scroll 0 -4"]),
    ("scroll een beetje omlaag", ["scroll 0 1"]),
    ("scroll helemaal naar boven", ["press ctrl+home"]),
    ("druk op enter", ["press enter"]),
    ("druk op de toets escape", ["press escape"]),
    ("druk op control plus s", ["press ctrl+s"]),
    ("typ hallo", ['type "hallo"']),
    ("sluit het tabblad alsjeblieft", ["press ctrl+w"]),
])
def test_dutch(said, lines):
    assert match_instant(said) == lines


@pytest.mark.parametrize("said", [
    "open het bestand en vat het samen", "open het bestand", "open de link", "open het eerste resultaat",
    "open de map", "open chrome en ga naar youtube", "typ een antwoord aan Anna", "typ hallo en druk op enter",
    "typ hallo in het zoekvak", "typ je naam", "sluit alle tabbladen", "druk op de verzendknop", "druk op home",
    "vergrendel het", "vergrendel dit", "kopieer dit naar een nieuw document", "scroll omlaag tot de reacties",
    "zet het geluid harder en open youtube", "nog een keer",
])
def test_dutch_requests_that_go_to_the_model(said):
    assert match_instant(said) is None


# --------------------------------------------------------------------------- normalising


@pytest.mark.parametrize("said, lines", [
    ("اِفْتَحْ كُرُوم", ['open "chrome"']),  # diacritics
    ("افـــتح كروم", ['open "chrome"']),  # tatweel
    ("إفتح كروم", ['open "chrome"']),  # alef with hamza
    ("لقطه شاشه", ["press win+printscreen"]),  # haa for taa marbuta
    ("اعلي الصفحه", ["press ctrl+home"]),  # yaa for alef maqsura
    ("أعلى الصفحة", ["press ctrl+home"]),
    ("‏سكر التاب‏", ["press ctrl+w"]),  # right-to-left marks
    ("سكر التاب؟", ["press ctrl+w"]),  # Arabic question mark
    ("فايك، سكر التاب", ["press ctrl+w"]),  # Arabic comma
    ("انزل ١٠", ["scroll 0 10"]),  # Arabic-Indic digits
    ("انزل ۱۲", ["scroll 0 12"]),  # Eastern Arabic-Indic digits
    ("ﺍﻓﺘﺢ ﻛﺮﻭﻡ", ['open "chrome"']),  # presentation forms
    ("CIERRA LA PESTAÑA", ["press ctrl+w"]),
    ("cierra la pestana", ["press ctrl+w"]),  # no accents
    ("ferme l'onglet.", ["press ctrl+w"]),
    ("selectionne tout", ["press ctrl+a"]),
    ("kopiëren", ["press ctrl+c"]),
])
def test_normalising(said, lines):
    assert match_instant(said) == lines


def test_normalise():
    assert normalise("  أَهْلًا   بِكُمْ ") == "اهلا بكم"
    assert normalise("مدرسة مستشفى") == "مدرسه مستشفي"
    assert normalise("٠١٢٣٤٥٦٧٨٩ ۰۱۲") == "0123456789 012"
    assert normalise("Ça Déjà Pestaña") == "ca deja pestana"
    assert normalise("ـــمرحبـــا") == "مرحبا"


# --------------------------------------------------------------------------- mixing languages


@pytest.mark.parametrize("said, lines", [
    ("por favor, next tab", ["press ctrl+tab"]),
    ("please افتح كروم", ['open "chrome"']),
    ("Voxling، افتح كروم", ['open "chrome"']),
    ("افتح notepad", ['open "notepad"']),
    ("s'il te plaît, scroll down", ["scroll 0 3"]),
    ("next tab لو سمحت", ["press ctrl+tab"]),
])
def test_mixed_languages(said, lines):
    assert match_instant(said) == lines


@pytest.mark.parametrize("said", [
    "start the timer",  # "start" is not an open verb in any language
    "tape the show",  # French "tape" (type) + English text that reads like a task
    "open de map",  # Dutch: "open the folder": which one is on screen
    "open het bestand",  # English alone would open a file named "het bestand"
    "keep it open",
])
def test_one_language_never_misfires_for_another(said):
    assert match_instant(said) is None


def test_a_language_can_be_asked_for_alone():
    assert match_instant("سكر التاب", language="ar") == ["press ctrl+w"]
    assert match_instant("سكر التاب", language="en") is None
    assert match_instant("cierra la pestaña", language="fr") is None


def test_again_and_a_little_more_in_every_language():
    clock = Clock()
    state = InstantState(clock=clock)
    assert match_instant("انزل ٤", state) == ["scroll 0 4"]
    assert match_instant("كمان", state) == ["scroll 0 4"]
    assert match_instant("مرة تانية", state) == ["scroll 0 4"]
    assert match_instant("كمان شوي", state) == ["scroll 0 2"]
    assert match_instant("otra vez", state) == ["scroll 0 2"]
    assert match_instant("un poco más", state) == ["scroll 0 1"]
    assert match_instant("encore", state) == ["scroll 0 1"]
    assert match_instant("nog een keer", state) == ["scroll 0 1"]
    clock.now += 60
    assert match_instant("كمان", state) is None


def test_every_language_match_is_a_valid_command_that_the_gate_sees():
    gate = SafetyGate()
    said = ["افتح كروم", "سكر التاب", "ارفع الصوت", "اكتم الصوت", "خذ لقطة شاشة", "انزل", "اكتب مرحبا",
            "cierra la pestaña", "sube el volumen", "ferme l'onglet", "coupe le son", "sluit het tabblad",
            "zet het geluid harder", "volume up", "mute the sound"]
    for phrase in said:
        lines = match_instant(phrase)
        assert lines, phrase
        for line in lines:
            cmd = parse_line(line)
            assert gate.check(cmd, mode="drive").decision == "allow", line
            assert gate.check(cmd, mode="guide").decision == "deny", line


# --------------------------------------------------------------------------- what the user sees


def test_step_text_is_marked_for_translation():
    assert describe_instant("press ctrl+w") == "Close the tab"
    assert describe_instant("press volumeup") == "Turn the volume up"
    assert describe_instant("scroll 0 3") == "Scroll down"
    assert describe_instant("scroll 0 -3") == "Scroll up"
    assert describe_instant("scroll -2 0") == "Scroll left"
    assert describe_instant('type "مرحبا"') == 'Type "مرحبا"'
    assert getattr(describe_instant('type "مرحبا"'), "template", None) == 'Type "{text}"'
    assert getattr(describe_instant('open "chrome"'), "template", None) == 'Open "{name}"'
    assert getattr(describe_instant("press ctrl+shift+s"), "template", None) == "Press {keys}"
    assert describe_instant('do files.echo {"text": "x"}') is None
    assert describe_instant("not a command") is None


def test_volume_runs_as_one_step_with_five_presses():
    brain, cap, shell, els, inp, ev, planner, _ = make([['done "unused"']])
    out = run(brain.run("ارفع الصوت", "background", lines=match_instant("ارفع الصوت")))
    assert out.state == "done" and planner.calls == 0
    steps = ev.tasks[-1]["steps"]
    assert [s["text"] for s in steps] == ["Turn the volume up"]
    assert out.summary == "Turn the volume up"
    downs = [e for e in inp.events if e.kind == "key_down"]
    assert len(downs) == LINE_REPEATS["press volumeup"]


def test_an_instant_step_names_the_action_not_the_keys():
    brain, cap, shell, els, inp, ev, planner, _ = make([['done "unused"']])
    out = run(brain.run("سكر التاب", "background", lines=match_instant("سكر التاب")))
    assert out.state == "done"
    assert [s["text"] for s in ev.tasks[-1]["steps"]] == ["Close the tab"]


@pytest.mark.parametrize("code, close_tab, opened", [
    ("ar", "إغلاق علامة التبويب", "فتح «chrome»"),
    ("es", "Cerrar la pestaña", "Abrir “chrome”"),
    ("fr", "Fermer l'onglet", "Ouvrir « chrome »"),
    ("nl", "Tabblad sluiten", '"chrome" openen'),
])
def test_step_text_reads_in_the_interface_language(code, close_tab, opened):
    from voxling.ui import i18n

    try:
        i18n.set_language(code)
        assert i18n.tr(describe_instant("press ctrl+w")) == close_tab
        assert i18n.tr(str(describe_instant('open "chrome"'))) == opened  # a plain str, as a signal hands it over
        for text in _LINE_TEXT.values():
            assert i18n.tr(text) != text, (code, text)
    finally:
        i18n.set_language("en")
