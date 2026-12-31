"""How the user's own words say a deck's pictures and words go together.

30 Dec 2026: "a picture on every slide that takes the whole slide, and the text is part of the picture", said in
Arabic, became full-screen pictures with ordinary slide text on top. The words were clear; nothing carried them to
the skill. They are read here (English, Arabic, Spanish, French, Dutch) and put into the calls' arguments
(``settle``), so the layout is what the user said and never a guess afterwards:

* **poster**: the words are in the picture ("text inside the picture", "the text as part of the image").
* **full**: the picture covers the slide behind the slide's text ("takes the whole slide", "full screen", "as the
  background").
* **beside**: the picture next to the text.

"Fills the slide" together with "text in the picture" is a poster. Two layouts that cannot both hold ("inside the
picture" and "beside the text" in one line), or a layout the user rules out ("not inside the picture"), leave the
choice to the model. The newest line that speaks of a layout counts, also one that only rules a layout out; "each picture
should fill its slide" after "the information should be inside the pictures" takes nothing back, so that is a poster still,
and "no, just make the pictures full screen" does. A picture that is there already and is to be read ("the information inside
the picture on my desktop") says nothing about a layout. Words only: no model, no PowerPoint.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable

POSTER, FULL, BESIDE = "poster", "full", "beside"


def fold(text: Any) -> str:
    """Lower case, no accents or Arabic marks, one form of each Arabic letter; words, and a comma where a sentence
    or a clause ends (a layout is never read across one)."""
    text = unicodedata.normalize("NFKD", str(text or "").casefold().replace("\u2019", "'"))
    text = "".join(c for c in text if not unicodedata.combining(c)).replace("\u0640", "")
    text = text.translate(str.maketrans("أإآٱىةؤئ", "اااايهوي"))
    text = re.sub(r"[.,;:!?؟؛،\n]+", " , ", text)
    return " ".join(re.sub(r"[^\w,]+", " ", text).split())


# A picture, and a slide's words, as the five languages (and the English words Arabic speakers borrow) name them.
_PIC = (r"(?:pictures?|images?|photos?|imgs?|pics?|imagen(?:es)?|fotos?|fotografias?|photographies?|afbeelding(?:en)?|"
        r"plaatjes?|plaatje|(?:ال|لل|بال|وال)?صور(?:ه|ته|تها|ها)?|(?:ال)?صوره)")
_TEXT = (r"(?:texts?|words?|wording|writing|titles?|captions?|lettering|textos?|palabras?|titulos?|letras?|textes?|"
         r"mots?|titres?|ecritures?|tekst(?:en)?|woorden|titels?|"
         r"(?:ال|وال)?(?:نص|نصوص|كلام|كتابه|كتابات|تكست|عنوان|عناوين|كلمات|محتوي))")
# What a slide tells, by another name. "The information in this picture" is also what a picture shows, so these need a
# clearer word than "in" (31 Dec 2026: "the information should be inside the pictures themselves" was not understood).
_INFO = (r"(?:informations?|infos?|details?|facts?|contents?|bullets?|points?|informacion(?:es)?|datos|detalles|contenidos?|contenus?|donnees|"
         r"informatie|gegevens|inhoud|(?:ال|وال)?(?:معلومات|معلومه|تفاصيل|بيانات))")
_SLIDE = (r"(?:slides?|screens?|pages?|diapositivas?|pantallas?|laminas?|diapositives?|diapos?|ecrans?|dias?|dia s|"
          r"scherm(?:en)?|(?:ال|بال|لل)?(?:سلايد|سلايدات|شريحه|شرائح|شاشه|صفحه))")
_GAP = r"(?:\s+\w+){0,4}?\s+"  # a few words in between ("should always be", "يكون")
_ART = r"(?:(?:the|each|every|its|their|that|this|a|an|el|la|las|los|cada|su|sus|une?|l|les|le|chaque|sa|ses|de|het|elke|"\
       r"iedere|zijn|hun|كل)\s+)?"

_POSTER = re.compile(
    # the text ... inside / part of ... the picture
    rf"(?<!\w){_TEXT}{_GAP}(?:(?:as\s+)?(?:a\s+)?part of|inside(?: of)?|within|into|in|baked (?:in|into)|embedded (?:in|into)|"
    rf"built (?:in|into)|written (?:in|into|inside)|drawn (?:in|into|inside)|rendered (?:in|into|inside)|burned (?:in|into)|"
    rf"dentro de|en|parte de|como parte de|incrustad\w+ en|integrad\w+ en|incluid\w+ en|escrit\w+ en|"
    rf"dans|a l interieur de|partie de|integre\w* (?:a|dans)|incruste\w* dans|inclus\w* dans|ecrit\w* dans|"
    rf"binnen|onderdeel van|deel van|verwerkt in|ingebakken in|geschreven in|"
    rf"(?:من\s+)?ضمن|داخل|بداخل|جوا|جوه|بقلب|في قلب|في|جزء من|كجزء من|مدمج\w*\s+(?:في|مع|ب|داخل|ضمن)|"
    rf"مكتوب\w*\s+(?:في|داخل|جوا|ضمن)|مرسوم\w*\s+(?:في|داخل|ضمن))\s+{_ART}{_PIC}(?!\w)"
    # the information ... inside / should be in / part of ... the picture
    rf"|(?<!\w){_INFO}{_GAP}(?:(?:should|must|has to|have to|needs? to|ought to|to)\s+(?:be|go|appear|stand)\s+(?:in|into|on)|"
    rf"(?:as\s+)?(?:a\s+)?part of|inside(?: of)?|within|(?:baked|embedded|built|written|drawn|rendered|burned) (?:in|into|inside)|"
    rf"dentro de|parte de|(?:incrustad|integrad|incluid|escrit)\w+ en|(?:este|esten|estar|ir|vaya|vayan) en|"
    rf"a l interieur de|partie de|(?:soit|soient|etre|aller|integre\w*|incruste\w*|inclus\w*|ecrit\w*) dans|"
    rf"binnen|onderdeel van|deel van|(?:moet|moeten|verwerkt|ingebakken|geschreven) in|"
    rf"(?:من\s+)?ضمن|داخل|بداخل|جوا|جوه|بقلب|في قلب|جزء من|كجزء من|مكتوب\w*\s+في)\s+{_ART}{_PIC}(?!\w)"
    # the picture ... holds / with ... the text (inside)
    rf"|(?<!\w){_PIC}{_GAP}(?:(?:that\s+)?(?:carr(?:y|ies)|contains?|holds?|includes?|has|have|with)\s+{_ART}{_TEXT}\s+"
    rf"(?:inside|in (?:it|them)|within|baked in|embedded|built in)|"
    rf"con\s+{_ART}{_TEXT}\s+(?:dentro|incluid\w+|integrad\w+|incrustad\w+)|"
    rf"avec\s+{_ART}{_TEXT}\s+(?:dedans|a l interieur|integre\w*|incruste\w*|inclus\w*)|"
    rf"met\s+{_ART}{_TEXT}\s+(?:erin|erop|ingebakken|verwerkt)|"
    rf"(?:فيها|بداخلها|داخلها|جواها|ضمنها)\s+{_TEXT}|(?:تحتوي|تتضمن|تحمل|تشمل)\s+(?:علي\s+)?{_TEXT})(?!\w)"
    # "put / write / draw the text in(to) the picture", "text-in-image slides", "poster slides"
    rf"|(?<!\w)(?:text|words?) in (?:the )?(?:image|picture)s? (?:slides?|style|layout)"
    rf"|(?<!\w)poster (?:slides?|style|layout|deck|presentation)(?!\w)"
    rf"|(?<!\w)(?:text|words?) and (?:image|picture) (?:as )?one (?:image|picture)(?!\w)")

_WHOLE = (r"(?:all of\s+|toda\s+|todo\s+|toute?\s+|heel\s+|hele\s+|volledige?\s+|كامل\s+|كل\s+)?" + _ART
          + r"(?:whole\s+|entire\s+|full\s+|complete\s+|entera\s+|completa\s+|entiere?\s+|hele\s+|gehele\s+|"
            r"volledige\s+|كامل\s+)?")
_FULL = re.compile(
    # the picture takes / fills / covers the (whole) slide
    rf"(?<!\w){_PIC}{_GAP}(?:take\w*(?: up)?|fill\w*|cover\w*|occup\w+|span\w*|"
    rf"ocup\w+|cubr\w+|llen\w+|abarca\w*|occupe\w*|couvr\w+|rempli\w+|pren\w+|vul\w+|bedek\w+|besla\w+|neem\w*|"
    rf"تاخذ|تاخد|ياخذ|ياخد|تملا|تملي|تغطي|تعبي|مالي\w*)\s+{_WHOLE}{_SLIDE}(?!\w)"
    rf"|(?<!\w){_PIC}{_GAP}{_WHOLE}{_SLIDE}\s+(?:vult|vullen|bedekt|bedekken|beslaat|beslaan|inneemt|innemen)(?!\w)"  # Dutch, verb last
    rf"|(?<!\w)full\s?(?:screen|bleed|slide|frame)(?!\w)|(?<!\w)edge to edge(?!\w)"
    # the picture as the background
    rf"|(?<!\w){_PIC}{_GAP}(?:as|for|como|de|en|comme|als|ك)\s*{_ART}(?:full\s+|whole\s+)?"
    rf"(?:backgrounds?|fondo|arriere plan|fond|achtergrond|خلفيه)(?!\w)"
    rf"|(?<!\w)background {_PIC}(?!\w)|(?<!\w){_PIC} (?:backgrounds?|خلفيه|كخلفيه)(?!\w)"
    rf"|(?<!\w)(?:imagen|foto) de fondo(?!\w)|(?<!\w)image (?:de fond|d arriere plan)(?!\w)|(?<!\w)achtergrond(?:afbeelding|foto)\w*(?!\w)"
    rf"|(?<!\w)خلفيه\s+{_ART}(?:ال|لل)?(?:سلايد|سلايدات|شريحه|شرائح)(?:\s+\w+){{0,2}}?\s+{_PIC}(?!\w)"
    # full screen, in the other languages
    rf"|(?<!\w)pantalla completa(?!\w)|(?<!\w)toda la pantalla(?!\w)|(?<!\w)plein ecran(?!\w)|(?<!\w)pleine page(?!\w)"
    rf"|(?<!\w)tout l ecran(?!\w)|(?<!\w)schermvullend\w*(?!\w)|(?<!\w)volledig scherm(?!\w)|(?<!\w)het hele scherm(?!\w)"
    rf"|(?<!\w)(?:ال)?شاشه\s+(?:ال)?كامل\w*(?!\w)|(?<!\w)(?:كامل|ملء|ملي|بحجم)\s+(?:ال)?شاشه(?!\w)")

_BESIDE = re.compile(
    rf"(?<!\w)(?:{_PIC}{_GAP}(?:beside|next to|alongside|to the (?:left|right|side) of|on the (?:left|right|side) of|"
    rf"junto a(?:l)?|al lado de(?:l)?|a un lado de(?:l)?|a la (?:izquierda|derecha) de(?:l)?|a cote d[ue]|pres d[ue]|"
    rf"a (?:gauche|droite) d[ue]|naast|links van|rechts van|بجانب|بجنب|جنب|جانب|يمين|يسار|علي يمين|علي يسار|حد)\s+{_ART}{_TEXT}"
    rf"|{_TEXT}{_GAP}(?:beside|next to|alongside|junto a|al lado de|a cote de|naast|بجانب|بجنب|جنب|جانب)\s+{_ART}{_PIC})(?!\w)"
    rf"|(?<!\w)side by side(?!\w)|(?<!\w)lado a lado(?!\w)|(?<!\w)cote a cote(?!\w)|(?<!\w)naast elkaar(?!\w)|(?<!\w)جنب بعض(?!\w)")

# Before a match: the user rules that layout out ("not inside the picture", "pictures without text in them"). A
# "no" that only starts a correction ("no, I want the text inside the picture") rules nothing out.
_NOT = re.compile(r"(?<!\w)(?:not|don t|dont|do not|never|rather than|instead of|nunca|en vez de|en lugar de|"
                  r"pas|jamais|au lieu d\w*|niet|nooit|in plaats van|مش|مو|بدل|لا|ليس|ليست|مب|"
                  r"no(?!\s+(?:i|we|please|just|put|make|the|it|that|quiero|je|ik)\b))(?:\s+\w+){0,4}\s*$"
                  r"|(?<!\w)(?:without|sin|sans|geen|zonder|بدون|بلا)(?:\s+\w+){0,1}\s*$")

# Before "the information inside the picture": what the picture shows is to be read, nothing is said about a layout.
_READS = re.compile(r"(?<!\w)(?:use|using|read|reading|extract|from|take|summari[sz]e|based on|explain|check|translate|usa|lee|extrae|resume|segun|lis|"
                    r"utilise|extrais|d apres|gebruik|lees|haal|استخدم|اقرا|لخص|من|استخرج)(?:\s+\w+){0,2}\s*$")

_DECK = re.compile(r"(?<!\w)(?:presentations?|power\s?points?|pptx?|decks?|slides?|slideshows?|presentacion(?:es)?|"
                   r"diapositivas?|diaporamas?|diapositives?|diapos?|presentaties?|dia s|dias|"
                   r"(?:ال|لل|بال)?(?:عرض|عرضا|عروض|بوربوينت|باوربوينت|برزنتيشن|بريزنتيشن|برزنتيشين|سلايد|سلايدات|شرائح|شريحه))(?!\w)")
_PICTURE = re.compile(rf"(?<!\w){_PIC}(?!\w)")


# Between the words and the picture: "the text should not be in the pictures", "el texto no debe ir en las imagenes". Not
# "not beside but inside the picture".
_NOT_IN = re.compile(r"(?<!\w)(?:not|never|cannot|(?:don|won|shouldn|mustn|can|isn|aren|needn|doesn|didn) t|no|nunca|jamas|tampoco|pas|jamais|"
                     r"niet|nooit|geen|ما|مش|مو|مب|لا|ليس|ليست|بدون|مابدي)(?!\w)(?!.*(?<!\w)(?:but|sino|mais|maar|بل|انما)(?!\w))")
# The words are to go there: a wish about the layout, whatever the picture is.
_WISH = re.compile(r"(?<!\w)(?:should|must|has to|have to|needs? to|ought to|to be|to go|to appear|put|place|goes|go|written|baked|embedded|built|drawn|"
                   r"rendered|burned|debe\w*|tiene\w* que|vaya\w*|esten?|estar|ir|pon\w*|incrustad\w+|integrad\w+|incluid\w+|escrit\w+|"
                   r"doi(?:t|vent)|soi(?:t|ent)|etre|aller|mets|mettre|integre\w*|incruste\w*|inclus\w*|ecrit\w*|"
                   r"moet(?:en)?|zet|komen|verwerkt|ingebakken|geschreven|لازم|يكون\w*|تكون\w*|يصير\w*|تصير\w*|حط\w*|مكتوب\w*|مدمج\w*|مرسوم\w*)(?!\w)")
# What a picture shows, and a part of a picture: "bullet points about what is inside the images", "the part of the picture that".
_SHOWN = re.compile(r"(?<!\w)(?:what|whatever|which|the part of|lo que|la parte de|ce qui|ce que|la partie de|wat|het deel van|اللي|الذي|الجزء)(?!\w)")
_ABOUT = re.compile(r"(?<!\w)(?:about|from|on|sobre|acerca de|desde|sur|a propos de|over|uit|عن|حول|من)(?:\s+(?:all|the|las?|los|el|les?|la|toute?s?|de|het|alle|كل))*\s*$")
_ABOUT_IN = re.compile(r"(?<!\w)(?:about|from|sobre|acerca|desde|sur|over|uit|عن|حول)(?!\w)")
# A picture that is there already: "... on my desktop", "... I sent you".
_THERE = re.compile(r"^\s+(?:(?:that|which|que|qui|die|dat|اللي|التي|اللى)(?!\w)|(?:i|we|he|she|they|you) (?:\w+ )?(?:sent|gave|have|has|took|made|shared|uploaded|attached|"
                    r"showed|see|opened|saved)(?!\w)|(?:on|in|from|at) (?:my|the|our|this) (?!slides?|screens?|decks?|presentations?|pages?)\w+|attached|here(?!\w)|"
                    r"(?:en|de|del) (?:mi|el|la)? ?(?:escritorio|carpeta|telefono)|(?:sur|de|dans) (?:mon|le|ma) (?:bureau|dossier|telephone)|"
                    r"(?:op|in|uit|van) (?:mijn|het|de) (?:bureaublad|map|telefoon)|je t ai|"
                    r"(?:يلي|الموجود\w*|علي (?:سطح|ال?شاشه|الكمبيوتر|الجهاز)|بعت\w*|ارسلت\w*)(?!\w))")
_POINTED = re.compile(rf"(?<!\w)(?:this|that|these|those|est[ae]s?|cette|cet|ce|ces|deze|dit|die|هاي|هاد|هذه|هذي|هال)\s+{_PIC}$")
_ONE_PIC = re.compile(r"(?:picture|image|photo|img|pic|imagen|foto|fotografia|photographie|afbeelding|plaatje|(?:ال|لل|بال|وال)?صور(?:ه|ته))$")
_EACH = re.compile(r"(?<!\w)(?:each|every|its|cada|su|sus|chaque|sa|ses|elke|iedere|zijn|hun|كل)\s+\w+$")
_BARE = re.compile(rf"(?<!\w)(?:in|into|on|en|dans)\s+{_PIC}$")  # "the facts should be in pictures": shown as pictures
_ALSO_SHOWN = re.compile(r"^\s+(?:and|or|y|o|et|ou|en|of|و)\s*(?:the |las |los |les |de |ال)?(?:charts?|graphs?|tables?|diagrams?|graficos?|tablas?|graphiques?|tableaux|"
                         r"grafieken|tabellen|رسوم\w*|جداول)(?!\w)")
# The user takes back what they said before: "no, just make the pictures full screen". Not "and each picture should fill its slide".
_TAKES_BACK = re.compile(r"^(?:, )*(?:oh |ok |okay |wait |hmm )*(?:no|nope|nah|actually|instead|rather|forget|never mind|scratch|just|only|on second thought|i changed my mind|"
                         r"mejor|en realidad|olvida\w*|solo|non|plutot|en fait|finalement|oublie\w*|juste|seulement|nee|eigenlijk|toch|liever|vergeet|alleen|"
                         r"لا|لاا?|بلاش|خلص|بس|فقط|الاصح|غيرت رايي)(?!\w)|(?<!\w)(?:instead|en su lugar|a la place|in plaats daarvan|بدل(?:ا)?)(?!\w)")


def _ruled_out(m: re.Match[str], text: str) -> bool:
    """The user says it is not to be so: just before the words, or in the middle of them."""
    return bool(_NOT.search(text[:m.start()]) or _NOT_IN.search(m.group()))


def _said(pattern: re.Pattern[str], text: str) -> bool:
    """The layout is asked for in ``text``: named, and not ruled out."""
    return any(not _ruled_out(m, text) for m in pattern.finditer(text))


def _wants_words_in(m: re.Match[str], text: str, strict: bool) -> bool:
    """Words inside a picture are asked for, and not only spoken of: "make a presentation with the information inside the picture
    on my desktop" has a picture that is to be read. ``strict``: only words that say it clearly."""
    said, before, after = m.group(), text[:m.start()], text[m.end():]
    info = re.match(rf"{_INFO}(?!\w)", said) is not None
    wish = _WISH.search(said) is not None
    if _SHOWN.search(said) or not wish and (_THERE.match(after) or _ABOUT.search(before)):
        return False
    if not info:
        return True
    if _BARE.search(said) or _ALSO_SHOWN.match(after):
        return False
    if wish:
        return True
    if strict or _READS.search(before) or _ABOUT_IN.search(said) or _POINTED.search(said):
        return False
    return bool(_EACH.search(said)) or not _ONE_PIC.search(said)


