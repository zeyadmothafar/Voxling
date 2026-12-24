"""A Word document written as its file, without starting Word.

Why: ``office.word_many`` made each document through Word, one after another: Word started (8 s on the user's PC on
24 Dec 2026), then every document was added, written, saved, shown and read back there (about 2.4 s each): 21 s for
six summaries. A ``.docx`` file is a zip of a few XML parts; written here, six take a few hundredths of a second,
and Word is not needed at all.

The file is what Word itself saves for the same paragraphs from a new blank document (compared part by part with
documents a current Word made): the same styles by the same names (Title, Subtitle, Heading 1 to 6, List Bullet,
List Number, Quote, over Normal), the same spacing, fonts and colours (the Office theme: Aptos, 12 pt), bullet
and number lists that are Word's own lists, and Arabic or Hebrew paragraphs marked right to left the way Word marks
them. Word opens it as any document of its own.

Two things Word takes from the user's own setup are taken from Windows here (``_region``): the paper (A4 in most of
the world, Letter in North America) and the language the text is marked with for spelling. Margins are 2.54 cm on
every side, Word's "Normal".

Only the standard library. Nothing here logs text or file names.
"""
from __future__ import annotations

import datetime as _dt
import functools
import os
import re
import time
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'

# WdBuiltinStyle numbers (``office._WORD_STYLES``) and the names a model writes -> the style's id in the file.
STYLE_IDS: dict[int | str, str] = {
    -63: "Title", -75: "Subtitle", -2: "Heading1", -3: "Heading2", -4: "Heading3", -5: "Heading4",
    -49: "ListBullet", -50: "ListNumber", -181: "Quote",
    "title": "Title", "subtitle": "Subtitle", "quote": "Quote", "list bullet": "ListBullet",
    "list number": "ListNumber", "list paragraph": "ListParagraph",
    **{f"heading {i}": f"Heading{i}" for i in range(1, 7)},
}


def style_id(style: int | str | None) -> str:
    """The file's style for one of ``office._word_style``'s values; "" is Normal (also for a name Word would
    not know: Word leaves such a paragraph Normal too)."""
    if style is None or style == -1:
        return ""
    if isinstance(style, int):
        return STYLE_IDS.get(style, "")
    return STYLE_IDS.get(" ".join(str(style).casefold().replace("_", " ").split()), "")


# --------------------------------------------------------------------------- the parts that never change

_CONTENT_TYPES = (
    _XML + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.'
    'wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.'
    'wordprocessingml.numbering+xml"/>'
    '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.'
    'wordprocessingml.styles+xml"/>'
    '<Override PartName="/word/settings.xml" ContentType="application/vnd.openxmlformats-officedocument.'
    'wordprocessingml.settings+xml"/>'
    '<Override PartName="/word/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.'
    'theme+xml"/>'
    '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.'
    'core-properties+xml"/>'
    '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.'
    'extended-properties+xml"/></Types>')

_RELS = (
    _XML + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
    'officeDocument" Target="word/document.xml"/>'
    '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/'
    'core-properties" Target="docProps/core.xml"/>'
    '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
    'extended-properties" Target="docProps/app.xml"/></Relationships>')

_DOC_RELS = (
    _XML + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
    'numbering" Target="numbering.xml"/>'
    '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
    'styles" Target="styles.xml"/>'
    '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
    'settings" Target="settings.xml"/>'
    '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
    'theme" Target="theme/theme1.xml"/></Relationships>')

_MAJOR = ('<w:rFonts w:asciiTheme="majorHAnsi" w:eastAsiaTheme="majorEastAsia" w:hAnsiTheme="majorHAnsi" '
          'w:cstheme="majorBidi"/>')
_MAJOR_EA = '<w:rFonts w:eastAsiaTheme="majorEastAsia" w:cstheme="majorBidi"/>'
_ACCENT = '<w:color w:val="0F4761" w:themeColor="accent1" w:themeShade="BF"/>'
_GREY = '<w:color w:val="595959" w:themeColor="text1" w:themeTint="A6"/>'


