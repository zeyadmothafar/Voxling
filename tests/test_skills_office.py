"""The Office skills.

Most tests run against a fake Office object model injected as the COM layer: no
Office app is started, nothing is shown, no file outside ``tmp_path`` is touched.

The tests marked "real Office" start their OWN invisible instances through
``RealCom(private=True)`` (never the user's running Excel, Word or PowerPoint;
Word and PowerPoint are skipped when they are already open, because Windows would
hand back the user's instance), write only under ``tmp_path``, and quit those
instances at the end. They skip when Office is not installed. Outlook is never
used for real.
"""
from __future__ import annotations

import asyncio
import csv
import ctypes
import datetime as dt
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from voxling.skills import office
from voxling.skills.base import REGISTRY, SkillContext
from voxling.skills.runner import check_args


def run(skill_name: str, ctx: SkillContext, /, **args: Any):
    skill = REGISTRY[skill_name]
    checked, error = check_args(skill.params, args)
    assert not error, error
    return asyncio.run(skill.run(checked, ctx))


@pytest.fixture
def ctx(tmp_path: Path) -> SkillContext:
    (tmp_path / "Documents").mkdir()
    return SkillContext(settings=None, home=tmp_path)


# =========================================================================== a fake Office


class FakeComError(Exception):
    def __init__(self, hresult: int, text: str = "") -> None:
        super().__init__(hresult, text)
        self.hresult = hresult
        self.details = (text, None, None, 0, None) if text else None


class Collection:
    def __init__(self, items: list) -> None:
        self.items = items

    @property
    def Count(self) -> int:
        return len(self.items)

    def Item(self, i: int):
        return self.items[i - 1]

    def __iter__(self):
        return iter(list(self.items))


# ------------------------------------------------------------------ Excel


class FakeFont:
    def __init__(self, rng: "FakeRange") -> None:
        self.__dict__["rng"] = rng

    @property
    def Bold(self) -> bool:
        return all(cell in self.rng.sheet.bold for cell in self.rng.cells())

    @Bold.setter
    def Bold(self, value: bool) -> None:
        for cell in self.rng.cells():
            (self.rng.sheet.bold.add if value else self.rng.sheet.bold.discard)(cell)


class FakeColumns:
    def __init__(self, rng: "FakeRange") -> None:
        self.rng = rng

    @property
    def Count(self) -> int:
        return self.rng.nc

    def AutoFit(self) -> None:
        self.rng.sheet.autofit.append(self.rng.address)


class FakeRange:
    def __init__(self, sheet: "FakeSheet", r: int, c: int, nr: int, nc: int) -> None:
        self.sheet, self.r, self.c, self.nr, self.nc = sheet, r, c, nr, nc

    address = property(lambda self: office.range_address(self.r, self.c, self.nr, self.nc))
    Row = property(lambda self: self.r)
    Column = property(lambda self: self.c)
    Rows = property(lambda self: SimpleNamespace(Count=self.nr))
    Columns = property(lambda self: FakeColumns(self))
    Font = property(lambda self: FakeFont(self))
    Left = property(lambda self: 48.0 * (self.c - 1))
    Top = property(lambda self: 15.0 * (self.r - 1))

    def cells(self):
        return [(r, c) for r in range(self.r, self.r + self.nr) for c in range(self.c, self.c + self.nc)]

    def _get(self):
        grid = tuple(tuple(self.sheet.grid.get((r, c)) for c in range(self.c, self.c + self.nc))
                     for r in range(self.r, self.r + self.nr))
        return grid[0][0] if (self.nr, self.nc) == (1, 1) else grid

    @property
    def Value2(self):
        return self._get()

    @Value2.setter
    def Value2(self, value) -> None:
        self.sheet.writes.append(self.address)
        if isinstance(value, (list, tuple)):
            assert len(value) == self.nr and all(len(row) == self.nc for row in value)
            for i, row in enumerate(value):
                for j, v in enumerate(row):
                    self.sheet.set(self.r + i, self.c + j, v)
        else:
            for cell in self.cells():
                self.sheet.set(*cell, value)

    def Value(self):
        return self._get()

    @property
    def Formula(self):
        if self.address in self.sheet.formulas:
            return self.sheet.formulas[self.address]
        f = self.sheet.cell_formulas
        grid = tuple(tuple(f.get((r, c), self.sheet.grid.get((r, c), "")) for c in range(self.c, self.c + self.nc))
                     for r in range(self.r, self.r + self.nr))
        return grid[0][0] if (self.nr, self.nc) == (1, 1) else grid

    @property
    def CurrentRegion(self) -> "FakeRange":
        """Excel's current region: grown while a filled cell touches it (diagonals too)."""
        r1, c1, r2, c2 = self.r, self.c, self.r, self.c
        while True:
            near = [(r, c) for r, c in self.sheet.grid if r1 - 1 <= r <= r2 + 1 and c1 - 1 <= c <= c2 + 1]
            g = (min([r1] + [r for r, _ in near]), min([c1] + [c for _, c in near]),
                 max([r2] + [r for r, _ in near]), max([c2] + [c for _, c in near]))
            if g == (r1, c1, r2, c2):
                return FakeRange(self.sheet, r1, c1, r2 - r1 + 1, c2 - c1 + 1)
            r1, c1, r2, c2 = g

    @Formula.setter
    def Formula(self, value: str) -> None:
        self.sheet.formulas[self.address] = value
        result = _fake_aggregate(self.sheet, value)
        for i, cell in enumerate(self.cells()):
            self.sheet.set(*cell, float(i) if result is None else result)  # stands in for the computed results

    @property
    def NumberFormat(self):
        return self.sheet.formats.get(self.address)

    @NumberFormat.setter
    def NumberFormat(self, value: str) -> None:
        self.sheet.formats[self.address] = value


_AGGREGATES = {"SUM": sum, "AVERAGE": lambda v: sum(v) / len(v), "COUNT": lambda v: float(len(v)), "MIN": min,
               "MAX": max}