def _in_line(line: str, strict: bool = False) -> str | None:
    """The layout one line asks for; "" when it names layouts that cannot both hold; None when it names none."""
    text = fold(line)
    if not text:
        return None
    poster = any(not _ruled_out(m, text) and _wants_words_in(m, text, strict) for m in _POSTER.finditer(text))
    full, beside = _said(_FULL, text), _said(_BESIDE, text)
    if poster and beside:
        return ""
    if poster:
        return POSTER
    if full and beside:
        return ""
    if full:
        return FULL
    if beside:
        return BESIDE
    return None


def _no_more(line: str) -> set[str]:
    """The layouts a line rules out: "the text should not be inside the pictures"."""
    text = fold(line)
    return {name for name, pattern in ((POSTER, _POSTER), (FULL, _FULL), (BESIDE, _BESIDE))
            if any(_ruled_out(m, text) for m in pattern.finditer(text))}


def layout(lines: Iterable[str] | str, *, strict: bool = False) -> str:
    """poster, full or beside as the user's words ask for a deck's pictures, the newest line that speaks of it
    first; "" when they leave it open. ``strict``: only what they say clearly, which is what may replace the
    model's own choice (``settle``)."""
    if isinstance(lines, str):
        lines = [lines]
    lines = [str(line) for line in lines if str(line or "").strip()]
    fills = False  # the newest wish is only that the pictures fill their slides, which a poster does too
    no_more: set[str] = set()  # what a newer line has ruled out
    for line in reversed(lines):
        said = _in_line(line, strict)
        if said is None:
            no_more |= _no_more(line)
            continue
        if said in no_more:
            return FULL if fills else ""
        if fills:
            return POSTER if said == POSTER else FULL
        if said != FULL or re.search(rf"(?<!\w)(?:{_TEXT}|{_INFO})(?!\w)", fold(line)):  # "... with the text on top of it"
            return said
        if _TAKES_BACK.search(fold(line)):
            return FULL
        fills = True
        no_more |= _no_more(line)
    if fills:
        return FULL
    if len(lines) > 1 and not no_more:  # no single line settles it: all that was said, as one
        return _in_line(" , ".join(lines), strict) or ""
    return ""


