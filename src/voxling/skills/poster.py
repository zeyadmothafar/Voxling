"""A slide's words drawn into its picture: poster slides.

30 Dec 2026: asked, in Arabic, for a deck whose pictures fill each slide "and the text is part of the picture",
Voxling made full-screen pictures with ordinary slide text on top. Image models often misspell or scramble
words, Arabic most of all, and nothing can check what they wrote. So the picture is generated WITHOUT words,
with calm space left for them, and the words are drawn into the PNG here, on this PC:

* Qt lays the text out (``QTextLayout``: HarfBuzz joins Arabic letters and orders right-to-left text), in the
  Tajawal font Voxling ships (Arabic and Latin letters) or Segoe UI for text in Latin letters only.
* The picture is cropped to cover the slide's shape (``cover``), never stretched and never letterboxed.
* The words go where the picture is calmest (``_zone``): a panel on one side for a title with points, a band
  along the bottom or top for a title alone. Under them a soft dark band, made as dark as it takes for white
  letters to reach ``CONTRAST`` against the brightest part behind them, and a soft shadow.
* Text is never cut or shrunk below a readable size (``MIN_SCALE``): words that do not fit are refused
  (``PosterError``), so the caller can shorten them.
* The file records its words (``RECORD``, a PNG text chunk), and ``verify`` draws those words again and finds
  their exact letter shapes in the file's pixels. What is in the picture is what Voxling wrote, proven.

Nothing here calls a model or the network.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageFilter
from PIL.PngImagePlugin import PngInfo

from voxling.core.text import N_, fmt

log = logging.getLogger("voxling.skills.poster")

RECORD = "voxling:poster"  # the PNG text chunk with the words that were drawn, and where
HEIGHT = 1080  # pixels of a poster's height; the width follows the slide's shape
CONTRAST = 4.5  # white letters against what is behind them, at least (WCAG AA for body text)
MIN_SCALE = 0.72  # of the full letter size: points stay at 16 pt or more on a slide shown full screen
MAX_PIXELS = 8_294_400
_TITLE, _SUBTITLE, _BODY = 0.082, 0.046, 0.042  # letter sizes as a share of the picture's height (44, 25, 23 pt)
_PAD = 0.055  # the margin around the words, as a share of the height
_SIDE = (0.46, 0.60)  # a side panel's share of the width, tried in turn; then the whole picture
_BAND = (0.36, 0.52)  # a band's share of the height
_LOCK = threading.Lock()  # one poster at a time: Qt's text layout is asked from worker threads

TOO_MUCH = N_("Slide {number} has too many words to draw inside its picture at a readable size. "
              "Give it a short title and at most {n} short points.")  # tr: a slide of a presentation whose text is drawn inside its picture
NO_DRAW = N_("Voxling could not draw the words into the picture.")  # tr: a presentation slide whose text is drawn inside its picture
NO_LETTERS = N_("Voxling has no font with these letters to draw into the picture: {letters}")  # tr: {letters} are a few characters


class PosterError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class Words:
    """What a slide says: exactly these strings are drawn."""

    title: str = ""
    subtitle: str = ""
    bullets: tuple[str, ...] = ()

    @classmethod
    def of(cls, title: Any = "", subtitle: Any = "", bullets: Any = ()) -> "Words":
        if isinstance(bullets, str):
            bullets = bullets.replace("\n", "\r").split("\r")
        clean = lambda t: " ".join(str(t or "").split())  # noqa: E731
        return cls(clean(title), clean(subtitle), tuple(b for b in map(clean, bullets or ()) if b))

    def __bool__(self) -> bool:
        return bool(self.title or self.subtitle or self.bullets)

    def all(self) -> list[str]:
        return [t for t in (self.title, self.subtitle, *self.bullets) if t]

    def spoken(self) -> str:
        """The words in one piece, as a screen reader says them (alt text, notes)."""
        return "\n".join(self.all())

    def as_dict(self) -> dict[str, Any]:
        return {"title": self.title, "subtitle": self.subtitle, "bullets": list(self.bullets)}


@dataclass
class Poster:
    path: Path
    words: Words
    rtl: bool
    size: tuple[int, int]
    zone: str  # left | right | bottom | top | all
    scale: float
    contrast: float
    ink: int  # solid letter pixels drawn
    seconds: float = 0.0
    record: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------- the picture


def cover(image: Image.Image, ratio: float) -> Image.Image:
    """The middle of the picture in the shape ``ratio`` (width / height): cropped to cover, never stretched."""
    w, h = image.size
    if w <= 0 or h <= 0 or ratio <= 0:
        raise PosterError(NO_DRAW)
    if w / h > ratio:  # too wide: the sides go
        keep = max(1, round(h * ratio))
        left = (w - keep) // 2
        return image.crop((left, 0, left + keep, h))
    keep = max(1, round(w / ratio))
    top = (h - keep) // 2
    return image.crop((0, top, w, top + keep))


def is_rtl(text: str) -> bool:
    """Do right-to-left letters (Arabic, Hebrew) lead in this text?"""
    rtl = sum(1 for c in text if "\u0590" <= c <= "\u08ff" or "\ufb1d" <= c <= "\ufdff" or "\ufe70" <= c <= "\ufeff")
    ltr = sum(1 for c in text if c.isalpha() and c < "\u0590")
    return rtl > ltr


def _busy(small: Image.Image, box: tuple[float, float, float, float]) -> float:
    """How much detail a part of the picture has (0 calm ... 255), from its edges."""
    w, h = small.size
    region = small.crop((int(box[0] * w), int(box[1] * h), max(int(box[2] * w), int(box[0] * w) + 1),
                         max(int(box[3] * h), int(box[1] * h) + 1)))
    from PIL import ImageStat

    return float(ImageStat.Stat(region).mean[0])


def _zone(base: Image.Image, points: bool, rtl: bool) -> str:
    """Where the words go: the calmer side for a title with points (the side reading starts on, unless the other
    is clearly calmer), the calmer of bottom and top for a title alone (the bottom, unless the top clearly is)."""
    small = base.convert("L").resize((160, max(1, round(160 * base.height / base.width))), Image.BILINEAR)
    edges = small.filter(ImageFilter.FIND_EDGES)
    if points:
        first, other = ("right", "left") if rtl else ("left", "right")
        boxes = {"left": (0.0, 0.0, _SIDE[0], 1.0), "right": (1 - _SIDE[0], 0.0, 1.0, 1.0)}
    else:
        first, other = "bottom", "top"
        boxes = {"bottom": (0.0, 1 - _BAND[0], 1.0, 1.0), "top": (0.0, 0.0, 1.0, _BAND[0])}
    return other if _busy(edges, boxes[other]) < 0.75 * _busy(edges, boxes[first]) - 0.5 else first


def _rects(zone: str, share: float, size: tuple[int, int]) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """(the part of the picture the band darkens, the box the words are laid out in), each x, y, width, height."""
    w, h = size
    pad = round(_PAD * h)
    if zone in ("left", "right"):
        pw = round(share * w)
        x = 0 if zone == "left" else w - pw
        return (x, 0, pw, h), (x + pad, pad, pw - 2 * pad, h - 2 * pad)
    if zone in ("bottom", "top"):
        ph = round(share * h)
        y = 0 if zone == "top" else h - ph
        return (0, y, w, ph), (pad, y + pad, w - 2 * pad, ph - 2 * pad)
    return (0, 0, w, h), (2 * pad, pad, w - 4 * pad, h - 2 * pad)


def _ramp(n: int, start: int, stop: int, fade: int, alpha: float) -> bytes:
    """One row (or column) of the band: ``alpha`` dark from start to stop, fading out smoothly over ``fade``."""
    out = bytearray(n)
    for i in range(n):
        d = 0 if start <= i < stop else (start - i if i < start else i - stop + 1)
        t = max(0.0, 1.0 - d / fade) if fade else 0.0
        out[i] = round(255 * (1.0 - alpha * t * t * (3 - 2 * t)))
    return bytes(out)


def _band(base: Image.Image, zone: str, panel: tuple[int, int, int, int], alpha: float) -> Image.Image:
    """The picture with a soft dark band under the words."""
    w, h = base.size
    if zone in ("left", "right"):
        row = _ramp(w, panel[0], panel[0] + panel[2], round(0.14 * w), alpha)
        mask = Image.frombytes("L", (w, 1), row).resize((w, h), Image.NEAREST)
    elif zone in ("bottom", "top"):
        col = _ramp(h, panel[1], panel[1] + panel[3], round(0.16 * h), alpha)
        mask = Image.frombytes("L", (1, h), col).resize((w, h), Image.NEAREST)
    else:
        mask = Image.new("L", (w, h), round(255 * (1.0 - alpha)))
    return ImageChops.multiply(base, Image.merge("RGB", (mask, mask, mask)))


def _luminance(image: Image.Image, box: tuple[int, int, int, int], top: float = 0.95) -> float:
    """The relative luminance (0 black ... 1 white) that ``top`` of the pixels in the box stay under."""
    import numpy as np

    x, y, w, h = box
    region = image.crop((x, y, x + max(w, 1), y + max(h, 1)))
    region.thumbnail((240, 240))
    rgb = np.asarray(region.convert("RGB"), dtype=np.float32) / 255.0
    lin = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    lum = 0.2126 * lin[..., 0] + 0.7152 * lin[..., 1] + 0.0722 * lin[..., 2]
    return float(np.quantile(lum, top))


def contrast_of(luminance: float) -> float:
    """White letters against a background of this luminance (WCAG's ratio, 1 to 21)."""
    return 1.05 / (luminance + 0.05)


# --------------------------------------------------------------------------- the words (Qt)


def _qt_ready() -> bool:
    try:
        from PySide6.QtGui import QGuiApplication
    except Exception:  # noqa: BLE001
        return False
    return QGuiApplication.instance() is not None


def _family(arabic: bool) -> str:
    """Tajawal (shipped with Voxling) for text with Arabic letters; Segoe UI for the rest, when Windows has it."""
    from PySide6.QtGui import QFontDatabase

    from voxling.ui import theme

    have = set(QFontDatabase.families())
    tajawal = theme.TAJAWAL if theme.load_fonts() or theme.TAJAWAL in have else ""
    if arabic and tajawal:
        return tajawal
    for name in ("Segoe UI", tajawal, "Tahoma", "Arial"):
        if name and (name in have or name == tajawal):
            return name
    return next(iter(sorted(have)), "")


@dataclass
class _Block:
    role: str  # title | subtitle | bullet
    text: str
    layout: Any  # QTextLayout, laid out
    x: float
    y: float
    width: float
    height: float
    px: int
    dot: tuple[float, float, float] | None = None  # a point's mark: centre x, centre y, radius


def _lay(text: str, family: str, px: int, weight: int, width: float, rtl: bool) -> tuple[Any, float]:
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QFont, QTextLayout, QTextOption

    font = QFont(family)
    font.setPixelSize(px)
    font.setWeight(QFont.Weight(weight))
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    option = QTextOption()
    option.setTextDirection(Qt.LayoutDirection.RightToLeft if rtl else Qt.LayoutDirection.LeftToRight)
    option.setAlignment((Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft) | Qt.AlignmentFlag.AlignAbsolute)
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout = QTextLayout(text, font)
    layout.setTextOption(option)
    layout.beginLayout()
    y = 0.0
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(width)
        line.setPosition(QPointF(0.0, y))
        y += line.height() * (1.02 if weight >= 700 else 1.1)
    layout.endLayout()
    return layout, y


def _within(block: "_Block") -> bool:
    """No line runs past the block's width (a word too long for it)."""
    lay = block.layout
    return all(lay.lineAt(i).naturalTextWidth() <= block.width + 1 for i in range(lay.lineCount()))


def _missing(layout: Any, text: str) -> str:
    """Letters no font could draw (they would show as empty boxes)."""
    try:
        if all(index != 0 for run in layout.glyphRuns() for index in run.glyphIndexes()):
            return ""
    except Exception:  # noqa: BLE001 - a Qt without glyph runs: nothing to tell
        return ""
    from PySide6.QtGui import QFontMetricsF

    metrics = QFontMetricsF(layout.font())
    lost = [c for c in dict.fromkeys(text) if not c.isspace() and not metrics.inFontUcs4(ord(c))]
    return "".join(lost[:8])


def _blocks(words: Words, box: tuple[int, int, int, int], height: int, scale: float, rtl: bool, family: str,
            anchor: str) -> tuple[list[_Block], float]:
    """The words laid out in the box (``anchor``: top, middle or bottom of it). Returns them and their height."""
    x, y, w, h = box
    sizes = {"title": max(8, round(_TITLE * height * scale)), "subtitle": max(8, round(_SUBTITLE * height * scale)),
             "bullet": max(8, round(_BODY * height * scale))}
    blocks: list[_Block] = []
    at = 0.0
    for role, text in (("title", words.title), ("subtitle", words.subtitle), *(("bullet", b) for b in words.bullets)):
        if not text:
            continue
        px = sizes[role]
        indent = 1.15 * px if role == "bullet" else 0.0
        if blocks:
            before = blocks[-1].role
            at += 0.75 * sizes["title"] if before == "title" else (0.6 if role != before else 0.42) * px
        layout, tall = _lay(text, family, px, 700 if role == "title" else 500, w - indent, rtl)
        left = x if rtl else x + indent
        dot = None
        if role == "bullet":
            first = layout.lineAt(0)
            dot = ((x + w - 0.42 * px) if rtl else (x + 0.42 * px), at + first.y() + first.height() / 2, 0.16 * px)
        blocks.append(_Block(role, text, layout, left, at, w - indent, tall, px, dot))
        at += tall
    shift = y + (0 if anchor == "top" else (h - at) if anchor == "bottom" else (h - at) / 2)
    for b in blocks:
        b.y += shift
        if b.dot:
            b.dot = (b.dot[0], b.dot[1] + shift, b.dot[2])
    return blocks, at


def _rule(blocks: list[_Block], height: int, rtl: bool) -> tuple[float, float, float, float] | None:
    """The short line under the title, when more follows it."""
    title = next((b for b in blocks if b.role == "title"), None)
    if title is None or len(blocks) < 2:
        return None
    wide, thick = 0.11 * height, max(3.0, 0.006 * height)
    y = title.y + title.height + 0.22 * title.px
    return ((title.x + title.width - wide) if rtl else title.x, y, wide, thick)


def _layer(size: tuple[int, int], blocks: list[_Block], rule: Any, accent: tuple[int, int, int] | None,
           *, shadow: bool) -> Image.Image:
    """The words alone on a see-through layer: white letters (with a soft dark shadow under them when asked)."""
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter

    w, h = size
    image = QImage(w, h, QImage.Format.Format_RGBA8888_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        if shadow:
            for b in blocks:
                r = max(1.0, b.px / 28.0)
                painter.setPen(QColor(0, 0, 0, 46))
                for dx, dy in ((-r, 0), (r, 0), (0, -r), (0, r), (-r, r), (r, r), (0, 2 * r), (r, 2 * r), (-r, 2 * r)):
                    b.layout.draw(painter, QPointF(b.x + dx, b.y + dy))
        mark = QColor(*(accent or (255, 255, 255)), 255 if accent else 215)
        if shadow:  # the marks are decoration: they are no part of the letters ``verify`` looks for
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(mark)
            if rule is not None:
                painter.drawRect(QRectF(*rule))
            for b in blocks:
                if b.dot:
                    painter.drawEllipse(QPointF(b.dot[0], b.dot[1]), b.dot[2], b.dot[2])
        painter.setPen(QColor(255, 255, 255))
        for b in blocks:
            b.layout.draw(painter, QPointF(b.x, b.y))
    finally:
        painter.end()
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    data = bytes(image.constBits())
    return Image.frombuffer("RGBA", (w, h), data, "raw", "RGBA", image.bytesPerLine(), 1).copy()


def _solid(layer: Image.Image, block: _Block) -> int:
    """Fully solid letter pixels of one block on a letters-only layer."""
    box = (max(0, int(block.x) - 2), max(0, int(block.y) - 2), min(layer.width, int(block.x + block.width) + 3),
           min(layer.height, int(block.y + block.height) + 3))
    return sum(layer.crop(box).getchannel("A").histogram()[250:])


# --------------------------------------------------------------------------- composing


def _fit(words: Words, base: Image.Image, rtl: bool, family: str, zone: str, number: int):
    """The largest letters that fit: the zone grows before the letters shrink below ``MIN_SCALE``."""
    size = base.size
    shares = (*(_SIDE if zone in ("left", "right") else _BAND), 1.0)
    for share in shares:
        where = zone if share < 1.0 else "all"
        panel, box = _rects(where, share, size)
        anchor = {"bottom": "bottom", "top": "top"}.get(where, "middle")
        scale = 1.0
        while scale >= MIN_SCALE - 1e-6:
            blocks, tall = _blocks(words, box, size[1], scale, rtl, family, anchor)
            if tall <= box[3] and all(_within(b) for b in blocks):
                return where, panel, box, scale, blocks
            scale -= 0.04
    raise PosterError(fmt(TOO_MUCH, number=number, n=4))


def compose(source: Path, dest: Path, words: Words, *, rtl: bool | None = None, ratio: float = 16 / 9,
            accent: tuple[int, int, int] | None = None, number: int = 1) -> Poster:
    """Draw ``words`` into the picture at ``source`` and save the poster as a PNG at ``dest``.

    The picture is cropped to cover ``ratio`` and made ``HEIGHT`` pixels tall. ``rtl``: None reads the direction
    from the letters. ``PosterError``: the words do not fit at a readable size, or could not be drawn."""
    started = time.perf_counter()
    if not words:
        raise PosterError(NO_DRAW)
    if not _qt_ready():
        log.warning("a poster slide was asked for where Qt is not running")
        raise PosterError(NO_DRAW)
    rtl = is_rtl(" ".join(words.all())) if rtl is None else bool(rtl)
    try:
        with Image.open(source) as opened:
            if opened.width * opened.height > 4 * MAX_PIXELS:
                raise PosterError(NO_DRAW)
            picture = opened.convert("RGB")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise PosterError(NO_DRAW) from None
    height = HEIGHT
    width = max(2, round(height * ratio / 2) * 2)
    base = cover(picture, ratio).resize((width, height), Image.LANCZOS)
    with _LOCK:
        family = _family(any("\u0600" <= c <= "\u08ff" or "\ufb50" <= c <= "\ufeff" for c in " ".join(words.all())))
        zone = _zone(base, bool(words.bullets), rtl)
        zone, panel, box, scale, blocks = _fit(words, base, rtl, family, zone, number)
        for b in blocks:
            lost = _missing(b.layout, b.text)
            if lost:
                raise PosterError(fmt(NO_LETTERS, letters=lost))
        rule = _rule(blocks, height, rtl)
        letters = _layer((width, height), blocks, rule, accent, shadow=False)
        ink = [_solid(letters, b) for b in blocks]
        if any(n < 8 for n in ink):  # a block that left no letters: never a poster without its words
            raise PosterError(NO_DRAW)
        drawn = _layer((width, height), blocks, rule, accent, shadow=True)
    # The band: as dark as it takes for white letters to reach CONTRAST against the brightest part behind them.
    behind = (min(int(b.x) for b in blocks), min(int(b.y) for b in blocks),
              int(max(b.x + b.width for b in blocks) - min(b.x for b in blocks)),
              int(max(b.y + b.height for b in blocks) - min(b.y for b in blocks)))
    alpha, shaded, reached = 0.36, base, 0.0
    while True:
        shaded = _band(base, zone, panel, alpha)
        reached = contrast_of(_luminance(shaded, behind))
        if reached >= CONTRAST + 0.2 or alpha >= 0.9:
            break
        alpha = min(0.9, alpha + 0.06)
    out = shaded.convert("RGBA")
    out.alpha_composite(drawn)
    record = {"v": 1, **words.as_dict(), "rtl": rtl, "size": [width, height], "zone": zone, "box": list(box),
              "scale": round(scale, 4), "font": family, "contrast": round(reached, 2), "ink": sum(ink),
              "accent": list(accent) if accent else None}
    info = PngInfo()
    info.add_itxt(RECORD, json.dumps(record, ensure_ascii=False))
    info.add_itxt("Description", words.spoken())  # the words, for anything that reads a picture's description
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_name(f".{dest.stem}.{threading.get_ident()}.tmp")
    try:
        out.convert("RGB").save(temp, "PNG", pnginfo=info, compress_level=3)
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)
    took = time.perf_counter() - started
    log.info("poster: %dx%d, words on the %s, letters at %.0f%%, contrast %.1f, %.0f ms", width, height, zone,
             scale * 100, reached, took * 1000)
    return Poster(dest, words, rtl, (width, height), zone, scale, reached, sum(ink), took, record)


# --------------------------------------------------------------------------- reading a poster back


def read(path: Path) -> dict[str, Any] | None:
    """What a poster file says was drawn into it, or None when it is no poster of Voxling's."""
    try:
        with Image.open(path) as image:
            raw = (getattr(image, "text", None) or {}).get(RECORD)
    except (OSError, ValueError, SyntaxError):
        return None
    try:
        record = json.loads(raw) if raw else None
    except ValueError:
        return None
    return record if isinstance(record, dict) and record.get("v") == 1 else None


def words_in(path: Path) -> Words | None:
    record = read(path)
    return Words.of(record.get("title"), record.get("subtitle"), record.get("bullets") or ()) if record else None


def verify(path: Path, words: Words | None = None, shown: Path | None = None) -> tuple[bool | None, str]:
    """Are the words really in the picture? The file's record is read, the same words are drawn again the same
    way, and every solid letter pixel must be white in the file while the pixels around the letters are not.

    ``words``: what the picture must say, exactly. ``shown``: another picture to look for the letters in, in place
    of the file itself (a slide as PowerPoint draws it, exported; it is scaled to the poster's size, and a little
    softness is allowed). Returns ``(True | False | None, what was seen)``; None when it cannot be told here (no
    Qt, or the font it was drawn in is not on this PC)."""
    record = read(path)
    if record is None:
        return False, f'"{Path(path).name}" has no words recorded in it'
    said = Words.of(record.get("title"), record.get("subtitle"), record.get("bullets") or ())
    if words is not None and said != words:
        return False, f'"{Path(path).name}" was drawn with other words'
    if not _qt_ready():
        return None, "the words could not be drawn again to compare"
    try:
        size = (int(record["size"][0]), int(record["size"][1]))
        with Image.open(shown or path) as image:
            picture = image.convert("RGB")
        if shown is not None:
            if abs(picture.width / picture.height - size[0] / size[1]) > 0.01:
                return False, f'"{Path(shown).name}" is not the shape of the picture'
            picture = picture.resize(size, Image.LANCZOS)
        box = tuple(int(v) for v in record["box"])
        if picture.size != size or len(box) != 4:
            return False, f'"{Path(path).name}" is not the size it was drawn at'
        with _LOCK:
            from PySide6.QtGui import QFontDatabase

            family = str(record.get("font") or "")
            _family(True)  # Voxling's own font is loaded
            if family not in set(QFontDatabase.families()):
                return None, "the font the words were drawn in is not on this PC"
            anchor = {"bottom": "bottom", "top": "top"}.get(str(record.get("zone")), "middle")
            blocks, _tall = _blocks(said, box, size[1], float(record["scale"]), bool(record["rtl"]), family, anchor)  # type: ignore[arg-type]
            letters = _layer(size, blocks, None, None, shadow=False)
    except (OSError, ValueError, KeyError, TypeError, SyntaxError):
        return False, f'"{Path(path).name}" could not be read back'
    import numpy as np

    mask = letters.getchannel("A")
    if shown is not None:  # a picture of the slide is a little soft: the middle of each stroke is looked at
        from PIL import ImageFilter

        mask = mask.filter(ImageFilter.MinFilter(3))
    alpha = np.asarray(mask)
    low = np.asarray(picture).min(axis=2)  # a white pixel has all three colours high
    solid, shown = 0, 0
    for b in blocks:
        ys, xs = slice(max(0, int(b.y) - 2), int(b.y + b.height) + 3), slice(max(0, int(b.x) - 2), int(b.x + b.width) + 3)
        a, p = alpha[ys, xs], low[ys, xs]
        inside, outside = a >= 250, a == 0
        n = int(inside.sum())
        if n < 8:
            return False, f"no letters were found for {b.text[:24]!r}"
        white = int((p[inside] >= (190 if shown is not None else 245)).sum())
        if white < (0.85 if shown is not None else 0.98) * n:
            return False, f"the letters of {b.text[:24]!r} are not in the picture ({white} of {n} pixels)"
        if outside.any() and float((p[outside] >= (190 if shown is not None else 245)).mean()) > 0.5:
            return False, f"nothing sets the letters of {b.text[:24]!r} apart from the picture"
        solid, shown = solid + n, shown + white
    return True, f"its {len(blocks)} pieces of text are drawn in the picture ({shown:,} letter pixels found)"


# --------------------------------------------------------------------------- which file is a slide's picture


INDEX_KEPT = 600  # pictures remembered
_INDEX_LOCK = threading.Lock()


def _index_path() -> Path:
    from voxling.core.config import data_dir

    return data_dir() / "deck_pictures.json"


def _index() -> dict[str, dict[str, str]]:
    try:
        data = json.loads(_index_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    pictures = data.get("pictures") if isinstance(data, dict) else None
    return {str(k): v for k, v in pictures.items() if isinstance(v, dict)} if isinstance(pictures, dict) else {}


def remember(source: Path, made: Path | None = None) -> str:
    """A short key for a slide's picture file (and the poster made from it). The deck keeps only the key: a path
    with the user's name never goes into a presentation they may share. "" in a private conversation, where
    nothing is noted down."""
    from voxling.core import private
    from voxling.core.safe_file import write_atomic

    if private.active():
        return ""
    source = Path(source)
    key = hashlib.sha1(str(source).casefold().encode("utf-8")).hexdigest()[:16]
    with _INDEX_LOCK:
        pictures = _index()
        entry = {**pictures.pop(key, {}), "source": str(source)}
        if made is not None:
            entry["poster"] = str(made)
        pictures[key] = entry  # the newest last
        try:
            path = _index_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            kept = dict(list(pictures.items())[-INDEX_KEPT:])
            write_atomic(path, json.dumps({"v": 1, "pictures": kept}, ensure_ascii=False).encode("utf-8"))
        except OSError:
            log.info("the list of slide pictures could not be written")
            return ""
    return key


def recall(key: str, *, made: bool = False) -> Path | None:
    """The picture file a key stands for (``made``: the poster made from it), when it is still on this PC."""
    entry = _index().get(str(key or ""))
    raw = (entry or {}).get("poster" if made else "source")
    try:
        return Path(raw) if raw and Path(raw).is_file() else None
    except OSError:
        return None


def source_of(made: Path) -> Path | None:
    """The picture without words that a poster file was made from, when it is still on this PC."""
    want = str(made).casefold()
    for entry in reversed(list(_index().values())):
        if str(entry.get("poster") or "").casefold() == want:
            try:
                return Path(entry["source"]) if Path(entry["source"]).is_file() else None
            except (OSError, KeyError):
                return None
    return None