def _fake_aggregate(sheet: "FakeSheet", formula: Any) -> float | None:
    """=SUM(B2:B13) and its kind, worked out like Excel (numbers only); None for any other formula."""
    import re

    m = re.fullmatch(r"=(SUM|AVERAGE|COUNT|MIN|MAX)\(([A-Z]+\d+:[A-Z]+\d+)\)", str(formula or ""))
    if not m:
        return None
    rng = sheet.Range(m.group(2))
    values = [float(v) for v in (sheet.grid.get(c) for c in rng.cells())
              if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return float(_AGGREGATES[m.group(1)](values)) if values or m.group(1) in ("SUM", "COUNT") else 0.0


class FakeSort:
    """Worksheet.Sort, or a table's own (``table`` set: it sorts the table's range)."""

    def __init__(self, sheet: "FakeSheet", table: Any = None) -> None:
        self.sheet, self.table, self.fields, self.range, self.Header, self.MatchCase = sheet, table, [], None, 2, True
        self.Orientation = 1
        self.SortFields = SimpleNamespace(Clear=self.fields.clear, Add=lambda key, on, order: self.fields.append((key, order)))

    def SetRange(self, rng: FakeRange) -> None:
        self.range = rng

    def Apply(self) -> None:
        rng = self.table.Range if self.table is not None else self.range
        sheet = self.sheet
        first = rng.r + (1 if self.Header == office._XL_YES else 0)
        cols = range(rng.c, rng.c + rng.nc)
        rows = [[(sheet.grid.get((r, c)), sheet.cell_formulas.get((r, c))) for c in cols]
                for r in range(first, rng.r + rng.nr)]
        for key, order in reversed(self.fields):  # stable sorts, last key first
            k = key.c - rng.c
            filled = [row for row in rows if row[k][0] is not None]
            filled.sort(key=lambda row: (isinstance(row[k][0], str), row[k][0]), reverse=order == office._XL_DESCENDING)
            rows = filled + [row for row in rows if row[k][0] is None]  # blanks last either way
        for i, row in enumerate(rows):
            for j, (v, f) in enumerate(row):
                sheet.set(first + i, rng.c + j, v)
                if f is None:
                    sheet.cell_formulas.pop((first + i, rng.c + j), None)
                else:
                    sheet.cell_formulas[(first + i, rng.c + j)] = f
        sheet.sorted = (self.fields[0][0].address, self.fields[0][1])
        sheet.sorts.append((rng.address, [(key.address, order) for key, order in self.fields], self.Header))


class FakeListColumn:
    _CODES = {1: "SUM", 2: "AVERAGE", 4: "COUNT", 5: "MIN", 6: "MAX"}

    def __init__(self, table: "FakeTable", index: int) -> None:
        self.table, self.Index, self._calc = table, index, 0

    @property
    def TotalsCalculation(self) -> int:
        return self._calc

    @TotalsCalculation.setter
    def TotalsCalculation(self, calc: int) -> None:
        self._calc = calc
        t = self.table
        body, col = t.DataBodyRange, t.Range.c + self.Index - 1
        cell = (body.r + body.nr, col)
        t.sheet.cell_formulas.pop(cell, None)
        t.sheet.set(*cell, None)
        if calc in self._CODES:
            column = office.range_address(body.r, col, body.nr, 1)
            code = {1: 109, 2: 101, 4: 102, 5: 105, 6: 104}[calc]
            t.sheet.cell_formulas[cell] = f"=SUBTOTAL({code},{column})"
            t.sheet.set(*cell, _fake_aggregate(t.sheet, f"={self._CODES[calc]}({column})"))


class FakeTable:
    def __init__(self, sheet: "FakeSheet", name: str, rng: FakeRange, has_header: int, link: Any) -> None:
        self.sheet, self.Name, self.Range, self.TableStyle, self.header, self.link = sheet, name, rng, "", has_header, link
        self.ShowHeaders = True  # Excel adds a header row above data that had none
        self.Sort = FakeSort(sheet, self)
        self._totals = False
        self.columns = [FakeListColumn(self, i + 1) for i in range(rng.nc)]

    ListColumns = property(lambda self: Collection(self.columns))

    @property
    def ShowTotals(self) -> bool:
        return self._totals

    @ShowTotals.setter
    def ShowTotals(self, on: bool) -> None:
        if bool(on) == self._totals:
            return
        rng = self.Range
        self._totals = bool(on)
        self.Range = FakeRange(rng.sheet, rng.r, rng.c, rng.nr + (1 if on else -1), rng.nc)
        if on:  # like Excel: "Total" in the first column, a total in the last one
            self.sheet.set(rng.r + rng.nr, rng.c, "Total")
            self.columns[-1].TotalsCalculation = 1

    @property
    def DataBodyRange(self) -> FakeRange:
        rng = self.Range
        return FakeRange(rng.sheet, rng.r + 1, rng.c, rng.nr - 1 - self._totals, rng.nc)


class FakeChart:
    def __init__(self, parent) -> None:
        self.Parent, self.source, self.HasTitle, self.ChartType = parent, None, False, None
        self.ChartTitle = SimpleNamespace(Text="")

    def SetSourceData(self, rng: FakeRange) -> None:
        self.source = rng.address


class FakeSheet:
    def __init__(self, book: "FakeBook", name: str) -> None:
        self.book, self.Name = book, name
        self.grid: dict[tuple[int, int], Any] = {}
        self.writes: list[str] = []
        self.formulas: dict[str, str] = {}
        self.formats: dict[str, str] = {}
        self.bold: set = set()
        self.autofit: list[str] = []
        self.tables: list = []
        self.charts: list = []
        self.cell_formulas: dict[tuple[int, int], str] = {}  # formulas of single cells, by (row, column)
        self.sorted = None
        self.sorts: list = []
        self.Sort = FakeSort(self)

    def set(self, r: int, c: int, v: Any) -> None:
        if v is None:
            self.grid.pop((r, c), None)
        else:
            self.grid[(r, c)] = v

    def Range(self, address: str) -> FakeRange:
        return FakeRange(self, *office.parse_range(address))

    @property
    def UsedRange(self) -> FakeRange:
        if not self.grid:
            return FakeRange(self, 1, 1, 1, 1)
        rows = [r for r, _ in self.grid]
        cols = [c for _, c in self.grid]
        return FakeRange(self, min(rows), min(cols), max(rows) - min(rows) + 1, max(cols) - min(cols) + 1)

    @property
    def ListObjects(self):
        sheet = self

        class Tables(Collection):
            def Add(self, source_type, rng, link, has_header):
                table = FakeTable(sheet, f"Table{len(sheet.tables) + 1}", rng, has_header, link)
                sheet.tables.append(table)
                return table

        return Tables(self.tables)

    @property
    def Shapes(self):
        sheet = self

        def add_chart(style, kind, left, top, width, height):
            shape = SimpleNamespace(Name=f"Chart {len(sheet.charts) + 1}", position=(left, top, width, height))
            shape.Chart = FakeChart(shape)
            shape.Chart.ChartType = kind
            sheet.charts.append(shape)
            return shape

        return SimpleNamespace(AddChart2=add_chart)

    def Activate(self) -> None:
        self.book.ActiveSheet = self

    def Copy(self) -> None:
        app = self.book.app
        copy = app.add_book()
        copy.sheets[0].grid = dict(self.grid)
        app.ActiveWorkbook = copy

    def ExportAsFixedFormat(self, kind: int, path: str) -> None:
        Path(path).write_text("pdf of one sheet")


class FakeBook:
    def __init__(self, app: "FakeExcel", name: str) -> None:
        self.app, self.Name, self.Path, self.Saved = app, name, "", True
        self.sheets = [FakeSheet(self, "Sheet1")]
        self.ActiveSheet = self.sheets[0]
        self.saved_as: list = []

    FullName = property(lambda self: str(Path(self.Path) / self.Name) if self.Path else self.Name)
    Windows = property(lambda self: Collection([SimpleNamespace(Hwnd=4242)]))

    @property
    def Worksheets(self):
        book = self

        class Sheets(Collection):
            def Add(self, before, after):
                sheet = FakeSheet(book, f"Sheet{len(book.sheets) + 1}")
                book.sheets.insert(book.sheets.index(after) + 1, sheet)
                return sheet

        return Sheets(self.sheets)

    def SaveAs(self, path: str, file_format: int) -> None:
        if file_format in (office._XL_CSV_UTF8, office._XL_CSV):
            with open(path, "w", newline="", encoding="utf-8") as fh:
                rng = self.ActiveSheet.UsedRange
                csv.writer(fh).writerows([list(row) for row in rng.Value()])
        else:
            Path(path).write_text("xlsx")
        self.saved_as.append((path, file_format, self.app.DisplayAlerts))
        self.Path, self.Name = str(Path(path).parent), Path(path).name

    def ExportAsFixedFormat(self, kind: int, path: str) -> None:
        Path(path).write_text("pdf")

    def Save(self) -> None:
        self.saved_as.append(("in place", None, self.app.DisplayAlerts))

    def Close(self, save_changes) -> None:
        self.app.books.remove(self)
        if self.app.ActiveWorkbook is self:
            self.app.ActiveWorkbook = self.app.books[-1] if self.app.books else None

    def Activate(self) -> None:
        self.app.ActiveWorkbook = self


class FakeExcel:
    def __init__(self, busy: int = 0) -> None:
        self.busy = busy  # how many calls are rejected first, like Excel in cell-edit mode
        self.Visible, self.UserControl, self.ScreenUpdating, self.DisplayAlerts = False, False, True, True
        self.AutomationSecurity, self.WindowState, self.Hwnd = 1, office._XL_NORMAL, 4242
        self.books: list[FakeBook] = []
        self.ActiveWorkbook: FakeBook | None = None
        self.ActiveCell = None
        self.opened: list = []
        self.WorksheetFunction = SimpleNamespace(CountA=lambda rng: sum(1 for cell in rng.cells() if cell in rng.sheet.grid))

    @property
    def Name(self) -> str:
        if self.busy:
            self.busy -= 1
            raise FakeComError(0x80010001)
        return "Microsoft Excel"

    def add_book(self, name: str | None = None) -> FakeBook:
        book = FakeBook(self, name or f"Book{len(self.books) + 1}")
        self.books.append(book)
        self.ActiveWorkbook = book
        return book

    @property
    def Workbooks(self):
        app = self

        class Books(Collection):
            def Add(self):
                return app.add_book()

            def Open(self, path, update_links):
                app.opened.append((path, update_links, app.AutomationSecurity))
                book = app.add_book(Path(path).name)
                book.Path = str(Path(path).parent)
                return book

        return Books(self.books)


# ------------------------------------------------------------------ Word


class FakeDoc:
    def __init__(self, app: "FakeWord", name: str) -> None:
        self.app, self.Name, self.Path = app, name, ""
        self.paras: list[list] = [["", -1]]  # [text, style]; a new document has one empty paragraph
        self.find_calls: list = []
        self.saved: list = []

    FullName = property(lambda self: str(Path(self.Path) / self.Name) if self.Path else self.Name)

    def _text(self) -> str:
        return "".join(p[0] + "\r" for p in self.paras)

    def _set_text(self, text: str, keep_styles: int = 0) -> None:
        old = self.paras
        parts = text.split("\r")
        self.paras = [[t, old[i][1] if i < keep_styles else old[-1][1]] for i, t in enumerate(parts)]

    @property
    def Content(self):
        doc = self

        class Content:
            @property
            def End(self):
                return len(doc._text())

            @property
            def Text(self):
                return doc._text()

            @Text.setter
            def Text(self, value):
                doc._set_text(value)

            def InsertAfter(self, text):
                n = len(doc.paras)
                doc._set_text(doc._text()[:-1] + text, keep_styles=n)

            @property
            def Find(self):
                def execute(find, case, whole, wild, sounds, forms, forward, wrap, fmt_, repl, mode):
                    if mode == 0:  # wdReplaceNone: only a search (the skill reading its replace back)
                        text = find.replace("^^", "^")
                        return any((text in p[0]) if case else (text.casefold() in p[0].casefold())
                                   for p in doc.paras)
                    doc.find_calls.append((find, case, whole, repl, mode))
                    for p in doc.paras:
                        p[0] = p[0].replace(find.replace("^^", "^"), repl.replace("^^", "^"))
                    return True

                return SimpleNamespace(ClearFormatting=lambda: None, Execute=execute,
                                       Replacement=SimpleNamespace(ClearFormatting=lambda: None))

        return Content()

    def _start(self, i: int) -> int:
        return sum(len(p[0]) + 1 for p in self.paras[: i - 1])

    @property
    def Paragraphs(self):
        doc = self

        class Para:
            def __init__(self, i):
                self.i = i
                self.Range = SimpleNamespace(Start=doc._start(i))

            @property
            def Style(self):
                return doc.paras[self.i - 1][1]

            @Style.setter
            def Style(self, value):
                doc.paras[self.i - 1][1] = value

        class Paras:
            Count = len(doc.paras)

            def Item(self, i):
                return Para(i)

        return Paras()

    def Range(self, start: int, end: int):
        doc = self

        class R:
            def __setattr__(self, name, value):
                assert name == "Style"
                for i in range(1, len(doc.paras) + 1):
                    if doc._start(i) >= start:
                        doc.paras[i - 1][1] = value

        return R()

    def SaveAs2(self, path, file_format):
        Path(path).write_text("docx")
        self.saved.append((path, file_format, self.app.DisplayAlerts))
        self.Path, self.Name = str(Path(path).parent), Path(path).name

    def ExportAsFixedFormat(self, path, file_format):
        Path(path).write_text("pdf")
        self.saved.append((path, file_format, self.app.DisplayAlerts))

    def Save(self):
        self.saved.append(("in place", None, self.app.DisplayAlerts))

    def Activate(self):
        self.app.ActiveDocument = self


class FakeWord:
    def __init__(self) -> None:
        self.Name, self.Visible, self.DisplayAlerts, self.AutomationSecurity = "Microsoft Word", False, -1, 1
        self.docs: list[FakeDoc] = []
        self.ActiveDocument = None
        self.ActiveWindow = SimpleNamespace(Hwnd=777, WindowState=0)
        self.activated = 0

    def Activate(self):
        self.activated += 1

    @property
    def Documents(self):
        app = self

        class Docs(Collection):
            def Add(self):
                doc = FakeDoc(app, f"Document{len(app.docs) + 1}")
                app.docs.append(doc)
                app.ActiveDocument = doc
                return doc

        return Docs(self.docs)


# ------------------------------------------------------------------ PowerPoint and Outlook


# Where a 960 x 540 slide's placeholders sit: left, top, width, height (title, centred title, body, subtitle).
_PLACES = {1: (48, 30, 864, 100), 3: (72, 170, 816, 120), 2: (48, 140, 864, 360), 4: (120, 300, 720, 80)}


class FakeTags:
    """PowerPoint's tags: names in capitals, "" for one that is not there, Add replaces."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def Add(self, name, value):
        self.values[str(name).upper()] = str(value)

    def Item(self, name):
        return self.values.get(str(name).upper(), "")


class FakePptText:
    def __init__(self, kind=None, place=(0, 0, 100, 40)):
        self.Tags, self.Visible = FakeTags(), office._MSO_TRUE
        self.Name = "Text placeholder" if kind else "Text box"
        self.Type = office._MSO_PLACEHOLDER if kind else 17
        self.PlaceholderFormat = SimpleNamespace(Type=kind)
        self.HasTextFrame, self.HasTable = office._MSO_TRUE, office._MSO_FALSE
        self.Left, self.Top, self.Width, self.Height = _PLACES.get(kind, place)
        self.TextFrame2 = SimpleNamespace(AutoSize=0)
        self.Fill = SimpleNamespace(Visible=office._MSO_FALSE, Solid=lambda: None, ForeColor=SimpleNamespace(RGB=None),
                                    Transparency=0.0)
        font = SimpleNamespace(Color=SimpleNamespace(RGB=None))
        paragraph = SimpleNamespace(TextDirection=None, Alignment=None, Bullet=SimpleNamespace(Visible=0))
        text = SimpleNamespace(Text="", Font=font, ParagraphFormat=paragraph)
        self.TextFrame = SimpleNamespace(HasText=office._MSO_TRUE, TextRange=text)


class FakePptPicture:
    Type, HasTextFrame, HasTable = 13, office._MSO_FALSE, office._MSO_FALSE

    def __init__(self, width=1200, height=600):
        self._width, self.Height = width, height
        self.LockAspectRatio = office._MSO_FALSE
        self.Name, self.Left, self.Top = "Picture", 0, 0
        self.Tags, self.Visible, self.AlternativeText = FakeTags(), office._MSO_TRUE, ""

    @property
    def Width(self):
        return self._width

    @Width.setter
    def Width(self, width):
        if self.LockAspectRatio == office._MSO_TRUE:
            self.Height *= width / self._width
        self._width = width


class FakePptShapes(Collection):
    picture_size = (1200, 600)  # what PowerPoint makes of the next picture, before any scaling (None: the file's own)
    picture_class = FakePptPicture

    def __init__(self, layout):
        kinds = {office._PP_LAYOUT_TITLE: (3, 4), office._PP_LAYOUT_TEXT: (1, 2),
                 office._PP_LAYOUT_TITLE_ONLY: (1,), office._PP_LAYOUT_BLANK: ()}[layout]
        super().__init__([FakePptText(kind) for kind in kinds])
        self.Placeholders = Collection(list(self.items))
        self.pictures = []

    def AddTextbox(self, orientation, left, top, width, height):
        assert orientation == office._MSO_HORIZONTAL_TEXT
        shape = FakePptText(place=(left, top, width, height))
        self.items.append(shape)
        return shape

    def AddPicture(self, path, link, save, left, top, width, height):
        size = self.picture_size
        if size is None:  # as PowerPoint does: the file's own size, in points
            with Image.open(path) as image:
                size = (image.width * 0.75, image.height * 0.75)
        picture = self.picture_class(*size)
        picture.path = path
        picture.Delete = lambda: self.items.remove(picture)
        self.items.append(picture)
        self.pictures.append((path, link, save, left, top, width, height, picture))
        return picture


def _fake_background():
    return SimpleNamespace(Fill=SimpleNamespace(Solid=lambda: None, ForeColor=SimpleNamespace(RGB=None)))


def _fake_notes():
    """A slide's notes page: the slide's picture, then the box the notes are written in."""
    return SimpleNamespace(Shapes=Collection([SimpleNamespace(Type=office._MSO_PLACEHOLDER,
                                                              PlaceholderFormat=SimpleNamespace(Type=1),
                                                              HasTextFrame=office._MSO_FALSE), FakePptText(2)]))


class FakePowerPoint:
    def __init__(self) -> None:
        self.Name, self.Visible, self.DisplayAlerts, self.HWND = "Microsoft PowerPoint", 0, 2, 999
        self.decks: list = []
        self.ActivePresentation = None
        self.undo_entries = 0

    def StartNewUndoEntry(self):
        self.undo_entries += 1

    @property
    def Presentations(self):
        app = self

        class Decks(Collection):
            def Add(self, with_window):
                slides: list = []

                class Slides(Collection):
                    def Add(self, index, layout):
                        slide = SimpleNamespace(layout=layout, Shapes=FakePptShapes(layout), SlideIndex=index,
                                                Background=_fake_background(), FollowMasterBackground=office._MSO_TRUE,
                                                Tags=FakeTags(), NotesPage=_fake_notes())
                        slide.Delete = lambda: slides.remove(slide)
                        slides.insert(index - 1, slide)
                        return slide

                name = f"Presentation{len(app.decks) + 1}"
                theme_colors = {index: SimpleNamespace(RGB=None) for index in office._THEME_COLORS.values()}
                color_scheme = SimpleNamespace(Colors=theme_colors.__getitem__)
                text_styles = Collection([
                    SimpleNamespace(Levels=Collection([FakePptText().TextFrame.TextRange for _ in range(5)]))
                    for _ in office._PP_TEXT_STYLES
                ])
                master = SimpleNamespace(Theme=SimpleNamespace(ThemeColorScheme=color_scheme),
                                         Background=_fake_background(), TextStyles=text_styles)
                deck = SimpleNamespace(Name=name, FullName=name, Path="", with_window=with_window,
                                       slides=slides, Slides=Slides(slides),
                                       Designs=Collection([SimpleNamespace(SlideMaster=master)]),
                                       PageSetup=SimpleNamespace(SlideWidth=960, SlideHeight=540))
                app.decks.append(deck)
                app.ActivePresentation = deck
                return deck

        return Decks(self.decks)


class FakeMail:
    def __init__(self) -> None:
        self.To = self.CC = self.BCC = self.Subject = self.Body = ""
        self.files: list[str] = []
        self.Attachments = SimpleNamespace(Add=self.files.append)
        self.displays = []

    def Display(self, modal):
        self.displays.append((modal, self.To, self.CC, self.Subject, self.Body, list(self.files)))

    def Send(self):  # pragma: no cover - the skill must never get here
        raise AssertionError("a draft was sent")


class FakeOutlook:
    Name = "Outlook"

    def __init__(self) -> None:
        self.mails: list[FakeMail] = []

    def CreateItem(self, kind):
        assert kind == 0
        mail = FakeMail()
        self.mails.append(mail)
        return mail


class FakeCom(office.ComLayer):
    """Runs jobs inline; ``running`` are the user's open apps, ``factories`` start new ones."""

    def __init__(self, **running: Any) -> None:
        self.running: dict[str, Any] = {getattr(office, k.upper()): v for k, v in running.items()}
        self.factories = {office.EXCEL: FakeExcel, office.WORD: FakeWord, office.POWERPOINT: FakePowerPoint,
                          office.OUTLOOK: FakeOutlook}
        self.not_installed: set[str] = set()
        self.created: list[str] = []
        self.fronted: list[int] = []
        self.calls = 0

    def call(self, fn, timeout):
        self.calls += 1
        return fn()

    def active(self, progid):
        if progid in self.not_installed:
            raise FakeComError(0x800401F3)
        return self.running.get(progid)

    def create(self, progid):
        if progid in self.not_installed:
            raise FakeComError(0x800401F3)
        app = self.factories[progid]()
        self.running[progid] = app
        self.created.append(progid)
        return app

    def front(self, hwnd):
        self.fronted.append(hwnd)


@pytest.fixture
def com():
    layer = FakeCom()
    previous = office.use_com_layer(layer)
    yield layer
    office.use_com_layer(previous)


# =========================================================================== registration and schemas


def test_skills_are_registered_with_strict_schemas():
    names = {n for n in REGISTRY if n.startswith("office.")}
    assert {"office.excel_new", "office.excel_open", "office.excel_fill", "office.excel_read",
            "office.excel_formula_column", "office.excel_table", "office.excel_sort", "office.excel_chart",
            "office.excel_save", "office.excel_list", "office.word_new", "office.word_open", "office.word_append",
            "office.word_replace", "office.word_save", "office.ppt_new", "office.ppt_save",
            "office.outlook_draft"} <= names
    for name in names:
        skill = REGISTRY[name]
        assert skill.group == "office" and skill.summary and skill.params["type"] == "object"
        assert skill.params["additionalProperties"] is False, name
    assert not any("send" in n for n in names)  # nothing here sends mail


def test_summaries_say_which_excel_skill_to_use():
    assert "NEW" in REGISTRY["office.excel_new"].summary and "office.excel_fill" in REGISTRY["office.excel_new"].summary
    assert "ALREADY OPEN" in REGISTRY["office.excel_fill"].summary
    assert "office.excel_new" in REGISTRY["office.excel_fill"].summary


def test_runner_accepts_the_shapes_the_model_sends():
    params = REGISTRY["office.excel_new"].params
    for args in ({"generate": True}, {"generate": "sales"}, {"columns": ["name", "email", "city", "age"]},
                 {"generate": {"kind": "customers", "rows": 10}, "columns": ["name", "email"]},
                 {"values": [["Name", "Age"], ["Ana", 31]], "sheet": "People"}):
        assert check_args(params, args)[1] == "", args
    assert "no \"bogus\"" in check_args(params, {"bogus": 1})[1]
    assert check_args(params, {"generate": {"kind": "customers", "extra": 1}})[1]


# =========================================================================== range maths and values


def test_columns_and_cells():
    assert [office.col_number(x) for x in ("A", "z", "AA", "AZ", "BA", "XFD")] == [1, 26, 27, 52, 53, 16384]
    assert [office.col_letters(n) for n in (1, 26, 27, 52, 53, 702, 703, 16384)] == \
        ["A", "Z", "AA", "AZ", "BA", "ZZ", "AAA", "XFD"]
    assert office.parse_cell("B3") == (3, 2)
    assert office.parse_cell("$c$10") == (10, 3)
    for bad in ("", "3B", "A0", "XFE1", "A1048577", "A1:B2", "Sheet1!A1"):
        with pytest.raises(office.OfficeError):
            office.parse_cell(bad)


def test_ranges():
    assert office.range_address(1, 1, 51, 4) == "A1:D51"
    assert office.range_address(3, 2, 1, 1) == "B3"
    assert office.range_address(5, 26, 2, 2) == "Z5:AA6"
    assert office.parse_range("A1:D51") == (1, 1, 51, 4)
    assert office.parse_range("D51:A1") == (1, 1, 51, 4)
    assert office.parse_range("c5") == (5, 3, 1, 1)
    with pytest.raises(office.OfficeError):
        office.range_address(1048576, 1, 2, 1)  # past the last row
    with pytest.raises(office.OfficeError):
        office.range_address(1, 16384, 1, 2)  # past the last column
    with pytest.raises(office.OfficeError):
        office.parse_range("Sheet1!A1:B2")


def test_values_are_rectangular_and_typed():
    rows = office.normalize_rows([["Name", "Age", "Active"], ["Ana", 31], ["Omar", 2.5, True, None]])
    assert rows == [["Name", "Age", "Active", None], ["Ana", 31, None, None], ["Omar", 2.5, True, None]]
    assert office.normalize_rows([["007", "12345678901234567", 3_000_000_000, 10**16]])[0] == \
        ["'007", "'12345678901234567", 3e9, "'" + str(10**16)]
    assert office.normalize_rows([[dt.date(2024, 3, 1)]]) == [[dt.datetime(2024, 3, 1)]]
    for bad in ([], [[{"a": 1}]], [[float("nan")]], [["x" * 40000]], "text"):
        with pytest.raises(office.OfficeError):
            office.normalize_rows(bad)
    with pytest.raises(office.OfficeError):
        office.normalize_rows([[0] * 600])


def test_cells_for_the_model():
    assert office._cell_out(3.0) == 3 and office._cell_out(2.5) == 2.5
    assert office._cell_out(dt.datetime(2024, 3, 1)) == "2024-03-01"
    assert office._cell_out(dt.datetime(2024, 3, 1, 9, 30)) == "2024-03-01T09:30"
    assert office._cell_out("x" * 600).endswith("...")
    error_cell = SimpleNamespace(vt=10, _=SimpleNamespace(scode=0x800A07D7))
    assert office._cell_out(error_cell) == "#DIV/0!"
    assert office._as_2d(5) == ((5,),)
    assert office._as_2d(((1, 2),)) == ((1, 2),)


# =========================================================================== dummy data


def test_generate_is_deterministic_and_shaped():
    rows, formats = office.generate_rows("customers", 50)
    assert len(rows) == 51 and rows[0] == ["Name", "Email", "Age", "City", "Joined", "Spent"]
    assert rows == office.generate_rows("customers", 50)[0]
    assert rows != office.generate_rows("customers", 50, seed=2)[0]
    assert all(r[1].endswith("@example.com") for r in rows[1:])
    assert formats == {4: "yyyy-mm-dd", 5: "#,##0.00"}
    for kind in office.GENERATE_KINDS:
        rows, _ = office.generate_rows(kind, 3)
        assert len(rows) == 4 and len({len(r) for r in rows}) == 1


def test_generate_columns_pick_and_order():
    rows, formats = office.generate_rows("", 3, columns=["name", "email", "city", "age"])
    assert rows[0] == ["Name", "Email", "City", "Age"] and formats == {}
    assert isinstance(rows[1][3], int)
    rows, formats = office.generate_rows("sales", 2, top=3, left=2, columns=["product", "qty", "price", "total"])
    assert rows[0] == ["Product", "Units", "Unit Price", "Total"]
    assert rows[1][3] == "=C4*D4" and rows[2][3] == "=C5*D5"  # the formula follows the chosen columns
    assert formats == {2: "#,##0.00", 3: "#,##0.00"}
    rows, _ = office.generate_rows("sales", 1, columns=["product", "total"])
    assert isinstance(rows[1][1], float)  # no Units column to point at: a plain number
    with pytest.raises(office.OfficeError, match="no favourite colour column"):
        office.resolve_generate(True, ["name", "favourite colour"])


def test_generate_accepts_true_and_kind_names():
    assert office.resolve_generate(True) == ("customers", 10, 1, ["Name", "Email", "Age", "City", "Joined", "Spent"])
    assert office.resolve_generate("staff")[0] == "employees"
    assert office.resolve_generate({}, ["product", "category", "stock"])[0] == "products"
    assert office.resolve_generate({"kind": "sales", "rows": 7, "seed": 3})[:3] == ("sales", 7, 3)
    for bad in (5, [1], {"kind": "planets"}, {"rows": 0}, {"rows": 99999}):
        with pytest.raises(office.OfficeError):
            office.resolve_generate(bad)


# =========================================================================== risks


def _risk(name: str, ctx: SkillContext, **args):
    return REGISTRY[name].risk(args, ctx)


def test_creating_and_filling_is_safe(ctx):
    assert _risk("office.excel_new", ctx, generate=True).level == "safe"
    assert _risk("office.excel_fill", ctx, values=[["a", "=SUM(B1:B3)"]]).level == "safe"
    assert _risk("office.word_new", ctx, text="hi").level == "safe"
    assert _risk("office.ppt_new", ctx, slides=[{"title": "x"}]).level == "safe"
    assert _risk("office.outlook_draft", ctx, to=["a@example.com"], subject="hi").level == "safe"


def test_writing_over_data_needs_a_yes(ctx):
    r = _risk("office.excel_fill", ctx, values=[["a"]], replace=True)
    assert (r.level, r.kind) == ("confirm", "files")
    r = _risk("office.excel_formula_column", ctx, header="T", formula="=A2", replace=True)
    assert (r.level, r.kind) == ("confirm", "files")


def test_formulas_that_run_things_are_refused(ctx):
    for bad in ("=cmd|' /C calc'!A0", "=CALL(\"user32\",\"x\")", "=RUN(\"macro\")", "+cmd|'/c x'!A1",
                "=EXEC(\"calc\")", "=REGISTER.ID(\"a\",\"b\")"):
        r = _risk("office.excel_fill", ctx, values=[["x", bad]])
        assert (r.level, r.kind) == ("deny", "command"), bad
    assert _risk("office.excel_new", ctx, values=[["=RUN(\"m\")"]]).level == "deny"
    assert _risk("office.excel_formula_column", ctx, header="H", formula="=RUN(\"m\")").level == "deny"
    r = _risk("office.excel_fill", ctx, values=[["=WEBSERVICE(\"https://example.com/?\"&A1)"]])
    assert (r.level, r.kind) == ("confirm", "network")
    assert _risk("office.excel_fill", ctx, values=[["=A1|B1", "a|b!c"]]).level == "safe"  # not a formula / no DDE


def test_save_risks(ctx, tmp_path):
    docs = tmp_path / "Documents"
    for name, ext in (("office.excel_save", "xlsx"), ("office.word_save", "docx"), ("office.ppt_save", "pptx")):
        assert _risk(name, ctx, path=f"new.{ext}").level == "safe"
        (docs / f"old.{ext}").write_text("x")
        r = _risk(name, ctx, path=f"old.{ext}")
        assert (r.level, r.kind) == ("confirm", "files")
        assert _risk(name, ctx).level == "safe"  # in place: the document's own file asks nothing (20 Dec)
        made = SkillContext(settings=None, home=tmp_path, made=(str(docs / f"old.{ext}"),))
        assert _risk(name, made, path=f"old.{ext}").level == "safe"  # a file Voxling made here: no question
    (docs / "old.pdf").write_text("x")
    assert _risk("office.excel_save", ctx, path="old", format="pdf").level == "confirm"
    windir = Path(office.os.environ.get("SystemRoot", r"C:\Windows"))
    r = _risk("office.excel_save", ctx, path=str(windir / "x.xlsx"))
    assert (r.level, r.kind) == ("confirm", "privacy")  # asked even when system changes are not


def test_save_targets(ctx, tmp_path):
    docs = tmp_path / "Documents"
    allowed = office._EXCEL_SAVE_TYPES
    assert office._save_target("report", None, ctx, allowed) == (docs / "report.xlsx", "xlsx")
    assert office._save_target("report", "csv", ctx, allowed) == (docs / "report.csv", "csv")
    assert office._save_target("Desktop\\r.PDF", None, ctx, allowed) == (tmp_path / "Desktop" / "r.PDF", "pdf")
    for path, kind in (("r.xlsx", "csv"), ("r.xlsm", None), ("r.xlsx", "xlsm")):
        with pytest.raises(office.OfficeError):
            office._save_target(path, kind, ctx, allowed)


def test_describe_is_one_sentence():
    assert REGISTRY["office.excel_new"].describe({"generate": True}) == \
        "Create a new Excel workbook filled with 10 rows of dummy customers (Name, Email, Age, City, Joined, Spent)."
    assert REGISTRY["office.excel_new"].describe({}) == "Create a new Excel workbook."
    assert REGISTRY["office.excel_fill"].describe({"values": [[1, 2], [3]], "sheet": "S"}) == \
        "Fill 2 rows x 2 columns from A1 on sheet S of the active workbook in Excel."
    assert "without sending" in REGISTRY["office.outlook_draft"].describe({"to": ["a@example.com"], "subject": "Hi"})


# =========================================================================== Excel, with the fake


def test_new_workbook_filled_in_one_call(com, ctx):
    r = run("office.excel_new", ctx, generate=True, sheet="Customers")
    assert r.ok, r.summary
    assert r.summary == "Created Book1 and filled A1:F11 on Customers."
    app = com.running[office.EXCEL]
    assert com.created == [office.EXCEL] and app.Visible and app.UserControl  # started here, handed to the user
    ws = app.books[0].sheets[0]
    assert ws.Name == "Customers" and ws.writes == ["A1:F11"]  # one Value2 assignment for every cell
    assert ws.grid[(1, 1)] == "Name" and (1, 6) in ws.bold and (2, 1) not in ws.bold
    assert ws.formats == {"E2:E11": "yyyy-mm-dd", "F2:F11": "#,##0.00"}
    assert ws.autofit == ["A1:F11"] and com.fronted == [4242]
    assert r.data["rows"] == 11 and r.data["columns"] == 6 and "values" not in r.data


def test_new_workbook_with_chosen_columns(com, ctx):
    r = run("office.excel_new", ctx, generate={"rows": 5}, columns=["name", "email", "city", "age"])
    assert r.ok and r.data["range"] == "A1:D6"
    ws = com.running[office.EXCEL].books[0].sheets[0]
    assert [ws.grid[(1, c)] for c in range(1, 5)] == ["Name", "Email", "City", "Age"]


def test_new_workbook_without_data(com, ctx):
    r = run("office.excel_new", ctx)
    assert r.ok and r.summary == "Created Book1 with sheet Sheet1 in Excel."
    assert com.running[office.EXCEL].books[0].sheets[0].writes == []


def test_excel_new_uses_the_running_excel(com, ctx):
    users = FakeExcel()
    users.Visible = True
    users.add_book("Budget.xlsx")
    com.running[office.EXCEL] = users
    r = run("office.excel_new", ctx, values=[["a", 1]])
    assert r.ok and com.created == [] and len(users.books) == 2
    assert users.books[0].sheets[0].grid == {}  # the user's workbook is untouched


def test_fill_the_active_workbook_and_refuse_overwrite(com, ctx):
    app = FakeExcel()
    book = app.add_book("Budget.xlsx")
    book.sheets[0].set(2, 2, "keep me")
    com.running[office.EXCEL] = app
    values = [["Item", "Cost"], ["Rent", 900], ["Food", 300]]
    r = run("office.excel_fill", ctx, values=values)
    assert not r.ok and "already has data" in r.summary and "replace" in r.summary
    assert book.sheets[0].grid == {(2, 2): "keep me"} and book.sheets[0].writes == []
    r = run("office.excel_fill", ctx, values=values, start="D1")
    assert r.ok and r.summary == "Filled D1:E3 on Sheet1 of Budget.xlsx."
    r = run("office.excel_fill", ctx, values=values, replace=True)
    assert r.ok and book.sheets[0].grid[(2, 2)] == 900
    assert com.created == [] and com.fronted == []  # the user's own window is left where it is


def test_fill_a_named_workbook_and_a_new_sheet(com, ctx):
    app = FakeExcel()
    app.add_book("Budget.xlsx")
    other = app.add_book("Report.xlsx")
    app.ActiveWorkbook = app.books[0]
    com.running[office.EXCEL] = app
    r = run("office.excel_fill", ctx, workbook="report", sheet="Q1", values=[[1, 2]])
    assert r.ok and r.data["sheet"] == "Q1" and r.data["workbook"] == "Report.xlsx"
    assert [s.Name for s in other.sheets] == ["Sheet1", "Q1"] and other.ActiveSheet.Name == "Q1"
    r = run("office.excel_fill", ctx, workbook="Nope.xlsx", values=[[1]])
    assert not r.ok and r.summary == "No open workbook is called Nope.xlsx." + " To open a workbook file, use office.excel_open; for a new workbook, office.excel_new."
    r = run("office.excel_fill", ctx, sheet="bad/name", values=[[1]])
    assert not r.ok and "sheet name" in r.summary


def test_fill_needs_values_or_generate(com, ctx):
    r = run("office.excel_fill", ctx)
    assert not r.ok and "generate" in r.summary
    r = run("office.excel_fill", ctx, values=[[1]], generate=True)
    assert not r.ok and "not both" in r.summary
    r = run("office.excel_fill", ctx, values=[[1]], columns=["name"])
    assert not r.ok and "columns" in r.summary
    assert com.calls == 0  # nothing reached Excel


def test_fill_starts_excel_when_nothing_is_open(com, ctx):
    r = run("office.excel_fill", ctx, generate={"kind": "products", "rows": 3})
    assert r.ok and r.data["new_workbook"] and com.created == [office.EXCEL]


def test_busy_excel_is_retried_then_reported(com, ctx, monkeypatch):
    monkeypatch.setattr(office, "BUSY_WAIT_S", 2.0)
    app = FakeExcel(busy=2)
    app.add_book()
    com.running[office.EXCEL] = app
    assert run("office.excel_read", ctx).ok  # two rejections, then it answers
    monkeypatch.setattr(office, "BUSY_WAIT_S", 0.3)
    app.busy = 100
    r = run("office.excel_read", ctx)
    assert not r.ok and "Excel is busy" in r.summary and "dialog box" in r.summary


def test_office_not_installed(com, ctx):
    com.not_installed.add(office.EXCEL)
    r = run("office.excel_new", ctx)
    assert not r.ok and r.summary == "Excel is not installed on this PC."
    r = run("office.excel_list", ctx)
    assert not r.ok and r.summary == "Excel is not installed on this PC."


def test_com_errors_become_plain_sentences(com, ctx, monkeypatch):
    app = FakeExcel()
    app.add_book().sheets[0].set(1, 1, "x")
    com.running[office.EXCEL] = app

    def boom(*_a):
        raise FakeComError(0x800A03EC, "Cannot change part of a merged cell.")

    monkeypatch.setattr(FakeSheet, "ListObjects", property(lambda self: SimpleNamespace(Add=boom, Count=0)))
    r = run("office.excel_table", ctx)
    assert not r.ok and r.summary == "Excel could not do that: Cannot change part of a merged cell."
    assert r.error == r.summary


def test_read_is_capped_and_plain(com, ctx):
    app = FakeExcel()
    ws = app.add_book().sheets[0]
    for r in range(1, 301):
        for c in range(1, 61):
            ws.set(r, c, r * 1000 + c)
    ws.set(1, 1, dt.datetime(2024, 5, 1))
    com.running[office.EXCEL] = app
    r = run("office.excel_read", ctx)
    assert r.ok and r.data["range"] == "A1:AX200" and r.data["truncated"]
    assert r.data["total_range"] == "A1:BH300" and len(r.data["values"]) == 200 and len(r.data["values"][0]) == 50
    assert r.data["values"][0][0] == "2024-05-01" and r.data["values"][1][1] == 2002
    assert "read more with a range" in r.summary
    r = run("office.excel_read", ctx, range="B2")
    assert r.data["values"] == [[2002]] and not r.data["truncated"]


def test_read_empty_sheet_and_closed_excel(com, ctx):
    r = run("office.excel_read", ctx)
    assert not r.ok and r.summary == "Excel is not open. To open a workbook file, use office.excel_open; for a new workbook, office.excel_new." and com.created == []
    app = FakeExcel()
    app.add_book()
    com.running[office.EXCEL] = app
    r = run("office.excel_read", ctx)
    assert r.ok and r.data["values"] == [] and "is empty" in r.summary


def _data_sheet(com) -> FakeSheet:
    app = FakeExcel()
    ws = app.add_book("Data.xlsx").sheets[0]
    rows = [["Name", "Age", "Amount"], ["Ana", 31, 10.0], ["Omar", 25, 30.0], ["Lena", 40, 20.0]]
    for i, row in enumerate(rows, 1):
        for j, v in enumerate(row, 1):
            ws.set(i, j, v)
    ws.bold.update({(1, 1), (1, 2), (1, 3)})
    com.running[office.EXCEL] = app
    return ws


def test_formula_column(com, ctx):
    ws = _data_sheet(com)
    r = run("office.excel_formula_column", ctx, header="Double", formula="=C2*2")
    assert r.ok and r.data["column"] == "D" and r.data["range"] == "D2:D4"
    assert ws.grid[(1, 4)] == "Double" and ws.formulas == {"D2:D4": "=C2*2"} and (1, 4) in ws.bold
    r = run("office.excel_formula_column", ctx, header="Again", formula="=C2*3", column="D")
    assert not r.ok and "already has data" in r.summary
    r = run("office.excel_formula_column", ctx, header="H", formula="C2*2")
    assert not r.ok and "starts with =" in r.summary


def test_table_sort_and_chart(com, ctx):
    ws = _data_sheet(com)
    r = run("office.excel_table", ctx, style="TableStyleMedium2", name="People")
    assert r.ok and r.data["range"] == "A1:C4" and ws.tables[0].TableStyle == "TableStyleMedium2"
    assert ws.tables[0].Name == "People" and ws.tables[0].header == office._XL_YES
    r = run("office.excel_sort", ctx, column="age", order="descending")
    assert r.ok and r.data["column"] == "B" and ws.sorted == ("B2:B4", office._XL_DESCENDING)
    assert [ws.grid[(i, 1)] for i in (2, 3, 4)] == ["Lena", "Ana", "Omar"] and ws.grid[(1, 1)] == "Name"
    r = run("office.excel_sort", ctx, column="C")
    assert r.ok and [ws.grid[(i, 3)] for i in (2, 3, 4)] == [10.0, 20.0, 30.0]
    r = run("office.excel_sort", ctx, column="Height")
    assert not r.ok and r.summary == "No column is called Height."
    r = run("office.excel_chart", ctx, type="line", title="Ages", range="A1:B4")
    assert r.ok and r.data["chart"] == "Chart 1"
    chart = ws.charts[0].Chart
    assert chart.source == "A1:B4" and chart.ChartType == office.CHART_TYPES["line"] and chart.ChartTitle.Text == "Ages"
    assert ws.charts[0].position[0] > 48.0 * 2  # placed right of the data


@pytest.mark.parametrize("args, says", [
    ({}, "To move the chart, give shift_columns"),
    ({"color": "bluish"}, "bluish is not a color Voxling knows"),
    ({"size": "large", "scale": 2}, "not both"),
    ({"scale": 9}, "from 0.2 to 5"),
    ({"width": 5000}, "width is from 120 to 2000 points"),
    ({"height": 10}, "height is from 80 to 1400 points"),
    ({"size": "large", "width": 500}, "not both"),
    ({"move_to": "somewhere nice"}, "cell such as H2"),
    ({"color": "red", "colors": ["blue"]}, "not both"),
])
def test_chart_update_checks_what_it_is_asked_before_excel(com, ctx, args, says):
    r = run("office.excel_chart_update", ctx, **args)
    assert not r.ok and says in r.summary


def test_chart_update_schema_names_its_choices():
    params = REGISTRY["office.excel_chart_update"].params
    for bad in ({"legend": "middle"}, {"size": "huge"}, {"type": "radar"}):
        assert "must be one of" in check_args(params, bad)[1]
    assert not check_args(params, {"move_to": "H2", "colors": ["orange", "#000000"], "legend": "none"})[1]


def test_chart_arguments_models_invent_are_tidied():
    """Gemini sent {"chart": "Chart 1", "style": {"background": "black", "series_color": "orange"}}."""
    args = _normalized("office.excel_chart_update", chart="Chart 1",
                       style={"background": "black", "series_color": "orange"}, position="below data",
                       size="bigger", show_legend=False, theme={"text_color": "white"})
    assert args == {"chart": "Chart 1", "background": "black", "color": "orange", "move_to": "below data",
                    "size": "large", "legend": "none", "text_color": "white"}


@pytest.mark.parametrize("args, plan", [
    ({"move_to": "right"}, {"shift": (0, office.CHART_SHIFT_COLUMNS)}),
    ({"move_to": "a bit more to the right"}, {"shift": (0, office.CHART_SHIFT_COLUMNS)}),
    ({"move_to": "right", "shift_columns": 2}, {"shift": (0, 2)}),
    ({"move_to": "left", "shift_columns": 2}, {"shift": (0, -2)}),
    ({"move_to": "move it down a little"}, {"shift": (office.CHART_SHIFT_ROWS, 0)}),
    ({"move_to": "up and left"}, {"shift": (-office.CHART_SHIFT_ROWS, -office.CHART_SHIFT_COLUMNS)}),
    ({"shift_rows": -4}, {"shift": (-4, 0)}),
    ({"move_to": "below the data"}, {"move_to": "below"}),
    ({"move_to": "next to the data"}, {"move_to": "right"}),
    ({"move_to": "h2"}, {"move_to": "H2"}),
])
def test_a_move_in_a_direction_starts_where_the_chart_is(args, plan):
    """The user's case: "move the chart to the right" became move_to D1, a cell the model guessed, and the
    chart went up; asked again, it went down. A direction now moves it from where it is."""
    assert office._chart_plan(args, creating=False) == plan


@pytest.mark.parametrize("args, says", [
    ({"move_to": "H2", "shift_rows": 3}, "not both"),
    ({"shift_columns": "lots"}, "whole number of rows"),
    ({"move_to": "over there"}, "by a direction (right, left, up, down)"),
])
def test_chart_moves_that_cannot_both_happen_are_refused(args, says):
    with pytest.raises(office.OfficeError) as err:
        office._chart_plan(args, creating=False)
    assert says in str(err.value)


@pytest.mark.parametrize("args, plan", [
    ({"title_position": "center"}, {"title_position": "center"}),
    ({"title_position": "top right"}, {"title_position": "right"}),
    ({"title_position": "Top-Left"}, {"title_position": "left"}),
    ({"title_position": "middle of the plot"}, {"title_position": "middle"}),
    ({"title_position": "top middle"}, {"title_position": "center"}),
    ({"title_position": "centred overlay"}, {"title_position": "overlay"}),
    ({"title_size": 18.2, "title_bold": True}, {"title_size": 18.0, "title_bold": True}),
    ({"x_axis_title": " Month ", "y_axis_title": ""}, {"x_axis_title": "Month", "y_axis_title": ""}),
    ({"data_label_position": "outside end"}, {"data_label_position": "outside_end"}),
    ({"data_label_position": "inside", "data_labels": True}, {"data_label_position": "inside_end", "data_labels": True}),
])
def test_chart_parts_inside_are_planned(args, plan):
    """The user's case: "move the chart title to the center of the chart" had no skill to do it."""
    assert office._chart_plan(args, creating=False) == plan


@pytest.mark.parametrize("args, says", [
    ({"title_position": "somewhere"}, "A chart title goes center"),
    ({"title_size": 200}, "from 6 to 72 points"),
    ({"title_size": "big"}, "from 6 to 72 points"),
    ({"show_title": False, "title_position": "center"}, "Hide the title or place and style it"),
    ({"title": "", "title_bold": True}, "Hide the title or place and style it"),
    ({"data_label_position": "sideways"}, "Data labels go center"),
    ({"data_labels": False, "data_label_position": "center"}, "Hide the data labels or place them"),
    ({"title_size_change": 0}, "Change a chart title's size by some points"),
    ({"title_size": 20, "title_size_change": 4}, "a size or change its size, not both"),
])
def test_chart_parts_that_cannot_be_are_refused(args, says):
    with pytest.raises(office.OfficeError) as err:
        office._chart_plan(args, creating=False)
    assert says in str(err.value)


def test_chart_title_names_models_invent_are_tidied():
    assert _normalized("office.excel_chart_update", title_position="top centre") == {"title_position": "center"}
    assert _normalized("office.excel_chart_update", title_align="center") == {"title_position": "center"}
    assert _normalized("office.excel_chart_update", title_alignment="Right") == {"title_position": "right"}
    assert _normalized("office.excel_chart_update", title={"text": "Sales", "position": "center", "bold": True,
                                                           "font": {"size": 18}}) == {
        "title": "Sales", "title_position": "center", "title_bold": True, "title_size": 18}
    assert _normalized("office.excel_chart_update", title={"position": "middle"}) == {"title_position": "middle"}
    assert _normalized("office.excel_chart_update", style={"title_font_size": 16}, x_axis_label="Month",
                       vertical_axis_title="Units") == {"title_size": 16, "x_axis_title": "Month",
                                                        "y_axis_title": "Units"}
    assert _normalized("office.excel_chart_update", data_labels="outside end") == {
        "data_labels": True, "data_label_position": "outside_end"}
    assert _normalized("office.excel_chart_update", data_labels="none") == {"data_labels": False}
    assert _normalized("office.excel_chart_update", data_labels="show") == {"data_labels": True}
    # Gemini sent {"title_bold": true, "title_size": "larger"} for "make the title bigger and bold"
    assert _normalized("office.excel_chart_update", title_bold=True, title_size="larger") == {
        "title_bold": True, "title_size_change": 4.0}
    assert _normalized("office.excel_chart_update", title_size="-2") == {"title_size_change": -2.0}
    assert _normalized("office.excel_chart_update", title_size="18pt") == {"title_size": 18.0}


def test_chart_schemas_name_the_parts_inside():
    for name in ("office.excel_chart_update", "office.excel_chart"):
        skill = REGISTRY[name]
        props = skill.params["properties"]
        for key in ("title_position", "title_size", "title_bold", "x_axis_title", "y_axis_title",
                    "data_label_position"):
            assert key in props, (name, key)
        assert set(props["title_position"]["enum"]) == {"center", "top", "above", "middle", "left", "right",
                                                        "overlay"}
        assert not check_args(skill.params, {"title_position": "center", "title_size": 18, "title_bold": True,
                                             "data_label_position": "outside_end"})[1]
        assert "must be one of" in check_args(skill.params, {"title_position": "sideways"})[1]
    assert "title_position" in REGISTRY["office.excel_chart_update"].summary
    assert "move the title to the center" in REGISTRY["office.excel_chart_update"].summary


def test_chart_title_place_is_read_from_its_box():
    """Where the result says the title is comes from the title's box in the chart, as Excel reports it."""
    def chart(left, top, width=60.0, height=20.0, shown=True):
        return SimpleNamespace(HasTitle=shown, ChartTitle=SimpleNamespace(Left=left, Top=top, Width=width, Height=height),
                               ChartArea=SimpleNamespace(Width=480.0, Height=288.0))
    assert office._title_where(chart(210, 2)) == "top center"
    assert office._title_where(chart(400, 2)) == "top right"
    assert office._title_where(chart(6, 2)) == "top left"
    assert office._title_where(chart(220, 130)) == "middle center"
    assert office._title_where(chart(210, 2, shown=False)) == ""
    assert office._title_said({"title_position": "center"}, {"title_at": "top center", "title": "x"}) == \
        "The title is now centred at the top of the chart."
    assert office._title_said({"color": "red"}, {"title_at": "top center"}) == ""


@pytest.mark.parametrize("args, plan", [
    ({"move_to": "UP2"}, {"move_to": "UP2"}),  # a cell, not "up"
    ({"move_to": "le5"}, {"move_to": "LE5"}),
    ({"move_to": "right 2"}, {"shift": (0, 2)}),
    ({"move_to": "2 columns to the right"}, {"shift": (0, 2)}),
    ({"move_to": "left5"}, {"shift": (0, -5)}),
    ({"move_to": "down 4 rows and right 1"}, {"shift": (4, 1)}),
    ({"move_to": "right 2", "shift_columns": 6}, {"shift": (0, 6)}),  # the argument wins over the words
    ({"shift_rows": 0, "shift_columns": 2}, {"shift": (0, 2)}),  # zero rows: no move that way
    ({"shift_rows": 0}, {}),
])
def test_audit_chart_moves_read_cells_numbers_and_zero(args, plan):
    """Audit: UP2 was read as "up", "right 2" moved 3 columns, and shift_rows=0 was refused."""
    assert office._chart_plan(args, creating=False) == plan


@pytest.mark.parametrize("args, says", [
    ({"move_to": "right 2.5"}, "whole number"),
    ({"move_to": "right 2 3"}, "next to its direction"),
    ({"move_to": "right 900"}, "up to 100"),
])
def test_audit_chart_move_numbers_that_cannot_be_used_are_refused(args, says):
    with pytest.raises(office.OfficeError) as err:
        office._chart_plan(args, creating=False)
    assert says in str(err.value)


def test_audit_colors_point_by_point_are_capped():
    """Audit: colouring one series point by point made one COM call per point, however many there were."""
    touched = []

    class Point:
        def __init__(self):
            self.Format = SimpleNamespace(Fill=SimpleNamespace(Visible=0, Solid=lambda: touched.append(1),
                                                               ForeColor=SimpleNamespace(RGB=0)))

    points = [Point() for _ in range(office.MAX_CHART_POINTS + 1)]
    series = SimpleNamespace(Points=lambda: SimpleNamespace(Count=len(points), Item=lambda i: points[i - 1]))
    chart = SimpleNamespace(ChartType=5, SeriesCollection=lambda: SimpleNamespace(Count=1, Item=lambda i: series))
    done, failed = office._apply_chart(None, SimpleNamespace(Chart=chart), {"colors": [0xFF, 0xFF00]})
    assert done == [] and len(failed) == 1 and str(office.MAX_CHART_POINTS) in failed[0]
    assert touched == []


def test_color_codes_take_hex_and_basic_names():
    assert office.color_code("#F57C00", "x") == office.color_code("orange", "x") == 0x007CF5
    assert office.color_code("Dark-Grey", "x") == office.color_code("424242", "x")
    with pytest.raises(office.OfficeError):
        office.color_code("#12345", "x")


def test_save_as_xlsx_csv_pdf_and_in_place(com, ctx, tmp_path):
    ws = _data_sheet(com)
    book = ws.book
    r = run("office.excel_save", ctx)
    assert not r.ok and "never been saved" in r.summary
    r = run("office.excel_save", ctx, path="out.xlsx")
    assert r.ok and (tmp_path / "Documents" / "out.xlsx").exists()
    assert book.saved_as[-1][1:] == (office._XL_OPENXML, False)  # alerts off while saving
    assert com.running[office.EXCEL].DisplayAlerts is True  # and back on afterwards
    r = run("office.excel_save", ctx, path="out", format="csv")
    assert r.ok and list(csv.reader(open(tmp_path / "Documents" / "out.csv", encoding="utf-8")))[0] == \
        ["Name", "Age", "Amount"]
    assert len(com.running[office.EXCEL].books) == 1 and book.Name == "out.xlsx"  # the copy was closed
    r = run("office.excel_save", ctx, path="Documents\\out.pdf")
    assert r.ok and (tmp_path / "Documents" / "out.pdf").exists()
    r = run("office.excel_save", ctx)
    assert r.ok and r.summary == "Saved out.xlsx."
    r = run("office.excel_save", ctx, path="nofolder\\x.xlsx")
    assert not r.ok and "does not exist" in r.summary


def test_open_turns_macros_off(com, ctx, tmp_path):
    f = tmp_path / "Documents" / "Budget.xlsm"
    f.write_text("x")
    r = run("office.excel_open", ctx, path="Budget.xlsm")
    assert r.ok, r.summary
    app = com.running[office.EXCEL]
    assert app.opened == [(str(f), 0, office._MSO_FORCE_DISABLE)] and app.AutomationSecurity == 1
    r = run("office.excel_open", ctx, path="Budget.xlsm")
    assert r.ok and r.data["already_open"] and len(app.opened) == 1
    r = run("office.excel_open", ctx, path="missing.xlsx")
    assert not r.ok and "no file" in r.summary
    (tmp_path / "Documents" / "x.exe").write_text("x")
    assert not run("office.excel_open", ctx, path="x.exe").ok


def test_list_workbooks(com, ctx):
    assert run("office.excel_list", ctx).summary == "Excel is not open."
    assert com.created == []  # listing never starts Excel
    app = FakeExcel()
    app.add_book("PERSONAL.XLSB")
    app.add_book("Budget.xlsx").sheets.append(FakeSheet(app.books[1], "Q2"))
    com.running[office.EXCEL] = app
    r = run("office.excel_list", ctx)
    assert r.ok and r.summary == "Excel has 1 workbook open."
    assert r.data["workbooks"] == [{"name": "Budget.xlsx", "path": "", "sheets": ["Sheet1", "Q2"],
                                    "active_sheet": "Sheet1", "saved": True, "active": True}]


def test_nothing_is_logged_from_the_cells(com, ctx, caplog):
    caplog.set_level("DEBUG", logger="voxling.skills")
    run("office.excel_new", ctx, values=[["SECRET-CELL", "token-123"]], sheet="Private")
    run("office.word_new", ctx, text="SECRET-PARAGRAPH")
    assert "SECRET" not in caplog.text and "token-123" not in caplog.text


# =========================================================================== Word, PowerPoint, Outlook with fakes


def test_word_new_with_headings(com, ctx):
    r = run("office.word_new", ctx, paragraphs=[{"style": "Title", "text": "Report"},
                                                {"style": "heading 1", "text": "Intro"},
                                                {"text": "Line one\nLine two"},
                                                {"style": "bullet", "text": "Point"}])
    assert r.ok and r.summary == "Created Document1 in Word with 5 paragraphs."
    doc = com.running[office.WORD].docs[0]
    assert doc.paras == [["Report", -63], ["Intro", -2], ["Line one", -1], ["Line two", -1], ["Point", -49]]
    word = com.running[office.WORD]
    assert word.Visible and word.activated and com.fronted == [777]


def test_word_append_replace_save(com, ctx, tmp_path):
    run("office.word_new", ctx, paragraphs=[{"style": "Heading 1", "text": "Title"}])
    r = run("office.word_append", ctx, text="Hello cat\nThe Cat sat")
    assert r.ok and r.data["paragraphs"] == 2
    doc = com.running[office.WORD].docs[0]
    assert [p[0] for p in doc.paras] == ["Title", "Hello cat", "The Cat sat"]
    assert doc.paras[1][1] == -1  # appended text does not inherit the heading
    r = run("office.word_replace", ctx, find="cat", replace="dog", match_case=True)
    assert r.ok and r.data["replaced"] == 1 and r.summary == "Replaced 1 match in Document1."
    assert doc.find_calls[-1] == ("cat", True, False, "dog", 2)
    r = run("office.word_replace", ctx, find="zebra", replace="x")
    assert r.ok and r.data["replaced"] == 0 and len(doc.find_calls) == 1
    r = run("office.word_save", ctx, path="memo")
    assert r.ok and (tmp_path / "Documents" / "memo.docx").exists()
    assert doc.saved[-1][1:] == (office._WD_FORMAT_DOCX, office._WD_ALERTS_NONE)
    r = run("office.word_save", ctx, path="memo.pdf")
    assert r.ok and doc.saved[-1][1] == office._WD_EXPORT_PDF
    assert com.running[office.WORD].DisplayAlerts == -1


def test_word_needs_an_open_document(com, ctx):
    r = run("office.word_append", ctx, text="x")
    assert not r.ok and r.summary == "Word is not open. To write a new document, use office.word_new; to open a file, office.word_open."
    com.running[office.WORD] = FakeWord()
    r = run("office.word_append", ctx, text="x")
    assert not r.ok and r.summary == "No document is open in Word. To write a new document, use office.word_new; to open a file, office.word_open."
    assert not run("office.word_new", ctx).ok  # no text


def test_powerpoint_slides(com, ctx):
    r = run("office.ppt_new", ctx, slides=[{"title": "Plan", "subtitle": "2025"},
                                           {"title": "Goals", "bullets": ["Grow", "Hire"]},
                                           {"title": "Questions?"}])
    assert r.ok and r.summary == "Created Presentation1 in PowerPoint with 3 slides."
    app = com.running[office.POWERPOINT]
    deck = app.decks[0]
    assert app.Visible == office._MSO_TRUE and deck.with_window == office._MSO_TRUE
    layouts = [s.layout for s in deck.slides]
    assert layouts == [office._PP_LAYOUT_TITLE, office._PP_LAYOUT_TEXT, office._PP_LAYOUT_TITLE_ONLY]
    texts = [[h.TextFrame.TextRange.Text for h in s.Shapes.Placeholders.items] for s in deck.slides]
    assert texts == [["Plan", "2025"], ["Goals", "Grow\rHire"], ["Questions?"]]
    assert not run("office.ppt_new", ctx, slides=[]).ok


def test_powerpoint_update_revises_the_open_deck_and_preserves_unedited_content(com, ctx):
    assert run("office.ppt_new", ctx, slides=[{"title": "Cover", "subtitle": "Keep"},
                                             {"title": "Goals", "bullets": ["Keep this body"]}]).ok
    app = com.running[office.POWERPOINT]
    deck, = app.decks
    cover, goals = deck.slides
    original_picture = FakePptPicture()
    goals.Shapes.items.append(original_picture)
    theme = {"background": "#171717", "foreground": "#FFFFFF", "accent": "#F57C00"}
    result = run("office.ppt_update", ctx, presentation=deck.Name, slide_count=4, rtl=True, theme=theme,
                 slides=[{"number": 2, "title": "الأهداف"}, {"number": 3, "title": "النتائج", "bullets": ["النمو"]}])
    assert result.ok, result.summary
    assert app.decks == [deck] and deck.slides[:2] == [cover, goals]
    assert result.data == {"presentation": deck.Name, "slides": 4, "slides_updated": [2, 3], "added": 2, "removed": 0}
    assert app.undo_entries == 1 and deck.LayoutDirection == office._PP_DIRECTION_RTL
    assert deck.slides[3].layout == office._PP_LAYOUT_BLANK
    title, body = [shape.TextFrame.TextRange for shape in goals.Shapes.Placeholders]
    assert (title.Text, body.Text) == ("الأهداف", "Keep this body")
    assert title.Font.Color.RGB == 0x007CF5 and body.Font.Color.RGB == 0xFFFFFF
    for slide in deck.slides:
        assert slide.FollowMasterBackground == office._MSO_FALSE
        assert slide.Background.Fill.ForeColor.RGB == 0x171717
        for shape in slide.Shapes.Placeholders:
            para = shape.TextFrame.TextRange.ParagraphFormat
            assert para.TextDirection == office._PP_DIRECTION_RTL and para.Alignment == office._PP_ALIGN_RIGHT
    assert original_picture in goals.Shapes.items and original_picture.AlternativeText == ""  # not touched
    master = deck.Designs.Item(1).SlideMaster
    assert master.Theme.ThemeColorScheme.Colors(5).RGB == 0x007CF5
    assert cover.Shapes.Placeholders.Item(2).TextFrame.TextRange.Text == "Keep"


def test_powerpoint_update_validates_removal_and_duplicate_numbers_before_editing(com, ctx):
    assert run("office.ppt_new", ctx, slides=[{"title": "First"}, {"title": "Second"}]).ok
    app = com.running[office.POWERPOINT]
    deck, = app.decks
    assert not run("office.ppt_update", ctx, slides=[{"title": "Changed"}], slide_count=1).ok
    assert not run("office.ppt_update", ctx, slides=[{"title": "Changed"}, {"number": 1, "title": "Repeated"}]).ok
    assert deck.Slides.Count == 2 and deck.slides[0].Shapes.Placeholders.Item(1).TextFrame.TextRange.Text == "First"
    assert app.undo_entries == 0
    risk = _risk("office.ppt_update", ctx, slide_count=1, remove_extra=True)
    assert (risk.level, risk.kind) == ("confirm", "delete")
    assert _risk("office.ppt_update", ctx, slide_count=3).level == "safe"
    result = run("office.ppt_update", ctx, slide_count=1, remove_extra=True)
    assert result.ok and result.data["removed"] == 1 and deck.Slides.Count == 1


def test_powerpoint_image_targets_one_selected_slide_and_embeds_the_file(com, ctx, tmp_path):
    path = tmp_path / "Documents" / "visual.png"
    Image.new("RGB", (200, 100)).save(path)
    assert run("office.ppt_new", ctx, slides=[{"title": "One"}, {"title": "Two"}]).ok
    app = com.running[office.POWERPOINT]
    deck, = app.decks
    first, second = deck.slides
    selection = SimpleNamespace(SlideRange=Collection([first, second]))
    app.ActiveWindow = SimpleNamespace(Selection=selection, Presentation=deck)
    assert not run("office.add_image", ctx, app="powerpoint", path=path.name).ok  # selection must be unambiguous
    assert not run("office.add_image", ctx, app="powerpoint", path=path.name, slide=3).ok
    selection.SlideRange = Collection([second])
    result = run("office.add_image", ctx, app="powerpoint", path=path.name, alt_text="Generated graphic")
    assert result.ok and result.data["slide"] == 2 and not first.Shapes.pictures
    original, link, save, _, _, _, _, picture = second.Shapes.pictures[0]
    assert (original, link, save) == (str(path), office._MSO_FALSE, office._MSO_TRUE)
    assert picture.AlternativeText == "Generated graphic"
    assert (picture.Width, picture.Height, picture.Left, picture.Top) == (576, 288, 192, 126)


def test_word_image_collapses_a_copy_of_the_selection(com, ctx, tmp_path):
    path = tmp_path / "Documents" / "visual.png"
    Image.new("RGB", (20, 10)).save(path)
    assert run("office.word_new", ctx, text="Selected text").ok
    doc = com.running[office.WORD].ActiveDocument
    marker = SimpleNamespace(collapsed=False)
    marker.Collapse = lambda direction: setattr(marker, "collapsed", direction == office._WD_COLLAPSE_END)
    doc.ActiveWindow = SimpleNamespace(Selection=SimpleNamespace(Range=SimpleNamespace(Duplicate=marker)))
    picture = SimpleNamespace()
    calls = []

    def add_picture(path, link, save, insertion):
        calls.append((path, link, save, insertion is marker and marker.collapsed))
        return picture

    doc.InlineShapes = SimpleNamespace(AddPicture=add_picture)
    assert run("office.add_image", ctx, app="word", path=path.name, alt_text="Screenshot").ok
    assert calls == [(str(path), False, True, True)] and picture.AlternativeText == "Screenshot"
    assert doc.Content.Text == "Selected text\r"


def test_office_image_validates_file_content_before_automation(com, ctx, tmp_path):
    path = tmp_path / "Documents" / "not-an-image.png"
    path.write_text("test text")
    result = run("office.add_image", ctx, app="powerpoint", path=path.name)
    assert not result.ok and "not a readable image" in result.summary and com.calls == 0


# ------------------------------------------------------------------ pictures on slides


def _pictures(tmp_path: Path, *names: str) -> list[str]:
    for name in names:
        Image.new("RGB", (200, 100), "orange").save(tmp_path / "Documents" / name)
    return list(names)


def _overlap(a: Any, b: Any) -> bool:
    return (a.Left < b.Left + b.Width and b.Left < a.Left + a.Width
            and a.Top < b.Top + b.Height and b.Top < a.Top + a.Height)


def _voxling_pictures(slide: Any) -> list:
    return [s for s in slide.Shapes.items if s.Name == office._PP_IMAGE_NAME]


def _check_slide(slide: Any, alt: str) -> Any:
    """One Voxling picture, its shape kept (the fake makes 2:1 pictures), on the slide, clear of every text."""
    picture, = _voxling_pictures(slide)
    assert picture.AlternativeText == alt and picture.LockAspectRatio == office._MSO_TRUE
    assert picture.Width / picture.Height == pytest.approx(2)
    assert 0 <= picture.Left and picture.Left + picture.Width <= 960
    assert 0 <= picture.Top and picture.Top + picture.Height <= 540
    for shape in slide.Shapes.items:
        if shape.HasTextFrame == office._MSO_TRUE:
            assert not _overlap(shape, picture), shape.Name
    return picture


def test_ppt_new_lays_out_a_picture_on_every_slide_in_one_call(com, ctx, tmp_path):
    a, b, c = _pictures(tmp_path, "a.png", "b.png", "c.png")
    r = run("office.ppt_new", ctx, slides=[
        {"title": "Mars", "subtitle": "The red planet", "image": a},
        {"title": "Facts", "bullets": ["Cold", "Dusty"], "image": b},
        {"title": "حقائق", "bullets": ["بارد"], "image": c, "rtl": True}])
    assert r.ok, r.summary
    assert r.summary == "Created Presentation1 in PowerPoint with 3 slides and 3 pictures."
    assert r.data["images"] == 3 and com.calls == 1
    deck, = com.running[office.POWERPOINT].decks
    cover, facts, arabic = deck.slides
    assert [s.layout for s in deck.slides] == [office._PP_LAYOUT_TITLE_ONLY, office._PP_LAYOUT_TEXT,
                                               office._PP_LAYOUT_TEXT]
    assert [p[0] for s in deck.slides for p in s.Shapes.pictures] == \
        [str(tmp_path / "Documents" / n) for n in (a, b, c)]
    # No bullets: the picture is large, under the title and the subtitle.
    picture = _check_slide(cover, "Mars")
    title, subtitle = cover.Shapes.items[:2]
    assert subtitle.Top == pytest.approx(title.Top + title.Height + 14.4)  # straight under the title
    assert picture.Top >= subtitle.Top + subtitle.Height and picture.Width > 500
    # Bullets: the text on one side, the picture on the other, mirrored for right-to-left text.
    picture = _check_slide(facts, "Facts")
    body = facts.Shapes.items[1]
    assert body.Left + body.Width <= picture.Left and body.TextFrame2.AutoSize == 2
    assert body.TextFrame.TextRange.ParagraphFormat.TextDirection is None  # only slide 3 is right-to-left
    picture = _check_slide(arabic, "حقائق")
    body = arabic.Shapes.items[1]
    assert picture.Left + picture.Width <= body.Left
    assert body.TextFrame.TextRange.ParagraphFormat.TextDirection == office._PP_DIRECTION_RTL
    assert body.TextFrame.TextRange.ParagraphFormat.Alignment == office._PP_ALIGN_RIGHT


def test_tall_pictures_keep_their_shape_and_a_deck_wide_rtl_mirrors_every_slide(com, ctx, tmp_path, monkeypatch):
    monkeypatch.setattr(FakePptShapes, "picture_size", (300, 900))
    a, = _pictures(tmp_path, "tall.png")
    assert run("office.ppt_new", ctx, slides=[{"title": "T", "bullets": ["x"], "image": a}], rtl=True).ok
    slide, = com.running[office.POWERPOINT].decks[0].slides
    picture, = _voxling_pictures(slide)
    body = slide.Shapes.items[1]
    assert picture.Height / picture.Width == pytest.approx(3) and picture.Left + picture.Width <= body.Left
    assert not any(_overlap(s, picture) for s in slide.Shapes.items if s.HasTextFrame == office._MSO_TRUE)


def test_ppt_update_replaces_voxling_pictures_instead_of_stacking(com, ctx, tmp_path):
    a, b, c = _pictures(tmp_path, "a.png", "b.png", "c.png")
    assert run("office.ppt_new", ctx, slides=[{"title": "One"}, {"title": "Two", "bullets": ["x"], "image": a}]).ok
    deck, = com.running[office.POWERPOINT].decks
    second = deck.slides[1]
    users = FakePptPicture()  # the user's own picture stays
    second.Shapes.items.append(users)
    r = run("office.ppt_update", ctx, slides=[{"number": 2, "image": b}, {"number": 3, "title": "Three", "image": c}])
    assert r.ok and r.data["images"] == 2 and r.summary.count("2 pictures placed") == 1, r.summary
    picture = _check_slide(second, "Two")
    assert second.Shapes.pictures[-1][0] == str(tmp_path / "Documents" / b) and users in second.Shapes.items
    assert second.Shapes.items[1].TextFrame.TextRange.Text == "x"  # the text was left as it was
    _check_slide(deck.slides[2], "Three")
    assert picture.Left > second.Shapes.items[1].Left  # left-to-right deck: the picture on the right
    deck.LayoutDirection = office._PP_DIRECTION_RTL  # no rtl given: the deck's own direction decides
    assert run("office.ppt_update", ctx, slides=[{"number": 2, "image": a}]).ok
    picture = _check_slide(second, "Two")
    assert picture.Left + picture.Width <= second.Shapes.items[1].Left


def test_slide_pictures_are_checked_before_powerpoint_is_touched(com, ctx, tmp_path):
    (tmp_path / "Documents" / "fake.png").write_text("not a picture")
    r = run("office.ppt_new", ctx, slides=[{"title": "A", "image": "fake.png"}])
    assert not r.ok and "not a readable image" in r.summary
    r = run("office.ppt_new", ctx, slides=[{"title": "A", "image": "missing.png"}])
    assert not r.ok and "no file" in r.summary
    (tmp_path / "Documents" / "notes.txt").write_text("x")
    assert not run("office.ppt_update", ctx, slides=[{"number": 1, "image": "notes.txt"}]).ok
    assert com.calls == 0


def test_picture_descriptions_and_summaries_tell_the_model_to_pass_every_picture_at_once():
    assert REGISTRY["office.ppt_new"].describe({"slides": [{"title": "a", "image": "x.png"}, {"title": "b"}]}) == \
        "Create a PowerPoint presentation with 2 slides and 1 picture."
    for name in ("office.ppt_new", "office.ppt_update"):
        skill = REGISTRY[name]
        assert "image" in skill.summary and "one call" in skill.summary
        item = skill.params["properties"]["slides"]["items"]
        assert item["properties"]["image"]["type"] == "string" and item["additionalProperties"] is False
    assert "office.ppt_new" in REGISTRY["office.add_image"].summary


def _normalized(name: str, **args: Any) -> dict:
    """What the runner hands the skill: its normalize hook, then the schema check."""
    skill = REGISTRY[name]
    checked, error = check_args(skill.params, skill.normalize(dict(args)))
    assert not error, error
    return checked


def test_add_image_takes_the_near_misses_the_live_model_sends(com, ctx, tmp_path):
    a, = _pictures(tmp_path, "a.png")
    assert _normalized("office.add_image", slide_number=2, image=a) == {"app": "powerpoint", "slide": 2, "path": a}
    assert _normalized("office.add_image", slide_index="3", file=a)["slide"] == 3
    assert _normalized("office.add_image", app="Microsoft PowerPoint", image_path=a)["app"] == "powerpoint"
    assert _normalized("office.add_image", app="Word", path=a)["app"] == "word"
    assert _normalized("office.add_image", document="Report", path=a)["app"] == "word"
    assert run("office.ppt_new", ctx, slides=[{"title": "One"}, {"title": "Two"}]).ok
    args = _normalized("office.add_image", slide_number=2, image=a, alt_text="Mars")
    result = asyncio.run(REGISTRY["office.add_image"].run(args, ctx))
    assert result.ok and result.data["slide"] == 2, result.summary
    slides = _normalized("office.ppt_new", slides=[{"title": "A", "image_path": a}, {"title": "B", "picture": a}])
    assert [s["image"] for s in slides["slides"]] == [a, a]



def test_outlook_draft_is_displayed_never_sent(com, ctx, tmp_path):
    f = tmp_path / "Documents" / "report.pdf"
    f.write_text("x")
    r = run("office.outlook_draft", ctx, to=["a@example.com", "b@example.com"], cc=["c@example.com"],
            subject="Report", body="Hi,\nattached.", attachments=["report.pdf"])
    assert r.ok and "has not been sent" in r.summary
    mail, = com.running[office.OUTLOOK].mails
    assert mail.displays == [
        (False, "a@example.com; b@example.com", "c@example.com", "Report", "Hi,\r\nattached.", [str(f)]),
    ]
    assert r.data == {"to": 2, "cc": 1, "bcc": 0, "attachments": 1}
    r = run("office.outlook_draft", ctx, to=["a@example.com"], attachments=["missing.pdf"])
    assert not r.ok and "no file to attach" in r.summary and len(com.running[office.OUTLOOK].mails) == 1


def test_outlook_draft_has_no_recipient_when_only_drafting_a_summary(com, ctx):
    result = run("office.outlook_draft", ctx, subject="Slide summary", body="The goals are growth and hiring.")
    assert result.ok
    mail, = com.running[office.OUTLOOK].mails
    assert mail.displays == [(False, "", "", "Slide summary", "The goals are growth and hiring.", [])]


def test_outlook_unavailable_before_a_draft_is_created(com, ctx):
    com.not_installed.add(office.OUTLOOK)
    result = run("office.outlook_draft", ctx, subject="Slide summary", body="Summary")
    assert not result.ok and "Classic Outlook is unavailable" in result.summary
    assert result.data == {"draft_state": "unavailable"}
    assert com.running == {} and com.created == []


def test_outlook_does_not_display_a_draft_if_filling_it_fails(com, ctx, tmp_path, monkeypatch):
    attachment = tmp_path / "Documents" / "summary.pdf"
    attachment.write_text("test file")
    original_create = FakeOutlook.CreateItem

    def fail_attachment(_path):
        raise FakeComError(0x80004005)

    def create_mail(app, kind):
        mail = original_create(app, kind)
        mail.Attachments.Add = fail_attachment
        return mail

    monkeypatch.setattr(FakeOutlook, "CreateItem", create_mail)
    result = run("office.outlook_draft", ctx, body="Summary", attachments=[attachment.name])
    assert not result.ok and result.data == {"draft_state": "not_displayed"}
    mail, = com.running[office.OUTLOOK].mails
    assert mail.displays == []


def test_outlook_draft_display_failure_may_have_opened_the_window(com, ctx, monkeypatch):
    display = FakeMail.Display

    def fail_after_display(mail, modal):
        display(mail, modal)
        raise FakeComError(0x800706BE)

    monkeypatch.setattr(FakeMail, "Display", fail_after_display)
    result = run("office.outlook_draft", ctx, subject="Slide summary", body="Summary")
    assert not result.ok and result.data == {"draft_state": "uncertain"}
    assert "before opening another" in result.summary
    mail, = com.running[office.OUTLOOK].mails
    assert mail.displays == [(False, "", "", "Slide summary", "Summary", [])]


def test_outlook_worker_timeout_could_still_display_the_draft(com, ctx, monkeypatch):
    def timeout(_fn, _seconds):
        raise office.OfficeError("Timed out.")

    monkeypatch.setattr(com, "call", timeout)
    result = run("office.outlook_draft", ctx, subject="Slide summary", body="Summary")
    assert not result.ok and result.data == {"draft_state": "uncertain"}


# =========================================================================== the COM thread


def test_com_thread_runs_jobs_on_one_thread_and_survives_a_stuck_call():
    if sys.platform != "win32":
        pytest.skip("Windows only")
    import threading

    thread = office._ComThread()
    try:
        names = {thread.call(lambda: threading.current_thread().name, 5) for _ in range(3)}
        assert len(names) == 1 and next(iter(names)).startswith("voxling-office")
        with pytest.raises(office.OfficeError, match="did not answer in time"):
            thread.call(lambda: time.sleep(1.0), 0.2)
        assert thread.call(lambda: threading.current_thread().name, 5) not in names  # a fresh thread took over
        with pytest.raises(office.OfficeError, match="could not do that"):
            thread.call(lambda: 1 / 0, 5)
    finally:
        thread.close()


# =========================================================================== real Office (own invisible instances)


def _installed(progid: str) -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, progid + "\\CLSID"):
            return True
    except OSError:
        return False