def _heading(n: int, before: int, after: int, run: str, shown: bool = True) -> str:
    """Heading ``n`` and the character style Word links to it."""
    hidden = "" if n == 1 else "<w:unhideWhenUsed/>" if shown else "<w:semiHidden/><w:unhideWhenUsed/>"
    space = f' w:before="{before}"' if before else ""
    return (f'<w:style w:type="paragraph" w:styleId="Heading{n}"><w:name w:val="heading {n}"/>'
            f'<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:link w:val="Heading{n}Char"/>'
            f'<w:uiPriority w:val="9"/>{hidden}<w:qFormat/><w:pPr><w:keepNext/><w:keepLines/>'
            f'<w:spacing{space} w:after="{after}"/><w:outlineLvl w:val="{n - 1}"/></w:pPr><w:rPr>{run}</w:rPr>'
            f'</w:style><w:style w:type="character" w:customStyle="1" w:styleId="Heading{n}Char">'
            f'<w:name w:val="Heading {n} Char"/><w:basedOn w:val="DefaultParagraphFont"/>'
            f'<w:link w:val="Heading{n}"/><w:uiPriority w:val="9"/><w:rPr>{run}</w:rPr></w:style>')


def _linked(sid: str, name: str, priority: int, ppr: str, run: str) -> str:
    """A paragraph style with the character style Word links to it (Title, Subtitle, Quote)."""
    return (f'<w:style w:type="paragraph" w:styleId="{sid}"><w:name w:val="{name}"/><w:basedOn w:val="Normal"/>'
            f'<w:next w:val="Normal"/><w:link w:val="{sid}Char"/><w:uiPriority w:val="{priority}"/><w:qFormat/>'
            f'<w:pPr>{ppr}</w:pPr><w:rPr>{run}</w:rPr></w:style>'
            f'<w:style w:type="character" w:customStyle="1" w:styleId="{sid}Char"><w:name w:val="{name} Char"/>'
            f'<w:basedOn w:val="DefaultParagraphFont"/><w:link w:val="{sid}"/><w:uiPriority w:val="{priority}"/>'
            f'<w:rPr>{run}</w:rPr></w:style>')


