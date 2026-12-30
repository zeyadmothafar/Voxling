"""``office.do``: any change Excel, Word or PowerPoint can make, through the apps' own object model.

The specific Office skills (``office.excel_chart_update``, ``office.ppt_update``...) cover what people
ask for most, each with its own fields. Everything else an Office app can change (a chart title's
place, an axis title's font, a heading's colour, a shape's fill) would need a new field each time.
People who know VBA reach all of it through the object model, and the model knows that object model
well, so this skill lets it write short VBA-like steps::

    ActiveSheet.ChartObjects(1).Chart.ChartTitle.Left                        a read
    ActiveSheet.ChartObjects(1).Chart.ChartTitle.Font.Bold = True             a set, read back afterwards
    ActiveSheet.ChartObjects(1).Chart.SetElement(msoElementChartTitleAboveChart)   a method call
    ActiveSheet.ChartObjects(1).Chart.ChartTitle.Left = (ActiveSheet.ChartObjects(1).Chart.ChartArea.Width
        - ActiveSheet.ChartObjects(1).Chart.ChartTitle.Width) / 2           arithmetic on reads

Safety
------
* **No eval.** A small parser reads each step (paths with indexes and arguments, named arguments
  ``Name:=value``, numbers, 'text' or "text", True/False, ``RGB(r, g, b)``, ``Array(...)``, the apps'
  own constants such as ``xlCenter``, ``+ - * / &`` and brackets). Nothing else is understood.
* **Roots.** A path starts at one of a few objects of the active document (``ActiveSheet``,
  ``ActiveDocument``, ``ActivePresentation``...), never at the Application itself, and no step may name
  ``Application``. A step that walks back up to the Application (``ActiveWorkbook.Parent``) stops there.
* **Members are checked twice.** Before anything runs, every name in a step is checked against
  ``DENIED_NAMES`` (code, macros, add-ins, links out, files, printing, passwords...). While it runs, the
  app's own type library says what each name is: a property may be read or set (unless denied); a
  method runs only when it is in ``READ_METHODS``, ``CHANGE_METHODS`` or ``CONFIRM_METHODS``; an object
  whose type is in ``DENIED_TYPES`` (VBProject, OLE objects, connections, fields...) is never used.
* **Text.** File paths, network shares and connection strings are refused wherever they appear; web
  addresses only as a hyperlink's address. Text that would become a formula passes the same check as
  ``office.excel_fill`` (programs, macros and DDE refused; the internet asks first), at parse time for
  literal text and again at run time for text built while running.
* **Destructive steps ask first** through the skill risk system: deleting or clearing (kind "delete"),
  closing (kind "quit": unsaved changes are lost), saving over the file (kind "files") and writing over
  Excel cells that have data (``overwrite``, kind "files").
* **Every set is read back** and reported as held or not. A step that fails stops the list; the result
  says which steps ran.
* **Limits.** ``MAX_STEPS`` steps, ``RUN_LIMIT_S`` seconds, ``MAX_READ_CELLS`` cells read and
  ``office.MAX_FILL_CELLS`` written at once, values trimmed to ``MAX_VALUE_CHARS`` and the whole result
  to ``MAX_DATA_CHARS``.

It only works in an app that is already open: it never starts one. Nothing here logs the steps, the
values or document text: counts and timings only.
"""
from __future__ import annotations

import datetime as _dt
import decimal
import difflib
import json
import logging
import math
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from ..core.text import N_, fmt
from . import office
from .base import SAFE, FunctionSkill, Risk, SkillContext, SkillResult, register

log = logging.getLogger("voxling.skills.office_model")

MAX_STEPS = 30
MAX_STEP_CHARS = 1_000
MAX_DEPTH = 12  # nested brackets and paths inside arguments
RUN_LIMIT_S = 30.0  # all the steps of one call; the COM job itself is cut off at office.CALL_TIMEOUT_S
MAX_READ_CELLS = 2_000  # Excel cells one read may return (office.excel_read is for more)
MAX_VALUE_CHARS = 400
MAX_ARRAY_ROWS = 20
MAX_ARRAY_COLS = 10
MAX_DATA_CHARS = 8_000

APPS = {"excel": office.EXCEL, "word": office.WORD, "powerpoint": office.POWERPOINT}
_APP_ALIASES = {"xl": "excel", "xls": "excel", "xlsx": "excel", "spreadsheet": "excel", "doc": "word",
                "docx": "word", "ppt": "powerpoint", "pptx": "powerpoint", "power point": "powerpoint",
                "powerpnt": "powerpoint", "slides": "powerpoint"}
LABELS = {"excel": "Excel", "word": "Word", "powerpoint": "PowerPoint"}

# Where a path may start: properties of the Application that are the user's document or a part of it.
ROOTS: dict[str, frozenset[str]] = {
    "excel": frozenset({"activeworkbook", "activesheet", "activechart", "activecell", "selection", "activewindow",
                        "workbooks", "worksheets", "sheets", "charts", "range", "cells", "rows", "columns"}),
    "word": frozenset({"activedocument", "documents", "selection", "activewindow"}),
    "powerpoint": frozenset({"activepresentation", "presentations", "activewindow"}),
}

# Names never used anywhere in a step: they run code or macros, reach outside the document (files, the web,
# other programs, mail), print, change passwords or protection, or get back to the Application.
DENIED_NAMES = frozenset(n.casefold() for n in (
    "Application", "Run", "RunAutoMacros", "Shell", "VBProject", "VBE", "VBComponents", "ExecuteExcel4Macro",
    "Evaluate", "_Evaluate", "Excel4MacroSheets", "Excel4IntlMacroSheets", "DialogSheets", "MacroOptions",
    "MacroContainer", "RegisterXLL", "OnTime", "OnKey", "OnRepeat", "OnUndo", "OnAction", "OnCalculate", "OnData",
    "OnDoubleClick", "OnEntry", "OnSheetActivate", "OnSheetDeactivate", "OnWindow", "SendKeys", "CallByName",
    "CreateObject", "GetObject", "ExecuteMso", "CommandBars", "Dialogs", "FileDialog", "Wait", "Quit",
    "FollowHyperlink", "Follow", "Open", "OpenText", "OpenXML", "OpenDatabase", "OpenLinks", "SaveAs", "SaveAs2",
    "SaveCopyAs", "SaveCopyAs2", "SaveAsXMLData", "ExportAsFixedFormat", "ExportAsFixedFormat2",
    "ExportAsFixedFormat3", "Export", "ExportSlide", "PublishObjects", "Publish", "PrintOut", "PrintOut2",
    "PrintPreview", "SendMail", "SendForReview", "SendFaxOverInternet", "MailEnvelope", "Envelope", "MailMerge",
    "Route", "RoutingSlip", "AddIns", "AddIns2", "COMAddIns", "InsertFile", "InsertXML", "InsertDatabase",
    "ImportFragment", "AddOLEObject", "AddOLEControl", "OLEObjects", "OLEFormat", "LinkFormat", "AddMediaObject",
    "AddMediaObject2", "AddMediaObjectFromEmbedTag", "AddPicture", "AddPicture2", "UserPicture", "UserTextured",
    "SetBackgroundPicture", "ApplyTemplate", "ApplyTheme", "ApplyDocumentTheme", "ApplyChartTemplate",
    "SaveChartTemplate", "LoadThemeFile", "AttachedTemplate", "Templates", "ChangeLink", "UpdateLink", "BreakLink",
    "LinkSources", "SetLinkOnData", "UpdateFromFile", "ReloadAs", "ChangeFileAccess", "Refresh", "RefreshAll",
    "QueryTables", "Connections", "Queries", "Model", "PivotCaches", "XmlImport", "XmlImportXml", "XmlMaps",
    "XMLSchemaReferences", "CustomXMLParts", "Fields", "Field", "ActionSettings", "Protect", "Unprotect",
    "ProtectSharing", "UnprotectSharing", "Password", "WritePassword", "SetPasswordEncryptionOptions",
    "PasswordEncryptionProvider", "Permission", "Signatures", "Saved", "AutoSaveOn", "IsAddin", "CheckIn",
    "CheckOut", "DDEExecute", "DDEInitiate", "DDEPoke", "DDERequest", "DDETerminate", "WebPagePreview",
    "SmartTags", "Research", "xlExcel4MacroSheet", "xlExcel4IntlMacroSheet", "xlDialogSheet",
))