def _gone(pid: int) -> bool:
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = ctypes.c_void_p
    k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k.OpenProcess(0x00100000, False, pid)
    if not h:
        return True
    try:
        return k.WaitForSingleObject(h, 0) == 0
    finally:
        k.CloseHandle(h)


@pytest.fixture
def private_com():
    layer = office.RealCom(private=True)
    previous = office.use_com_layer(layer)
    yield layer
    layer.shutdown()
    office.use_com_layer(previous)
    for pid in layer.pids:
        assert _gone(pid), "a private Office instance was left running"


@pytest.mark.skipif(not _installed("Excel.Application"), reason="real Office: Excel is not installed")
def test_real_excel_fill_read_save(private_com, ctx, tmp_path):
    values = [["Name", "Age", "City", "Amount"]] + [[f"Person {i}", 20 + i, "Cairo", i * 2.5] for i in range(50)]
    t0 = time.perf_counter()
    r = run("office.excel_new", ctx, values=values, header=True, sheet="Data")
    first = time.perf_counter() - t0
    assert r.ok, r.summary
    assert r.data["range"] == "A1:D51" and private_com.pids
    t0 = time.perf_counter()
    r = run("office.excel_fill", ctx, values=values, sheet="Again", header=True)
    fill = time.perf_counter() - t0
    assert r.ok, r.summary
    print(f"\n[real Excel] new workbook + 51x4 fill: {first * 1000:.0f} ms (starting Excel included); "
          f"51x4 fill into the open workbook: {fill * 1000:.0f} ms (inside Excel {r.data['ms']} ms)")
    r = run("office.excel_read", ctx, sheet="Data")
    assert r.ok and r.data["range"] == "A1:D51"
    assert r.data["values"][0] == ["Name", "Age", "City", "Amount"]
    assert r.data["values"][50] == ["Person 49", 69, "Cairo", 122.5]
    r = run("office.excel_new", ctx, generate={"kind": "sales", "rows": 20}, columns=["date", "product", "qty",
                                                                                      "price", "total"])
    assert r.ok
    r = run("office.excel_read", ctx, range="A1:E3")
    assert r.data["values"][1][4] == round(r.data["values"][1][2] * r.data["values"][1][3], 2)  # live formula
    assert len(r.data["values"][1][0]) == 10  # a real date, shown as yyyy-mm-dd
    r = run("office.excel_save", ctx, path=str(tmp_path / "real.xlsx"))
    assert r.ok and (tmp_path / "real.xlsx").stat().st_size > 1000
    r = run("office.excel_save", ctx, path=str(tmp_path / "real.csv"))
    assert r.ok and (tmp_path / "real.csv").read_text(encoding="utf-8-sig").startswith("Date,Product,Units")
    r = run("office.excel_list", ctx)
    assert r.ok and len(r.data["workbooks"]) == 2