_STYLES = (
    _XML + f'<w:styles xmlns:w="{W}"><w:docDefaults><w:rPrDefault><w:rPr>'
    '<w:rFonts w:asciiTheme="minorHAnsi" w:eastAsiaTheme="minorHAnsi" w:hAnsiTheme="minorHAnsi" '
    'w:cstheme="minorBidi"/><w:kern w:val="2"/><w:sz w:val="24"/><w:szCs w:val="24"/>'
    '@LANG@</w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>'
    '<w:spacing w:after="160" w:line="278" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>'
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>'
    + _heading(1, 360, 80, _MAJOR + _ACCENT + '<w:sz w:val="40"/><w:szCs w:val="40"/>')
    + _heading(2, 160, 80, _MAJOR + _ACCENT + '<w:sz w:val="32"/><w:szCs w:val="32"/>')
    + _heading(3, 160, 80, _MAJOR_EA + _ACCENT + '<w:sz w:val="28"/><w:szCs w:val="28"/>')
    + _heading(4, 80, 40, _MAJOR_EA + "<w:i/><w:iCs/>" + _ACCENT)
    + _heading(5, 80, 40, _MAJOR_EA + _ACCENT, shown=False)
    + _heading(6, 40, 0, _MAJOR_EA + "<w:i/><w:iCs/>" + _GREY, shown=False)
    + '<w:style w:type="character" w:default="1" w:styleId="DefaultParagraphFont">'
    '<w:name w:val="Default Paragraph Font"/><w:uiPriority w:val="1"/><w:semiHidden/><w:unhideWhenUsed/></w:style>'
    '<w:style w:type="table" w:default="1" w:styleId="TableNormal"><w:name w:val="Normal Table"/>'
    '<w:uiPriority w:val="99"/><w:semiHidden/><w:unhideWhenUsed/><w:tblPr><w:tblInd w:w="0" w:type="dxa"/>'
    '<w:tblCellMar><w:top w:w="0" w:type="dxa"/><w:left w:w="108" w:type="dxa"/><w:bottom w:w="0" w:type="dxa"/>'
    '<w:right w:w="108" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>'
    '<w:style w:type="numbering" w:default="1" w:styleId="NoList"><w:name w:val="No List"/>'
    '<w:uiPriority w:val="99"/><w:semiHidden/><w:unhideWhenUsed/></w:style>'
    + _linked("Title", "Title", 10, '<w:spacing w:after="80" w:line="240" w:lineRule="auto"/><w:contextualSpacing/>',
              _MAJOR + '<w:spacing w:val="-10"/><w:kern w:val="28"/><w:sz w:val="56"/><w:szCs w:val="56"/>')
    + _linked("Subtitle", "Subtitle", 11, '<w:numPr><w:ilvl w:val="1"/></w:numPr>',
              _MAJOR_EA + _GREY + '<w:spacing w:val="15"/><w:sz w:val="28"/><w:szCs w:val="28"/>')
    + _linked("Quote", "Quote", 29, '<w:spacing w:before="160"/><w:jc w:val="center"/>',
              '<w:i/><w:iCs/><w:color w:val="404040" w:themeColor="text1" w:themeTint="BF"/>')
    + '<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/>'
    '<w:basedOn w:val="Normal"/><w:uiPriority w:val="34"/><w:qFormat/><w:pPr><w:ind w:left="720"/>'
    '<w:contextualSpacing/></w:pPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="ListBullet"><w:name w:val="List Bullet"/><w:basedOn w:val="Normal"/>'
    '<w:uiPriority w:val="99"/><w:unhideWhenUsed/><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr>'
    '<w:contextualSpacing/></w:pPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="ListNumber"><w:name w:val="List Number"/><w:basedOn w:val="Normal"/>'
    '<w:uiPriority w:val="99"/><w:unhideWhenUsed/><w:pPr><w:numPr><w:numId w:val="2"/></w:numPr>'
    '<w:contextualSpacing/></w:pPr></w:style></w:styles>')


def _level(fmt: str, style: str, text: str, font: str = "") -> str:
    return (f'<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/><w:pStyle w:val="{style}"/>'
            f'<w:lvlText w:val="{text}"/><w:lvlJc w:val="left"/><w:pPr><w:tabs><w:tab w:val="num" w:pos="360"/>'
            f'</w:tabs><w:ind w:left="360" w:hanging="360"/></w:pPr>{font}</w:lvl>')


# Word's own lists behind List Number and List Bullet (the bullet is the Symbol font's U+F0B7).
_NUMBERING = (
    _XML + f'<w:numbering xmlns:w="{W}">'
    '<w:abstractNum w:abstractNumId="0"><w:nsid w:val="FFFFFF88"/><w:multiLevelType w:val="singleLevel"/>'
    '<w:tmpl w:val="84E4A8B4"/>' + _level("decimal", "ListNumber", "%1.") + '</w:abstractNum>'
    '<w:abstractNum w:abstractNumId="1"><w:nsid w:val="FFFFFF89"/><w:multiLevelType w:val="singleLevel"/>'
    '<w:tmpl w:val="A9C43B1C"/>'
    + _level("bullet", "ListBullet", "\uf0b7",
             '<w:rPr><w:rFonts w:ascii="Symbol" w:hAnsi="Symbol" w:hint="default"/></w:rPr>')
    + '</w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num>'
    '<w:num w:numId="2"><w:abstractNumId w:val="0"/></w:num></w:numbering>')