def about_deck_pictures(lines: Iterable[str] | str) -> bool:
    """Are the pictures being asked for the pictures of a presentation? The newest line that speaks of pictures
    says so by naming the deck too ("a deck with a picture on each slide"); a later "now draw me a cat" does not.
    When no line speaks of pictures, the newest line decides (a deck the model chose to illustrate)."""
    lines = [fold(line) for line in ([lines] if isinstance(lines, str) else lines or ()) if str(line or "").strip()]
    for text in reversed(lines):
        if _PICTURE.search(text):
            return bool(_DECK.search(text))
    return bool(lines and _DECK.search(lines[-1]))


def settle(name: str, args: dict[str, Any], lines: Iterable[str] | str) -> tuple[dict[str, Any], str]:
    """A deck skill's or the picture skill's arguments with the layout the user's words ask for. Returns
    ``(arguments, what was put in)``; the second is "" when nothing changed. Words that are not clear never replace a
    layout the model has chosen itself."""
    if not isinstance(args, dict):
        return args, ""
    lines = [lines] if isinstance(lines, str) else [str(line) for line in lines or ()]
    slides = args.get("slides") if isinstance(args.get("slides"), list) else []
    own = [s for s in slides if isinstance(s, dict) and s.get("image_layout")]
    given = str(args.get("for_deck" if name == "images.generate" else "image_layout") or "")
    said = layout(lines, strict=bool(given or own))
    if name == "images.generate":
        if not about_deck_pictures(lines):
            return args, ""
        want = said or given or BESIDE
        if args.get("for_deck") == want:
            return args, ""
        return {**args, "for_deck": want}, f"for_deck {want}"
    if name not in ("office.ppt_new", "office.ppt_update") or not said:
        return args, ""
    pictured = any(isinstance(s, dict) and s.get("image") for s in slides)
    if name == "office.ppt_update" and not (pictured or given or own):
        return args, ""  # a change to the text or the colours: the pictures stay as they are
    if name == "office.ppt_new" and not pictured:
        return args, ""
    if given in (said, "auto" if said == BESIDE else said) and not own:
        return args, ""
    out = {**args, "image_layout": said}
    if own:  # the user's words hold for every slide
        out["slides"] = [{k: v for k, v in s.items() if k != "image_layout"} if isinstance(s, dict) else s for s in slides]
    return out, f"image_layout {said}"