def test_a_chart_on_a_right_to_left_sheet_stays_inside_its_column():
    """Measured in Excel on 22 Dec: 786,000 points from column A it keeps a chart's Left in steps of 1/16 point. 785866.8
    became 785866.8125, the chart's edge lay 0.01 point in column A, and "column B" was reported as column A."""
    last = SimpleNamespace(Left=786391.2, Width=48.0)
    ws = SimpleNamespace(DisplayRightToLeft=True, Cells=lambda row, col: last)
    end = last.Left + last.Width
    for cell_left in (0.0, 32.4, 61.2, 91.2, 139.2):
        for width in (480.0, 359.9, 720.03):
            x = office._chart_left(ws, SimpleNamespace(Width=width), cell_left)
            assert x * 16 == int(x * 16), "a place Excel can keep as it is"
            assert 0 <= (end - cell_left) - (x + width) < 1 / 16 + 1e-6, "never past the column's edge"
    ws.DisplayRightToLeft = False
    assert office._chart_left(ws, SimpleNamespace(Width=480.0), 32.4) == 32.4


@pytest.mark.skipif(not _installed("Excel.Application"), reason="real Office: Excel is not installed")
def test_real_excel_chart_is_moved_resized_and_recolored(private_com, ctx):
    """The user's case: a chart was made, then "move it and make it orange" was done with the mouse and
    reported done while nothing changed. office.excel_chart_update makes each change and reads it back."""
    values = [["Month", "Sales", "Costs"], ["Jan", 10, 7], ["Feb", 14, 8], ["Mar", 12, 9], ["Apr", 18, 11]]
    assert run("office.excel_new", ctx, values=values, header=True).ok
    r = run("office.excel_chart", ctx, type="column", title="Sales")
    assert r.ok and r.data["chart"] == "Chart 1" and r.data["cells"].startswith("D1:")
    assert f"It covers {r.data['cells']}." in r.summary
    r = run("office.excel_chart_update", ctx, move_to="right")  # from where it is: three columns on, same rows
    assert r.ok and r.data["top_left_cell"] == "G1" and "moved 3 columns right" in r.summary
    assert f"It now covers {r.data['cells']}." in r.summary
    r = run("office.excel_chart_update", ctx, shift_rows=2, shift_columns=-1)
    assert r.ok and r.data["top_left_cell"] == "F3"
    r = run("office.excel_chart_update", ctx, shift_columns=-40)  # stops at the sheet's edge and says so
    assert r.ok and r.data["top_left_cell"] == "A3" and "5 columns left, to the sheet's edge" in r.summary
    r = run("office.excel_chart_update", ctx, move_to="left")
    assert not r.ok and "already at the sheet's edge" in r.summary

    def right_to_left(on):
        private_com._owned[office.EXCEL].ActiveWorkbook.ActiveSheet.DisplayRightToLeft = on

    private_com.call(lambda: right_to_left(True), 10)  # column A is on the right: "left" goes away from it
    r = run("office.excel_chart_update", ctx, move_to="left")
    assert r.ok and r.data["top_left_cell"] == "D3" and "3 columns left" in r.summary
    r = run("office.excel_chart_update", ctx, move_to="right", shift_columns=1)  # towards column A
    assert r.ok and r.data["top_left_cell"] == "C3"
    r = run("office.excel_chart_update", ctx, move_to="H5")
    assert r.ok and r.data["top_left_cell"] == "H5"
    private_com.call(lambda: right_to_left(False), 10)
    r = run("office.excel_chart_update", ctx, move_to="A3")
    assert r.ok and r.data["top_left_cell"] == "A3"
    t0 = time.perf_counter()
    r = run("office.excel_chart_update", ctx, move_to="below data", color="orange", background="black",
            text_color="white", legend="bottom", size="large")
    took = time.perf_counter() - t0
    assert r.ok, r.summary
    assert not r.data["not_changed"] and len(r.data["changed"]) == 6
    assert r.data["top_left_cell"] == "A7"
    assert abs(r.data["width"] - 720) <= 1 and abs(r.data["height"] - 432) <= 1  # Excel rounds to its grid
    assert "#F57C00" in r.summary and "background #000000" in r.summary
    print(f"\n[real Excel] chart moved, resized and recolored in {took * 1000:.0f} ms")

    def chart_now():
        chart = private_com._owned[office.EXCEL].ActiveWorkbook.ActiveSheet.ChartObjects().Item(1).Chart
        series = chart.SeriesCollection()
        return ([int(series.Item(i).Format.Fill.ForeColor.RGB) for i in (1, 2)],
                int(chart.ChartArea.Format.Fill.ForeColor.RGB), int(chart.ChartArea.Font.Color),
                bool(chart.HasLegend), int(chart.Legend.Position))

    # read straight from Excel, not from the skill's own report
    assert private_com.call(chart_now, 10) == ([0x007CF5, 0x007CF5], 0, 0xFFFFFF, True, -4107)

    r = run("office.excel_chart_update", ctx, move_to="H2", colors=["#F57C00", "gray"], data_labels=True, scale=0.5)
    assert r.ok and r.data["top_left_cell"] == "H2"
    assert abs(r.data["width"] - 360) <= 1 and abs(r.data["height"] - 216) <= 1  # Excel rounds to its grid
    assert private_com.call(chart_now, 10)[0] == [0x007CF5, 0x9E9E9E]
    r = run("office.excel_chart_update", ctx, width=600)  # one side: the chart keeps its proportions
    assert r.ok and abs(r.data["width"] - 600) <= 1 and abs(r.data["height"] - 360) <= 1
    r = run("office.excel_chart_update", ctx, type="pie", colors=["red", "orange", "yellow", "green"])
    assert r.ok and "type pie" in r.summary
    r = run("office.excel_chart", ctx, type="bar", title="Second", color="navy", move_to="H30", legend="none")
    assert r.ok and "Styled:" in r.summary and r.data["chart"] == "Chart 2"
    r = run("office.excel_chart_update", ctx, chart="Sales", title="Monthly sales")
    assert r.ok and r.data["chart"] == "Chart 1" and r.data["title"] == "Monthly sales"
    r = run("office.excel_chart_update", ctx, color="purple")  # no name: the newest chart
    assert r.ok and r.data["chart"] == "Chart 2"
    r = run("office.excel_chart_update", ctx, chart="Nope", color="red")
    assert not r.ok and "Charts there: Chart 1 (Monthly sales), Chart 2 (Second)" in r.summary


