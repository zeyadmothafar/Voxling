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
choice to the model. The newest line that speaks of a layout counts; pictures that are to fill their slides are still a poster
when the text was asked for inside them before. Only a plain wish counts: a line with a "not", "without" or "take out" in it
sets nothing, and ends what was asked for before it. Words only: no model, no PowerPoint.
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

# "The information should be inside the pictures" (31 Dec 2026), "put the details in each picture". "The information in the
# picture" alone is what a picture shows, so these need the wish said in so many words, and pictures that are named as the deck's.
_INFO = (r"(?:informations?|infos?|details?|facts?|informacion(?:es)?|datos|detalles|contenidos?|contenus?|donnees|informatie|gegevens|inhoud|"
         r"(?:ال|وال)?(?:معلومات|تفاصيل|بيانات))")
_INSIDE = (r"(?:inside(?: of)?|within|into|in|part of|dentro de|en|parte de|dans|a l interieur de|partie de|binnen|onderdeel van|deel van|"
           r"داخل|جوا|بقلب|ضمن|في|جزء من)")
_THESE = (rf"(?:(?:the|each|every|all the|their|its|las?|los|cada|sus|les|chaque|leurs|de|elke|iedere|hun|كل)\s+{_PIC}|(?:ال|لل)صور(?:ه)?)")
_INFO_IN = re.compile(
    rf"(?<!\w)(?:{_INFO}{_GAP}?(?:should|must|has to|have to|needs? to|to be|debe\w*|tiene\w* que|doit|doivent|moet(?:en)?|لازم|تكون|يكون)"
    rf"(?:\s+\w+){{0,2}}?|(?:put|place|write|want|pon\w*|quiero|mets|mettez|veux|zet|wil|حط\w*|بدي)\s+{_ART}{_INFO}(?:\s+\w+){{0,2}}?)"
    rf"\s+{_INSIDE}\s+{_THESE}(?!\w)")
# A picture that is there already and is to be read: "the text in this photo", "... in the pictures I sent you".
_GIVEN = re.compile(rf"(?<!\w)(?:this|that|these|those|my|mi|mis|est[ae]s?|cette|ces|mon|mes|deze|dit|die|mijn|هاي|هاد|هذه|هال)\s+{_PIC}(?!\w)"
                    rf"|(?<!\w){_PIC}\s+(?:(?:that\s+|que\s+|die\s+)?(?:i|we|you|he|she|they|te|je|ik)\s+\w+|(?:on|in|from|en|de|sur|dans|op|in|van|علي|في)\s+"
                    r"(?:my|mi|mon|ma|mijn|سطح)|here|attached|بعت\w*|ارسلت\w*|اللي|التي)(?!\w)")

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

# Anywhere in a line: it may take a layout back, and no pattern here can tell what it leaves. The model reads it.
_TAKES_AWAY = re.compile(
    r"(?<!\w)(?:not|no|never|none|nothing|without|cannot|\w+n t|dont|remove\w*|delete\w*|get rid|(?:take|taking|pull|move|keep|leave)(?:\s+\w+){0,5}\s+(?:out|off|away)|"
    r"instead of|rather than|nunca|jamas|tampoco|sin|quit[ae]\w*|sac[ae]\w*|elimin\w+|borr[ae]\w*|en vez de|en lugar de|"
    r"ne|n|pas|jamais|sans|aucune?|enlev\w+|retir\w+|supprim\w+|au lieu d\w*|niet|geen|nooit|zonder|haal\w*|verwijder\w*|weg|in plaats van|"
    r"لا|ما|مابدي|مش|مو|مب|لم|لن|ليس\w*|بدون|بلا|من غير|شيل\w*|احذف\w*|امسح\w*|ازل|ازيل\w*|بدل)(?!\w)")
# ... but not the "no" that only starts a correction: "no, put the picture beside the text".
_CORRECTS = re.compile(r"^(?:no|nope|non|nee|لا)(?:\s*,\s*|\s+(?=(?:i|we|please|just|put|make|quiero|je|ik)(?!\w)))")