_SETTINGS = (
    _XML + f'<w:settings xmlns:w="{W}"><w:zoom w:percent="100"/><w:defaultTabStop w:val="720"/>'
    '<w:characterSpacingControl w:val="doNotCompress"/><w:compat>'
    + "".join(f'<w:compatSetting w:name="{name}" w:uri="http://schemas.microsoft.com/office/word" w:val="{val}"/>'
              for name, val in (("compatibilityMode", 15), ("overrideTableStyleFontSizeAndJustification", 1),
                                ("enableOpenTypeFeatures", 1), ("doNotFlipMirrorIndents", 1),
                                ("differentiateMultirowTableHeaders", 1), ("useWord2013TrackBottomHyphenation", 0)))
    + '</w:compat>@THEME_LANG@'
    '<w:clrSchemeMapping w:bg1="light1" w:t1="dark1" w:bg2="light2" w:t2="dark2" w:accent1="accent1" '
    'w:accent2="accent2" w:accent3="accent3" w:accent4="accent4" w:accent5="accent5" w:accent6="accent6" '
    'w:hyperlink="hyperlink" w:followedHyperlink="followedHyperlink"/>'
    '<w:decimalSymbol w:val="."/><w:listSeparator w:val=","/></w:settings>')


def _fonts(latin: str, arabic: str) -> str:
    return (f'<a:latin typeface="{latin}" panose="02110004020202020204"/><a:ea typeface=""/><a:cs typeface=""/>'
            f'<a:font script="Arab" typeface="{arabic}"/><a:font script="Hebr" typeface="{arabic}"/>'
            '<a:font script="Thaa" typeface="MV Boli"/><a:font script="Syrc" typeface="Estrangelo Edessa"/>')


_FILL = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
# The Office theme's colours and fonts (the looks of lines and fills, which a text document never uses, are plain).
_THEME = (
    _XML + '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="Office Theme">'
    '<a:themeElements><a:clrScheme name="Office"><a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1>'
    '<a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1>'
    + "".join(f'<a:{name}><a:srgbClr val="{rgb}"/></a:{name}>' for name, rgb in (
        ("dk2", "0E2841"), ("lt2", "E8E8E8"), ("accent1", "156082"), ("accent2", "E97132"), ("accent3", "196B24"),
        ("accent4", "0F9ED5"), ("accent5", "A02B93"), ("accent6", "4EA72E"), ("hlink", "467886"),
        ("folHlink", "96607D")))
    + '</a:clrScheme><a:fontScheme name="Office"><a:majorFont>' + _fonts("Aptos Display", "Times New Roman")
    + '</a:majorFont><a:minorFont>' + _fonts("Aptos", "Arial") + '</a:minorFont></a:fontScheme>'
    '<a:fmtScheme name="Office"><a:fillStyleLst>' + _FILL * 3 + '</a:fillStyleLst><a:lnStyleLst>'
    + ('<a:ln w="12700" cap="flat" cmpd="sng" algn="ctr">' + _FILL + '<a:prstDash val="solid"/></a:ln>') * 3
    + '</a:lnStyleLst><a:effectStyleLst>' + '<a:effectStyle><a:effectLst/></a:effectStyle>' * 3
    + '</a:effectStyleLst><a:bgFillStyleLst>' + _FILL * 3 + '</a:bgFillStyleLst></a:fmtScheme>'
    '</a:themeElements><a:objectDefaults/><a:extraClrSchemeLst/></a:theme>')

_PAGE = ('<w:sectPr><w:pgSz w:w="@W@" w:h="@H@"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" '
         'w:left="1440" w:header="720" w:footer="720" w:gutter="0"/><w:cols w:space="720"/>'
         '<w:docGrid w:linePitch="360"/></w:sectPr>')

# ---- what Word takes from the user's own setup

# Windows' paper for the user's region (LOCALE_IPAPERSIZE) -> the page in twentieths of a point. Anything else, and
# a region that cannot be read, is A4: the paper of most of the world.
_PAPERS = {1: (12240, 15840), 5: (12240, 20160), 8: (16838, 23811), 9: (11906, 16838)}
_A4 = _PAPERS[9]
_RTL_LANGS = ("ar", "he", "fa", "ur", "ps", "ug", "yi", "dv", "syr", "ku")
_LOCALE = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}")