@pytest.mark.skipif(not _installed("Excel.Application"), reason="real Office: Excel is not installed")
def test_real_excel_chart_title_is_placed_and_styled(private_com, ctx):
    """The user's case: "move the chart title to the center of the chart", with the placeholder title
    dragged to the top right of a clustered column chart, could not be done: no skill moved a chart's parts."""
    values = [["Color", "2019", "2020", "2021"], ["Purple", 10, 8, 1], ["Blue", 8, 6, 2], ["Red", 5, 5, 0],
              ["Other", 8, 2, 3], ["Total", 44, 26, 13]]
    assert run("office.excel_new", ctx, values=values, header=True).ok
    assert run("office.excel_chart", ctx, type="column").ok
    excel = private_com._owned[office.EXCEL]

    def chart():
        return excel.ActiveWorkbook.ActiveSheet.ChartObjects().Item(1).Chart

    def to_top_right():
        c = chart()
        c.HasTitle = True
        c.ChartTitle.Left = float(c.ChartArea.Width) - float(c.ChartTitle.Width) - 4

    def title_now():
        c = chart()
        t, area, plot = c.ChartTitle, c.ChartArea, c.PlotArea
        return {"text": str(t.Text), "middle_x": float(t.Left) + float(t.Width) / 2,
                "middle_y": float(t.Top) + float(t.Height) / 2, "area_w": float(area.Width),
                "area_h": float(area.Height), "overlay": not t.IncludeInLayout, "size": float(t.Font.Size),
                "bold": bool(t.Font.Bold), "left": float(t.Left), "width": float(t.Width),
                "plot_x": float(plot.InsideLeft) + float(plot.InsideWidth) / 2,
                "plot_y": float(plot.InsideTop) + float(plot.InsideHeight) / 2}

    private_com.call(to_top_right, 10)
    assert run("office.excel_chart_update", ctx, color="orange").data["title_at"] == "top right"
    r = run("office.excel_chart_update", ctx, **office._normalize_chart({"title_position": "center of the chart"}))
    assert r.ok and not r.data["not_changed"], r.summary
    assert "title centred at the top" in r.summary and "The title is now centred at the top of the chart." in r.summary
    assert r.data["title_at"] == "top center"
    now = private_com.call(title_now, 10)  # read straight from Excel, not from the skill's own report
    assert abs(now["middle_x"] - now["area_w"] / 2) <= 2 and now["middle_y"] < now["area_h"] / 4
    assert not now["overlay"] and now["text"] == "Chart Title"

    r = run("office.excel_chart_update", ctx, title="Favourite colors", title_size=20, title_bold=True,
            title_position="center", x_axis_title="Color", y_axis_title="People",
            data_label_position="outside_end")
    assert r.ok and not r.data["not_changed"] and len(r.data["changed"]) == 7, r.summary
    now = private_com.call(title_now, 10)  # bigger text, still centred: it is placed after it grows
    assert now["text"] == "Favourite colors" and now["size"] == 20 and now["bold"]
    assert abs(now["middle_x"] - now["area_w"] / 2) <= 2

    def axes():
        c = chart()
        return ([str(c.Axes(i).AxisTitle.Text) for i in (1, 2)],
                {int(c.SeriesCollection(i).DataLabels().Position) for i in (1, 2, 3)})
    assert private_com.call(axes, 10) == (["Color", "People"], {2})
    r = run("office.excel_chart_update", ctx, **office._normalize_chart({"title_size": "bigger"}))  # Gemini's words
    assert r.ok and "title size 24 points" in r.summary, r.summary
    now = private_com.call(title_now, 10)
    assert now["size"] == 24 and abs(now["middle_x"] - now["area_w"] / 2) <= 2  # Excel keeps its own title centred

    r = run("office.excel_chart_update", ctx, title_position="left")
    assert r.ok and r.data["title_at"] == "top left" and "top left" in r.summary
    now = private_com.call(title_now, 10)
    assert abs(now["left"] - 6) <= 1
    r = run("office.excel_chart_update", ctx, title_position="right")
    assert r.ok and r.data["title_at"] == "top right"
    now = private_com.call(title_now, 10)
    assert abs(now["left"] + now["width"] + 6 - now["area_w"]) <= 1.5
    r = run("office.excel_chart_update", ctx, title_position="middle")
    assert r.ok and r.data["title_at"] == "middle center", r.summary
    now = private_com.call(title_now, 10)
    assert now["overlay"] and abs(now["middle_x"] - now["plot_x"]) <= 2 and abs(now["middle_y"] - now["plot_y"]) <= 2
    r = run("office.excel_chart_update", ctx, title_position="overlay", title_bold=False)
    assert r.ok and r.data["title_at"] == "top center" and not r.data["not_changed"], r.summary
    now = private_com.call(title_now, 10)
    assert now["overlay"] and not now["bold"] and abs(now["middle_x"] - now["area_w"] / 2) <= 2
    r = run("office.excel_chart_update", ctx, title_position="top", y_axis_title="")
    assert r.ok and "value axis title removed" in r.summary
    assert not private_com.call(lambda: bool(chart().Axes(2).HasTitle), 10)
    assert not private_com.call(title_now, 10)["overlay"]

    r = run("office.excel_chart_update", ctx, show_title=False)
    assert r.ok and "title_at" not in r.data
    r = run("office.excel_chart_update", ctx, title_position="center")  # placing a hidden title shows it
    assert r.ok and r.data["title_at"] == "top center"

    # data labels "above" a bar go to its nearest place (outside end), and say so; a part Excel cannot have is
    # reported as not done: a pie has no axes
    r = run("office.excel_chart_update", ctx, data_label_position="above")
    assert r.ok and "data labels outside end (this chart type has no above" in r.summary, r.summary
    r = run("office.excel_chart_update", ctx, type="pie", x_axis_title="Color")
    assert r.ok and r.data["not_changed"] == ["category axis title Color"], r.summary
    assert "those parts are not done" in r.summary

    r = run("office.excel_chart", ctx, type="bar", title="Second", title_position="left", title_size=16,
            move_to="H30")
    assert r.ok and "The title is now at the top left of the chart." in r.summary, r.summary


