"""Review saved Office files and export edited Word text to a verified new copy."""
from __future__ import annotations

import os
import re
import stat
import tempfile
import zipfile
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from xml.dom import Node, minidom
from xml.parsers.expat import ExpatError

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
                               QPlainTextEdit, QPushButton, QVBoxLayout)

from ..core.text import N_, fmt
from ..core.ziplimit import ZipLimitError, iter_member, read_member
from ..skills import office, xlsx_text
from ..ui.i18n import tr

_WORD = office._NS["w"]
_XML = "http://www.w3.org/XML/1998/namespace"
_CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
_WORD_TYPES = {".docx", ".docm", ".dotx", ".dotm"}
_EXCEL_TYPES = {".xlsx", ".xlsm"}
_SLIDE_TYPES = {".pptx", ".pptm", ".ppsx", ".ppsm", ".potx", ".potm"}
_FILE_FILTER = (" (" + " ".join(
    "*" + suffix for suffix in sorted(_WORD_TYPES | _EXCEL_TYPES | _SLIDE_TYPES)) + ")")
_EDIT_LIMIT = office.READ_MAX_CHARS
_MAX_COPY_BYTES = office._MAX_READ_BYTES
_PLAIN_RUN = {"rPr", "t", "tab"}
_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


class DocumentError(ValueError):
    """A message suitable for the local document dialog."""


@dataclass(frozen=True)
class _WordBody:
    title: str
    text: str


@dataclass(frozen=True)
class DocumentPreview:
    path: Path
    text: str
    version: tuple[int, int, int, int, int]
    word: _WordBody | None = None
    limited: bool = False