@functools.lru_cache(maxsize=1)
def _region() -> tuple[int, str]:
    """``(paper, language)`` of the user's Windows region: 1 Letter, 5 Legal, 8 A3, 9 A4 (0: not known), and the
    name Word uses for the language ("en-GB", "nl-NL"; "": not known)."""
    paper, name = 0, ""
    try:
        import ctypes

        kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
        value = ctypes.c_uint32(0)
        # LOCALE_IPAPERSIZE | LOCALE_RETURN_NUMBER, for the user's default locale (a null name)
        if kernel.GetLocaleInfoEx(None, 0x100A | 0x20000000, ctypes.byref(value), 2):
            paper = int(value.value)
        buffer = ctypes.create_unicode_buffer(85)
        if kernel.GetUserDefaultLocaleName(buffer, 85):
            name = str(buffer.value)
    except Exception:  # noqa: BLE001 - not Windows, or the call is not there
        pass
    return paper, name


def _page() -> str:
    width, height = _PAPERS.get(_region()[0], _A4)
    return _PAGE.replace("@W@", str(width)).replace("@H@", str(height))


def _langs() -> tuple[str, str]:
    """The ``w:lang`` of the text and the settings' ``w:themeFontLang``: the user's language for spelling, in the
    place Word keeps it (a right-to-left language is the ``bidi`` one). No language is claimed when it is not
    known: Word then uses its own."""
    name = _region()[1]
    name = name if _LOCALE.fullmatch(name or "") else ""
    if name.split("-")[0].casefold() in _RTL_LANGS:
        return f'<w:lang w:bidi="{name}"/>', f'<w:themeFontLang w:val="en-US" w:bidi="{name}"/>'
    if not name:
        return '<w:lang w:bidi="ar-SA"/>', '<w:themeFontLang w:val="en-US" w:bidi="ar-SA"/>'
    return f'<w:lang w:val="{name}" w:bidi="ar-SA"/>', f'<w:themeFontLang w:val="{name}" w:bidi="ar-SA"/>'


# --------------------------------------------------------------------------- the text

# Letters of the scripts written right to left, with the marks that sit on them.
_RTL_WORD = re.compile(r"[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc]+")
# What XML refuses, and half of a character (a lone surrogate cannot be written as UTF-8 at all).
_NOT_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _t(text: str) -> str:
    keep = ' xml:space="preserve"' if text != text.strip() or "  " in text else ""
    return f"<w:t{keep}>{escape(text)}</w:t>"


def _runs(text: str, rtl: bool) -> str:
    """The runs of one paragraph. In a right-to-left paragraph Word marks each Arabic or Hebrew word (and the
    spaces between such words) as right-to-left text, and leaves Latin words, numbers and the rest as they are."""
    out: list[str] = []
    for i, piece in enumerate(text.split("\t")):
        if i:
            out.append("<w:r><w:tab/></w:r>")
        if not piece:
            continue
        if not rtl:
            out.append(f"<w:r>{_t(piece)}</w:r>")
            continue
        at = 0
        words = list(_RTL_WORD.finditer(piece))
        for n, m in enumerate(words):
            between = piece[at:m.start()]
            if between:
                joins = n > 0 and not between.strip()  # only spaces, between two right-to-left words
                out.append(f"<w:r><w:rPr><w:rtl/></w:rPr>{_t(between)}</w:r>" if joins else f"<w:r>{_t(between)}</w:r>")
            out.append(f'<w:r><w:rPr><w:rFonts w:hint="cs"/><w:rtl/></w:rPr>{_t(m.group(0))}</w:r>')
            at = m.end()
        if piece[at:]:
            out.append(f"<w:r>{_t(piece[at:])}</w:r>")
    return "".join(out)


def clean(text: str) -> str:
    """One paragraph's text as it can be written: no line breaks, none of the characters XML refuses."""
    return _NOT_XML.sub("", str(text or "").replace("\r", " ").replace("\n", " "))


def _paragraph(style: str, text: str, rtl: bool) -> str:
    ppr = (f'<w:pStyle w:val="{style}"/>' if style else "") + ("<w:bidi/>" if rtl else "")
    return f"<w:p>{'<w:pPr>' + ppr + '</w:pPr>' if ppr else ''}{_runs(text, rtl)}</w:p>"