@pytest.mark.skipif(not _installed("Word.Application"), reason="real Office: Word is not installed")
def test_real_word_new_append_replace_save(private_com, ctx, tmp_path):
    if office.process_running("WINWORD.EXE"):
        pytest.skip("Word is open; Windows would hand back the user's own Word")
    t0 = time.perf_counter()
    r = run("office.word_new", ctx, paragraphs=[{"style": "Title", "text": "Test report"},
                                                {"style": "Heading 1", "text": "Intro"},
                                                {"text": "The cat sat."}])
    assert r.ok, r.summary
    r = run("office.word_append", ctx, text="Another cat.\nEnd.")
    assert r.ok and r.data["paragraphs"] == 2
    r = run("office.word_replace", ctx, find="cat", replace="dog", whole_word=True)
    assert r.ok and r.data["replaced"] == 2
    r = run("office.word_save", ctx, path=str(tmp_path / "real.docx"))
    assert r.ok and (tmp_path / "real.docx").stat().st_size > 1000
    r = run("office.word_save", ctx, path=str(tmp_path / "real.pdf"))
    assert r.ok and (tmp_path / "real.pdf").read_bytes()[:4] == b"%PDF"
    print(f"\n[real Word] new, append, replace, save docx and pdf: {(time.perf_counter() - t0) * 1000:.0f} ms")


@pytest.mark.skipif(not _installed("Word.Application"), reason="real Office: Word is not installed")
def test_real_word_embeds_image_without_replacing_selected_text(private_com, ctx, tmp_path):
    if office.process_running("WINWORD.EXE"):
        pytest.skip("Word is open; Windows would hand back the user's own Word")
    assert run("office.word_new", ctx, text="Select me").ok

    def select_text():
        doc = private_com._owned[office.WORD].ActiveDocument
        doc.ActiveWindow.Selection.SetRange(0, 6)

    private_com.call(select_text, 10)
    image = tmp_path / "image.png"
    Image.new("RGB", (200, 100), "orange").save(image)
    result = run("office.add_image", ctx, app="word", path=str(image), alt_text="An orange graphic")
    assert result.ok, result.summary
    target = tmp_path / "with-image.docx"
    saved = run("office.word_save", ctx, path=str(target))
    assert saved.ok, saved.summary
    with zipfile.ZipFile(target) as package:
        assert any(name.startswith("word/media/") for name in package.namelist())
        xml = package.read("word/document.xml")
        assert xml.index(b"Select") < xml.index(b"An orange graphic") < xml.index(b" me")


@pytest.mark.skipif(not _installed("PowerPoint.Application"), reason="real Office: PowerPoint is not installed")
def test_real_powerpoint_new_save(private_com, ctx, tmp_path):
    if office.process_running("POWERPNT.EXE"):
        pytest.skip("PowerPoint is open; Windows would hand back the user's own PowerPoint")
    r = run("office.ppt_new", ctx, slides=[{"title": "Plan", "subtitle": "Test"},
                                           {"title": "Goals", "bullets": ["One", "Two"]}])
    assert r.ok, r.summary
    r = run("office.ppt_save", ctx, path=str(tmp_path / "real.pptx"))
    assert r.ok and (tmp_path / "real.pptx").stat().st_size > 1000


@pytest.mark.skipif(not _installed("PowerPoint.Application"), reason="real Office: PowerPoint is not installed")
def test_real_powerpoint_update_theme_and_image(private_com, ctx, tmp_path):
    if office.process_running("POWERPNT.EXE"):
        pytest.skip("PowerPoint is open; Windows would hand back the user's own PowerPoint")
    theme = {"background": "#171717", "foreground": "#FFFFFF", "accent": "#F57C00"}
    created = run("office.ppt_new", ctx, slides=[{"title": "Plan"}, {"title": "Goals", "bullets": ["One"]}], theme=theme)
    assert created.ok, created.summary
    updated = run("office.ppt_update", ctx, slides=[{"number": 2, "title": "الأهداف", "bullets": ["النمو"]},
                                                    {"number": 3, "title": "النتائج"}], slide_count=3,
                  rtl=True, theme=theme)
    assert updated.ok, updated.summary
    assert updated.data["presentation"] == created.data["presentation"] and updated.data["slides"] == 3
    added = run("office.ppt_update", ctx, slides=[{"number": 4, "title": "تفاصيل أخرى"}])
    assert added.ok and added.data["slides"] == 4, added.summary

    def inherited_style():
        pres = private_com._owned[office.POWERPOINT].Presentations.Item(1)
        slide = pres.Slides.Item(4)
        text = slide.Shapes.Title.TextFrame.TextRange
        return text.Font.Color.RGB, text.ParagraphFormat.TextDirection, slide.Background.Fill.ForeColor.RGB

    assert private_com.call(inherited_style, 10) == (0x007CF5, office._PP_DIRECTION_RTL, 0x171717)
    image_path = tmp_path / "image.png"
    Image.new("RGB", (600, 300), "orange").save(image_path)
    image = run("office.add_image", ctx, app="powerpoint", path=str(image_path), slide=3, alt_text="Orange rectangle")
    assert image.ok, image.summary
    target = tmp_path / "updated.pptx"
    saved = run("office.ppt_save", ctx, path=str(target))
    assert saved.ok, saved.summary
    slides, count = office.pptx_slides(target)
    assert count == 4 and [slide["title"] for slide in slides] == ["Plan", "الأهداف", "النتائج", "تفاصيل أخرى"]
    with zipfile.ZipFile(target) as package:
        assert any(name.startswith("ppt/media/") for name in package.namelist())
        slide = package.read("ppt/slides/slide2.xml").decode("utf-8")
        # PowerPoint saves direction and text colour once on the master when every slide inherits them.
        master = package.read("ppt/slideMasters/slideMaster1.xml").decode("utf-8")
        assert 'rtl="1"' in slide + master and 'val="F57C00"' in slide + master and 'val="171717"' in slide
        assert b"Orange rectangle" in package.read("ppt/slides/slide3.xml")