_DECK = re.compile(r"(?<!\w)(?:presentations?|power\s?points?|pptx?|decks?|slides?|slideshows?|presentacion(?:es)?|"
                   r"diapositivas?|diaporamas?|diapositives?|diapos?|presentaties?|dia s|dias|"
                   r"(?:ال|لل|بال)?(?:عرض|عرضا|عروض|بوربوينت|باوربوينت|برزنتيشن|بريزنتيشن|برزنتيشين|سلايد|سلايدات|شرائح|شريحه))(?!\w)")
_PICTURE = re.compile(rf"(?<!\w){_PIC}(?!\w)")
_WORDS = re.compile(rf"(?<!\w)(?:{_TEXT}|{_INFO})(?!\w)")


def _said(pattern: re.Pattern[str], text: str) -> bool:
    """The layout is asked for in ``text``: named, and not ruled out just before."""
    return any(not _NOT.search(text[:m.start()]) for m in pattern.finditer(text))


def _in_line(line: str) -> str | None:
    """The layout one line asks for; "" when it names layouts that cannot both hold; None when it names none."""
    text = fold(line)
    if not text:
        return None
    poster = _GIVEN.search(text) is None and (_said(_POSTER, text) or _said(_INFO_IN, text))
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


def layout(lines: Iterable[str] | str) -> str:
    """poster, full or beside as the user's words ask for a deck's pictures, the newest line that speaks of it
    first; "" when they leave it open."""
    if isinstance(lines, str):
        lines = [lines]
    lines = [str(line) for line in lines if str(line or "").strip()]
    fills = False  # a newer line only says that the pictures fill their slides, which a poster does too
    for line in reversed(lines):
        text = fold(line)
        wish = _CORRECTS.sub("", text)
        if _TAKES_AWAY.search(wish):
            if _PICTURE.search(wish) or _WORDS.search(wish):
                return FULL if fills else ""
            continue  # "don't send it"
        said = _in_line(wish)
        if fills and said is not None:
            return POSTER if said == POSTER else FULL
        if said == FULL and wish == text and not _WORDS.search(text) and not re.search(r"(?<!\w)(?:actually|instead)(?!\w)", text):
            fills = True
        elif said is not None:
            return said
    return FULL if fills else ""


def about_deck_pictures(lines: Iterable[str] | str) -> bool:
    """Are the pictures being asked for the pictures of a presentation? The newest line that speaks of pictures
    says so by naming the deck too ("a deck with a picture on each slide"); a later "now draw me a cat" does not.
    When no line speaks of pictures, the newest line decides (a deck the model chose to illustrate)."""
    lines = [fold(line) for line in ([lines] if isinstance(lines, str) else lines or ()) if str(line or "").strip()]
    for text in reversed(lines):
        if _PICTURE.search(text):
            return bool(_DECK.search(text))
    return bool(lines and _DECK.search(lines[-1]))


def settle(name: str, args: dict[str, Any], lines: Iterable[str] | str, said: Iterable[str] = ()) -> tuple[dict[str, Any], str]:
    """A deck skill's or the picture skill's arguments with the layout the user's words ask for. Returns
    ``(arguments, what was put in)``; the second is "" when nothing changed. ``said``: ``lines`` and what else was heard while
    the job ran, where that may name a layout too."""
    if not isinstance(args, dict):
        return args, ""
    lines = [lines] if isinstance(lines, str) else [str(line) for line in lines or ()]
    said = layout(said or lines)
    if name == "images.generate":
        if not about_deck_pictures(lines):
            return args, ""
        want = said or str(args.get("for_deck") or "") or BESIDE
        if args.get("for_deck") == want:
            return args, ""
        return {**args, "for_deck": want}, f"for_deck {want}"
    if name not in ("office.ppt_new", "office.ppt_update") or not said:
        return args, ""
    slides = args.get("slides") if isinstance(args.get("slides"), list) else []
    given = str(args.get("image_layout") or "")
    own = [s for s in slides if isinstance(s, dict) and s.get("image_layout")]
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