def document_xml(paras: list[tuple[int | str | None, str]], rtl: list[bool]) -> str:
    body = "".join(_paragraph(style_id(style), clean(text), bool(r)) for (style, text), r in zip(paras, rtl))
    return f'{_XML}<w:document xmlns:w="{W}"><w:body>{body}{_page()}</w:body></w:document>'


def _props(title: str, paras: list[tuple[int | str | None, str]]) -> tuple[str, str]:
    now = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    words = sum(len(t.split()) for _s, t in paras)
    chars = sum(len(t.replace(" ", "")) for _s, t in paras)
    core = (_XML + '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/'
            'core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:title>{escape(clean(title)[:255])}</dc:title><dc:creator></dc:creator>'
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>'
            f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified></cp:coreProperties>')
    app = (_XML + '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
           f'<Template>Normal</Template><Words>{words}</Words><Characters>{chars}</Characters>'
           f'<Application>Voxling</Application><Paragraphs>{len(paras)}</Paragraphs></Properties>')
    return core, app


RETRIES = 3  # giving the file its name: an antivirus or a sync client may hold the new file for a moment
RETRY_S = 0.15


def write(path: Path, paras: list[tuple[int | str | None, str]], rtl: list[bool], title: str = "", *,
          give_up: Any = None) -> None:
    """Write the document to ``path`` (its folder exists). The file appears whole or not at all: it is written
    beside itself first, then given its name (tried ``RETRIES`` times when something holds the new file). Raises
    ``OSError`` when the folder cannot be written. ``give_up`` (a ``threading.Event``): once it is set nobody waits
    for this file any more, and none is left behind."""
    core, app = _props(title, paras)
    lang, theme_lang = _langs()
    partial = path.with_name(f"~{os.getpid()}-{path.name}.tmp")

    def gone() -> bool:
        return give_up is not None and give_up.is_set()

    try:
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as z:
            for name, text in (("[Content_Types].xml", _CONTENT_TYPES), ("_rels/.rels", _RELS),
                               ("word/document.xml", document_xml(paras, rtl)),
                               ("word/_rels/document.xml.rels", _DOC_RELS),
                               ("word/styles.xml", _STYLES.replace("@LANG@", lang)),
                               ("word/numbering.xml", _NUMBERING),
                               ("word/settings.xml", _SETTINGS.replace("@THEME_LANG@", theme_lang)),
                               ("word/theme/theme1.xml", _THEME), ("docProps/core.xml", core),
                               ("docProps/app.xml", app)):
                z.writestr(name, text.encode("utf-8"))
        for attempt in range(RETRIES):
            if gone():
                raise OSError("the file is not waited for any more")
            try:
                os.replace(partial, path)
                break
            except PermissionError:
                if attempt == RETRIES - 1:
                    raise
                time.sleep(RETRY_S * (attempt + 1))
        if gone():  # it got its name just as the caller gave up: the caller said it was not made
            try:
                path.unlink()
            except OSError:
                pass
            raise OSError("the file is not waited for any more")
    finally:
        try:
            partial.unlink()
        except OSError:
            pass


def read_paragraphs(path: Path) -> list[tuple[str, str, bool]]:
    """``(style id, text, right to left)`` of every paragraph of a file written here, read from the file."""
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    out = []
    for p in root.iter(f"{{{W}}}p"):
        ppr = p.find(f"{{{W}}}pPr")
        style = ppr.find(f"{{{W}}}pStyle") if ppr is not None else None
        bidi = ppr is not None and ppr.find(f"{{{W}}}bidi") is not None
        text = "".join("\t" if node.tag == f"{{{W}}}tab" else (node.text or "")
                       for run in p.iter(f"{{{W}}}r") for node in run
                       if node.tag in (f"{{{W}}}t", f"{{{W}}}tab"))
        out.append((style.get(f"{{{W}}}val", "") if style is not None else "", text, bidi))
    return out