# Object types never used (the type library's name, without a leading underscore).
DENIED_TYPES = frozenset(n.casefold() for n in (
    "Application", "VBProject", "VBE", "VBComponents", "VBComponent", "AddIn", "AddIns", "AddIns2", "COMAddIn",
    "COMAddIns", "OLEObject", "OLEObjects", "OLEFormat", "LinkFormat", "QueryTable", "QueryTables",
    "WorkbookConnection", "Connections", "ODBCConnection", "OLEDBConnection", "TextConnection", "WorkbookQuery",
    "Queries", "Model", "ModelConnection", "PivotCache", "PivotCaches", "XmlMap", "XmlMaps",
    "XMLSchemaReferences", "CustomXMLParts", "CustomXMLPart", "Field", "Fields", "MailMerge", "MailEnvelope",
    "Envelope", "RoutingSlip", "ActionSetting", "ActionSettings", "FileDialog", "Dialogs", "Dialog",
    "CommandBars", "CommandBar", "CommandBarControl", "KeyBindings", "KeyBinding", "Templates", "Template",
    "RecentFiles", "RecentFile", "ProtectedViewWindows", "ProtectedViewWindow", "SignatureSet", "Signature",
    "Permission", "PublishObjects", "PublishObject", "SmartTags", "SmartTag", "Research", "FileConverters",
    "Sync", "SharedWorkspace", "ServerPolicy", "DocumentLibraryVersions", "WebOptions", "DefaultWebOptions",
))

# Methods that only find or return something; they change nothing.
READ_METHODS = frozenset(n.casefold() for n in (
    "Item", "ChartObjects", "SeriesCollection", "FullSeriesCollection", "Points", "Axes", "ChartGroups",
    "DataLabels", "Range", "Cell", "Characters", "Words", "Sentences", "Paragraphs", "Lines", "Runs",
    "Find", "FindNext", "FindPrevious", "SpecialCells", "FindBySlideID", "Next", "Previous", "GetPoint",
    "ComputeStatistics", "Information", "Shapes", "Slides", "Count",
))

# Methods that change the document without losing anything (sizes, places, formats, new things).
CHANGE_METHODS = frozenset(n.casefold() for n in (
    "Add", "AddShape", "AddTextbox", "AddTextEffect", "AddLabel", "AddLine", "AddConnector", "AddCurve",
    "AddPolyline", "AddChart", "AddChart2", "AddTable", "AddTitle", "AddComment", "AddCommentThreaded",
    "AddSlide", "AddDatabar", "AddColorScale", "AddIconSetCondition", "AddTop10", "AddAboveAverage",
    "AddUniqueValues", "NewSeries", "SetSourceData", "SetElement", "ApplyLayout", "ApplyDataLabels",
    "ChartWizard", "ClearToMatchStyle", "Select", "Activate", "AutoFit", "AutoFilter", "Sort", "SortSpecial",
    "Merge", "UnMerge", "Insert", "InsertAfter", "InsertBefore", "InsertParagraph", "InsertParagraphAfter",
    "InsertParagraphBefore", "InsertBreak", "FillDown", "FillUp", "FillLeft", "FillRight", "AutoFill", "Group",
    "Ungroup", "Regroup", "BorderAround", "Replace", "Execute", "ClearFormatting", "Solid", "TwoColorGradient",
    "OneColorGradient", "PresetGradient", "PresetTextured", "Patterned", "IncrementLeft", "IncrementTop",
    "IncrementRotation", "ScaleHeight", "ScaleWidth", "Flip", "ZOrder", "Duplicate", "Align", "Distribute",
    "Collapse", "Expand", "MoveStart", "MoveEnd", "Move", "MoveTo", "SetRange", "StartOf", "EndOf", "TypeText",
    "TypeParagraph", "ApplyBulletDefault", "ApplyNumberDefault", "ApplyListTemplate", "RemoveNumbers",
    "ConvertToTable", "AutoFitBehavior", "AutoFormat", "Indent", "Outdent", "Space1", "Space15", "Space2",
    "Reset", "Calculate", "TextToColumns", "Subtotal", "Copy", "Grow", "Shrink", "HomeKey", "EndKey",
    "MoveRight", "MoveLeft", "MoveUp", "MoveDown", "GoTo", "SetShapesDefaultProperties", "PickUp", "Apply",
    "ConvertToShape", "SetPosition", "SetEditingType", "Nodes", "SetFormat", "Split", "DistributeColumns",
    "DistributeRows", "SetHeight", "SetWidth", "SetLeftIndent", "MergeCells", "SplitTable", "Relayout",
))

# Methods that lose something, with the risk kind of the question the user is asked first.
CONFIRM_METHODS: dict[str, str] = {n.casefold(): kind for n, kind in (
    ("Delete", "delete"), ("Clear", "delete"), ("ClearContents", "delete"), ("ClearFormats", "delete"),
    ("ClearComments", "delete"), ("ClearNotes", "delete"), ("ClearOutline", "delete"), ("ClearHyperlinks", "delete"),
    ("RemoveDuplicates", "delete"), ("DeleteNumberFormat", "delete"), ("Close", "quit"), ("Save", "files"),
)}

# Methods allowed only on some types of object (the type library's name).
METHOD_TYPES: dict[str, frozenset[str]] = {
    "execute": frozenset({"find"}),
    "merge": frozenset({"range"}), "unmerge": frozenset({"range"}),
    "goto": frozenset({"selection", "range"}),
    "insert": frozenset({"range", "characters"}),  # not Pictures.Insert(file name)
}
# ``Add`` on these collections opens files or templates when given text, and Excel can add macro sheets.
_NEW_FILE_TYPES = frozenset({"workbooks", "documents", "presentations", "sheets", "worksheets", "charts"})
_MACRO_SHEET_TYPES = (3, 4, -4116)  # xlExcel4MacroSheet, xlExcel4IntlMacroSheet, xlDialogSheet

# Excel Range members that read or write every cell at once.
_CELL_MEMBERS = frozenset({"value", "value2", "formula", "formular1c1", "formula2", "formula2r1c1", "formulalocal",
                           "formular1c1local", "formulaarray", "text", "_default"})

_BUILTINS: dict[str, Any] = {
    "true": True, "false": False, "vbtrue": -1, "vbfalse": 0, "vbblack": 0x000000, "vbred": 0x0000FF,
    "vbgreen": 0x00FF00, "vbyellow": 0x00FFFF, "vbblue": 0xFF0000, "vbmagenta": 0xFF00FF, "vbcyan": 0xFFFF00,
    "vbwhite": 0xFFFFFF, "mstrue": -1, "msotrue": -1, "msofalse": 0, "msoctrue": 1, "msotristatetoggle": -3,
    "msotristatemixed": -2,
}

# Text that reaches outside the document: a drive path, a network share, a URL, a connection string.
_DRIVE_PATH = re.compile(r"(^|[^A-Za-z])[A-Za-z]:[\\/]")
_SHARE = re.compile(r"^\s*(\\\\|//)|\\\\[^\\\s]+\\")
_URL = re.compile(r"\b([a-z][a-z0-9+.\-]{1,15}):(//|[^\s@]*@)", re.IGNORECASE)
_WEB_URL = re.compile(r"^\s*(https?://[^\s\"'<>\\]+|mailto:[^\s\"'<>\\]+)\s*$", re.IGNORECASE)
_CONNECTION = re.compile(r"\b(OLEDB|ODBC|URL|TEXT|FINDER|DSN|Provider|Data Source)\s*[;=]", re.IGNORECASE)
_HOME_PATH = re.compile(r"^\s*~[\\/]|%[A-Za-z_]+%")