def _saved_slide_boxes(path: Path) -> list[tuple[list, list, list]]:
    """Per slide of a saved deck: (picture boxes, picture alt texts, boxes of the shapes that hold text), in
    points. A placeholder Voxling did not move keeps the position its layout (or master) gives it."""
    import posixpath
    import re
    from xml.etree import ElementTree as ET

    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main",
          "p": "http://schemas.openxmlformats.org/presentationml/2006/main"}
    q = lambda tag: "{%s}%s" % (ns[tag.split(":")[0]], tag.split(":")[1])  # noqa: E731

    with zipfile.ZipFile(path) as package:
        def related(part: str, kind: str) -> str:
            folder, base = posixpath.split(part)
            for rel in ET.fromstring(package.read(f"{folder}/_rels/{base}.rels")):
                if rel.get("Type", "").endswith("/" + kind):
                    return posixpath.normpath(posixpath.join(folder, rel.get("Target")))
            raise AssertionError(f"{part} has no {kind}")

        def box(shape) -> tuple | None:
            off, ext = shape.find("p:spPr/a:xfrm/a:off", ns), shape.find("p:spPr/a:xfrm/a:ext", ns)
            if off is None or ext is None:
                return None
            return tuple(int(v) / 12700 for v in (off.get("x"), off.get("y"), ext.get("cx"), ext.get("cy")))

        def placeholder(shape) -> tuple | None:
            ph = shape.find("p:nvSpPr/p:nvPr/p:ph", ns)
            return None if ph is None else (ph.get("type", "body"), ph.get("idx", "0"))

        def inherited(part: str, key: tuple) -> tuple:
            for kind in ("slideLayout", "slideMaster"):
                part = related(part, kind)
                for shape in ET.fromstring(package.read(part)).iter(q("p:sp")):
                    other = placeholder(shape)
                    if other and (key[1] != "0" and other[1] == key[1] or other[0] == key[0]) and box(shape):
                        return box(shape)
            raise AssertionError(f"no position for placeholder {key}")

        names = sorted((n for n in package.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                       key=lambda n: int(re.findall(r"\d+", n)[0]))
        out = []
        for name in names:
            tree = ET.fromstring(package.read(name))
            pictures = list(tree.iter(q("p:pic")))
            texts = [box(sp) or inherited(name, placeholder(sp)) for sp in tree.iter(q("p:sp"))
                     if "".join(t.text or "" for t in sp.iter(q("a:t"))).strip()]
            out.append(([box(p) for p in pictures], [p.find("p:nvPicPr/p:cNvPr", ns).get("descr") for p in pictures],
                         texts))
        return out


def _boxes_overlap(a: tuple, b: tuple) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


@pytest.mark.skipif(not _installed("PowerPoint.Application"), reason="real Office: PowerPoint is not installed")
def test_real_powerpoint_deck_with_a_picture_on_every_slide(private_com, ctx, tmp_path):
    if office.process_running("POWERPNT.EXE"):
        pytest.skip("PowerPoint is open; Windows would hand back the user's own PowerPoint")
    pictures = []
    for name, size, color in (("wide.png", (1600, 900), "orange"), ("tall.png", (600, 900), "teal"),
                              ("square.png", (800, 800), "purple")):
        Image.new("RGB", size, color).save(tmp_path / name)
        pictures.append(str(tmp_path / name))
    created = run("office.ppt_new", ctx, slides=[
        {"title": "Mars", "subtitle": "The red planet", "image": pictures[0]},
        {"title": "Facts", "bullets": ["Cold", "Dusty", "Two small moons"], "image": pictures[1]},
        {"title": "حقائق عن المريخ", "bullets": ["بارد", "مغبر"], "image": pictures[2], "rtl": True}])
    assert created.ok and created.data["images"] == 3, created.summary
    target = tmp_path / "pictures.pptx"
    assert run("office.ppt_save", ctx, path=str(target)).ok
    slides = _saved_slide_boxes(target)
    assert len(slides) == 3 and [len(p) for p, _, _ in slides] == [1, 1, 1]
    with zipfile.ZipFile(target) as package:
        assert len([n for n in package.namelist() if n.startswith("ppt/media/")]) == 3
    assert [alt for _, alts, _ in slides for alt in alts] == ["Mars", "Facts", "حقائق عن المريخ"]
    for (picture,), _, texts in slides:
        assert texts and not any(_boxes_overlap(picture, text) for text in texts), (picture, texts)
    ratios = [p[0][2] / p[0][3] for p, _, _ in slides]  # the shape of every picture is kept
    assert ratios == pytest.approx([16 / 9, 600 / 900, 1], rel=0.01)
    (wide,), _, cover_texts = slides[0]
    assert wide[1] >= max(t[1] + t[3] for t in cover_texts) and wide[2] > 400  # large, under title and subtitle
    (tall,), _, facts_texts = slides[1]
    (square,), _, arabic_texts = slides[2]
    body = max(facts_texts, key=lambda t: t[3])
    assert body[0] + body[2] <= tall[0]  # left-to-right: text left, picture right
    body = max(arabic_texts, key=lambda t: t[3])
    assert square[0] + square[2] <= body[0]  # right-to-left: picture left, text right


def test_private_mode_never_uses_outlook(private_com, ctx):
    r = run("office.outlook_draft", ctx, to=["a@example.com"], subject="x")
    assert not r.ok and "test mode" in r.summary


# =========================================================================== reading presentations and documents

import zipfile  # noqa: E402

_RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_P_NS = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
         'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
         f'xmlns:r="{_R}"')
_W_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _rels(*items: tuple[str, str, str]) -> str:
    body = "".join(f'<Relationship Id="{i}" Type="{_R}/{t}" Target="{target}"/>' for i, t, target in items)
    return f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{_RELS_NS}">{body}</Relationships>'


def _sp(text: str, ph: str | None = None) -> str:
    nv = f'<p:nvPr><p:ph type="{ph}"/></p:nvPr>' if ph else "<p:nvPr/>"
    paras = "".join(f"<a:p><a:r><a:t>{line}</a:t></a:r></a:p>" for line in text.split("\n"))
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="s"/><p:cNvSpPr/>{nv}</p:nvSpPr><p:spPr/>'
            f"<p:txBody><a:bodyPr/>{paras}</p:txBody></p:sp>")


def _table(rows: list[list[str]]) -> str:
    trs = "".join("<a:tr>" + "".join(f"<a:tc><a:txBody><a:bodyPr/><a:p><a:r><a:t>{c}</a:t></a:r></a:p></a:txBody></a:tc>"
                                     for c in row) + "</a:tr>" for row in rows)
    return ('<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="9" name="t"/><p:cNvGraphicFramePr/><p:nvPr/>'
            '</p:nvGraphicFramePr><p:xfrm/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/'
            f'drawingml/2006/table"><a:tbl>{trs}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>')


def make_pptx(path: Path, slides: list[dict[str, Any]]) -> Path:
    """A minimal .pptx: each slide {title, shapes: [xml], notes, hidden}."""
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("_rels/.rels", _rels(("rId1", "officeDocument", "ppt/presentation.xml")))
        ids = "".join(f'<p:sldId id="{256 + i}" r:id="rId{i + 1}"/>' for i in range(len(slides)))
        z.writestr("ppt/presentation.xml", f"<p:presentation {_P_NS}><p:sldIdLst>{ids}</p:sldIdLst></p:presentation>")
        z.writestr("ppt/_rels/presentation.xml.rels",
                   _rels(*[(f"rId{i + 1}", "slide", f"slides/slide{i + 1}.xml") for i in range(len(slides))]))
        for i, s in enumerate(slides, 1):
            shapes = (_sp(s["title"], "title") if s.get("title") else "") + "".join(s.get("shapes", []))
            show = ' show="0"' if s.get("hidden") else ""
            z.writestr(f"ppt/slides/slide{i}.xml",
                       f"<p:sld {_P_NS}{show}><p:cSld><p:spTree>{shapes}</p:spTree></p:cSld></p:sld>")
            if s.get("notes"):
                z.writestr(f"ppt/slides/_rels/slide{i}.xml.rels",
                           _rels(("rId1", "notesSlide", f"../notesSlides/notesSlide{i}.xml")))
                z.writestr(f"ppt/notesSlides/notesSlide{i}.xml",
                           f"<p:notes {_P_NS}><p:cSld><p:spTree>{_sp('1', 'sldNum')}{_sp(s['notes'], 'body')}"
                           "</p:spTree></p:cSld></p:notes>")
    return path


def _wp(text: str, style: str | None = None, extra: str = "") -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/>{extra}</w:pPr>' if style else (f"<w:pPr>{extra}</w:pPr>" if extra else "")
    return f"<w:p>{ppr}<w:r><w:t xml:space=\"preserve\">{text}</w:t></w:r></w:p>"


_STYLES = (f'<w:styles {_W_NS}>'
           '<w:style w:type="paragraph" w:styleId="Titel"><w:name w:val="Title"/></w:style>'
           '<w:style w:type="paragraph" w:styleId="berschrift1"><w:name w:val="heading 1"/></w:style>'
           '<w:style w:type="paragraph" w:styleId="berschrift2"><w:name w:val="heading 2"/></w:style>'
           '<w:style w:type="paragraph" w:styleId="MyHeading"><w:name w:val="My heading"/>'
           '<w:basedOn w:val="berschrift2"/></w:style>'
           '<w:style w:type="paragraph" w:styleId="Normal"><w:name w:val="Normal"/></w:style></w:styles>')


def _wbody() -> str:
    table = ("<w:tbl><w:tr><w:tc>" + _wp("Item") + "</w:tc><w:tc>" + _wp("Cost") + "</w:tc></w:tr>"
             "<w:tr><w:tc>" + _wp("Rent") + "</w:tc><w:tc>" + _wp("900") + "</w:tc></w:tr></w:tbl>")
    deleted = '<w:p><w:r><w:t>Kept</w:t></w:r><w:del><w:r><w:delText>Gone</w:delText></w:r></w:del></w:p>'
    return (_wp("Quarterly report", "Titel") + _wp("Intro", "berschrift1") + _wp("Plain text here.")
            + _wp("A point", None, '<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>')
            + _wp("Custom", "MyHeading") + table + deleted + _wp("") + '<w:sectPr/>')