def _version(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _elements(element):
    return [child for child in element.childNodes if child.nodeType == Node.ELEMENT_NODE]


def _word_child(element, name):
    return next((child for child in _elements(element)
                 if child.namespaceURI == _WORD and child.localName == name), None)


def _word_text(paragraph) -> str:
    pieces = []
    for run in paragraph.getElementsByTagNameNS(_WORD, "r"):
        for item in _elements(run):
            if item.namespaceURI != _WORD:
                continue
            if item.localName == "t":
                pieces.extend(node.data for node in item.childNodes
                              if node.nodeType in (Node.TEXT_NODE, Node.CDATA_SECTION_NODE))
            elif item.localName == "tab":
                pieces.append("\t")
    return "".join(pieces)


def _plain_paragraph(paragraph) -> bool:
    for child in _elements(paragraph):
        if child.namespaceURI != _WORD:
            return False
        if child.localName == "pPr":
            if any(item.localName in {"sectPr", "pPrChange", "rPrChange"}
                   for item in child.getElementsByTagNameNS(_WORD, "*")):
                return False
            continue
        if child.localName != "r":
            return False
        for item in _elements(child):
            if item.namespaceURI != _WORD or item.localName not in _PLAIN_RUN:
                return False
            if item.localName == "rPr" and item.getElementsByTagNameNS(_WORD, "rPrChange"):
                return False
    return True


def _is_title(paragraph, levels: dict[str, int]) -> bool:
    properties = _word_child(paragraph, "pPr")
    if properties is not None:
        style = _word_child(properties, "pStyle")
        if style is not None:
            name = style.getAttributeNS(_WORD, "val")
            if levels.get(name, -1) >= 0 or name.casefold() == "title" or re.fullmatch(r"Heading[1-9]", name):
                return True
        outline = _word_child(properties, "outlineLvl")
        if outline is not None and outline.getAttributeNS(_WORD, "val") in "012345678" and outline.hasAttributeNS(_WORD, "val"):
            return True

    runs = [run for run in _elements(paragraph) if run.namespaceURI == _WORD
            and run.localName == "r" and _word_child(run, "t") is not None]
    for run in runs:
        properties = _word_child(run, "rPr")
        bold = _word_child(properties, "b") if properties is not None else None
        if bold is None or bold.getAttributeNS(_WORD, "val").casefold() in {"0", "false", "off"}:
            return False
    return bool(runs)


class _EditableWord:
    """A plain Word body. Retain its package, original XML prefixes and untouched elements."""

    def __init__(self, package: office._Package):
        self.package = package
        self.part = package.main_part()
        self.xml = None
        self.view: _WordBody | None = None
        self.paragraphs = []
        self.body = None
        self.section = None
        if not self.part:
            return
        types = package.xml("[Content_Types].xml")
        if types is None or types.tag != _CT + "Types":
            return
        entries = package.zip.infolist()
        if len(entries) != len({entry.filename.casefold() for entry in entries}):
            return
        if sum(entry.file_size for entry in entries) > _MAX_COPY_BYTES:
            return
        if any("vbaproject" in entry.filename.casefold() or entry.filename.startswith("_xmlsignatures/")
               for entry in entries):
            return
        if any(any(kind in item.get("ContentType", "").casefold() for kind in
                   ("macroenabled", "vba", "digital-signature")) for item in types):
            return
        if not any(item.tag == _CT + "Override" and item.get("PartName") == "/" + self.part
                   and item.get("ContentType") == _DOCX_TYPE for item in types):
            return

        try:
            part = package.zip.getinfo(self.part)
        except KeyError:
            return
        raw = read_member(package.zip, part, office._MAX_PART_BYTES)
        root = office._parse_xml(raw, package.name)
        if root.tag != office._q("w:document"):
            return
        self.xml = minidom.parseString(raw)
        self.body = _word_child(self.xml.documentElement, "body")
        if self.body is None:
            return

        paragraphs = _elements(self.body)
        if paragraphs and paragraphs[-1].namespaceURI == _WORD and paragraphs[-1].localName == "sectPr":
            self.section = paragraphs.pop()
        if any(p.namespaceURI != _WORD or p.localName != "p" or not _plain_paragraph(p) for p in paragraphs):
            return
        lines = [_word_text(p) for p in paragraphs]
        if any("\n" in line or "\r" in line for line in lines):
            return
        title = ""
        styles = next((package.xml(target) for kind, target in package.rels(self.part).values()
                       if kind.endswith("/styles")), None)
        first = next((index for index, line in enumerate(lines) if line.strip()), None)
        if first is not None and _is_title(paragraphs[first], office._style_levels(styles)):
            title = lines[first]
            paragraphs = paragraphs[first + 1:]
            lines = lines[first + 1:]
        text = "\n".join(lines)
        if len(text) <= _EDIT_LIMIT and len(lines) <= office.READ_MAX_BLOCKS:
            self.paragraphs = paragraphs
            self.view = _WordBody(title, text)

    def _new_element(self, anchor, name):
        return self.xml.createElementNS(_WORD, f"{anchor.prefix}:{name}" if anchor.prefix else name)

    def _set_text(self, paragraph, text):
        runs = [item for item in _elements(paragraph) if item.localName == "r"]
        # A changed paragraph takes the first text run's formatting. Untouched runs elsewhere are retained.
        base = next((run for run in runs if _word_child(run, "t") is not None), runs[0] if runs else None)
        run = base.cloneNode(False) if base is not None else self._new_element(paragraph, "r")
        properties = _word_child(base, "rPr") if base is not None else None
        if properties is not None:
            run.appendChild(properties.cloneNode(True))
        for index, piece in enumerate(text.split("\t")):
            if index:
                run.appendChild(self._new_element(run, "tab"))
            item = self._new_element(run, "t")
            item.setAttributeNS(_XML, "xml:space", "preserve")
            item.appendChild(self.xml.createTextNode(piece))
            run.appendChild(item)
        for existing in runs:
            paragraph.removeChild(existing)
        paragraph.appendChild(run)

    def _insert(self, before, text, template=None):
        paragraph = self._new_element(self.body, "p")
        if template is not None:
            for node in _elements(template):
                paragraph.appendChild(node.cloneNode(True))
        self._set_text(paragraph, text)
        self.body.insertBefore(paragraph, before)

    def replace(self, text: str) -> bytes:
        original = [_word_text(paragraph) for paragraph in self.paragraphs]
        lines = text.split("\n")
        changes = SequenceMatcher(a=original, b=lines, autojunk=False).get_opcodes()
        for kind, start, end, new_start, new_end in changes:
            if kind == "equal":
                continue
            current = self.paragraphs[start:end]
            wanted = lines[new_start:new_end]
            for paragraph, line in zip(current, wanted):
                self._set_text(paragraph, line)
            for paragraph in current[len(wanted):]:
                self.body.removeChild(paragraph)
            before = self.paragraphs[end] if end < len(original) else self.section
            template = self.paragraphs[start - 1] if start else before
            if current:
                template = current[-1]
            if template is self.section:
                template = None
            for line in wanted[len(current):]:
                self._insert(before, line, template)
        return self.xml.toxml(encoding="utf-8")

    def write_package(self, path: Path, replacement: bytes) -> None:
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as copy:
            for entry in self.package.zip.infolist():
                if entry.filename == self.part:
                    copy.writestr(entry.filename, replacement)
                    continue
                with copy.open(entry.filename, "w") as stream:
                    for chunk in iter_member(self.package.zip, entry, limit=_MAX_COPY_BYTES):
                        stream.write(chunk)


def read_document(path: Path) -> DocumentPreview:
    """Read a user-selected Office package locally, without launching Office."""
    path = Path(path).absolute()
    ext = path.suffix.lower()
    if ext not in _WORD_TYPES | _EXCEL_TYPES | _SLIDE_TYPES:
        raise DocumentError(N_("Choose a Word, Excel or PowerPoint Open XML file."))
    word = None
    limited = False
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise DocumentError(N_("Choose a regular document file."))
        version = _version(info)
        if ext in _WORD_TYPES:
            blocks, _, limited = office.cap_blocks(office.docx_blocks(path))
            text = "\n\n".join(block["text"] if "text" in block else
                               "\n".join(" | ".join(row) for row in block["table"]) for block in blocks)
            if ext == ".docx" and not limited:
                package = office._Package(path)
                try:
                    word = _EditableWord(package).view
                finally:
                    package.close()
        elif ext in _EXCEL_TYPES:
            text = xlsx_text.read(path)["text"]
            limited = True  # the shared reader caps sheets, rows, columns and characters
        else:
            slides, total = office.pptx_slides(path)
            slides, _, limited = office.cap_slides(slides)
            limited = limited or len(slides) < total
            text = "\n\n".join("\n".join(part for part in (
                f"Slide {slide['number']}" + (" (hidden)" if slide.get("hidden") else ""),
                slide.get("title"), slide.get("text"),
                f"Notes\n{slide['notes']}" if slide.get("notes") else None) if part) for slide in slides)
        if _version(path.stat()) != version:
            raise DocumentError(N_("The file changed while it was being read. Open it again."))
    except office.OfficeError as error:
        raise DocumentError(error.message) from None
    except (OSError, ZipLimitError, ExpatError, OverflowError, RecursionError):
        raise DocumentError(N_("Voxling could not read this document.")) from None
    return DocumentPreview(path, text, version, word, limited)


def _body_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip() or _ILLEGAL_XML.search(text):
        raise DocumentError(N_("Enter body text using characters supported by Word."))
    if len(text) > _EDIT_LIMIT or text.count("\n") >= office.READ_MAX_BLOCKS:
        raise DocumentError(fmt("Use up to {n} characters and {m} paragraphs.", n=f"{_EDIT_LIMIT:,}", m=f"{office.READ_MAX_BLOCKS:,}"))
    return text


def export_word(preview: DocumentPreview, destination: Path, text: str) -> Path:
    """Verify a new copy before publishing it. Publishing cannot replace an existing path."""
    if preview.word is None:
        raise DocumentError(N_("This document is available for reading."))
    text = _body_text(text)
    destination = Path(destination).absolute()
    if destination.suffix.lower() != ".docx":
        raise DocumentError(N_("Choose a name ending in .docx."))
    try:
        package = office._Package(preview.path)
        try:
            source_version = lambda: _version(os.fstat(package.zip.fp.fileno()))
            if source_version() != preview.version or _version(preview.path.stat()) != preview.version:
                raise DocumentError(N_("The original changed. Open it again before exporting."))
            source = _EditableWord(package)
            if source.view != preview.word:
                raise DocumentError(N_("The original changed. Open it again before exporting."))
            with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".voxling-") as folder:
                staged = Path(folder) / destination.name
                source.write_package(staged, source.replace(text))
                verified = office._Package(staged)
                try:
                    copy = _EditableWord(verified).view
                    if copy != _WordBody(preview.word.title, text):
                        raise DocumentError(N_("Voxling could not verify the exported Word document."))
                finally:
                    verified.close()
                if source_version() != preview.version or _version(preview.path.stat()) != preview.version:
                    raise DocumentError(N_("The original changed. Open it again before exporting."))
                os.link(staged, destination)
        finally:
            package.close()
    except FileExistsError:
        raise DocumentError(N_("That file already exists. Choose a new name.")) from None
    except (OSError, office.OfficeError, ZipLimitError, ExpatError, OverflowError, RecursionError):
        raise DocumentError(N_("Voxling could not save a verified Word copy in that folder.")) from None
    return destination