# Sorting rows in Excel is office.excel_sort: it leaves totals and the header where they are and reads the new
# order back. A Sort step here would sort whatever range the model guessed, unchecked.
_EXCEL_SORT_NAMES = frozenset({"sort", "sortspecial", "sortfields"})
SORT_HINT = ("sorting is not done with office.do: call office.excel_sort with the column (its header, its letter, "
             "or its place such as 2 for the second column) and the order")

NOT_USABLE = N_("Voxling cannot use those Office steps.")  # tr: the user's request was turned into steps Voxling refuses
NOT_ALL_DONE = N_("Office did not do every step, so Voxling stopped at the one that failed.")
NOT_HELD = N_("Office did not take every change.")


class StepError(Exception):
    """A step that cannot be parsed, is not allowed, or fails while running (English, for the model)."""


# --------------------------------------------------------------------------- parsing

_TOKEN = re.compile(r"""
    (?P<space>\s+)
  | (?P<number>&[Hh][0-9A-Fa-f]+&?|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
  | (?P<str1>'(?:[^']|'')*')
  | (?P<str2>"(?:[^"]|"")*")
  | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>:=|<>|[().,=+\-*/&])
""", re.VERBOSE)


@dataclass
class Seg:
    name: str
    args: list[tuple[str | None, Any]] | None = None  # None: no brackets; each (name or None, expression)


@dataclass
class Path:
    segs: list[Seg]


@dataclass
class Lit:
    value: Any


@dataclass
class Const:
    name: str


@dataclass
class ArrayExpr:
    items: list[Any]


@dataclass
class RGBExpr:
    parts: list[Any]


@dataclass
class Unary:
    op: str
    expr: Any


@dataclass
class Bin:
    op: str
    left: Any
    right: Any


class _Missing:
    def __repr__(self) -> str:
        return "Missing"


MISSING = _Missing()


@dataclass
class Step:
    text: str
    target: Path
    value: Any = None  # an expression for a set, else None
    is_set: bool = False