def make_docx(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("_rels/.rels", _rels(("rId1", "officeDocument", "word/document.xml")))
        z.writestr("word/document.xml", f"<w:document {_W_NS}><w:body>{_wbody()}</w:body></w:document>")
        z.writestr("word/_rels/document.xml.rels", _rels(("rId1", "styles", "styles.xml")))
        z.writestr("word/styles.xml", _STYLES)
    return path


def flat_opc() -> str:
    pkg = "http://schemas.microsoft.com/office/2006/xmlPackage"
    return (f'<?xml version="1.0" standalone="yes"?><pkg:package xmlns:pkg="{pkg}">'
            f'<pkg:part pkg:name="/word/document.xml"><pkg:xmlData><w:document {_W_NS}><w:body>{_wbody()}'
            '</w:body></w:document></pkg:xmlData></pkg:part>'
            f'<pkg:part pkg:name="/word/styles.xml"><pkg:xmlData>{_STYLES}</pkg:xmlData></pkg:part></pkg:package>')


_EXPECTED_BLOCKS = [{"heading": 0, "text": "Quarterly report"}, {"heading": 1, "text": "Intro"},
                    {"text": "Plain text here."}, {"text": "- A point"}, {"heading": 2, "text": "Custom"},
                    {"table": [["Item", "Cost"], ["Rent", "900"]]}, {"text": "Kept"}]


def _deck(tmp_path: Path, name: str = "Plan.pptx") -> Path:
    group = "<p:grpSp><p:nvGrpSpPr/><p:grpSpPr/>" + _sp("In a group") + "</p:grpSp>"
    return make_pptx(tmp_path / "Documents" / name, [
        {"title": "Plan 2025", "shapes": [_sp("Subtitle line", "subTitle")]},
        {"title": "Goals", "shapes": [_sp("Grow\nHire", "body"), group, _table([["Q1", "10"], ["Q2", "20"]])],
         "notes": "Say the numbers slowly."},
        {"title": "Backup", "hidden": True},
    ])


def test_pptx_text_titles_groups_tables_notes(tmp_path, ctx):
    slides, total = office.pptx_slides(_deck(tmp_path))
    assert total == 3
    assert slides == [
        {"number": 1, "title": "Plan 2025", "text": "Subtitle line", "notes": ""},
        {"number": 2, "title": "Goals", "text": "Grow\nHire\nIn a group\nQ1 | 10\nQ2 | 20",
         "notes": "Say the numbers slowly."},
        {"number": 3, "title": "Backup", "text": "", "notes": "", "hidden": True},
    ]
    assert office.pptx_slides(tmp_path / "Documents" / "Plan.pptx", first=3)[0][0]["number"] == 3


def test_docx_paragraphs_headings_lists_tables(tmp_path):
    assert office.docx_blocks(make_docx(tmp_path / "r.docx")) == _EXPECTED_BLOCKS
    assert office.flat_opc_blocks(flat_opc(), "r.docx") == _EXPECTED_BLOCKS


def test_ppt_read_skill_from_a_file_without_office(com, ctx, tmp_path, monkeypatch):
    monkeypatch.setattr(office, "_app_running", lambda progid: False)
    _deck(tmp_path)
    r = run("office.ppt_read", ctx, path="Plan.pptx")
    assert r.ok, r.summary
    assert r.summary == "Read 3 slides (92 characters)."
    assert r.data["source"] == "file" and r.data["slide_count"] == 3 and not r.data["truncated"]
    assert r.data["slides"][1] == {"number": 2, "title": "Goals", "text": "Grow\nHire\nIn a group\nQ1 | 10\nQ2 | 20",
                                   "notes": "Say the numbers slowly."}
    assert r.data["slides"][2] == {"number": 3, "title": "Backup", "hidden": True}  # empty fields left out
    assert com.calls == 0 and com.created == []  # no Office at all


def test_word_read_skill_from_a_file_without_office(com, ctx, tmp_path, monkeypatch):
    monkeypatch.setattr(office, "_app_running", lambda progid: False)
    make_docx(tmp_path / "Documents" / "Report.docx")
    r = run("office.word_read", ctx, path="Documents\\Report.docx")
    assert r.ok, r.summary
    assert r.summary.startswith("Read Report.docx: 6 paragraphs and 1 table (")
    assert [{k: v for k, v in b.items() if k != "n"} for b in r.data["blocks"]] == _EXPECTED_BLOCKS
    assert [b["n"] for b in r.data["blocks"]] == list(range(1, 8)) and com.calls == 0
    r = run("office.word_read", ctx, path="Report.docx", from_block=6)
    assert [b["n"] for b in r.data["blocks"]] == [6, 7]


def test_reading_caps_and_says_truncated(com, ctx, tmp_path, monkeypatch):
    monkeypatch.setattr(office, "_app_running", lambda progid: False)
    monkeypatch.setattr(office, "READ_MAX_CHARS", 40)
    _deck(tmp_path)
    r = run("office.ppt_read", ctx, path="Plan.pptx")
    assert r.ok and r.data["truncated"] and r.data["characters"] <= 40
    assert "truncated" in r.summary and "from_slide 2" in r.summary and r.data["next_slide"] == 2
    assert [slide["number"] for slide in r.data["slides"]] == [1]
    r = run("office.ppt_read", ctx, path="Plan.pptx", from_slide=r.data["next_slide"])
    assert r.data["slides"][0]["text"].endswith("[...]") and r.data["next_slide"] == 3
    monkeypatch.setattr(office, "READ_MAX_CHARS", 75)
    r = run("office.ppt_read", ctx, path="Plan.pptx")
    assert r.data["next_slide"] == 2
    r = run("office.ppt_read", ctx, path="Plan.pptx", from_slide=2)
    assert r.data["slides"][0]["notes"] == "Say the numbers slowly."
    monkeypatch.setattr(office, "READ_MAX_SLIDES", 1)
    monkeypatch.setattr(office, "READ_MAX_CHARS", 60_000)
    r = run("office.ppt_read", ctx, path="Plan.pptx")
    assert len(r.data["slides"]) == 1 and r.data["truncated"] and "slides 1-1 of 3" in r.summary
    r = run("office.ppt_read", ctx, path="Plan.pptx", from_slide=2)
    assert r.data["slides"][0]["number"] == 2
    monkeypatch.setattr(office, "READ_MAX_CHARS", 2)
    r = run("office.ppt_read", ctx, path="Plan.pptx", from_slide=3)
    assert r.data["truncated"] and "next_slide" not in r.data and "from_slide" not in r.summary


def test_reading_refuses_bad_files(com, ctx, tmp_path, monkeypatch):
    monkeypatch.setattr(office, "_app_running", lambda progid: False)
    docs = tmp_path / "Documents"
    (docs / "fake.pptx").write_bytes(b"not a zip")
    r = run("office.ppt_read", ctx, path="fake.pptx")
    assert not r.ok and "password" in r.summary
    with zipfile.ZipFile(docs / "bomb.docx", "w") as z:
        z.writestr("_rels/.rels", _rels(("rId1", "officeDocument", "word/document.xml")))
        z.writestr("word/document.xml", '<!DOCTYPE x [<!ENTITY a "aaaa">]><w:document/>')
    r = run("office.word_read", ctx, path="bomb.docx")
    assert not r.ok and "does not read" in r.summary
    make_docx(docs / "wrong.pptx")  # a document dressed as a presentation
    assert not run("office.ppt_read", ctx, path="wrong.pptx").ok
    assert not run("office.ppt_read", ctx, path="missing.pptx").ok
    assert not run("office.word_read", ctx, path="x.pptx").ok  # not a Word format
    assert not run("office.ppt_read", ctx, path="Plan.pptx", presentation="Plan").ok


def test_old_formats_need_office(com, ctx, tmp_path, monkeypatch):
    monkeypatch.setattr(office, "office_installed", lambda progid: False)
    (tmp_path / "Documents" / "old.ppt").write_bytes(b"x")
    (tmp_path / "Documents" / "old.doc").write_bytes(b"x")
    r = run("office.ppt_read", ctx, path="old.ppt")
    assert not r.ok and r.summary.startswith("Reading .ppt files needs PowerPoint, which is not installed here.")
    r = run("office.word_read", ctx, path="old.doc")
    assert not r.ok and "needs Word" in r.summary and com.calls == 0


class FakeOpenDeck:
    def __init__(self, full_name: str, source: Path) -> None:
        self.FullName, self.Name, self.source, self.copies = full_name, Path(full_name).name, source, []

    def SaveCopyAs(self, path: str, file_format: int) -> None:
        assert file_format == 24
        Path(path).write_bytes(self.source.read_bytes())
        self.copies.append(path)


def test_ppt_read_uses_the_open_copy(com, ctx, tmp_path, monkeypatch):
    monkeypatch.setattr(office, "_app_running", lambda progid: True)
    on_disk = _deck(tmp_path)
    unsaved = make_pptx(tmp_path / "unsaved.pptx", [{"title": "Edited, not saved"}])
    deck = FakeOpenDeck(str(on_disk), unsaved)
    app = FakePowerPoint()
    app.decks.append(deck)
    app.ActivePresentation = deck
    com.running[office.POWERPOINT] = app
    r = run("office.ppt_read", ctx, path="Plan.pptx")
    assert r.ok and r.data["source"] == "open" and r.data["slides"][0]["title"] == "Edited, not saved"
    assert deck.copies and not Path(deck.copies[0]).exists()  # the temporary copy is gone
    assert len(app.decks) == 1  # left open, nothing closed
    r = run("office.ppt_read", ctx)  # no path: the presentation in front
    assert r.ok and r.data["presentation"] == "Plan.pptx"
    other = make_pptx(tmp_path / "Documents" / "Other.pptx", [{"title": "From disk"}])
    r = run("office.ppt_read", ctx, path=str(other))  # PowerPoint is running but has not got this one
    assert r.ok and r.data["source"] == "file" and r.data["slides"][0]["title"] == "From disk"


def test_ppt_read_attaches_to_visible_deck_before_com_registration(ctx, tmp_path, monkeypatch):
    deck_path = make_pptx(tmp_path / "Works in Explorer.pptx", [{"title": "Slide text from PowerPoint"}])
    deck = FakeOpenDeck(str(deck_path), deck_path)
    app = FakePowerPoint()
    app.decks.append(deck)
    app.ActivePresentation = deck

    def get_active(progid, *, dynamic):
        assert progid == office.POWERPOINT and dynamic
        raise FakeComError(0x800401E3)  # not in the running object table

    client = SimpleNamespace(GetActiveObject=get_active)
    guid = SimpleNamespace(from_progid=lambda progid: progid)  # installed
    monkeypatch.setitem(sys.modules, "comtypes", SimpleNamespace(client=client, GUID=guid))
    monkeypatch.setitem(sys.modules, "comtypes.client", client)
    layer = office.RealCom()
    monkeypatch.setattr(office, "com_layer", lambda: layer)
    monkeypatch.setattr(layer, "call", lambda fn, timeout: fn())
    monkeypatch.setattr(ctypes, "WINFUNCTYPE", lambda *types: lambda fn: fn, raising=False)

    def top_windows(visit, param):
        for hwnd in (10, 15, 20):
            assert visit(hwnd, param)
        return True

    def children(hwnd, visit, param):
        assert hwnd == 20
        for child in (21, 22, 23):
            assert visit(child, param)
        return True

    def class_name(child, buffer, size):
        assert size == len(buffer)
        buffer.value = {10: "PPTFrameClass", 15: "Notepad", 20: "PPTFrameClass", 21: "MsoCommandBar"}.get(
            child, "paneClassDC")
        return len(buffer.value)

    user32 = SimpleNamespace(EnumWindows=top_windows, IsWindowVisible=lambda hwnd: hwnd != 10,
                             EnumChildWindows=children, GetClassNameW=class_name)
    wintypes = SimpleNamespace(BOOL=object(), HWND=object(), LPARAM=object())
    monkeypatch.setattr(office, "_w32", lambda: (user32, None, wintypes))
    monkeypatch.setattr(office, "_window_pid", lambda hwnd: 700)
    checked_panes = []

    def native_app(hwnd):
        checked_panes.append(hwnd)
        return app if hwnd == 23 else None

    monkeypatch.setattr(office, "_native_window_app", native_app)
    result = run("office.ppt_read", ctx)
    assert result.ok and result.data["source"] == "open"
    assert result.data["slides"][0]["title"] == "Slide text from PowerPoint"
    assert checked_panes == [22, 23]


def test_ppt_read_with_nothing_open(com, ctx):
    r = run("office.ppt_read", ctx)
    assert not r.ok and r.summary.startswith("PowerPoint is not open.") and com.created == []


def test_word_read_uses_the_open_copy(com, ctx, tmp_path, monkeypatch):
    monkeypatch.setattr(office, "_app_running", lambda progid: True)
    word = FakeWord()
    doc = word.Documents.Add()
    doc.Name, doc.Path = "Report.docx", str(tmp_path / "Documents")
    type(doc).WordOpenXML = property(lambda self: flat_opc())
    com.running[office.WORD] = word
    make_docx(tmp_path / "Documents" / "Report.docx")
    try:
        r = run("office.word_read", ctx, path="Report.docx")
        assert r.ok and r.data["source"] == "open" and len(r.data["blocks"]) == 7
        r = run("office.word_read", ctx, document="report")
        assert r.ok and r.data["document"] == "Report.docx"
    finally:
        del type(doc).WordOpenXML


def test_word_read_falls_back_to_the_file_when_word_fails(com, ctx, tmp_path, monkeypatch):
    monkeypatch.setattr(office, "_app_running", lambda progid: True)
    com.not_installed.add(office.WORD)  # every COM call fails
    make_docx(tmp_path / "Documents" / "Report.docx")
    r = run("office.word_read", ctx, path="Report.docx")
    assert r.ok and r.data["source"] == "file" and len(r.data["blocks"]) == 7


def test_read_skills_are_safe_and_described(ctx):
    for name in ("office.ppt_read", "office.word_read"):
        assert REGISTRY[name].risk({"path": "x"}, ctx).level == "safe"
        assert "no need to open it on screen" in REGISTRY[name].summary
    assert REGISTRY["office.ppt_read"].describe({"path": "Desktop\\Plan.pptx"}) == \
        "Read the text of Desktop\\Plan.pptx."
    draft = REGISTRY["office.outlook_draft"]
    assert "never sent" in draft.summary and "required" not in draft.params
    assert check_args(draft.params, {"subject": "Summary", "body": "x" * 20_000})[1] == ""


@pytest.mark.skipif(not _installed("PowerPoint.Application"), reason="real Office: PowerPoint is not installed")
def test_real_powerpoint_read(private_com, ctx, tmp_path, monkeypatch):
    if office.process_running("POWERPNT.EXE"):
        pytest.skip("PowerPoint is open; Windows would hand back the user's own PowerPoint")
    assert run("office.ppt_new", ctx, slides=[{"title": "Plan", "subtitle": "Real test"},
                                              {"title": "Goals", "bullets": ["Grow", "Hire"]}]).ok
    saved = tmp_path / "real.pptx"
    assert run("office.ppt_save", ctx, path=str(saved)).ok
    r = run("office.ppt_read", ctx, path=str(saved))  # open in (our private) PowerPoint: read via a copy
    assert r.ok and r.data["source"] == "open", r.summary
    assert [(s["title"], s.get("text")) for s in r.data["slides"]] == [("Plan", "Real test"), ("Goals", "Grow\nHire")]
    monkeypatch.setattr(office, "_app_running", lambda progid: False)
    r = run("office.ppt_read", ctx, path=str(saved))  # the same file read as XML, no PowerPoint
    assert r.ok and r.data["source"] == "file" and r.data["slides"][1]["text"] == "Grow\nHire"
    monkeypatch.undo()
    old = tmp_path / "real.ppt"

    def save_old_and_close():
        app = private_com._owned[office.POWERPOINT]
        pres = app.Presentations.Item(1)
        pres.SaveAs(str(old), 1)  # ppSaveAsPresentation (.ppt)
        pres.Close()

    private_com.call(save_old_and_close, 60)
    t0 = time.perf_counter()
    r = run("office.ppt_read", ctx, path=str(old))  # opened read-only without a window, then closed
    assert r.ok and r.data["slides"][1]["title"] == "Goals", r.summary
    assert private_com.call(lambda: private_com._owned[office.POWERPOINT].Presentations.Count, 10) == 0
    print(f"\n[real PowerPoint] read a closed .ppt through PowerPoint: {(time.perf_counter() - t0) * 1000:.0f} ms")


@pytest.mark.skipif(not _installed("Word.Application"), reason="real Office: Word is not installed")
def test_real_word_read(private_com, ctx, tmp_path, monkeypatch):
    if office.process_running("WINWORD.EXE"):
        pytest.skip("Word is open; Windows would hand back the user's own Word")
    assert run("office.word_new", ctx, paragraphs=[{"style": "Title", "text": "Real report"},
                                                   {"style": "Heading 1", "text": "Intro"},
                                                   {"text": "Body text."},
                                                   {"style": "List Bullet", "text": "A point"}]).ok
    saved = tmp_path / "real.docx"
    assert run("office.word_save", ctx, path=str(saved)).ok
    expected = [{"heading": 0, "text": "Real report"}, {"heading": 1, "text": "Intro"}, {"text": "Body text."},
                {"text": "- A point"}]
    r = run("office.word_read", ctx, path=str(saved))  # open in (our private) Word: WordOpenXML
    assert r.ok and r.data["source"] == "open", r.summary
    assert [{k: v for k, v in b.items() if k != "n"} for b in r.data["blocks"]] == expected
    monkeypatch.setattr(office, "_app_running", lambda progid: False)
    r = run("office.word_read", ctx, path=str(saved))
    assert r.ok and r.data["source"] == "file"
    assert [{k: v for k, v in b.items() if k != "n"} for b in r.data["blocks"]] == expected
    monkeypatch.undo()
    old = tmp_path / "real.doc"

    def save_old_and_close():
        app = private_com._owned[office.WORD]
        doc = app.Documents.Item(1)
        doc.SaveAs2(str(old), 0)  # wdFormatDocument (.doc)
        doc.Close(0)

    private_com.call(save_old_and_close, 60)
    r = run("office.word_read", ctx, path=str(old))  # opened read-only and invisible, then closed
    assert r.ok, r.summary
    assert [{k: v for k, v in b.items() if k != "n"} for b in r.data["blocks"]][:3] == expected[:3]
    assert private_com.call(lambda: private_com._owned[office.WORD].Documents.Count, 10) == 0


@pytest.mark.skipif(not _installed("PowerPoint.Application"), reason="real Office: PowerPoint is not installed")
def test_real_powerpoint_pictures_go_full_screen_and_an_empty_update_says_so(private_com, ctx, tmp_path):
    if office.process_running("POWERPNT.EXE"):
        pytest.skip("PowerPoint is open; Windows would hand back the user's own PowerPoint")
    pictures = []
    for name, size in (("wide.png", (1600, 900)), ("tall.png", (600, 900))):
        Image.new("RGB", size, "orange").save(tmp_path / name)
        pictures.append(str(tmp_path / name))
    created = run("office.ppt_new", ctx, slides=[
        {"title": "Past", "bullets": ["Turing", "ELIZA"], "image": pictures[0]},
        {"title": "Future", "image": pictures[1]}])
    assert created.ok, created.summary
    full = run("office.ppt_update", ctx, image_layout="full")
    assert full.ok and full.data["pictures_laid_out"] == [1, 2] and "full screen" in full.summary, full.summary

    def geometry():
        pres = private_com._owned[office.POWERPOINT].Presentations.Item(1)
        w, h = float(pres.PageSetup.SlideWidth), float(pres.PageSetup.SlideHeight)
        out = []
        for n in (1, 2):
            pic = [s for s in pres.Slides.Item(n).Shapes if s.Name == office._PP_IMAGE_NAME][0]
            out.append((round(pic.Left), round(pic.Top), round(pic.Width - w), round(pic.Height - h), pic.ZOrderPosition))
        return out

    for left, top, dw, dh, z in private_com.call(geometry, 10):
        assert (left, top, dw, dh) == (0, 0, 0, 0) and z == 1  # covers the slide, behind the text
    back = run("office.ppt_update", ctx, slides=[{"number": 1, "image_layout": "auto"}])
    assert back.ok and "beside the text" in back.summary
    target = tmp_path / "full.pptx"
    assert run("office.ppt_save", ctx, path=str(target)).ok



def _covers(deck, picture):
    width, height = deck.PageSetup.SlideWidth, deck.PageSetup.SlideHeight
    return (picture.Left <= 1 and picture.Top <= 1 and picture.Left + picture.Width >= width - 1
            and picture.Top + picture.Height >= height - 1)


def test_a_deck_wide_full_layout_reaches_pictures_placed_in_the_same_update(com, ctx, tmp_path):
    """Audit: ppt_update(image_layout="full") laid new pictures out beside the text, then skipped them."""
    a, b = _pictures(tmp_path, "a.png", "b.png")
    assert run("office.ppt_new", ctx, slides=[{"title": "One"}]).ok
    r = run("office.ppt_update", ctx, image_layout="full",
            slides=[{"number": 1, "image": a}, {"number": 2, "title": "Two", "image": b}])
    assert r.ok, r.summary
    deck, = com.running[office.POWERPOINT].decks
    for slide in deck.slides:
        picture, = _voxling_pictures(slide)
        assert _covers(deck, picture), (picture.Left, picture.Top, picture.Width, picture.Height)
    assert "full screen" in r.summary


def test_deck_colours_keep_the_white_text_on_full_screen_slides(com, ctx, tmp_path):
    """Audit: ppt_new with a theme recoloured the white text on the dark bands of full-screen slides."""
    a, = _pictures(tmp_path, "a.png")
    r = run("office.ppt_new", ctx, slides=[{"title": "Mars", "image": a}, {"title": "Plain"}],
            image_layout="full", theme={"background": "#FFFFFF", "foreground": "#202020", "accent": "#1E88E5"})
    assert r.ok, r.summary
    full, plain = com.running[office.POWERPOINT].decks[0].slides
    title = full.Shapes.items[0]
    assert title.Fill.Visible == office._MSO_TRUE and title.TextFrame.TextRange.Font.Color.RGB == 0xFFFFFF
    assert plain.Shapes.items[0].TextFrame.TextRange.Font.Color.RGB == 0xE5881E  # the accent, as before


def test_a_picture_back_beside_the_text_takes_the_dark_bands_away(com, ctx, tmp_path):
    """Audit: going from "full" back to "auto" left the dark see-through bands and the white text."""
    a, = _pictures(tmp_path, "a.png")
    assert run("office.ppt_new", ctx, slides=[{"title": "Mars", "bullets": ["Red"], "image": a}],
               image_layout="full", theme={"foreground": "#202020"}).ok
    assert run("office.ppt_new", ctx, slides=[{"title": "No theme", "image": a}], image_layout="full").ok
    themed, plain = (deck.slides[0] for deck in com.running[office.POWERPOINT].decks)
    title, body = themed.Shapes.items[:2]
    assert title.Fill.Visible == office._MSO_TRUE and body.TextFrame.TextRange.Font.Color.RGB == 0xFFFFFF
    for number, deck in ((1, "Presentation1"), (1, "Presentation2")):
        r = run("office.ppt_update", ctx, presentation=deck, slides=[{"number": number, "image_layout": "auto"}])
        assert r.ok and "beside the text" in r.summary, r.summary
    for shape in (title, body):  # the deck's own text colour again
        assert shape.Fill.Visible == office._MSO_FALSE
        assert shape.TextFrame.TextRange.Font.Color.RGB == 0x202020
    shape = plain.Shapes.items[0]  # no colour on the master: the text follows the theme's text colour
    assert shape.Fill.Visible == office._MSO_FALSE and shape.TextFrame.TextRange.Font.Color.ObjectThemeColor == 13


def test_an_update_that_changes_nothing_says_so():
    app = FakePowerPoint()
    previous = office.use_com_layer(FakeCom(powerpoint=app))
    try:
        ctx = SkillContext(settings=None)
        assert run("office.ppt_new", ctx, slides=[{"title": "No pictures here"}]).ok
        out = run("office.ppt_update", ctx, image_layout="full")
        assert not out.ok and "Nothing" in out.summary and "no pictures" in out.summary
    finally:
        office.use_com_layer(previous)