class Documents(QDialog):
    """Read a file and edit a new Word copy of it, on this Mac only."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.preview: DocumentPreview | None = None
        self.setWindowTitle(tr("Documents"))
        self.resize(690, 510)
        layout = QVBoxLayout(self)
        self.name = QLabel(tr("Choose a Word, Excel or PowerPoint file."))
        self.name.setTextFormat(Qt.TextFormat.PlainText)
        self.name.setWordWrap(True)
        layout.addWidget(self.name)
        self.title = QLabel()
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setWordWrap(True)
        self.title.hide()
        layout.addWidget(self.title)
        self.info = QLabel()
        self.info.setTextFormat(Qt.TextFormat.PlainText)
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.editor = QPlainTextEdit(readOnly=True)
        self.editor.setAccessibleName(tr("Document text"))
        self.editor.textChanged.connect(self._update_actions)
        layout.addWidget(self.editor, 1)
        actions = QHBoxLayout()
        choose = QPushButton(tr("Open file…"))
        choose.clicked.connect(self._choose)
        actions.addWidget(choose)
        self.save = QPushButton(tr("Export Word copy…"))
        self.save.setEnabled(False)
        self.save.clicked.connect(self._save)
        actions.addWidget(self.save)
        actions.addStretch()
        close = QPushButton(tr("Close"))
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)

    def _update_actions(self):
        if self.preview is None or self.preview.word is None:
            self.save.setEnabled(False)
            return
        text = self.editor.toPlainText()
        self.save.setEnabled(bool(text.strip()) and text != self.preview.word.text)

    def _choose(self):
        filename, _ = QFileDialog.getOpenFileName(
            self, tr("Open Office file"), "", tr("Office documents") + _FILE_FILTER)
        if not filename:
            return
        try:
            preview = read_document(Path(filename))
        except DocumentError as error:
            QMessageBox.warning(self, tr("Open Office file"), tr(str(error)))
            return
        self.preview = preview
        self.name.setText(preview.path.name)
        self.title.setText(preview.word.title if preview.word else "")
        self.title.setVisible(bool(self.title.text()))
        self.editor.setReadOnly(preview.word is None)
        self.editor.setPlainText(preview.word.text if preview.word else preview.text)
        if preview.word is not None:
            self.info.setText(tr("Edit the body below. Each line is a Word paragraph."))
        elif preview.limited:
            self.info.setText(tr("Read-only preview. Some content may be beyond the preview limits."))
        else:
            self.info.setText(tr("Read-only preview."))
        self._update_actions()

    def _save(self):
        if self.preview is None or self.preview.word is None:
            return
        source = self.preview.path
        filename, _ = QFileDialog.getSaveFileName(
            self, tr("Export Word copy"), str(source.with_name(f"{source.stem} (edited).docx")), tr("Word document") + " (*.docx)",
            options=QFileDialog.Option.DontConfirmOverwrite)
        if not filename:
            return
        path = Path(filename)
        if not path.suffix:
            path = path.with_suffix(".docx")
        try:
            saved = export_word(self.preview, path, self.editor.toPlainText())
        except DocumentError as error:
            QMessageBox.warning(self, tr("Export Word copy"), tr(str(error)))
        else:
            self.info.setText(tr("Saved a verified Word copy to {name}.", name=saved.name))