def _tokens(text: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            raise StepError(f"cannot read {text[pos:pos + 12]!r} (only object paths, numbers, 'text', True/False, "
                            "constants, + - * / & and brackets are understood)")
        pos = m.end()
        kind = m.lastgroup or ""
        if kind == "space":
            continue
        if kind in ("str1", "str2"):
            q = m.group()[0]
            out.append(("str", m.group()[1:-1].replace(q + q, q)))
        else:
            out.append((kind, m.group()))
    return out


class _Parser:
    def __init__(self, text: str, app: str) -> None:
        self.toks = _tokens(text)
        self.i = 0
        self.app = app
        self.depth = 0

    def peek(self, k: int = 0) -> tuple[str, str]:
        j = self.i + k
        return self.toks[j] if j < len(self.toks) else ("end", "")

    def take(self, value: str | None = None, kind: str | None = None) -> tuple[str, str]:
        tok = self.peek()
        if (value is not None and tok[1] != value) or (kind is not None and tok[0] != kind):
            want = value or kind
            got = tok[1] or "the end"
            raise StepError(f"expected {want!r} but found {got!r}")
        self.i += 1
        return tok

    def _nest(self) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise StepError("too deeply nested")

    def step(self, text: str) -> Step:
        tok = self.peek()
        if tok[0] == "name" and tok[1].casefold() in ("set", "call", "let") and self.peek(1)[0] == "name":
            self.i += 1
        target = self.path()
        if self.peek() == ("op", "="):
            self.i += 1
            value = self.expr()
            if self.peek()[0] != "end":
                raise StepError(f"unexpected {self.peek()[1]!r} after the value")
            return Step(text, target, value, True)
        if self.peek()[0] != "end":
            raise StepError(f"unexpected {self.peek()[1]!r}; a step is a path, a path = value, or a method call")
        return Step(text, target)

    def path(self) -> Path:
        segs = [self.seg()]
        while self.peek() == ("op", "."):
            self.i += 1
            segs.append(self.seg())
        if segs[0].name.casefold() == "application" and len(segs) > 1 and segs[0].args is None:
            segs = segs[1:]  # "Application.ActiveSheet" is "ActiveSheet"
        return Path(segs)

    def seg(self) -> Seg:
        name = self.take(kind="name")[1]
        args = None
        if self.peek() == ("op", "("):
            args = self.args()
        return Seg(name, args)

    def args(self) -> list[tuple[str | None, Any]]:
        self._nest()
        self.take("(")
        out: list[tuple[str | None, Any]] = []
        if self.peek() == ("op", ")"):
            self.i += 1
            self.depth -= 1
            return out
        while True:
            if self.peek() in (("op", ","), ("op", ")")):
                out.append((None, Lit(MISSING)))  # Range.Sort(, , , Order1) style: a left-out argument
            elif self.peek()[0] == "name" and self.peek(1) == ("op", ":="):
                name = self.take()[1]
                self.i += 1
                out.append((name, self.expr()))
            else:
                if any(n for n, _ in out):
                    raise StepError("a positional argument cannot follow a named one")
                out.append((None, self.expr()))
            if self.peek() == ("op", ","):
                self.i += 1
                continue
            self.take(")")
            break
        self.depth -= 1
        return out

    def expr(self) -> Any:
        self._nest()
        left = self.term()
        while self.peek() in (("op", "+"), ("op", "-"), ("op", "&")):
            op = self.take()[1]
            left = Bin(op, left, self.term())
        self.depth -= 1
        return left

    def term(self) -> Any:
        left = self.unary()
        while self.peek() in (("op", "*"), ("op", "/")):
            op = self.take()[1]
            left = Bin(op, left, self.unary())
        return left

    def unary(self) -> Any:
        if self.peek() in (("op", "-"), ("op", "+")):
            op = self.take()[1]
            self._nest()
            inner = self.unary()
            self.depth -= 1
            return Unary(op, inner)
        return self.atom()

    def atom(self) -> Any:
        kind, text = self.peek()
        if kind == "number":
            self.i += 1
            if text.startswith("&"):
                return Lit(int(text.strip("&")[1:], 16))
            value = float(text)
            return Lit(int(value) if value.is_integer() and not re.search(r"[.eE]", text) else value)
        if kind == "str":
            self.i += 1
            return Lit(text)
        if text == "(":
            self._nest()
            self.i += 1
            inner = self.expr()
            self.take(")")
            self.depth -= 1
            return inner
        if kind == "name":
            low = text.casefold()
            nxt = self.peek(1)
            if low == "array" and nxt == ("op", "("):
                self.i += 1
                return ArrayExpr([e for _, e in self.args()])
            if low == "rgb" and nxt == ("op", "("):
                self.i += 1
                parts = [e for _, e in self.args()]
                if len(parts) != 3:
                    raise StepError("RGB takes three numbers: RGB(red, green, blue)")
                return RGBExpr(parts)
            if nxt in (("op", "."), ("op", "(")) or low in ROOTS.get(self.app, ()) or low == "application":
                return self.path()
            self.i += 1
            if low in ("true", "false"):
                return Lit(low == "true")
            if low == "nothing":
                raise StepError("Nothing is not supported")
            return Const(text)
        raise StepError(f"expected a value but found {text or 'the end'!r}")


def _outside_quotes(text: str) -> str:
    """The step with its quoted text blanked out (a ':' inside 'text' is just text)."""
    return re.sub(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"", "''", text)


def parse_step(text: str, app: str) -> Step:
    text = str(text or "").strip()
    if not text:
        raise StepError("the step is empty")
    if len(text) > MAX_STEP_CHARS:
        raise StepError(f"the step is longer than {MAX_STEP_CHARS} characters")
    if re.match(r"(?i)\s*(dim|with|for|if|sub|function)\b", text) or re.search(r":(?!=)", _outside_quotes(text)):
        raise StepError("one statement per step, written out in full: no Dim, With, variables, loops or ':' "
                        "(put each statement in its own step)")
    p = _Parser(text, app)
    if not p.toks:
        raise StepError("the step is empty")
    return p.step(text)


# --------------------------------------------------------------------------- the checks made before anything runs


def _walk(node: Any):
    """Every node of an expression or path, depth first."""
    yield node
    if isinstance(node, Path):
        for seg in node.segs:
            for _, arg in seg.args or ():
                yield from _walk(arg)
    elif isinstance(node, (ArrayExpr, RGBExpr)):
        for item in (node.items if isinstance(node, ArrayExpr) else node.parts):
            yield from _walk(item)
    elif isinstance(node, Unary):
        yield from _walk(node.expr)
    elif isinstance(node, Bin):
        yield from _walk(node.left)
        yield from _walk(node.right)


def _hyperlink_place(path: Path, seg_index: int | None, is_set_target: bool) -> bool:
    """Is a web address allowed here: an argument of ``Hyperlinks.Add`` or the value of ``.Address``?"""
    names = [s.name.casefold() for s in path.segs]
    if is_set_target:
        return names[-1] in ("address", "subaddress")
    return (seg_index is not None and names[seg_index] == "add" and seg_index > 0
            and names[seg_index - 1] == "hyperlinks")


def text_problem(value: str, *, web_ok: bool = False) -> str:
    """Why this text may not be used in a step ("" when it may)."""
    if _SHARE.search(value):
        return "network shares are not used"
    if _DRIVE_PATH.search(value) or _HOME_PATH.search(value):
        return "file paths are not used (the files and Office skills save and open files)"
    if _CONNECTION.search(value):
        return "connection strings are not used"
    if value.lstrip().startswith(office._FORMULA_START) and len(value.strip()) > 1:
        return ""  # a formula's web addresses are office._formula_risk's: the user is asked first
    if _URL.search(value):
        if web_ok and _WEB_URL.match(value):
            return ""
        return "web addresses are used only as a hyperlink's address"
    return ""


@dataclass
class Checked:
    app: str
    steps: list[Step]
    risk: Risk
    literals: set[str] = field(default_factory=set)  # text checked here; text built while running is checked again


def check(app: Any, raw_steps: Any) -> Checked:
    """Parse and check every step without touching Office. Raises ``StepError`` naming the step."""
    app = normalize_app(app)
    if app not in APPS:
        raise StepError('app must be "excel", "word" or "powerpoint"')
    if not isinstance(raw_steps, list) or not raw_steps:
        raise StepError("steps must be a list of one or more steps")
    if len(raw_steps) > MAX_STEPS:
        raise StepError(f"at most {MAX_STEPS} steps in one call; split the work into several calls")
    steps: list[Step] = []
    confirm: dict[str, str] = {}  # kind -> reason
    network: Risk | None = None
    literals: set[str] = set()
    for n, raw in enumerate(raw_steps, 1):
        try:
            if not isinstance(raw, str):
                raise StepError("each step is one line of text")
            step = parse_step(raw, app)
            paths: list[tuple[Path, bool]] = [(step.target, True)]
            nodes = list(_walk(step.target)) + (list(_walk(step.value)) if step.is_set else [])
            paths += [(p, False) for p in nodes if isinstance(p, Path) and p is not step.target]
            for path, is_target in paths:
                root = path.segs[0]
                if root.name.casefold() not in ROOTS[app]:
                    raise StepError(f"a path must start at one of: {_roots_text(app)} (not {root.name})")
                for i, seg in enumerate(path.segs):
                    low = seg.name.casefold()
                    if app == "excel" and low in _EXCEL_SORT_NAMES:
                        raise StepError(SORT_HINT)
                    if low in DENIED_NAMES:
                        raise StepError(f"{seg.name} is not allowed: it could run code, reach outside the document, "
                                        "or change protection or Office itself")
                    if low in CONFIRM_METHODS:
                        kind = CONFIRM_METHODS[low]
                        confirm[kind] = _CONFIRM_REASONS[kind]
                    for _, arg in seg.args or ():
                        for node in _walk(arg):
                            if isinstance(node, Lit) and isinstance(node.value, str):
                                why = text_problem(node.value, web_ok=_hyperlink_place(path, i, False))
                                if why:
                                    raise StepError(f"text {node.value[:40]!r}: {why}")
                if is_target and step.is_set and path.segs[-1].name.casefold() in DENIED_NAMES:
                    raise StepError(f"{path.segs[-1].name} cannot be set")
            for node in nodes:
                if isinstance(node, Const) and node.name.casefold() in DENIED_NAMES:
                    raise StepError(f"{node.name} is not allowed")
            if step.is_set:
                for node in _walk(step.value):
                    if isinstance(node, Lit) and isinstance(node.value, str):
                        why = text_problem(node.value, web_ok=_hyperlink_place(step.target, None, True))
                        if why:
                            raise StepError(f"text {node.value[:40]!r}: {why}")
            texts = [node.value for node in nodes if isinstance(node, Lit) and isinstance(node.value, str)]
            risk = office._formula_risk(texts)
            if risk is not None:
                if risk.level == "deny":
                    raise StepError("formulas that start programs, run macros or use DDE are not allowed")
                network = risk
            literals.update(texts)
        except StepError as exc:
            raise StepError(f"step {n} ({_clip(str(raw), 80)}): {exc}") from None
        steps.append(step)
    if confirm:
        # The strongest question wins: deleting or closing loses work; saving overwrites the file.
        for kind in ("delete", "quit", "files"):
            if kind in confirm:
                return Checked(app, steps, Risk("confirm", confirm[kind], kind,
                                                 permission={"files": "overwrite"}.get(kind, kind)), literals)
    if network is not None:
        return Checked(app, steps, network, literals)
    return Checked(app, steps, SAFE, literals)


_CONFIRM_REASONS = {
    "delete": N_("This deletes or clears content in the document, and Office cannot undo it."),
    "quit": N_("This closes a document; changes that are not saved are lost."),
    "files": N_("This saves the document over its file."),
}


def _roots_text(app: str) -> str:
    names = {"activeworkbook": "ActiveWorkbook", "activesheet": "ActiveSheet", "activechart": "ActiveChart",
             "activecell": "ActiveCell", "selection": "Selection", "activewindow": "ActiveWindow",
             "workbooks": "Workbooks", "worksheets": "Worksheets", "sheets": "Sheets", "charts": "Charts",
             "range": "Range", "cells": "Cells", "rows": "Rows", "columns": "Columns",
             "activedocument": "ActiveDocument", "documents": "Documents",
             "activepresentation": "ActivePresentation", "presentations": "Presentations"}
    return ", ".join(names.get(r, r) for r in sorted(ROOTS[app]))


def _clip(text: str, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def normalize_app(value: Any) -> str:
    low = " ".join(str(value or "").casefold().replace("microsoft", "").split())
    return _APP_ALIASES.get(low, low)


# --------------------------------------------------------------------------- the object model through COM

INVOKE_FUNC, INVOKE_GET, INVOKE_PUT, INVOKE_PUTREF = 1, 2, 4, 8


@dataclass
class Member:
    name: str
    memid: int
    kinds: dict[int, tuple[int, list[str]]] = field(default_factory=dict)  # invkind -> (param count, param names)

    @property
    def is_method(self) -> bool:
        return INVOKE_FUNC in self.kinds and INVOKE_GET not in self.kinds


@dataclass
class ObjType:
    name: str  # the type library's name without a leading underscore: Range, Chart, Worksheet, FillFormat...
    members: dict[str, Member]  # by lower-case name
    default: Member | None = None  # DISPID_VALUE (0): Item on collections, _Default on an Excel Range


class ComApi:
    """What the steps need from COM: the type of an object, calling one of its members, constants.

    Everything runs on the Office COM thread. Types and constants are kept for the life of the process
    (an Office type library does not change while Voxling runs)."""

    def __init__(self) -> None:
        self._types: dict[tuple[str, str], ObjType] = {}
        self._constants: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def is_object(value: Any) -> bool:
        return getattr(value, "_comobj", None) is not None

    def type_of(self, obj: Any) -> ObjType:
        try:
            ti = obj._comobj.GetTypeInfo(0)
            name = str(ti.GetDocumentation(-1)[0])
            lib = ti.GetContainingTypeLib()[0]
            lib_name = str(lib.GetDocumentation(-1)[0])
        except Exception as exc:  # noqa: BLE001 - no type information: the object is not used
            raise StepError("Office does not describe this object, so Voxling does not use it") from exc
        key = (lib_name, name)
        with self._lock:
            known = self._types.get(key)
        if known is not None:
            return known
        members: dict[str, Member] = {}
        ta = ti.GetTypeAttr()
        for i in range(int(ta.cFuncs)):
            fd = ti.GetFuncDesc(i)
            if fd.wFuncFlags & 1:  # FUNCFLAG_FRESTRICTED: not for scripts
                continue
            names = list(ti.GetNames(fd.memid, fd.cParams + 1))
            if not names:
                continue
            m = members.setdefault(names[0].casefold(), Member(names[0], int(fd.memid)))
            m.kinds[int(fd.invkind)] = (int(fd.cParams), [str(n) for n in names[1:]])
        default = next((m for m in members.values() if m.memid == 0), None)
        found = ObjType(name.lstrip("_"), members, default)
        with self._lock:
            self._types[key] = found
        return found

    def invoke(self, obj: Any, member: Member, kind: int, args: list[Any]) -> Any:
        from comtypes.automation import VARIANT

        values = []
        for a in args:
            if a is MISSING:
                values.append(VARIANT.missing)
            elif self.is_object(a):
                values.append(a._comobj)
            else:
                values.append(a)
        return obj._comobj.Invoke(member.memid, *values, _invkind=kind)

    def constant(self, app: Any, name: str) -> Any:
        table = self._table(app)
        low = name.casefold()
        if low not in table:
            raise StepError(f"{name} is not a known constant of this app or of Office; use its number")
        return table[low]

    def _table(self, app: Any) -> dict[str, Any]:
        ti = app._comobj.GetTypeInfo(0)
        lib = ti.GetContainingTypeLib()[0]
        lib_name = str(lib.GetDocumentation(-1)[0])
        with self._lock:
            known = self._constants.get(lib_name)
        if known is not None:
            return known
        table: dict[str, Any] = {}
        _enum_values(lib, table)
        try:  # the Office library: msoTrue, msoElementChartTitleAboveChart, msoShapeRectangle...
            from comtypes.typeinfo import LoadRegTypeLib

            _enum_values(LoadRegTypeLib("{2DF8D04C-5BFA-101B-BDE5-00AA0044DE52}", 2, 0), table)
        except Exception:  # noqa: BLE001 - mso constants then need their numbers
            log.debug("the Office type library could not be read")
        with self._lock:
            self._constants[lib_name] = table
        return table


def _enum_values(lib: Any, table: dict[str, Any]) -> None:
    for i in range(int(lib.GetTypeInfoCount())):
        if lib.GetTypeInfoType(i) != 0:  # TKIND_ENUM
            continue
        ti = lib.GetTypeInfo(i)
        for j in range(int(ti.GetTypeAttr().cVars)):
            vd = ti.GetVarDesc(j)
            try:
                name = ti.GetNames(vd.memid)[0]
                table.setdefault(str(name).casefold(), vd._.lpvarValue[0].value)
            except Exception:  # noqa: BLE001
                continue


_api: Any = None
_api_lock = threading.Lock()


def api() -> Any:
    global _api
    with _api_lock:
        if _api is None:
            _api = ComApi()
        return _api


def use_api(new: Any) -> Any:
    """Swap the COM access (tests). Returns the previous one."""
    global _api
    with _api_lock:
        previous, _api = _api, new
    return previous


# --------------------------------------------------------------------------- running the steps (COM thread)


@dataclass
class _Ran:
    entries: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    failed_step: int = 0


class _Engine:
    def __init__(self, com: office.ComLayer, app_name: str, app: Any, checked: Checked, overwrite: bool,
                 deadline: float) -> None:
        self.com = com
        self.api = api()
        self.app_name = app_name
        self.app = app
        self.checked = checked
        self.overwrite = overwrite
        self.deadline = deadline
        self.label = LABELS[app_name]

    # ---------------------------------------------------------------- values

    def value(self, node: Any) -> Any:
        if time.monotonic() > self.deadline:
            raise StepError(f"the steps took longer than {RUN_LIMIT_S:.0f} s")
        if isinstance(node, Lit):
            return node.value
        if isinstance(node, Const):
            low = node.name.casefold()
            if low in _BUILTINS:
                return _BUILTINS[low]
            return self.api.constant(self.app, node.name)
        if isinstance(node, Path):
            return self.get(node)
        if isinstance(node, ArrayExpr):
            return [self.value(i) for i in node.items]
        if isinstance(node, RGBExpr):
            parts = [self.value(p) for p in node.parts]
            if not all(isinstance(p, (int, float)) and not isinstance(p, bool) and 0 <= p <= 255 for p in parts):
                raise StepError("RGB takes three numbers from 0 to 255")
            r, g, b = (int(round(p)) for p in parts)
            return r + g * 256 + b * 65536
        if isinstance(node, Unary):
            v = self.value(node.expr)
            if not _number(v):
                raise StepError("- and + go before a number")
            return -v if node.op == "-" else v
        if isinstance(node, Bin):
            a, b = self.value(node.left), self.value(node.right)
            if node.op == "&":
                return _text(a) + _text(b)
            if node.op == "+" and isinstance(a, str) and isinstance(b, str):
                return a + b
            if not (_number(a) and _number(b)):
                raise StepError(f"{node.op} needs two numbers")
            if node.op == "+":
                return a + b
            if node.op == "-":
                return a - b
            if node.op == "*":
                return a * b
            if b == 0:
                raise StepError("division by zero")
            return a / b
        raise StepError("this value is not understood")

    def args(self, seg: Seg, *, web_ok: bool = False) -> tuple[list[Any], dict[str, Any]]:
        pos: list[Any] = []
        named: dict[str, Any] = {}
        for name, expr in seg.args or ():
            v = self.value(expr)
            self.text_ok(v, web_ok=web_ok)
            if name is None:
                pos.append(v)
            else:
                named[name.casefold()] = v
        return pos, named

    def text_ok(self, value: Any, *, web_ok: bool) -> None:
        """Every text passes the path and address checks again, now that the object it goes to is known;
        text built while running also passes the formula check (written text passed it before the run)."""
        for s in office._strings(value):
            why = text_problem(s, web_ok=web_ok)
            if why:
                raise StepError(f"text {s[:40]!r}: {why}")
            if s not in self.checked.literals and office._formula_risk([s]) is not None:
                raise StepError("text built while running would become a formula that runs programs or reaches "
                                "the internet; write it in the step itself")

    # ---------------------------------------------------------------- objects

    def type_of(self, obj: Any) -> ObjType:
        t = self.api.type_of(obj)
        if t.name.casefold() in DENIED_TYPES:
            raise StepError(f"that leads to {t.name}, which Voxling does not use (it could run code or reach outside "
                            "the document)")
        return t

    def member(self, obj: Any, name: str) -> tuple[ObjType, Member]:
        t = self.type_of(obj)
        m = t.members.get(name.casefold())
        if m is None:
            near = difflib.get_close_matches(name.casefold(), list(t.members), n=4, cutoff=0.6)
            hint = f" Did you mean {', '.join(t.members[n].name for n in near)}?" if near else ""
            raise StepError(f"{t.name} has no member {name}.{hint}")
        if m.name.casefold() in DENIED_NAMES:
            raise StepError(f"{m.name} is not allowed")
        return t, m

    def method_allowed(self, t: ObjType, m: Member, pos: list[Any], named: dict[str, Any]) -> None:
        low = m.name.casefold()
        if low not in READ_METHODS and low not in CHANGE_METHODS and low not in CONFIRM_METHODS:
            raise StepError(f"{t.name}.{m.name} is a method Voxling does not run here")
        only = METHOD_TYPES.get(low)
        if only is not None and t.name.casefold() not in only:
            raise StepError(f"{m.name} is not used on {t.name}")
        if low in ("close", "save") and any(isinstance(v, str) for v in [*pos, *named.values()]):
            raise StepError(f"{m.name} does not take a file name here (office.excel_save and the other save skills "
                            "save to a file)")
        if low == "copy" and not pos and not named:
            raise StepError("Copy needs a destination here (Copy without one replaces the user's clipboard)")
        if low == "add" and t.name.casefold() in _NEW_FILE_TYPES:
            if any(isinstance(v, str) for v in [*pos, *named.values()]):
                raise StepError(f"{t.name}.Add does not take text here (it would open a file or a template)")
            kind = named.get("type", pos[3] if len(pos) > 3 else None)
            if kind in _MACRO_SHEET_TYPES:
                raise StepError("macro and dialog sheets are not added")
        if low == "add" and t.name.casefold() == "listobjects":
            source = named.get("sourcetype", pos[0] if pos else None)
            if source not in (None, MISSING, 1):  # xlSrcRange only: no external data, queries or models
                raise StepError("a table is added from a range of cells only")

    def call_member(self, obj: Any, t: ObjType, m: Member, kind: int, pos: list[Any], named: dict[str, Any]) -> Any:
        _count, names = m.kinds[kind]
        args = list(pos)
        if named:
            lower = [n.casefold() for n in names]
            for key, v in named.items():
                if key not in lower:
                    raise StepError(f"{m.name} has no argument {key}; its arguments are {', '.join(names) or 'none'}")
                idx = lower.index(key)
                if idx < len(pos):
                    raise StepError(f"{key} is given twice")
                while len(args) <= idx:
                    args.append(MISSING)
                args[idx] = v
        while args and args[-1] is MISSING:
            args.pop()
        args = [self.com.array2d(_rows(a)) if _is_table(a) else a for a in args]
        return self.api.invoke(obj, m, kind, args)

    def index(self, obj: Any, pos: list[Any], named: dict[str, Any], where: str) -> Any:
        """``X(1)`` where X takes no arguments: X's default member (Item on a collection)."""
        if obj is None:
            raise StepError(f"{where} is empty (Nothing)")
        if not self.api.is_object(obj):
            raise StepError(f"{where} is a value, not a collection")
        t = self.type_of(obj)
        d = t.members.get("item") or t.default  # Item: a Range's default member would give its value instead
        if d is None:
            raise StepError(f"{t.name} cannot be indexed")
        if d.is_method:
            self.method_allowed(t, d, pos, named)
            return self.call_member(obj, t, d, INVOKE_FUNC, pos, named)
        return self.call_member(obj, t, d, INVOKE_GET, pos, named)

    def step_into(self, obj: Any, seg: Seg, *, last_call: bool = False) -> Any:
        """One segment: a property read (with arguments or an index) or an allowed method."""
        if obj is None:
            raise StepError(f"there is nothing before {seg.name} (Nothing)")
        if not self.api.is_object(obj):
            raise StepError(f"{seg.name} is asked of a value, not of an object")
        t, m = self.member(obj, seg.name)
        pos, named = self.args(seg, web_ok=m.name.casefold() == "add" and t.name.casefold() == "hyperlinks")
        given = len(pos) + len(named)
        if INVOKE_GET in m.kinds:
            count, _ = m.kinds[INVOKE_GET]
            self.cell_guard(obj, t, m.name, reading=True)
            if given and count == 0:
                return self.index(self.call_member(obj, t, m, INVOKE_GET, [], {}), pos, named, m.name)
            return self.call_member(obj, t, m, INVOKE_GET, pos, named)
        if INVOKE_FUNC in m.kinds:
            self.method_allowed(t, m, pos, named)
            if not last_call and m.name.casefold() not in READ_METHODS and m.name.casefold() not in CHANGE_METHODS:
                raise StepError(f"{m.name} can only be the last part of a step")
            count, _ = m.kinds[INVOKE_FUNC]
            if given and count == 0:
                return self.index(self.call_member(obj, t, m, INVOKE_FUNC, [], {}), pos, named, m.name)
            return self.call_member(obj, t, m, INVOKE_FUNC, pos, named)
        raise StepError(f"{t.name}.{m.name} can only be set")

    def root(self, seg: Seg) -> Any:
        low = seg.name.casefold()
        if low not in ROOTS[self.app_name]:
            raise StepError(f"a path must start at one of: {_roots_text(self.app_name)}")
        t = self.api.type_of(self.app)  # the Application: only its document roots are read
        m = t.members.get(low)
        if m is None or INVOKE_GET not in m.kinds:
            raise StepError(f"{self.label} has no {seg.name}")
        pos, named = self.args(seg)
        count, _ = m.kinds[INVOKE_GET]
        if (pos or named) and count == 0:
            return self.index(self.call_member(self.app, t, m, INVOKE_GET, [], {}), pos, named, m.name)
        try:
            value = self.call_member(self.app, t, m, INVOKE_GET, pos, named)
        except Exception:
            if low != "activepresentation":
                raise
            # PowerPoint has no active presentation when none of its windows has had focus: the newest one
            decks = self.app.Presentations
            if not decks.Count:
                raise StepError("no presentation is open in PowerPoint") from None
            value = decks.Item(decks.Count)
        if value is None:
            raise StepError(f"{seg.name} is empty: nothing of that kind is active in {self.label}")
        return value

    def get(self, path: Path, *, last_call: bool = False) -> Any:
        obj = self.root(path.segs[0])
        for i, seg in enumerate(path.segs[1:], 1):
            obj = self.step_into(obj, seg, last_call=last_call and i == len(path.segs) - 1)
        if self.api.is_object(obj):
            self.type_of(obj)  # refuse to hand on an object of a denied type
        return obj

    def cell_guard(self, obj: Any, t: ObjType, member: str, *, reading: bool) -> None:
        """Excel ranges: at most MAX_READ_CELLS read at once; writing is capped and needs overwrite over data."""
        if self.app_name != "excel" or t.name.casefold() != "range" or member.casefold() not in _CELL_MEMBERS:
            return
        try:
            cells = int(self.read_plain(obj, "CountLarge"))
        except Exception:  # noqa: BLE001
            cells = int(self.read_plain(obj, "Count"))
        if reading and cells > MAX_READ_CELLS:
            raise StepError(f"that range has {cells} cells; read at most {MAX_READ_CELLS} at once "
                            "(office.excel_read reads a sheet's values)")
        if not reading:
            if cells > office.MAX_FILL_CELLS:
                raise StepError(f"that range has {cells} cells; write at most {office.MAX_FILL_CELLS} at once")
            if not self.overwrite:
                filled = int(self.app.WorksheetFunction.CountA(obj) or 0)
                if filled:
                    raise StepError(f"{filled} of those cells already have data; call again with overwrite true "
                                    "to write over them (the user is asked first)")

    def read_plain(self, obj: Any, name: str) -> Any:
        t = self.api.type_of(obj)
        m = t.members.get(name.casefold())
        if m is None or INVOKE_GET not in m.kinds:
            raise StepError(f"{t.name} has no {name}")
        return self.api.invoke(obj, m, INVOKE_GET, [])

    # ---------------------------------------------------------------- one step

    def run(self, n: int, step: Step) -> dict[str, Any]:
        if not step.is_set:
            if len(step.target.segs) == 1:
                value = self.get(step.target)
                return {"step": n, "read": _clip(step.text, 120), "value": self.plain(value)}
            obj = self.get(Path(step.target.segs[:-1]))
            seg = step.target.segs[-1]
            t, m = self.member(obj, seg.name)
            result = self.step_into(obj, seg, last_call=True)
            if m.is_method:
                out = {"step": n, "did": _clip(step.text, 120)}
                if result is not None:
                    out["returned"] = self.plain(result)
                return out
            return {"step": n, "read": _clip(step.text, 120), "value": self.plain(result)}
        return self.set(n, step)

    def set(self, n: int, step: Step) -> dict[str, Any]:
        segs = step.target.segs
        if len(segs) == 1:
            raise StepError(f"{segs[0].name} itself cannot be set; set one of its properties")
        obj = self.get(Path(segs[:-1]))
        seg = segs[-1]
        if obj is None or not self.api.is_object(obj):
            raise StepError(f"there is no object to set {seg.name} on")
        t, m = self.member(obj, seg.name)
        wanted = self.value(step.value)
        self.text_ok(wanted, web_ok=_hyperlink_place(step.target, None, True) and t.name.casefold() == "hyperlink")
        pos, named = self.args(seg)
        put = INVOKE_PUTREF if self.api.is_object(wanted) and INVOKE_PUTREF in m.kinds else INVOKE_PUT
        target, target_t, target_m, read_pos, read_named = obj, t, m, pos, named
        if put not in m.kinds:
            if INVOKE_GET not in m.kinds:
                raise StepError(f"{t.name}.{m.name} cannot be set")
            # "Cells(2, 3) = 5", "Paragraphs(1) = ...": set the default value of what the path finds
            inner = self.step_into(obj, seg)
            if not self.api.is_object(inner):
                raise StepError(f"{t.name}.{m.name} is read-only")
            target_t = self.type_of(inner)
            d = target_t.default
            if d is None or INVOKE_PUT not in d.kinds:
                raise StepError(f"{t.name}.{m.name} is read-only")
            target, target_m, read_pos, read_named, put = inner, d, [], {}, INVOKE_PUT
        if read_named:
            raise StepError("named arguments in the property being set are not supported")
        self.cell_guard(target, target_t, target_m.name, reading=False)
        value = self.com.array2d(_rows(wanted)) if _is_table(wanted) else wanted
        self.api.invoke(target, target_m, put, [*read_pos, value])
        out: dict[str, Any] = {"step": n, "set": _clip(step.text.split("=", 1)[0].strip(), 120),
                               "to": self.plain(wanted)}
        try:
            if INVOKE_GET not in target_m.kinds:
                raise StepError("write-only")
            now = self.call_member(target, target_t, target_m, INVOKE_GET, read_pos, read_named)
            out["now"] = self.plain(now)
            out["held"] = _holds(self, wanted, now)
        except Exception:  # noqa: BLE001 - it was set, but cannot be read back
            out["held"] = None
        return out

    # ---------------------------------------------------------------- results

    def plain(self, value: Any, depth: int = 0) -> Any:
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return round(value, 4) if math.isfinite(value) else str(value)
        if isinstance(value, decimal.Decimal):
            return float(value)
        if isinstance(value, str):
            return _clip_value(value)
        if isinstance(value, (_dt.datetime, _dt.date)):
            return value.isoformat()
        if isinstance(value, (list, tuple)):
            if depth >= 2:
                return "…"
            items = list(value)
            limit = MAX_ARRAY_ROWS if depth == 0 else MAX_ARRAY_COLS
            out = [self.plain(v, depth + 1) for v in items[:limit]]
            if len(items) > limit:
                out.append(f"… {len(items) - limit} more")
            return out
        if self.api.is_object(value):
            try:
                t = self.api.type_of(value)
            except StepError:
                return {"object": "unknown"}
            out: dict[str, Any] = {"object": t.name}
            if t.name.casefold() in DENIED_TYPES:
                return out
            for prop in ("Name", "Count"):
                m = t.members.get(prop.casefold())
                if m is not None and INVOKE_GET in m.kinds and m.kinds[INVOKE_GET][0] == 0:
                    try:
                        v = self.api.invoke(value, m, INVOKE_GET, [])
                        if isinstance(v, (str, int)) and not isinstance(v, bool):
                            out[prop.casefold()] = _clip_value(v) if isinstance(v, str) else v
                    except Exception:  # noqa: BLE001
                        pass
            return out
        return _clip_value(str(value))


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _text(v: Any) -> str:
    if isinstance(v, bool):
        return "True" if v else "False"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return "" if v is None else str(v)


def _is_table(v: Any) -> bool:
    return isinstance(v, list) and bool(v) and all(isinstance(r, list) and r for r in v) \
        and len({len(r) for r in v}) == 1 and not any(isinstance(c, list) for r in v for c in r)


def _rows(v: list[list[Any]]) -> list[list[Any]]:
    return [[None if c is MISSING else c for c in r] for r in v]


def _clip_value(text: str) -> str:
    return text if len(text) <= MAX_VALUE_CHARS else text[: MAX_VALUE_CHARS - 1] + "…"


def _truthy(v: Any) -> bool | None:
    if isinstance(v, bool):
        return v
    if _number(v) and v in (-1, 1, 0):
        return v != 0
    return None


def _holds(engine: _Engine, wanted: Any, now: Any) -> bool:
    if isinstance(wanted, bool) or isinstance(now, bool):
        a, b = _truthy(wanted), _truthy(now)
        return a is not None and a == b
    if _number(wanted) and _number(now):
        return abs(float(wanted) - float(now)) <= max(1.0, abs(float(wanted)) * 0.005)
    if isinstance(wanted, str):
        if engine.api.is_object(now):  # Style = 'Heading 1' reads back a Style object
            for prop in ("NameLocal", "Name"):
                try:
                    if str(engine.read_plain(now, prop)).casefold() == wanted.strip().casefold():
                        return True
                except Exception:  # noqa: BLE001
                    continue
            return False
        if now is None:
            return False
        clean = lambda s: " ".join(str(s).replace("\r", "\n").replace("\x07", "").split()).casefold()  # noqa: E731
        if _number(now):
            try:
                return abs(float(wanted) - float(now)) < 1e-9
            except ValueError:
                return False
        return clean(wanted) == clean(now)
    if isinstance(wanted, list):
        return True  # a table of values: Excel stores numbers and text its own way
    if engine.api.is_object(wanted):
        return engine.api.is_object(now)
    return wanted == now


def execute(com: office.ComLayer, checked: Checked, overwrite: bool) -> dict[str, Any]:
    """Run the steps in the app that is open (COM thread). Stops at the first step that fails."""
    progid = APPS[checked.app]
    label = LABELS[checked.app]
    app, _ = office._get_app(com, progid, start=False)
    alerts = _quiet(app, checked.app)
    ran = _Ran()
    engine = _Engine(com, checked.app, app, checked, overwrite, time.monotonic() + RUN_LIMIT_S)
    try:
        for n, step in enumerate(checked.steps, 1):
            try:
                if time.monotonic() > engine.deadline:
                    raise StepError(f"the steps took longer than {RUN_LIMIT_S:.0f} s")
                ran.entries.append(engine.run(n, step))
            except StepError as exc:
                ran.error, ran.failed_step = str(exc), n
                break
            except office.OfficeError:
                raise
            except Exception as exc:  # noqa: BLE001 - Office refused this step
                ran.error, ran.failed_step = str(office._explain(com, exc, label)), n
                break
    finally:
        _restore(app, checked.app, alerts)
    return {"entries": ran.entries, "error": ran.error, "failed_step": ran.failed_step}


def _quiet(app: Any, name: str) -> Any:
    """No dialog box may stop a step halfway (Excel asks before deleting a sheet): alerts off while it runs."""
    try:
        before = app.DisplayAlerts
        app.DisplayAlerts = False if name == "excel" else (0 if name == "word" else 1)
        return before
    except Exception:  # noqa: BLE001
        return None


def _restore(app: Any, name: str, before: Any) -> None:
    if before is None:
        return
    try:
        app.DisplayAlerts = before
    except Exception:  # noqa: BLE001
        log.debug("could not restore %s alerts", name)


# --------------------------------------------------------------------------- the skill


def _checked(args: dict[str, Any]) -> Checked:
    return check(args.get("app"), args.get("steps"))


def _normalize(args: dict[str, Any]) -> dict[str, Any]:
    if "app" in args:
        args["app"] = normalize_app(args["app"])
    steps = args.get("steps")
    if isinstance(steps, str):  # one step, or several on lines of their own
        args["steps"] = [s for s in (line.strip() for line in steps.splitlines()) if s]
    return args


def _risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    try:
        risk = _checked(args).risk
    except StepError:
        return Risk("deny", NOT_USABLE, "command")
    if args.get("overwrite") and risk.level == "safe":
        return Risk("confirm", N_("This writes over cells that already have data; Excel cannot undo it."), "files",
                    permission="overwrite")
    return risk


async def _prepare(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any] | SkillResult:
    try:
        _checked(args)
    except StepError as exc:
        return SkillResult(False, f"Nothing was done: {exc}.", error=NOT_USABLE)
    return args


def _describe(args: dict[str, Any]) -> str:
    app = LABELS.get(normalize_app(args.get("app")), "Office")
    steps = args.get("steps") if isinstance(args.get("steps"), list) else []
    shown = "; ".join(_clip(str(s), 90) for s in steps[:3])
    more = f" and {len(steps) - 3} more" if len(steps) > 3 else ""
    return f"In {app}: {shown}{more}"[:300]


async def _do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    try:
        checked = _checked(args)
    except StepError as exc:  # the runner checks first (prepare); this is for any other caller
        return SkillResult(False, f"Nothing was done: {exc}.", error=NOT_USABLE)
    overwrite = bool(args.get("overwrite"))
    label = LABELS[checked.app]
    t0 = time.perf_counter()
    result = await office._job(label, lambda com: execute(com, checked, overwrite))
    entries, error, failed = result["entries"], result["error"], result["failed_step"]
    total = len(checked.steps)
    unheld = [e for e in entries if e.get("held") is False]
    data: dict[str, Any] = {"app": checked.app, "ran": len(entries), "of": total, "steps": entries}
    if error:
        data["failed_step"] = failed
        data["error"] = _clip(error, 400)
    data = _fit(data)
    log.info("office.do: %d of %d steps ran in %.0f ms%s", len(entries), total, (time.perf_counter() - t0) * 1000,
             f", stopped at step {failed}" if error else "")
    sets = [e for e in entries if "set" in e]
    calls = [e for e in entries if "did" in e]
    parts = []
    if sets:
        parts.append(f"{len(sets) - len(unheld)} of {len(sets)} settings held when read back")
    if calls:
        parts.append(f"{len(calls)} method call{'s' if len(calls) != 1 else ''} done")
    reads = len(entries) - len(sets) - len(calls)
    if reads:
        parts.append(f"{reads} value{'s' if reads != 1 else ''} read (in data.steps)")
    done = "; ".join(parts) or "nothing ran"
    verified, seen = _read_back(sets, calls, unheld)
    if error:
        summary = (f"Step {failed} of {total} failed in {label}: {_clip(error, 300)}. Steps before it ran and stay "
                   f"done ({done}); the steps after it did not run. Tell the user what is not done; don't say it "
                   "is done.")
        return SkillResult(False, summary, data, error=NOT_ALL_DONE, verified=False if unheld else None,
                           seen=seen if sets else "")
    if unheld:
        which = ", ".join(str(e["step"]) for e in unheld)
        summary = (f"Ran all {total} steps in {label}, but {label} did not take step {which}: it reads back "
                   f"differently (see now in data.steps). Tell the user that part is not done; don't say it is.")
        return SkillResult(False, summary, data, error=NOT_HELD, verified=False, seen=seen)
    return SkillResult(True, f"Ran all {total} steps in {label}: {done}.", data, verified=verified, seen=seen)


def _read_back(sets: list[dict[str, Any]], calls: list[dict[str, Any]],
               unheld: list[dict[str, Any]]) -> tuple[bool | None, str]:
    """The completion contract (``voxling.brain.evidence``) from the steps' own read-backs: verified only when
    every set read back as set and no method call (which nothing reads back) changed something unseen."""
    def said(e: dict[str, Any]) -> str:
        return f"step {e['step']} {_clip(str(e['set']), 50)} now reads {office._excerpt(e.get('now'), 30)!r}"

    if unheld:
        return False, "; ".join(said(e) for e in unheld[:3])
    held = [e for e in sets if e.get("held") is True]
    unread = len(sets) - len(held)
    if not sets and not calls:
        return True, "only reads ran; nothing was changed"
    seen = f"{len(held)} of {len(sets)} settings read back as set" if sets else ""
    if held:
        seen += ": " + "; ".join(said(e) for e in held[:2])
    if unread:
        seen += f"; {unread} could not be read back"
    if calls:
        seen += f"; {len(calls)} method call{'s' if len(calls) != 1 else ''} not read back"
    return (None if unread or calls else True), seen.strip("; ")[:300]


def _fit(data: dict[str, Any]) -> dict[str, Any]:
    """The whole result within MAX_DATA_CHARS: the biggest values go first."""
    def size() -> int:
        return len(json.dumps(data, ensure_ascii=False, default=str))

    while size() > MAX_DATA_CHARS:
        biggest = max(data["steps"], key=lambda e: len(json.dumps(e, ensure_ascii=False, default=str)), default=None)
        if biggest is None:
            break
        key = next((k for k in ("value", "returned", "now", "to") if k in biggest and biggest[k] != "(trimmed)"), None)
        if key is None:
            break
        biggest[key] = "(trimmed)"
    return data


_STEPS_HELP = (
    "One VBA-like statement per step, run in order: a read (ActiveSheet.ChartObjects(1).Chart.ChartTitle.Left), a "
    "set (path = value, read back afterwards) or a method call (ActiveSheet.ChartObjects(1).Chart."
    "SetElement(msoElementChartTitleAboveChart)). Write text in single quotes: Range('A1'). Values may be numbers, "
    "'text', True/False, RGB(r, g, b), the app's constants (xlCenter, msoTrue, wdAlignParagraphCenter), reads of "
    "other paths and + - * / ( ), e.g. ...ChartTitle.Left = (...ChartArea.Width - ...ChartTitle.Width) / 2. Named "
    "arguments: Name:=value.")

SKILL = register(FunctionSkill(
    name="office.do",
    summary=(
        "Any other Office change via VBA-like steps. It changes anything in the open Excel workbook, Word document "
        "or PowerPoint deck through the app's own object model, as VBA would: properties no other office skill has (a chart title's or legend's position, an axis "
        "title's font, a heading's color or spacing, a shape's fill or outline, column widths, number formats, "
        "borders, alignment...). Use it when no specific office skill fits; read values first when you need them "
        "to compute (e.g. ChartArea.Width to centre a title), then set them. Paths start at ActiveSheet, "
        "ActiveWorkbook, ActiveChart, Selection, Range, Cells, Worksheets (Excel); ActiveDocument, Selection (Word); "
        "ActivePresentation, ActiveWindow (PowerPoint). Every set is read back. No macros, files, links out or "
        "Application settings; deleting, clearing, closing and saving ask the user first."),
    params=office._strict({"type": "object", "properties": {
        "app": {"type": "string", "enum": list(APPS), "description": "The open app to work in."},
        "steps": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": MAX_STEPS,
                  "description": _STEPS_HELP},
        "overwrite": {"type": "boolean", "description": "Excel: allow setting Value or Formula on cells that "
                                                        "already have data (the user is asked first)."},
    }, "required": ["app", "steps"]}),
    do=office._guard("office.do", _do),
    describe_fn=_describe,
    risk_fn=_risk,
    prepare_fn=_prepare,
))
SKILL.normalize = _normalize  # type: ignore[attr-defined]
