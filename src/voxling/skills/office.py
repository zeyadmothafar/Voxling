"""Office skills: Excel, Word, PowerPoint and Outlook through the apps' own automation (COM).

"Fill a new Excel sheet with dummy data" is one call here: the workbook appears
already filled, in the real Excel, in about a second, instead of Voxling clicking
cells. The user sees and keeps the result in the app.

How the apps are reached
------------------------
* Every COM call runs on one dedicated thread ("voxling-office") that joins a
  single-threaded apartment and pumps messages while idle. Voxling's UI and
  asyncio threads never touch COM for these skills: ``comtypes`` is imported on
  that thread only, skills hand it a job through ``asyncio.to_thread``, and a job
  returns plain Python data (no COM object ever leaves the thread, so every
  object is released where it was made).
* Dynamic dispatch (``comtypes.client`` with ``dynamic=True``), so no type
  library wrappers are generated.
* An app the user already has open is used as it is (``GetActiveObject``, then
  the front-most window). Its active workbook or document is the target unless
  one is named. An app the skill starts is made visible and left to the user.
  These skills never quit an app and never close the user's files.
* Open means it shows a window, minimised or not. Other programs run Office
  apps hidden (accounting tools, add-ins, scripts); such an app is not the
  user's: it is never joined, shown, written into or listed (``RealCom.active``).
  Excel and Word start a separate process for every program that asks, so the
  user gets a fresh one. PowerPoint runs once: with another program's files in
  it, the skill says so and leaves it alone. Outlook also runs once and is
  normally windowless (in the tray): it is always joined, and only the draft's
  own window is opened.
* Excel values go in with ONE ``Range.Value2`` assignment of a 2-D array.
* Busy apps (a dialog box open, a cell being edited) are retried for a few
  seconds, then reported in a plain sentence. Macros never run: files are
  opened with macros forced off, macro formats cannot be saved, and formulas
  that start programs or macros are refused.

Tests swap the COM layer (``use_com_layer``): a fake object model for the unit
tests, or ``RealCom(private=True)``, which starts its own invisible instances,
never attaches to the user's, and quits them on ``shutdown()``. Windows ends them
when the test's process ends any other way (a Job Object).

Nothing here logs cell values, document text, file names or window titles:
counts, kinds and timings only.
"""
from __future__ import annotations

import asyncio
import collections
import contextvars
import ctypes
import datetime as _dt
import decimal
import hashlib
import json
import logging
import math
import os
import posixpath
import random
import re
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from xml.etree import ElementTree as ET
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from typing import Any, Callable

from ..core.text import N_, fmt, fmt_n, join, marked
from ..core.ziplimit import ZipLimitError, read_member
from . import mail_subject
from .base import (REGISTRY, SAFE, AmbiguousFileName, FunctionSkill, Risk, SkillContext, SkillResult, UnsafePath,
                   register)
from .chart_layout import layout_in
from .files import _area_label, area, is_secret_file

log = logging.getLogger("voxling.skills.office")

EXCEL = "Excel.Application"
WORD = "Word.Application"
POWERPOINT = "PowerPoint.Application"
OUTLOOK = "Outlook.Application"
_LABELS = {EXCEL: "Excel", WORD: "Word", POWERPOINT: "PowerPoint", OUTLOOK: "Outlook"}
_IMAGES = {EXCEL: "EXCEL.EXE", WORD: "WINWORD.EXE", POWERPOINT: "POWERPNT.EXE", OUTLOOK: "OUTLOOK.EXE"}
# The classes of each app's own top-level windows (PowerPoint: also a running slide show), and of the child window
# that holds an open file, which hands out the app's object model.
_APP_WINDOWS = {EXCEL: ("XLMAIN",), WORD: ("OpusApp",), POWERPOINT: ("PPTFrameClass", "screenClass")}
_FILE_WINDOWS = {EXCEL: "EXCEL7", WORD: "_WwG", POWERPOINT: "paneClassDC"}
_PRIVATE_MARK = "VOXLING_PRIVATE_OFFICE"  # tests: set in the environment while a private instance starts

CALL_TIMEOUT_S = 45.0  # one skill's work inside the app
FILE_TIMEOUT_S = 120.0  # opening and saving files
BUSY_WAIT_S = 3.0  # how long a busy app (dialog open, cell being edited) is retried

MAX_ROWS = 1_048_576
MAX_COLS = 16_384
MAX_FILL_CELLS = 250_000
MAX_FILL_COLS = 500
MAX_CELL_TEXT = 32_767
READ_MAX_ROWS = 200
READ_MAX_COLS = 50
READ_MAX_TEXT = 500  # characters of one cell handed to the model
MAX_GENERATE_ROWS = 5_000
MAX_DOC_CHARS = 200_000
MAX_SLIDES = 100

# HRESULTs
_BUSY = {0x80010001, 0x8001010A, 0x800AC472}  # call rejected, retry later, Excel "ignore" (edit mode)
_NOT_INSTALLED = {0x800401F3, 0x80040154}  # invalid class string, class not registered
_GONE = {0x800706BA, 0x800706BE, 0x80010108, 0x80010012}  # server unavailable, call failed, disconnected
_RPC_E_CHANGED_MODE = 0x80010106
_CLSCTX_LOCAL_SERVER = 4

# Excel constants
_XL_OPENXML = 51
_XL_CSV_UTF8 = 62
_XL_CSV = 6
_XL_PDF = 0
_XL_SRC_RANGE = 1
_XL_YES = 1
_XL_NO = 2
_XL_ASCENDING = 1
_XL_DESCENDING = 2
_XL_MINIMIZED = -4140
_XL_NORMAL = -4143
_MAXIMIZED = {EXCEL: -4137, WORD: 1, POWERPOINT: 3}  # each app's own number for a maximised window
_MSO_FORCE_DISABLE = 3  # msoAutomationSecurityForceDisable: no macros in files we open

CHART_TYPES = {
    "column": 51,
    "stacked_column": 52,
    "bar": 57,
    "line": 65,  # with markers
    "pie": 5,
    "doughnut": -4120,
    "area": 1,
    "scatter": -4169,
}

_LINE_CHARTS = {65, 4, 63, 64, -4169}  # line, line with markers, stacked lines, scatter: colour the line
_ROUND_CHARTS = {5, -4120}  # pie, doughnut: one colour per slice
_LEGEND_POSITIONS = {"right": -4152, "left": -4131, "top": -4160, "bottom": -4107}
_CHART_SIZES = {"small": (360.0, 216.0), "medium": (480.0, 288.0), "large": (720.0, 432.0)}
_CHART_PLACES = {"rightofdata": "right", "nexttodata": "right", "besidedata": "right", "rightofthedata": "right",
                 "nexttothedata": "right", "besidethedata": "right", "belowdata": "below", "underdata": "below",
                 "belowthedata": "below", "underthedata": "below"}
_CHART_DIRECTIONS = {"right": (0, 1), "left": (0, -1), "up": (-1, 0), "down": (1, 0), "higher": (-1, 0),
                     "lower": (1, 0), "upwards": (-1, 0), "downwards": (1, 0)}
CHART_SHIFT_COLUMNS, CHART_SHIFT_ROWS = 3, 5  # "move it right" with no amount
MAX_CHART_POINTS = 500  # bars or slices coloured one by one; each is a few calls into Excel
# Where a chart's title goes. center, top and above are one place: centred above the plot (Excel's own).
TITLE_POSITIONS = ("center", "top", "above", "middle", "left", "right", "overlay")
_TITLE_WORDS = {  # words a model or the user may use for a place; "top right" is right (see title_place)
    "overlay": "overlay", "over": "overlay", "overlap": "overlay", "overlapping": "overlay", "floating": "overlay",
    "middle": "middle", "plot": "middle", "inside": "middle", "left": "left", "right": "right", "center": "center",
    "centre": "center", "centered": "center", "centred": "center", "top": "top",
    "above": "above", "default": "center", "automatic": "center", "auto": "center", "normal": "center",
}
_SIZE_WORDS = {"bigger": 4.0, "larger": 4.0, "big": 4.0, "large": 4.0, "increase": 4.0, "huge": 12.0,
               "much bigger": 10.0, "smaller": -4.0, "small": -4.0, "decrease": -4.0, "tiny": -8.0}
_TITLE_MARGIN = 6.0  # points between a title put left or right and the chart's edge
_DATA_LABEL_POSITIONS = {"center": -4108, "inside_end": 3, "inside_base": 4, "outside_end": 2, "above": 0,
                         "below": 1, "left": -4131, "right": -4152, "best_fit": 5}
_AXES = (("x_axis_title", 1), ("y_axis_title", 2))  # xlCategory, xlValue
_MOVE_FILLER = {"move", "it", "the", "chart", "to", "a", "an", "bit", "little", "more", "slightly", "further",
                "some", "towards", "toward", "side", "please", "again", "of", "by", "and", "then"}
NAMED_COLORS = {  # basic names the model may use instead of a hex code
    "red": "E53935", "dark red": "B71C1C", "orange": "F57C00", "dark orange": "E65100", "yellow": "FBC02D",
    "gold": "FFB300", "green": "43A047", "dark green": "1B5E20", "light green": "8BC34A", "teal": "00897B",
    "cyan": "00ACC1", "blue": "1E88E5", "light blue": "64B5F6", "dark blue": "0D47A1", "navy": "1A237E",
    "purple": "8E24AA", "violet": "7E57C2", "pink": "D81B60", "magenta": "C2185B", "brown": "6D4C41",
    "black": "000000", "white": "FFFFFF", "gray": "9E9E9E", "grey": "9E9E9E", "light gray": "E0E0E0",
    "light grey": "E0E0E0", "dark gray": "424242", "dark grey": "424242", "silver": "BDBDBD",
}

# Word constants
_WD_FORMAT_DOCX = 16
_WD_EXPORT_PDF = 17
_WD_ALERTS_NONE = 0
_WD_READING_RTL, _WD_READING_LTR = 0, 1  # WdReadingOrder
_WD_DO_NOT_SAVE = 0
_WD_COLLAPSE_END = 0
_WORD_STYLES = {  # WdBuiltinStyle: works whatever language Word is in
    "normal": -1, "body": -1, "text": -1, "paragraph": -1,
    "title": -63, "subtitle": -75,
    "heading 1": -2, "heading1": -2, "h1": -2, "heading": -2,
    "heading 2": -3, "heading2": -3, "h2": -3,
    "heading 3": -4, "heading3": -4, "h3": -4,
    "heading 4": -5, "heading4": -5, "h4": -5,
    "list bullet": -49, "bullet": -49, "bullets": -49,
    "list number": -50, "numbered": -50, "number": -50,
    "quote": -181,
}

# PowerPoint constants
_PP_LAYOUT_TITLE = 1
_PP_LAYOUT_TEXT = 2
_PP_LAYOUT_TITLE_ONLY = 11
_PP_LAYOUT_BLANK = 12
_PP_SAVE_PPTX = 24
_PP_SAVE_PDF = 32
_PP_ALERTS_NONE = 1
_PP_TITLE_PLACEHOLDERS = {1, 3, 5}  # title, centered title, vertical title
_PP_BODY_PLACEHOLDERS = {2, 6, 7}  # body, vertical body, content
_PP_SUBTITLE_PLACEHOLDER = 4
_PP_SLIDE_TEXT_NAMES = {"title": "Voxling slide title", "subtitle": "Voxling slide subtitle", "bullets": "Voxling slide body"}
_PP_ALIGN_LEFT, _PP_ALIGN_RIGHT = 1, 3
_PP_DIRECTION_LTR, _PP_DIRECTION_RTL = 1, 2
_PP_TEXT_STYLES = {"default": 1, "title": 2, "body": 3}
_MSO_TRUE = -1
_MSO_FALSE = 0
_MSO_GROUP = 6
_MSO_PLACEHOLDER = 14
_MSO_HORIZONTAL_TEXT = 1
_THEME_COLORS = {"foreground": 1, "background": 2, "accent": 5}  # Dark 1, Light 1, Accent 1

_CELL_ERRORS = {2000: "#NULL!", 2007: "#DIV/0!", 2015: "#VALUE!", 2023: "#REF!", 2029: "#NAME?",
                2036: "#NUM!", 2042: "#N/A", 2043: "#GETTING_DATA", 2045: "#SPILL!", 2047: "#BLOCKED!",
                2050: "#CALC!"}


class OfficeError(Exception):
    """A failure the user reads: ``args[0]`` is a plain sentence made with ``N_``/``fmt``."""

    @property
    def message(self) -> str:
        return self.args[0] if self.args else N_("The Office app could not do that.")


# --------------------------------------------------------------------------- range maths

_CELL_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]{1,7})$")


def col_number(letters: str) -> int:
    """``"A"`` -> 1, ``"AA"`` -> 27. Raises ``OfficeError`` for anything else."""
    text = (letters or "").strip().upper()
    if not text or not text.isalpha() or not text.isascii() or len(text) > 3:
        raise OfficeError(fmt("{column} is not a column letter.", column=letters))
    n = 0
    for ch in text:
        n = n * 26 + (ord(ch) - 64)
    if n > MAX_COLS:
        raise OfficeError(fmt("Column {column} is past the last column of a sheet (XFD).", column=text))
    return n


def col_letters(n: int) -> str:
    """1 -> ``"A"``, 27 -> ``"AA"``."""
    if not 1 <= n <= MAX_COLS:
        raise OfficeError(fmt("Column number {n} is outside the sheet.", n=n))
    out = ""
    while n:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def parse_cell(text: str) -> tuple[int, int]:
    """``"B3"`` (or ``"$B$3"``) -> ``(row 3, column 2)``."""
    m = _CELL_RE.match((text or "").strip())
    if not m:
        raise OfficeError(fmt("{cell} is not a cell address like A1.", cell=text))
    col = col_number(m.group(1))
    row = int(m.group(2))
    if not 1 <= row <= MAX_ROWS:
        raise OfficeError(fmt("Row {row} is outside the sheet.", row=row))
    return row, col


def cell_address(row: int, col: int) -> str:
    return f"{col_letters(col)}{row}"


def range_address(row: int, col: int, nrows: int, ncols: int) -> str:
    """Top-left corner and size -> ``"B3:E53"`` (``"B3"`` for one cell)."""
    if nrows < 1 or ncols < 1:
        raise OfficeError(N_("A range needs at least one row and one column."))
    last_row, last_col = row + nrows - 1, col + ncols - 1
    if last_row > MAX_ROWS or last_col > MAX_COLS:
        raise OfficeError(N_("That data does not fit on the sheet from that cell."))
    first = cell_address(row, col)
    return first if (nrows, ncols) == (1, 1) else f"{first}:{cell_address(last_row, last_col)}"


def parse_range(text: str) -> tuple[int, int, int, int]:
    """``"A1:D20"`` or ``"C5"`` -> ``(row, col, nrows, ncols)``; corners in any order."""
    raw = (text or "").strip()
    if "!" in raw:
        raise OfficeError(N_("Give the sheet separately; the range is just cells like A1:D20."))
    first, sep, second = raw.partition(":")
    r1, c1 = parse_cell(first)
    r2, c2 = parse_cell(second) if sep else (r1, c1)
    top, left = min(r1, r2), min(c1, c2)
    return top, left, abs(r2 - r1) + 1, abs(c2 - c1) + 1


# --------------------------------------------------------------------------- cell values

_LEADING_ZERO = re.compile(r"^0\d+$")
_LONG_DIGITS = re.compile(r"^\d{16,}$")


def _cell_in(value: Any) -> Any:
    """One cell for Excel: text, number, true/false, empty, or a date (dummy data)."""
    if value is None or isinstance(value, (bool, _dt.datetime)):
        return value
    if isinstance(value, _dt.date):
        return _dt.datetime(value.year, value.month, value.day)
    if isinstance(value, int):
        if abs(value) < 2**31:
            return value
        if abs(value) < 10**15:
            return float(value)
        return "'" + str(value)  # keep every digit: Excel numbers hold 15
    if isinstance(value, float):
        if not math.isfinite(value):
            raise OfficeError(N_("A cell value is not a finite number."))
        return value
    if isinstance(value, str):
        if len(value) > MAX_CELL_TEXT:
            raise OfficeError(N_("A cell can hold at most 32,767 characters of text."))
        if _LEADING_ZERO.match(value) or _LONG_DIGITS.match(value):
            return "'" + value  # an ID or a phone number stays text (007 stays 007)
        return value
    raise OfficeError(N_("Cell values must be text, numbers, true/false or empty."))


def normalize_rows(values: Any) -> list[list[Any]]:
    """A rectangular 2-D list for Excel; short rows are padded with empty cells."""
    if not isinstance(values, (list, tuple)) or not values:
        raise OfficeError(N_("Give the values as a list of rows, for example [[\"Name\", \"Age\"], [\"Ana\", 31]]."))
    rows = [list(r) if isinstance(r, (list, tuple)) else [r] for r in values]
    width = max(len(r) for r in rows)
    if width == 0:
        raise OfficeError(N_("The rows have no values."))
    if width > MAX_FILL_COLS:
        raise OfficeError(fmt("At most {n} columns can be filled at once.", n=MAX_FILL_COLS))
    if len(rows) * width > MAX_FILL_CELLS:
        raise OfficeError(fmt("At most {n} cells can be filled at once.", n=f"{MAX_FILL_CELLS:,}"))
    return [[_cell_in(v) for v in r] + [None] * (width - len(r)) for r in rows]


def _as_2d(value: Any) -> tuple:
    """``Range.Value`` gives a scalar for one cell and a tuple of row tuples otherwise."""
    if isinstance(value, tuple) and (not value or isinstance(value[0], tuple)):
        return value
    if isinstance(value, (list, tuple)):
        return tuple(tuple(r) if isinstance(r, (list, tuple)) else (r,) for r in value)
    return ((value,),)


def _cell_out(value: Any) -> Any:
    """One cell for the model: JSON-friendly and short."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer() and abs(value) < 1e15:
            return int(value)
        return value if math.isfinite(value) else str(value)
    if isinstance(value, int):
        return value
    if isinstance(value, _dt.datetime):
        if (value.hour, value.minute, value.second) == (0, 0, 0):
            return value.date().isoformat()
        return value.isoformat(timespec="minutes")
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, str):
        return value if len(value) <= READ_MAX_TEXT else value[:READ_MAX_TEXT] + "..."
    if getattr(value, "vt", None) == 10:  # VT_ERROR: a cell showing #DIV/0! and friends
        try:
            code = value._.scode & 0xFFFF
        except Exception:  # noqa: BLE001
            code = 0
        return _CELL_ERRORS.get(code, "#ERROR")
    return str(value)[:READ_MAX_TEXT]


# --------------------------------------------------------------------------- formulas that are never written

_FORMULA_START = ("=", "+", "-", "@")
# DDE is app|topic!item, and the app may be quoted, spaced or broken over lines (='cmd' |'/c calc'<newline>!A0).
# A pipe has no other use in a formula, so any pipe followed anywhere by a "!" is refused, even inside a quoted
# text (rare, and cheap to refuse).
def _is_dde(text: str) -> bool:
    pipe = text.find("|")
    return pipe >= 0 and "!" in text[pipe:]


# Programs, macros, Python in Excel (PY runs code) and SQL.REQUEST (a query on another data source).
_BLOCKED_FUNCS = re.compile(r"\b(CALL|REGISTER(\.ID)?|EXEC|EXECUTE|RUN|RTD|PY|SQL\.REQUEST)\s*\(", re.IGNORECASE)
_WEBSERVICE = re.compile(r"\bWEBSERVICE\s*\(", re.IGNORECASE)
# CUBE* functions read a data connection's server.
_NETWORK_FUNCS = re.compile(r"\b(IMAGE|HYPERLINK|STOCKHISTORY|CUBE[A-Z]*)\s*\(", re.IGNORECASE)
# \\server\share, //server/share, and so http://, file://
_REMOTE_REF = re.compile(r"\\\\|//")


def _formula_risk(texts: Any) -> Risk | None:
    """Formulas that start programs or macros are denied; ones that reach the internet need a yes."""
    network: str | None = None
    for raw in _strings(texts):
        text = raw.lstrip()  # " =cmd|..." is written as a formula once the spaces are trimmed
        if not text.startswith(_FORMULA_START):
            continue
        if _is_dde(text) or _BLOCKED_FUNCS.search(text):
            return Risk("deny", N_("Formulas that start programs or run macros are not allowed."), "command")
        if _WEBSERVICE.search(text):
            network = N_("A formula sends data to a web address (WEBSERVICE).")
        elif network is None and (_NETWORK_FUNCS.search(text) or _REMOTE_REF.search(text)):
            network = N_("A formula reaches a web address or a network share.")
    if network:
        return Risk("confirm", network, "network", permission="local_network")
    return None


def _strings(value: Any, _depth: int = 0):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple)) and _depth < 3:
        for v in value:
            yield from _strings(v, _depth + 1)


# --------------------------------------------------------------------------- dummy data

_FIRST = ["Ana", "Omar", "Lena", "Yusuf", "Mia", "Karim", "Sofia", "Noah", "Layla", "Ethan", "Hana", "Lucas",
          "Amira", "Leo", "Zara", "Adam", "Nora", "Samir", "Emma", "Rami", "Chloe", "Tariq", "Ines", "Daniel",
          "Maya", "Hugo", "Salma", "Felix", "Aisha", "Jonas", "Clara", "Idris", "Elena", "Marco", "Dina", "Theo"]
_LAST = ["Garcia", "Hassan", "Muller", "Rossi", "Khan", "Silva", "Novak", "Haddad", "Smith", "Dubois", "Kim",
         "Ibrahim", "Jensen", "Costa", "Nakamura", "Ali", "Fischer", "Lopez", "Mansour", "Brown", "Petrov",
         "Santos", "Farah", "Weber", "Moreau", "Aziz", "Larsen", "Romano", "Nasser", "Walker"]
_CITIES = [("Cairo", "Egypt"), ("London", "United Kingdom"), ("Berlin", "Germany"), ("Madrid", "Spain"),
           ("Paris", "France"), ("Dubai", "United Arab Emirates"), ("Toronto", "Canada"), ("Sydney", "Australia"),
           ("Tokyo", "Japan"), ("Lisbon", "Portugal"), ("Rome", "Italy"), ("Amman", "Jordan"),
           ("Istanbul", "Turkey"), ("Chicago", "United States"), ("Austin", "United States"), ("Dublin", "Ireland"),
           ("Oslo", "Norway"), ("Vienna", "Austria"), ("Casablanca", "Morocco"), ("Doha", "Qatar")]
_DEPARTMENTS = ["Sales", "Marketing", "Finance", "Engineering", "Support", "Operations", "HR", "Legal"]
_REGIONS = ["North", "South", "East", "West", "Central"]
_PRODUCTS = [("Laptop", "Electronics", 899.0), ("Monitor", "Electronics", 229.0), ("Keyboard", "Accessories", 49.0),
             ("Mouse", "Accessories", 25.0), ("Desk Chair", "Furniture", 179.0), ("Standing Desk", "Furniture", 449.0),
             ("Headphones", "Audio", 129.0), ("Speaker", "Audio", 89.0), ("Webcam", "Electronics", 69.0),
             ("Notebook", "Stationery", 4.5), ("Pen Set", "Stationery", 12.0), ("Backpack", "Bags", 59.0)]

# kind -> column -> other names the model may use for it. The first columns listed are the default set.
_GEN_COLUMNS: dict[str, dict[str, tuple[str, ...]]] = {
    "customers": {
        "Name": ("name", "full name", "customer", "customer name"),
        "Email": ("email", "e-mail", "mail", "email address"),
        "Age": ("age",),
        "City": ("city", "town", "location"),
        "Joined": ("joined", "join date", "signup", "signup date", "date", "since", "customer since"),
        "Spent": ("spent", "spend", "amount", "total", "total spent", "purchases"),
        "Country": ("country",),
        "Phone": ("phone", "phone number", "mobile", "telephone"),
    },
    "employees": {
        "Employee ID": ("employee id", "id", "staff id"),
        "Name": ("name", "full name", "employee", "employee name"),
        "Department": ("department", "dept", "team"),
        "Start Date": ("start date", "date", "hired", "hire date", "joined"),
        "Salary": ("salary", "pay", "wage"),
        "Email": ("email", "e-mail", "mail", "email address"),
        "City": ("city", "office", "location"),
    },
    "sales": {
        "Date": ("date", "order date", "sale date"),
        "Region": ("region", "area"),
        "Product": ("product", "item"),
        "Units": ("units", "quantity", "qty"),
        "Unit Price": ("unit price", "price"),
        "Total": ("total", "amount", "revenue", "sales"),
    },
    "products": {
        "SKU": ("sku", "id", "code", "product id"),
        "Product": ("product", "name", "product name", "item"),
        "Category": ("category", "type"),
        "Price": ("price", "unit price", "cost"),
        "Stock": ("stock", "quantity", "qty", "inventory"),
    },
}
_GEN_DEFAULT = {"customers": 6, "employees": 5, "sales": 6, "products": 5}  # how many of the columns by default
_GEN_FORMATS = {"Joined": "yyyy-mm-dd", "Spent": "#,##0.00", "Start Date": "yyyy-mm-dd", "Salary": "#,##0",
                "Date": "yyyy-mm-dd", "Unit Price": "#,##0.00", "Total": "#,##0.00", "Price": "#,##0.00"}
GENERATE_KINDS = {kind: ", ".join(cols) for kind, cols in _GEN_COLUMNS.items()}
DEFAULT_GENERATE_ROWS = 10


def _column_key(text: Any) -> str:
    return " ".join(str(text or "").strip().casefold().replace("_", " ").replace("-", " ").split())


def _match_column(kind: str, wanted: str) -> str | None:
    key = _column_key(wanted)
    for column, aliases in _GEN_COLUMNS[kind].items():
        if key == _column_key(column) or key in (_column_key(a) for a in aliases):
            return column
    return None


def resolve_generate(gen: Any, columns: Any = None) -> tuple[str, int, int, list[str]]:
    """``generate`` as the model sent it -> ``(kind, rows, seed, columns)``.

    Accepts ``true`` (customers, 10 rows), a kind name, or ``{kind, rows, seed, columns}``;
    the kind is guessed from the columns when it is left out.
    """
    if gen is True:
        gen = {}
    elif isinstance(gen, str):
        gen = {"kind": gen}
    elif not isinstance(gen, dict):
        raise OfficeError(N_('generate is an object such as {"kind": "customers", "rows": 10}, '
                             'with columns to pick, for example ["name", "email", "city", "age"].'))
    if columns is None:
        columns = gen.get("columns")
    if columns is not None and (not isinstance(columns, list) or not all(isinstance(c, str) for c in columns)):
        raise OfficeError(N_("columns is a list of column names, for example [\"name\", \"email\"]."))
    columns = [c for c in (columns or []) if c.strip()]
    kind = _column_key(gen.get("kind"))
    if kind and kind not in _GEN_COLUMNS:
        kind = {"customer": "customers", "people": "customers", "person": "customers", "clients": "customers",
                "employee": "employees", "staff": "employees", "sale": "sales", "orders": "sales",
                "product": "products", "inventory": "products"}.get(kind, kind)
    if kind and kind not in _GEN_COLUMNS:
        raise OfficeError(fmt("Dummy data can be one of: {kinds}.", kinds=", ".join(_GEN_COLUMNS)))
    if not kind:  # the kind that has most of the asked-for columns; customers when nothing says otherwise
        kind = max(_GEN_COLUMNS, key=lambda k: sum(_match_column(k, c) is not None for c in columns))
    picked: list[str] = []
    for c in columns:
        column = _match_column(kind, c)
        if column is None:
            raise OfficeError(fmt("Dummy {kind} data has no {column} column. It has: {columns}.",
                                  kind=kind, column=c, columns=GENERATE_KINDS[kind]))
        if column not in picked:
            picked.append(column)
    if not picked:
        picked = list(_GEN_COLUMNS[kind])[:_GEN_DEFAULT[kind]]
    try:
        rows = DEFAULT_GENERATE_ROWS if gen.get("rows") is None else int(gen["rows"])
        seed = 1 if gen.get("seed") is None else int(gen["seed"])
    except (TypeError, ValueError):
        raise OfficeError(N_("generate rows and seed are whole numbers.")) from None
    if not 1 <= rows <= MAX_GENERATE_ROWS:
        raise OfficeError(fmt("Dummy data can have 1 to {n} rows.", n=MAX_GENERATE_ROWS))
    return kind, rows, seed, picked


def _dummy_record(kind: str, i: int, rnd: random.Random) -> dict[str, Any]:
    """Every column of one row; drawn in a fixed order so a seed always gives the same data."""
    base = _dt.datetime(2024, 1, 1)
    first, last = rnd.choice(_FIRST), rnd.choice(_LAST)
    city, country = rnd.choice(_CITIES)
    email = f"{first}.{last}{i + 1}@example.com".lower()
    if kind == "customers":
        return {"Name": f"{first} {last}", "Email": email, "Age": rnd.randint(18, 75), "City": city,
                "Joined": base + _dt.timedelta(days=rnd.randint(0, 900)), "Spent": round(rnd.uniform(15, 2500), 2),
                "Country": country, "Phone": f"+1 555 01{rnd.randint(0, 99):02d}"}  # 555-01xx: fictional numbers
    if kind == "employees":
        return {"Employee ID": f"E{1001 + i}", "Name": f"{first} {last}", "Department": rnd.choice(_DEPARTMENTS),
                "Start Date": base - _dt.timedelta(days=rnd.randint(0, 3650)),
                "Salary": rnd.randrange(32000, 145000, 500), "Email": email, "City": city}
    if kind == "sales":
        product, _, unit_price = rnd.choice(_PRODUCTS)
        units = rnd.randint(1, 40)
        return {"Date": base + _dt.timedelta(days=rnd.randint(0, 364)), "Region": rnd.choice(_REGIONS),
                "Product": product, "Units": units, "Unit Price": unit_price, "Total": round(units * unit_price, 2)}
    product, category, unit_price = _PRODUCTS[i % len(_PRODUCTS)]
    return {"SKU": f"SKU-{10001 + i}",
            "Product": product if i < len(_PRODUCTS) else f"{product} {i // len(_PRODUCTS) + 1}",
            "Category": category, "Price": round(unit_price * rnd.uniform(0.9, 1.1), 2), "Stock": rnd.randint(0, 500)}


def generate_rows(kind: str, count: int, seed: int = 1, *, top: int = 1, left: int = 1,
                  columns: list[str] | None = None) -> tuple[list[list[Any]], dict[int, str]]:
    """Deterministic dummy rows (header first) and number formats by column offset.

    ``columns`` picks and orders the columns (names or their usual synonyms).
    ``top``/``left`` are where the header lands, so formulas point at the right cells.
    """
    kind, count, seed, picked = resolve_generate({"kind": kind, "rows": count, "seed": seed}, columns)
    rnd = random.Random(f"{kind}:{seed}")
    rows: list[list[Any]] = [list(picked)]
    total_formula = kind == "sales" and {"Total", "Units", "Unit Price"} <= set(picked)
    if total_formula:
        units = col_letters(left + picked.index("Units"))
        price = col_letters(left + picked.index("Unit Price"))
    for i in range(count):
        record = _dummy_record(kind, i, rnd)
        if total_formula:
            r = top + 1 + i
            record["Total"] = f"={units}{r}*{price}{r}"
        rows.append([record[c] for c in picked])
    formats = {i: _GEN_FORMATS[c] for i, c in enumerate(picked) if c in _GEN_FORMATS}
    return rows, formats


# --------------------------------------------------------------------------- the COM layer


def _hresult(exc: BaseException) -> int | None:
    for attr in ("hresult", "winerror"):
        v = getattr(exc, attr, None)
        if isinstance(v, int):
            return v & 0xFFFFFFFF
    args = getattr(exc, "args", ())
    if args and isinstance(args[0], int):
        return args[0] & 0xFFFFFFFF
    return None


class ComLayer:
    """What the skills need from COM. ``RealCom`` is the real one; tests pass a fake.

    ``call`` runs a job on the COM thread and returns its result. The other
    methods are only used inside a job.
    """

    private = False  # True: own invisible instances only (tests); never the user's apps
    missing: Any = None  # an optional argument left out

    def call(self, fn: Callable[[], Any], timeout: float) -> Any:
        raise NotImplementedError

    def active(self, progid: str) -> Any | None:
        """The running app the user has (never started here), or None. One that another program runs hidden is
        not the user's."""
        raise NotImplementedError

    def create(self, progid: str) -> Any:
        """Start the app (or, for single-instance apps, get the running one)."""
        raise NotImplementedError

    def in_background(self, progid: str) -> bool:
        """Would ``create`` hand back an app that already runs hidden (PowerPoint), instead of starting one?"""
        return False

    def array2d(self, rows: list[list[Any]]) -> Any:
        """A value for ``Range.Value2`` holding all the rows at once."""
        return rows

    def front(self, hwnd: int) -> None:
        """Bring an app window to the front (not in private mode)."""

    def work_screen(self) -> Any | None:
        """The screen the user is working on, asked before an app is started (None: not known)."""
        return None

    def fill(self, progid: str, screen: Any | None) -> None:
        """The window of an app just started and shown fills ``screen`` (not in private mode)."""

    def note_windows(self, progid: str) -> None:
        """The windows of an app the user has open, before Voxling works in it: ``front`` gives a new one their size."""

    def hresult(self, exc: BaseException) -> int | None:
        return _hresult(exc)

    def shutdown(self) -> None:
        """Stop the COM thread; in private mode, quit the instances it started."""


class _Job:
    __slots__ = ("fn", "result", "error", "done", "cancelled")

    def __init__(self, fn: Callable[[], Any]) -> None:
        self.fn: Callable[[], Any] | None = fn
        self.result: Any = None
        self.error: BaseException | None = None
        self.done = threading.Event()
        self.cancelled = False


_W32: Any = None


def _w32() -> Any:
    """Private ``user32``/``kernel32`` handles with their own prototypes."""
    global _W32
    if _W32 is None:
        from ctypes import wintypes as W

        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        u.MsgWaitForMultipleObjects.argtypes = [W.DWORD, ctypes.POINTER(W.HANDLE), W.BOOL, W.DWORD, W.DWORD]
        u.MsgWaitForMultipleObjects.restype = W.DWORD
        u.PeekMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT, W.UINT]
        u.PeekMessageW.restype = W.BOOL
        u.TranslateMessage.argtypes = [ctypes.POINTER(W.MSG)]
        u.TranslateMessage.restype = W.BOOL
        u.DispatchMessageW.argtypes = [ctypes.POINTER(W.MSG)]
        u.DispatchMessageW.restype = ctypes.c_ssize_t
        u.FindWindowExW.argtypes = [W.HWND, W.HWND, W.LPCWSTR, W.LPCWSTR]
        u.FindWindowExW.restype = W.HWND
        u.GetClassNameW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
        u.GetClassNameW.restype = ctypes.c_int
        u.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM), W.LPARAM]
        u.EnumWindows.restype = W.BOOL
        u.EnumChildWindows.argtypes = [W.HWND, ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM), W.LPARAM]
        u.EnumChildWindows.restype = W.BOOL
        u.IsWindowVisible.argtypes = [W.HWND]
        u.IsWindowVisible.restype = W.BOOL
        u.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
        u.GetWindowThreadProcessId.restype = W.DWORD
        k.CreateEventW.argtypes = [ctypes.c_void_p, W.BOOL, W.BOOL, W.LPCWSTR]
        k.CreateEventW.restype = W.HANDLE
        k.SetEvent.argtypes = [W.HANDLE]
        k.SetEvent.restype = W.BOOL
        k.CloseHandle.argtypes = [W.HANDLE]
        k.CloseHandle.restype = W.BOOL
        k.CreateToolhelp32Snapshot.argtypes = [W.DWORD, W.DWORD]
        k.CreateToolhelp32Snapshot.restype = W.HANDLE
        k.Process32FirstW.argtypes = [W.HANDLE, ctypes.POINTER(_ProcessEntry)]
        k.Process32FirstW.restype = W.BOOL
        k.Process32NextW.argtypes = [W.HANDLE, ctypes.POINTER(_ProcessEntry)]
        k.Process32NextW.restype = W.BOOL
        _W32 = (u, k, W)
    return _W32


class _ProcessEntry(ctypes.Structure):
    _fields_ = [("dwSize", ctypes.c_uint32), ("cntUsage", ctypes.c_uint32), ("th32ProcessID", ctypes.c_uint32),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", ctypes.c_uint32),
                ("cntThreads", ctypes.c_uint32), ("th32ParentProcessID", ctypes.c_uint32),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", ctypes.c_uint32), ("szExeFile", ctypes.c_wchar * 260)]


def process_ids(image: str) -> list[int]:
    """Ids of the processes with this file name (e.g. ``WINWORD.EXE``), anyone's."""
    _u, k, W = _w32()
    snap = k.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == W.HANDLE(-1).value:
        return []
    found = []
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(_ProcessEntry)
        ok = k.Process32FirstW(snap, ctypes.byref(entry))
        target = image.casefold()
        while ok:
            if entry.szExeFile.casefold() == target:
                found.append(int(entry.th32ProcessID))
            ok = k.Process32NextW(snap, ctypes.byref(entry))
        return found
    finally:
        k.CloseHandle(snap)


def process_running(image: str) -> bool:
    return bool(process_ids(image))


def _init_sta() -> None:
    """Join a single-threaded apartment on the calling (COM) thread."""
    import comtypes  # first import in the process initialises this thread, which is what we want

    try:
        comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
    except OSError as exc:
        if _hresult(exc) != _RPC_E_CHANGED_MODE:
            raise
        comtypes.CoUninitialize()
        comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)


class _Worker:
    """One STA thread: runs queued jobs, pumps window messages while idle."""

    def __init__(self, serial: int) -> None:
        u, k, W = _w32()
        self.jobs: collections.deque[_Job | None] = collections.deque()
        self.event = k.CreateEventW(None, False, False, None)  # auto-reset: "a job is queued"
        self._event_lock = threading.Lock()  # a closed handle's number can be reused: never signal it
        self.ready = threading.Event()
        self.init_error: BaseException | None = None
        self.abandoned = False
        self.thread = threading.Thread(target=self._run, name=f"voxling-office-{serial}", daemon=True)

    def put(self, job: _Job | None) -> None:
        self.jobs.append(job)
        self.wake()

    def wake(self) -> None:
        with self._event_lock:
            if self.event:
                _w32()[1].SetEvent(self.event)

    def _close_event(self) -> None:
        with self._event_lock:
            event, self.event = self.event, None
        if event:
            _w32()[1].CloseHandle(event)

    def _run(self) -> None:
        u, k, W = _w32()
        com_ready = False
        try:
            try:
                _init_sta()
                com_ready = True
            except BaseException as exc:  # noqa: BLE001 - reported to the caller
                self.init_error = exc
                return
            finally:
                self.ready.set()
            handles = (W.HANDLE * 1)(self.event)
            msg = W.MSG()
            while True:
                while self.jobs:
                    job = self.jobs.popleft()
                    if job is None:
                        return
                    if not job.cancelled:
                        _execute(job)
                    if self.abandoned:
                        return
                if self.abandoned:
                    return
                rc = u.MsgWaitForMultipleObjects(1, handles, False, 0xFFFFFFFF, 0x04FF)  # INFINITE, QS_ALLINPUT
                if rc == 1:  # a window message for this thread (COM's own hidden window)
                    while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):  # PM_REMOVE
                        u.TranslateMessage(ctypes.byref(msg))
                        u.DispatchMessageW(ctypes.byref(msg))
                elif rc == 0xFFFFFFFF:  # WAIT_FAILED: never spin
                    time.sleep(0.05)
        finally:
            if com_ready:
                try:
                    import comtypes

                    comtypes.CoUninitialize()
                except Exception:  # noqa: BLE001
                    pass
            self._close_event()  # every replaced or closed worker used to leak its event handle


def _execute(job: _Job) -> None:
    fn, job.fn = job.fn, None
    try:
        job.result = fn() if fn is not None else None
    except OfficeError as exc:
        job.error = OfficeError(*exc.args)  # fresh: no traceback holding COM objects
    except BaseException as exc:  # noqa: BLE001 - handed to the caller as a plain error
        log.error("office job failed unexpectedly: %s", type(exc).__name__)
        job.error = OfficeError(N_("The Office app could not do that."))
    finally:
        fn = None
        job.done.set()


class _ComThread:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._worker: _Worker | None = None
        self._serial = 0
        self._closed = False

    def _ensure(self) -> _Worker:
        with self._lock:
            if self._closed:
                raise OfficeError(N_("Office automation has been shut down."))
            worker = self._worker
            if worker is None or not worker.thread.is_alive():
                self._serial += 1
                worker = _Worker(self._serial)
                self._worker = worker
                worker.thread.start()
        if not worker.ready.wait(20.0) or worker.init_error is not None:
            with self._lock:
                if self._worker is worker:
                    self._worker = None
            log.error("office COM thread did not start: %s", type(worker.init_error).__name__)
            raise OfficeError(N_("Office automation could not start on this PC."))
        return worker

    def call(self, fn: Callable[[], Any], timeout: float) -> Any:
        worker = self._ensure()
        job = _Job(fn)
        worker.put(job)
        if not job.done.wait(timeout):
            job.cancelled = True
            self._abandon(worker)
            raise OfficeError(N_("The Office app did not answer in time. It may be showing a dialog box; "
                                 "close it and try again."))
        if job.error is not None:
            raise job.error
        return job.result

    def _abandon(self, worker: _Worker) -> None:
        """The thread is stuck inside the app: later jobs go to a fresh thread."""
        with self._lock:
            if self._worker is not worker:
                return
            self._worker = None
            pending = []
            while worker.jobs:
                j = worker.jobs.popleft()
                if j is not None:
                    pending.append(j)
            worker.abandoned = True
            worker.wake()
        log.warning("office COM thread replaced after a call ran out of time")
        if pending:
            fresh = self._ensure()
            for j in pending:
                fresh.put(j)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            worker, self._worker = self._worker, None
        if worker is not None:
            worker.put(None)
            worker.thread.join(timeout=5.0)


class RealCom(ComLayer):
    """COM through ``comtypes`` on a dedicated STA thread.

    ``private=True`` (tests): instances are created here, kept invisible
    (Excel: ``Visible``/``ScreenUpdating``/``DisplayAlerts`` off), never looked
    up among the user's running apps, and quit by ``shutdown()``. Each one is put
    in a Job Object of this process while it still starts, so it also ends when the
    tests are stopped by force. PowerPoint is refused when it is already
    running, because Windows would hand back the user's own instance, and Word
    because it would share the user's Normal template; Outlook is always refused.
    """

    def __init__(self, *, private: bool = False) -> None:
        self.private = private
        self._thread = _ComThread()
        self._owned: dict[str, Any] = {}  # private mode only; touched on the COM thread only
        self.pids: list[int] = []  # private Office processes started here (tests wait for them to exit)
        self._tied: Any = None  # private mode: the Job Object that ends them with this process
        self._theirs: dict[int, str] = {}  # the user's own windows, front first, and how each is or comes back

    def call(self, fn: Callable[[], Any], timeout: float) -> Any:
        return self._thread.call(fn, timeout)

    @property
    def missing(self) -> Any:  # type: ignore[override]
        from comtypes.automation import VARIANT

        return VARIANT.missing

    def active(self, progid: str) -> Any | None:
        if self.private:
            return self._owned.get(progid)
        import comtypes

        comtypes.GUID.from_progid(progid)  # raises when the app is not installed
        if progid not in _APP_WINDOWS:
            return _registered(progid)  # Outlook: normally runs without a window, in the tray
        shown, background = _app_windows(progid)
        if not shown:
            return None  # not open, or only running hidden for another program: not even asked
        if not background:
            app = _registered(progid)
            return app if app is not None else _app_from_windows(progid, shown)
        # Another program runs one hidden beside the user's. Windows' list gives out the first one registered,
        # which may be the hidden one (and one that is busy would keep the call waiting): ask the window instead.
        app = _app_from_windows(progid, shown)
        if app is None:  # the user's has no file open, so no window to ask
            app = _registered(progid)
            if app is not None and not _is_visible(app):
                app = None
        return app

    def in_background(self, progid: str) -> bool:
        return (progid == POWERPOINT and not self.private and process_running(_IMAGES[progid])
                and not _app_windows(progid)[0])

    def create(self, progid: str) -> Any:
        import comtypes.client

        if self.private:
            if progid not in self._owned:
                self._owned[progid] = self._start_private(progid)
            return self._owned[progid]
        hidden_already = self.in_background(progid)
        app = comtypes.client.CreateObject(progid, clsctx=_CLSCTX_LOCAL_SERVER, dynamic=True)
        if hidden_already and _when_ready(self, lambda: app.Presentations.Count):
            # PowerPoint runs once, and this one holds another program's files: showing it would show them. (An
            # empty one, such as the user's own after its last window closed, is what opening PowerPoint gives.)
            raise OfficeError(N_("Another program is using PowerPoint in the background, and PowerPoint can only run "
                                 "once, so Voxling left it alone. Wait until that program is done, or open PowerPoint "
                                 "yourself, then ask again."))
        return app

    def _start_private(self, progid: str) -> Any:
        import comtypes.client

        if progid == OUTLOOK:
            raise OfficeError(N_("Outlook is not used in private test mode."))
        before = set(process_ids(_IMAGES[progid]))
        if progid != EXCEL and before:
            raise OfficeError(fmt("{app} is already open, so a private test copy cannot be started.",
                                  app=_LABELS[progid]))
        # Windows gives an app it starts for COM the environment of the process that asked. The mark in it tells
        # this one from an app that the user or another program starts in the same second.
        mark, returned = f"{os.getpid()}-{os.urandom(8).hex()}", threading.Event()
        tie = threading.Thread(target=self._tie_while_it_starts, args=(progid, before, mark, returned), daemon=True)
        os.environ[_PRIVATE_MARK] = mark
        tie.start()
        try:
            app = comtypes.client.CreateObject(progid, clsctx=_CLSCTX_LOCAL_SERVER, dynamic=True)
        finally:
            returned.set()
            tie.join(10.0)
            os.environ.pop(_PRIVATE_MARK, None)
        self._make_private(progid, app)
        return app

    def _tie_while_it_starts(self, progid: str, before: set[int], mark: str, returned: threading.Event) -> None:
        """Find the process with the mark and tie it, some 30 ms after it begins: ``CreateObject`` returns after a
        second or more, and tests stopped in between would leave the app behind."""
        while True:
            last = returned.is_set()
            for pid in process_ids(_IMAGES[progid]):
                if pid not in before and mark in _environment(pid):
                    self.pids.append(pid)
                    self._tie(pid)
                    return
            if last:
                log.warning("the process of a private %s is not known", _LABELS[progid])
                return
            returned.wait(0.005)

    def _make_private(self, progid: str, app: Any) -> None:
        if progid == EXCEL:
            if app.Visible or app.Workbooks.Count:
                raise OfficeError(N_("Windows returned an Excel that is already in use; the test stops here."))
        elif progid == WORD:
            if app.Visible or app.Documents.Count:
                raise OfficeError(N_("Windows returned a Word that is already in use; the test stops here."))
        elif progid == POWERPOINT:
            if app.Visible or app.Presentations.Count:
                raise OfficeError(N_("Windows returned a PowerPoint that is already in use; the test stops here."))
        if progid == EXCEL:
            app.Visible = False
            app.ScreenUpdating = False
            app.DisplayAlerts = False
        elif progid == WORD:
            app.DisplayAlerts = _WD_ALERTS_NONE
        elif progid == POWERPOINT:
            app.DisplayAlerts = _PP_ALERTS_NONE

    def _tie(self, pid: int) -> None:
        """Windows ends this private instance when this process ends, whatever ends it: Windows then closes the
        job's only handle. On 22 Dec a force-stopped test run left its hidden Excel behind for hours."""
        from ..win.jobs import Job

        if self._tied is None:
            self._tied = Job.create()
        if self._tied is None or not self._tied.assign(SimpleNamespace(pid=pid)):
            log.warning("a private Office instance could not be tied to this process")

    def array2d(self, rows: list[list[Any]]) -> Any:
        """A 2-D ``SAFEARRAY`` of ``VARIANT`` (rows x columns) inside one ``VARIANT``."""
        from comtypes import _safearray
        from comtypes.automation import VARIANT, VT_ARRAY, VT_VARIANT

        nrows, ncols = len(rows), len(rows[0])
        bounds = (_safearray.SAFEARRAYBOUND * 2)()
        bounds[0].cElements, bounds[0].lBound = nrows, 0
        bounds[1].cElements, bounds[1].lBound = ncols, 0
        pa = _safearray.SafeArrayCreateEx(VT_VARIANT, 2, bounds, None)
        if not pa:
            raise MemoryError()
        out = VARIANT()
        out.vt = VT_ARRAY | VT_VARIANT
        out._.c_void_p = ctypes.cast(pa, ctypes.c_void_p).value  # ``out`` now owns the array
        data = ctypes.POINTER(VARIANT)()
        _safearray.SafeArrayAccessData(pa, ctypes.byref(data))
        try:
            for r, row in enumerate(rows):
                for c, value in enumerate(row):
                    if value is not None:  # cells start out VT_EMPTY
                        data[c * nrows + r].value = value  # column-major, like every SAFEARRAY
        finally:
            _safearray.SafeArrayUnaccessData(pa)
        return out

    def front(self, hwnd: int) -> None:
        if self.private or not hwnd:
            return
        try:
            from ..win.shell import WindowsShell
            from . import new_window

            new_window.note_opened(int(hwnd))
            self._like_theirs(int(hwnd))
            WindowsShell(warm_index=False).activate(int(hwnd))
        except Exception as exc:  # noqa: BLE001 - the window is open either way
            log.debug("could not bring the Office window forward: %s", type(exc).__name__)

    def note_windows(self, progid: str) -> None:
        self._theirs = {}
        if self.private or progid not in _APP_WINDOWS:
            return
        from . import apps

        try:
            self._theirs = {hwnd: apps.backend().comes_back_as(hwnd) for hwnd, _pid in _app_windows(progid)[0]}
        except Exception as exc:  # noqa: BLE001 - then a new window keeps the size the app gives it
            log.debug("the windows open before are not known: %s", type(exc).__name__)

    def _like_theirs(self, hwnd: int) -> None:
        """A new document's window is as large as the one the user had in front. Excel and Word do that themselves,
        except next to a minimised one: a user who works maximised then got a small window."""
        if not self._theirs or hwnd in self._theirs or next(iter(self._theirs.values())) != "maximized":
            return
        from . import apps, new_window

        new_window.fill(apps.backend(), hwnd)
        self._theirs = {}

    def work_screen(self) -> Any | None:
        if self.private:
            return None
        from . import apps, new_window

        return new_window.work_screen(apps.backend())

    def fill(self, progid: str, screen: Any | None) -> None:
        if self.private:
            return
        from . import apps, new_window

        for hwnd, _pid in _app_windows(progid)[0][:1]:
            new_window.note_opened(hwnd)
            if not new_window.fill(apps.backend(), hwnd, screen):
                log.info("%s did not take the whole screen", _LABELS[progid])

    def shutdown(self) -> None:
        if self.private and self._owned:
            try:
                self.call(self._quit_owned, 10.0)
            except OfficeError:
                log.warning("a private Office instance did not quit cleanly")
        self._thread.close()
        if self.private:
            # An invisible instance now and then hangs in its own shutdown (seen with Excel 16, about one run in
            # four, whatever was done in it): it is ours, so it is ended rather than left behind.
            for pid in self.pids:
                _end_private_process(pid, 8.0)
            if self._tied is not None:
                self._tied.close()

    def _quit_owned(self) -> None:
        owned, self._owned = self._owned, {}
        while owned:
            progid, app = owned.popitem()
            try:
                _close_documents(progid, app)  # their proxies are released before Quit
                if progid == WORD:
                    _drop_type_info(app)  # released while Word still runs
                    app.Quit(_WD_DO_NOT_SAVE)
                    # Word's process is gone now: releasing our proxy would call into a dead COM server
                    # (RPC_S_CALL_FAILED, which faulthandler prints as a fatal exception). Let it go unreleased.
                    _forget_proxy(app)
                else:
                    # PowerPoint (and Excel, now and then) disconnects every proxy in Quit, so releasing ours
                    # afterwards raises RPC_E_DISCONNECTED inside Release, which faulthandler prints as a fatal
                    # exception. Started by automation, invisible and with nothing open, they exit when their
                    # last reference goes; shutdown() ends one that does not.
                    _drop_type_info(app)
            except Exception as exc:  # noqa: BLE001
                log.warning("private %s did not quit: %s", _LABELS.get(progid, progid), type(exc).__name__)
            finally:
                app = None  # the last reference: Word has quit; Excel and PowerPoint exit on this release


def _drop_type_info(app: Any) -> None:
    """Release the type-information proxies ``comtypes`` keeps beside an app object, so the app object itself
    is the last reference to go (the app may exit on that release)."""
    attrs = getattr(app, "__dict__", None)
    if isinstance(attrs, dict):
        for name in ("_tcomp", "_tinfo"):
            if attrs.get(name) is not None:
                attrs[name] = None


def _forget_proxy(app: Any) -> None:
    """Drop an app object's COM pointer without ``Release`` (only for a private instance that has quit)."""
    attrs = getattr(app, "__dict__", None)
    ptr = attrs.get("_comobj") if isinstance(attrs, dict) else None
    if isinstance(ptr, ctypes.c_void_p):
        try:
            ctypes.c_void_p.from_address(ctypes.addressof(ptr)).value = None  # NULL: its __del__ releases nothing
        except (TypeError, ValueError):
            pass


def _close_documents(progid: str, app: Any) -> None:
    """Close every document of a private instance without saving (tests only)."""
    if progid == EXCEL:
        app.DisplayAlerts = False
        books = list(app.Workbooks)
        while books:
            books.pop().Close(False)
    elif progid == WORD:
        docs = list(app.Documents)
        while docs:
            docs.pop().Close(_WD_DO_NOT_SAVE)
    elif progid == POWERPOINT:
        decks = list(app.Presentations)
        while decks:
            decks.pop().Close()


def _end_private_process(pid: int, wait_s: float = 15.0) -> None:
    """Wait for a private test instance to exit; end it if it hangs. Never used on the user's apps."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    k.OpenProcess.restype = ctypes.c_void_p
    k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    k.WaitForSingleObject.restype = ctypes.c_uint32
    k.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    k.TerminateProcess.restype = ctypes.c_int
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = k.OpenProcess(0x00100000 | 0x0001, False, pid)  # SYNCHRONIZE | PROCESS_TERMINATE
    if not handle:
        return  # already gone
    try:
        if k.WaitForSingleObject(handle, int(wait_s * 1000)) != 0:
            log.warning("a private Office test instance did not exit; ending it")
            k.TerminateProcess(handle, 1)
            k.WaitForSingleObject(handle, 5000)
    finally:
        k.CloseHandle(handle)


def _environment(pid: int) -> str:
    """The environment a process was started with ("" when it cannot be read, or not yet). Used on processes that
    start while a private test instance does, to find that one."""
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        return ""  # the offsets below are the 64-bit ones
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    k.OpenProcess.restype = ctypes.c_void_p
    k.ReadProcessMemory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                    ctypes.POINTER(ctypes.c_size_t)]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    query = ctypes.WinDLL("ntdll").NtQueryInformationProcess
    query.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p]
    handle = k.OpenProcess(0x1000 | 0x0010, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ
    if not handle:
        return ""

    def read(address: int, size: int) -> bytes:
        data, got = ctypes.create_string_buffer(size), ctypes.c_size_t()
        return data.raw[:got.value] if address and k.ReadProcessMemory(handle, address, data, size,
                                                                       ctypes.byref(got)) else b""

    def number(address: int) -> int:
        return int.from_bytes(read(address, 8), "little")

    try:
        basic = (ctypes.c_size_t * 6)()  # PROCESS_BASIC_INFORMATION; the second is the address of the PEB
        if query(handle, 0, basic, ctypes.sizeof(basic), None) != 0:
            return ""
        parameters = number(basic[1] + 0x20)
        size = number(parameters + 0x3F0) if parameters else 0
        return read(number(parameters + 0x80), min(size, 1 << 20)).decode("utf-16-le", "replace") if size else ""
    finally:
        k.CloseHandle(handle)


def _native_window_app(hwnd: int) -> Any | None:
    """Get the application from an Office document window's native object model."""
    import comtypes.client
    from comtypes import GUID
    from comtypes.automation import IDispatch

    _u, _k, W = _w32()
    oleacc = ctypes.WinDLL("oleacc")
    fn = oleacc.AccessibleObjectFromWindow
    fn.argtypes = [W.HWND, W.DWORD, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.POINTER(IDispatch))]
    fn.restype = ctypes.c_long
    ptr = ctypes.POINTER(IDispatch)()
    iid = IDispatch._iid_
    if fn(hwnd, 0xFFFFFFF0, ctypes.byref(iid), ctypes.byref(ptr)) == 0 and ptr:  # OBJID_NATIVEOM
        return comtypes.client.dynamic.Dispatch(ptr).Application
    return None


def _registered(progid: str) -> Any | None:
    """The app in Windows' list of running apps (the first one registered), or None."""
    import comtypes.client

    try:
        return comtypes.client.GetActiveObject(progid, dynamic=True)
    except Exception as exc:  # noqa: BLE001
        if _hresult(exc) in _NOT_INSTALLED:
            raise
        return None


def _is_visible(app: Any) -> bool:
    try:
        return bool(app.Visible)
    except Exception:  # noqa: BLE001 - busy or gone: it cannot be told to be the user's
        return False


def _app_windows(progid: str) -> tuple[list[tuple[int, int]], set[int]]:
    """``(shown, background)``: the app's visible windows as ``(window, process id)``, front-most first (a
    minimised one is visible), and the ids of its processes that show none, which other programs run hidden.

    Asks Windows only, never the app. Its own ``UserControl`` cannot tell: it stays false in an Excel that a
    program started and then showed to the user."""
    u, _k, W = _w32()
    class_name = ctypes.create_unicode_buffer(32)
    found: list[tuple[int, int, bool]] = []

    @ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    def visit(hwnd, _param):
        if u.GetClassNameW(hwnd, class_name, len(class_name)) and class_name.value in _APP_WINDOWS[progid]:
            found.append((hwnd, _window_pid(hwnd), bool(u.IsWindowVisible(hwnd))))
        return True

    u.EnumWindows(visit, 0)
    shown = [(hwnd, pid) for hwnd, pid, visible in found if visible]
    return shown, {pid for _hwnd, pid, _visible in found} - {pid for _hwnd, pid in shown}


def _window_pid(hwnd: int) -> int:
    u, _k, W = _w32()
    pid = W.DWORD()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _app_from_windows(progid: str, shown: list[tuple[int, int]]) -> Any | None:
    """The app behind the front-most of these windows that has a file open: one not registered yet (PowerPoint and
    Word register when their first window loses focus), or one that is not first in Windows' list."""
    u, _k, W = _w32()
    class_name = ctypes.create_unicode_buffer(32)
    children: list[int] = []

    @ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    def visit(child, _param):
        if u.GetClassNameW(child, class_name, len(class_name)) and class_name.value == _FILE_WINDOWS[progid]:
            children.append(child)
        return True

    for hwnd, pid in shown:
        children.clear()
        u.EnumChildWindows(hwnd, visit, 0)
        for child in children:
            if _window_pid(child) != pid:
                continue  # Protected View: the file is in a sandbox process of its own
            try:
                app = _native_window_app(child)
            except Exception as exc:  # noqa: BLE001
                if _hresult(exc) in _BUSY:
                    raise  # a dialog box or a cell being edited: the caller waits (``_when_ready``)
                continue  # closing just now
            if app is not None:
                return app
    return None


_layer: ComLayer | None = None
_layer_lock = threading.Lock()


def com_layer() -> ComLayer:
    global _layer
    with _layer_lock:
        if _layer is None:
            _layer = RealCom()
        return _layer


def use_com_layer(layer: ComLayer | None) -> ComLayer | None:
    """Swap the COM layer (tests). Returns the previous one."""
    global _layer
    with _layer_lock:
        previous, _layer = _layer, layer
    return previous


# --------------------------------------------------------------------------- shared helpers (COM thread)


def _explain(com: ComLayer, exc: BaseException, label: str) -> str:
    """A plain sentence for a COM failure. Logs the code only."""
    h = com.hresult(exc)
    if h in _BUSY:
        return fmt("{app} is busy, probably with a dialog box open or a cell being edited. "
                   "Finish or close it in {app}, then try again.", app=label)
    if h in _NOT_INSTALLED:
        return fmt("{app} is not installed on this PC.", app=label)
    if h in _GONE:
        return fmt("{app} closed or stopped answering. Try again.", app=label)
    if isinstance(exc, (AttributeError, TypeError, KeyError, IndexError, ValueError)) and h is None:
        log.error("%s job failed: %s", label, type(exc).__name__)
        return fmt("Something went wrong while working in {app}.", app=label)
    log.warning("%s call failed: hresult %s", label, f"0x{h:08X}" if h is not None else type(exc).__name__)
    detail = ""
    details = getattr(exc, "details", None)
    if isinstance(details, tuple) and details and isinstance(details[0], str):
        detail = " ".join(details[0].split())
    if detail:
        return fmt("{app} could not do that: {detail}", app=label, detail=detail[:300])
    if h is not None:
        return fmt("{app} could not do that (error {code}).", app=label, code=f"0x{h:08X}")
    return fmt("{app} could not do that.", app=label)


def _when_ready(com: ComLayer, ask: Callable[[], Any]) -> Any:
    """``ask()``, tried again briefly while the app rejects calls (a dialog box, a cell being edited)."""
    deadline = time.monotonic() + BUSY_WAIT_S
    while True:
        try:
            return ask()
        except Exception as exc:  # noqa: BLE001
            if com.hresult(exc) in _BUSY and time.monotonic() < deadline:
                time.sleep(0.25)
                continue
            raise


def _ready(com: ComLayer, app: Any, label: str) -> None:
    _when_ready(com, lambda: app.Name)


def _open_app(com: ComLayer, progid: str) -> Any | None:
    """The app the user has open, ready for calls, or None."""
    app = _when_ready(com, lambda: com.active(progid))
    if app is not None:
        _ready(com, app, _LABELS[progid])
    return app


# What to call instead when a skill needs an open document and there is none: the model's next step, named, so a
# wrong choice (office.word_replace to write a summary into a new document) is put right on the next call.
_NOTHING_OPEN_HINTS = {
    EXCEL: N_("To open a workbook file, use office.excel_open; for a new workbook, office.excel_new."),
    WORD: N_("To write a new document, use office.word_new; to open a file, office.word_open."),
    POWERPOINT: N_("To make a new deck, use office.ppt_new; to open a file, office.ppt_read with show true."),
}


def _nothing_open(message: str, progid: str) -> OfficeError:
    """An error for a document that is not open, with the skill to use instead."""
    hint = _NOTHING_OPEN_HINTS.get(progid)
    return OfficeError(join(message, hint) if hint else message)


def _get_app(com: ComLayer, progid: str, *, start: bool) -> tuple[Any, bool]:
    """``(app, started_here)``; ``start=False`` -> an error when the app is not open."""
    label = _LABELS[progid]
    app = _open_app(com, progid)
    started = app is None
    if app is not None:
        com.note_windows(progid)
    if started:
        if not start:
            raise _nothing_open(fmt("{app} is not open.", app=label), progid)
        screen = com.work_screen()
        app = com.create(progid)
        _ready(com, app, label)
        if not com.private and progid in _MAXIMIZED:
            _open_up(com, progid, app, screen)
    return app, started


def _open_up(com: ComLayer, progid: str, app: Any, screen: Any | None) -> None:
    """Show an app Voxling just started, the way a person opens one to work in it: maximised, on the screen they
    are working on. Left alone it opens at the size and place it was last closed at, a small window on the other
    screen perhaps. It is maximised while still hidden, so it doesn't jump. One the user had open is never sized."""
    try:
        app.WindowState = _MAXIMIZED[progid]
    except Exception as exc:  # noqa: BLE001 - its size is no reason to fail the work; ``fill`` tries again
        log.debug("%s could not be maximised before it was shown: %s", _LABELS[progid], type(exc).__name__)
    app.Visible = _MSO_TRUE if progid == POWERPOINT else True
    if progid == EXCEL:
        app.UserControl = True  # the user's now: it stays open when Voxling lets go
    try:
        com.fill(progid, screen)
    except Exception as exc:  # noqa: BLE001
        log.debug("%s was not given the whole screen: %s", _LABELS[progid], type(exc).__name__)


def _same_name(actual: str, wanted: str) -> bool:
    a, w = (actual or "").casefold(), (wanted or "").strip().casefold()
    return a == w or Path(a).stem == w


def _same_doc(actual: str, wanted: str) -> bool:
    """An open document's name is the one asked for, also when it is asked for by its file's path (models pass
    the path a file search returned: C:\\Users\\...\\Sales.xlsx is the open Sales.xlsx)."""
    if _same_name(actual, wanted):
        return True
    w = (wanted or "").strip()
    return ("\\" in w or "/" in w) and _same_name(actual, PureWindowsPath(w).name)


def _workbook(app: Any, name: str | None, *, create: bool) -> tuple[Any, bool]:
    if name:
        for wb in app.Workbooks:
            if _same_doc(wb.Name, name):
                return wb, False
        raise _nothing_open(fmt("No open workbook is called {name}.", name=name), EXCEL)
    wb = app.ActiveWorkbook
    if wb is not None:
        return wb, False
    if not create:
        raise _nothing_open(N_("No workbook is open in Excel."), EXCEL)
    return app.Workbooks.Add(), True


_BAD_SHEET_CHARS = set('[]:*?/\\')


def _check_sheet_name(name: str) -> str:
    name = (name or "").strip()
    if not name or len(name) > 31 or _BAD_SHEET_CHARS & set(name) or name.startswith("'") or name.endswith("'"):
        raise OfficeError(N_("A sheet name has 1 to 31 characters and none of [ ] : * ? / \\."))
    return name


def _sheet(com: ComLayer, wb: Any, name: str | None, *, create: bool, new_workbook: bool = False) -> tuple[Any, bool]:
    """``(worksheet, created_here)``. In a workbook made just now, the first sheet is renamed."""
    if not name:
        return wb.ActiveSheet, False
    for ws in wb.Worksheets:
        if ws.Name.casefold() == name.strip().casefold():
            return ws, False
    if not create:
        raise OfficeError(fmt("No sheet is called {name}.", name=name))
    name = _check_sheet_name(name)
    if new_workbook:
        ws = wb.ActiveSheet
    else:
        sheets = wb.Worksheets
        ws = sheets.Add(com.missing, sheets.Item(sheets.Count))
    ws.Name = name
    return ws, True


def _bounds(rng: Any) -> tuple[int, int, int, int]:
    return int(rng.Row), int(rng.Column), int(rng.Rows.Count), int(rng.Columns.Count)


def _filled(app: Any, rng: Any) -> int:
    return int(app.WorksheetFunction.CountA(rng) or 0)


def _show_excel(com: ComLayer, app: Any, wb: Any) -> None:
    if com.private:
        return
    try:
        app.Visible = True
        wb.Activate()
        try:
            hwnd = int(wb.Windows.Item(1).Hwnd)
        except Exception:  # noqa: BLE001 - Excel before 2013
            hwnd = int(app.Hwnd)
        com.front(hwnd)  # a minimised one comes back at the size it had, maximised too
    except Exception as exc:  # noqa: BLE001 - the workbook is there either way
        log.debug("could not show the workbook: %s", type(exc).__name__)


def _data_region(ws: Any, raw_range: str | None) -> tuple[int, int, int, int]:
    """The cells a table, sort or chart works on: the given range, the sheet's first table, or the used range."""
    if raw_range:
        return parse_range(raw_range)
    tables = ws.ListObjects
    if tables.Count:
        return _bounds(tables.Item(1).Range)
    top, left, nrows, ncols = _bounds(ws.UsedRange)
    if nrows == 1 and ncols == 1 and ws.Range(cell_address(top, left)).Value2 is None:
        raise OfficeError(N_("The sheet is empty."))
    return top, left, nrows, ncols


# --------------------------------------------------------------------------- running jobs from skills


async def _job(label: str, fn: Callable[[ComLayer], Any], timeout: float = CALL_TIMEOUT_S) -> Any:
    com = com_layer()
    snap = _SNAPSHOT.get()  # a skill that changes an open document: its copy for "Undo that", taken first

    def work() -> Any:
        if snap is not None and snap.get("want") and "taken" not in snap:
            snap["taken"] = _snapshot_now(com, *snap["want"])
        try:
            return fn(com)
        except OfficeError:
            raise
        except Exception as exc:  # noqa: BLE001 - every COM failure becomes a plain sentence
            raise OfficeError(_explain(com, exc, label)) from None

    return await asyncio.to_thread(com.call, work, timeout)


def _guard(name: str, do: Callable[[dict[str, Any], SkillContext], Any]):
    async def run(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        t0 = time.perf_counter()
        # The copy is taken inside the skill's first COM job, after its own checks of the arguments and files:
        # a call refused before it reaches the app never touches it.
        holder: dict[str, Any] = {"want": _edit_target(name, args)}
        token = _SNAPSHOT.set(holder)
        try:
            result = await do(args, ctx)
        except OfficeError as exc:
            log.info("%s failed after %.0f ms", name, (time.perf_counter() - t0) * 1000)
            _drop_snapshot(holder.get("taken"))
            return SkillResult(False, summary=str(exc.message), error=exc.message)
        finally:
            _SNAPSHOT.reset(token)
        log.info("%s done in %.0f ms", name, (time.perf_counter() - t0) * 1000)
        _attach_snapshot(result, holder.get("taken"))
        return result

    return run


# --------------------------------------------------------------------------- undo: a copy from before
#
# "Undo that" for a change to a document the user has open (``voxling.skills.undo``). The apps' own undo is not
# used: Excel's Application.Undo only reverses the user's last action in the window, never a change made
# through COM; PowerPoint has no undo in its object model; Word's Document.Undo walks one stack shared with
# the user's own typing, so it cannot tell Voxling's steps from theirs. Instead, before the change, a copy of the
# document is kept (Excel and PowerPoint: SaveCopyAs, which also holds unsaved edits; Word: the file on disk,
# only while the document has no unsaved edits). Putting it back closes the document without saving, sends
# the saved file to the Recycle Bin, puts the copy in its place and opens it again, after the user's yes.
# A document never saved to a file has no place to be put back in, so its change cannot be undone.

# Skills that change an open document: the app, and the argument that names the document.
_EDITS: dict[str, tuple[str, str]] = {
    "office.excel_fill": (EXCEL, "workbook"), "office.excel_formula_column": (EXCEL, "workbook"),
    "office.excel_table": (EXCEL, "workbook"), "office.excel_sort": (EXCEL, "workbook"),
    "office.excel_total_row": (EXCEL, "workbook"),
    "office.excel_chart": (EXCEL, "workbook"), "office.excel_chart_update": (EXCEL, "workbook"),
    "office.excel_charts_arrange": (EXCEL, "workbook"),
    "office.word_append": (WORD, "document"), "office.word_replace": (WORD, "document"),
    "office.ppt_update": (POWERPOINT, "presentation"),
}
_APP_IDS = {"excel": EXCEL, "word": WORD, "powerpoint": POWERPOINT}


def _edit_target(name: str, args: dict[str, Any]) -> tuple[str, str | None] | None:
    """``(app, document name or None for the active one)`` a skill call will change, or None."""
    if name in _EDITS:
        progid, key = _EDITS[name]
        if key == "workbook" and args.get("new_workbook"):
            return None  # a new workbook: nothing of the user's changes
        return progid, _str(args, key)
    if name == "office.add_image":
        if args.get("app") == "powerpoint":
            return POWERPOINT, _str(args, "presentation")
        return WORD, _str(args, "document")
    if name == "office.do":
        progid = _APP_IDS.get(str(args.get("app") or "").casefold())
        return (progid, None) if progid else None
    return None


def _target_doc(app: Any, progid: str, name: str | None) -> Any:
    if progid == EXCEL:
        return _workbook(app, name, create=False)[0]
    if progid == WORD:
        return _document(app, name)
    return _presentation(app, name)


_SNAPSHOT: "contextvars.ContextVar[dict[str, Any] | None]" = contextvars.ContextVar("voxling_office_snapshot",
                                                                                     default=None)


def _snapshot_now(com: ComLayer, progid: str, doc_name: str | None) -> dict[str, Any] | None:
    """A copy of the document a call is about to change, for "Undo that"; None when there can be none. Runs on
    the COM thread, before the skill's own work, and never fails it."""
    try:
        return _snapshot_work(com, progid, doc_name)
    except Exception as exc:  # noqa: BLE001 - without a copy the change simply cannot be undone
        log.info("no copy for undo (%s)", type(exc).__name__)
        return None


def _snapshot_work(com: ComLayer, progid: str, doc_name: str | None) -> dict[str, Any] | None:
    app = com.active(progid)  # never starts the app: a document that is not open is not the user's change
    if app is None:
        return None
    doc = _target_doc(app, progid, doc_name)
    full = str(doc.FullName or "")
    path = Path(full)
    if not full or not path.is_absolute() or not path.is_file():
        return None
    from .undo import undo_dir

    copy = undo_dir() / f"{os.urandom(8).hex()}{path.suffix.lower()}"
    if progid == WORD:
        if not bool(doc.Saved):
            return None  # Word cannot copy unsaved edits without changing the document's own file
        shutil.copy2(path, copy)
    else:
        doc.SaveCopyAs(str(copy))
    if not copy.is_file():
        return None
    return {"app": _LABELS[progid], "path": full, "snapshot": str(copy)}


def _drop_snapshot(snap: dict[str, Any] | None) -> None:
    if snap:
        try:
            os.remove(snap["snapshot"])
        except OSError:
            pass


def _attach_snapshot(result: SkillResult, snap: dict[str, Any] | None) -> None:
    if not snap:
        return
    data = result.data if isinstance(result.data, dict) else {}
    if result.ok and result.verified is not False and not data.get("new_workbook") and not data.get("unchanged"):
        from .undo import step

        result.undo = [step("undo.office_restore", **snap)]
    else:
        _drop_snapshot(snap)


def _same_file(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


async def restore_snapshot(app_label: str, path: Path, snapshot: Path) -> dict[str, Any]:
    """Put the copy kept before a change back in place of the document at ``path`` (see above)."""
    progid = {label: pid for pid, label in _LABELS.items()}.get(app_label)
    if progid not in (EXCEL, WORD, POWERPOINT):
        raise OfficeError(N_("Voxling does not know that app."))

    def work(com: ComLayer) -> dict[str, Any]:
        from .files import recycle

        app, _started = _get_app(com, progid, start=True)
        docs = app.Workbooks if progid == EXCEL else app.Documents if progid == WORD else app.Presentations
        for doc in list(docs):
            if _same_file(str(doc.FullName or ""), str(path)):
                if progid == EXCEL:
                    doc.Close(False)
                elif progid == WORD:
                    doc.Close(0)  # wdDoNotSaveChanges
                else:
                    doc.Saved = True
                    doc.Close()
                break
        if path.exists():
            recycle([path])  # the version saved on disk stays in the Recycle Bin
        shutil.copy2(snapshot, path)
        opened = docs.Open(str(path))
        if progid == EXCEL:
            _show_excel(com, app, opened)
        elif progid == WORD:
            _show_word(com, app, opened)
        return {"name": str(opened.Name), "open": _same_file(str(opened.FullName or ""), str(path))}

    data = await _job(app_label, work, FILE_TIMEOUT_S)
    try:
        os.remove(snapshot)
    except OSError:
        pass
    return data


# --------------------------------------------------------------------------- reading a change back
#
# The completion contract (``voxling.brain.evidence``): a skill that changes a document says whether it read the
# change back. Each read-back runs on the COM thread right after the change, with a few property reads (never
# the whole document again), and goes into the job's result under _READ_BACK; the skill turns it into
# ``SkillResult.verified`` and ``seen``. A read-back that fails is no evidence either way (verified None).

_READ_BACK = "_read_back"
_SEEN_MAX = 300  # characters of ``seen``
_EXCERPT = 40  # characters of document text in ``seen``; never more than 60


def _excerpt(value: Any, n: int = _EXCERPT) -> str:
    """A short, one-line excerpt of a value for ``seen``."""
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        value = int(value)
    text = " ".join(str("" if value is None else value).replace("\x07", " ").replace("\x0b", " ").split())
    n = min(n, 60)
    return text if len(text) <= n else text[: n - 1] + "…"


def _look(name: str, read: Callable[[], tuple[bool | None, str]]) -> tuple[bool | None, str]:
    """``(verified, seen)`` from one read-back; ``(None, "")`` when the read-back itself fails."""
    try:
        verified, seen = read()
    except Exception as exc:  # noqa: BLE001 - the change stands; only the evidence is missing
        log.info("%s: the read-back failed (%s)", name, type(exc).__name__)
        return None, ""
    seen = " ".join(str(seen or "").split())
    return verified, seen if len(seen) <= _SEEN_MAX else seen[: _SEEN_MAX - 1] + "…"


def _peek(read: Callable[[], Any]) -> Any:
    """A value read before a change, to compare with after it; None when it cannot be read."""
    try:
        return read()
    except Exception:  # noqa: BLE001
        return None


def _read_back(data: dict[str, Any]) -> dict[str, Any]:
    """The read-back a job left in its result, as ``SkillResult`` keywords (and out of the model's data)."""
    verified, seen = data.pop(_READ_BACK, (None, ""))
    return {"verified": verified, "seen": seen}


def _file_written(path: Path, since: float) -> tuple[bool, str]:
    """A saved file is there, and was written by this save (not left from before)."""
    try:
        st = path.stat()
    except OSError:
        return False, f"{path.name} is not on disk"
    fresh = st.st_mtime >= since - 2.0
    when = "written just now" if fresh else "not written by this save (it is older)"
    return fresh, f"{path.name} is on disk ({st.st_size:,} bytes), {when}"


def _strict(schema: Any) -> Any:
    """Every object schema refuses keys it does not list (``additionalProperties: false``)."""
    if isinstance(schema, dict):
        out = {k: _strict(v) for k, v in schema.items()}
        kinds = schema.get("type")
        if (kinds == "object" or isinstance(kinds, list) and "object" in kinds) and "additionalProperties" not in out:
            out["additionalProperties"] = False
        return out
    if isinstance(schema, list):
        return [_strict(v) for v in schema]
    return schema


def _add(name: str, summary: str, params: dict[str, Any], do, describe, risk=None, prepare=None) -> None:
    register(FunctionSkill(name=name, summary=summary, params=_strict(params), do=_guard(name, do),
                           describe_fn=describe, risk_fn=risk, prepare_fn=prepare))


# --------------------------------------------------------------------------- paths and save risks


def _system_folders() -> list[Path]:
    out = []
    for var in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        v = os.environ.get(var)
        if v:
            out.append(Path(v))
    return out


def _in_system_folder(p: Path) -> bool:
    for root in _system_folders():
        try:
            if p.is_relative_to(root):
                return True
        except (ValueError, OSError):
            continue
    return False


def _save_target(raw: str, kind: str | None, ctx: SkillContext, allowed: tuple[str, ...]) -> tuple[Path, str]:
    """The file to write and its format (from ``kind`` or the file name); ``allowed[0]`` is the default."""
    try:
        p = ctx.resolve_path(raw)
    except UnsafePath as exc:  # a device path, a network share, a stream, Voxling's own data: say which
        raise OfficeError(exc.message) from None
    except ValueError:
        raise OfficeError(N_("A file path is needed.")) from None
    kind = (kind or "").strip().lower().lstrip(".") or None
    if kind is not None and kind not in allowed:
        raise OfficeError(fmt("This can save as {formats}.", formats=", ".join(allowed)))
    suffix = p.suffix.lower().lstrip(".")
    if suffix in allowed:
        if kind and kind != suffix:
            raise OfficeError(fmt("The file name ends in .{suffix} but the format asked for is {kind}.",
                                  suffix=suffix, kind=kind))
        return p, suffix
    if suffix in ("xlsm", "xltm", "xlsb", "xls", "docm", "dotm", "doc", "pptm", "potm", "ppt"):
        raise OfficeError(fmt("This can save as {formats}, not .{suffix}.", formats=", ".join(allowed), suffix=suffix))
    kind = kind or allowed[0]
    return p.with_name(p.name + "." + kind), kind


def _save_risk(label: str, allowed: tuple[str, ...]):
    """Saving asks only when it would replace a file that is not the document's own, or writes somewhere unusual
    (a system folder, another profile, AppData, the top of a drive). Saving the document to its own file (no path:
    in place; the runner turns its own path into that) or over a file Voxling made in this conversation asks
    nothing: on 20 Dec "save this Excel sheet" asked "Saves the changes over the Excel file on disk?", the answer
    tool lost the yes, and the request stalled."""
    def risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
        raw = args.get("path")
        if not raw:
            return SAFE  # in place: the file the user opened, or one Voxling saved, gets the changes they asked for
        try:
            ctx.resolve_path(raw)
        except UnsafePath as exc:
            return Risk("deny", exc.message, "files")
        except ValueError:
            return SAFE  # the run reports the problem
        try:
            p, _kind = _save_target(raw, args.get("format"), ctx, allowed)
        except OfficeError:
            return SAFE  # the run reports the problem
        if is_secret_file(p):
            return Risk("deny", fmt('Voxling will not change "{path}" because it looks like a key or password store.',
                                    path=str(p)), "privacy")
        kind = area(p, ctx)
        # "privacy", not "system": the user can turn off asking for system changes, but never for these.
        if _in_system_folder(p) or kind == "system":
            return Risk("confirm", fmt("Saves a file into a system folder ({folder}).", folder=str(p.parent)), "privacy")
        if kind:  # another user's profile, AppData (Startup lives there), the top of a drive
            return Risk("confirm", fmt("Saves a file into {area} ({folder}).", area=_area_label(kind),
                                       folder=str(p.parent)), "privacy")
        if p.exists() and not _made_here(p, ctx):
            return Risk("confirm", fmt("Replaces the existing file {file}.", file=p.name), "files", permission="overwrite")
        return SAFE

    return risk


def _made_here(p: Path, ctx: SkillContext) -> bool:
    """``p`` is a file Voxling made in this conversation (``SkillContext.made``)."""
    try:
        target = os.path.normcase(str(p.resolve()))
        return any(os.path.normcase(str(Path(m).resolve())) == target for m in ctx.made or ())
    except (OSError, ValueError):
        return False


async def saves_over_itself(skill: str, args: dict[str, Any], ctx: SkillContext) -> bool:
    """A save skill's ``path`` is the file the document was opened from (or last saved to): saving there is saving
    in place. False when it is another file, or that can't be told."""
    key = next((k for _p, _c, sk, k, _e in _UNSAVED_KINDS if sk == skill), "")
    raw = args.get("path")
    if not key or not raw:
        return False
    allowed = {"office.excel_save": _EXCEL_SAVE_TYPES, "office.word_save": _WORD_SAVE_TYPES,
               "office.ppt_save": _PPT_SAVE_TYPES}.get(skill)
    try:
        target, _kind = _save_target(str(raw), args.get("format"), ctx, allowed)
    except (OfficeError, UnsafePath, ValueError):
        return False
    if not target.is_file():
        return False  # a new file: nothing to replace
    wanted = str(args.get(key) or "").strip()

    def own(com: ComLayer) -> str:
        for progid, collection, save_skill, _key, _ext in _UNSAVED_KINDS:
            if save_skill != skill:
                continue
            app = com.active(progid)
            if app is None:
                return ""
            docs = [getattr(app, _ACTIVE_DOC[progid])] if not wanted else [
                d for d in getattr(app, collection)
                if str(getattr(d, "Name", "") or "").casefold() in (wanted.casefold(), PureWindowsPath(
                    wanted).name.casefold())]
            for doc in docs[:1]:
                return str(getattr(doc, "FullName", "") or "")
        return ""

    try:
        full = await _job("Office", own)
    except Exception:  # noqa: BLE001 - can't tell: it asks as before
        return False
    if not full or not PureWindowsPath(full).parent.name:
        return False
    return os.path.normcase(os.path.normpath(full)) == os.path.normcase(os.path.normpath(str(target)))


def _ready_to_write(p: Path) -> None:
    if not p.parent.is_dir():
        raise OfficeError(fmt("The folder {folder} does not exist.", folder=str(p.parent)))
    if p.is_dir():
        raise OfficeError(fmt("{path} is a folder.", path=str(p)))


def _source_file(raw: str, ctx: SkillContext, allowed: tuple[str, ...], label: str) -> Path:
    try:
        p = ctx.find_existing(raw)
    except AmbiguousFileName:
        raise OfficeError(N_("More than one file in the current File Explorer folder matches that name. Give a full path.")) from None
    except UnsafePath as exc:
        raise OfficeError(exc.message) from None
    except ValueError:
        raise OfficeError(N_("A file path is needed.")) from None
    if not p.is_file():
        raise OfficeError(fmt("There is no file at {path}.", path=str(p)))
    if p.suffix.lower().lstrip(".") not in allowed:
        raise OfficeError(fmt("{app} opens {formats} files here.", app=label, formats=", ".join(allowed)))
    _refuse_secret(p)
    return p


def _refuse_secret(p: Path) -> None:
    """Key and password stores never reach Office (a .csv in .ssh, an attachment from a browser profile)."""
    if is_secret_file(p):
        raise OfficeError(fmt('Voxling will not read "{path}" because it looks like a key or password store.',
                              path=str(p)))


def _source_risk(raws: list[Any], ctx: SkillContext) -> Risk:
    """Files a skill reads or attaches: like files.read, key stores are refused and protected folders ask first."""
    for raw in raws:
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            p = ctx.resolve_path(raw)
        except UnsafePath as exc:
            return Risk("deny", exc.message, "files")
        except (ValueError, OSError):
            continue  # the run reports it
        if is_secret_file(p):
            return Risk("deny", fmt('Voxling will not read "{path}" because it looks like a key or password store.',
                                    path=str(p)), "privacy")
        kind = area(p, ctx)
        if kind and _needs_asking(p, ctx, kind):
            # "privacy", as for files.read: a kind the user's confirmation setting never skips
            return Risk("confirm", fmt('"{path}" is in {area}, so Voxling asks before reading it.', path=str(p),
                                       area=_area_label(kind)), "privacy")
    return SAFE


def _needs_asking(p: Path, ctx: SkillContext, kind: str) -> bool:
    """A file in a protected area is asked about before it is read, except one Voxling made in this conversation and
    one in the profile of a user this PC does not have ("C:\\Users\\User\\Desktop\\...", a guessed name): there is
    nothing there to read, and the run says there is no such file. On 20 Dec reading the document Voxling had just
    saved waited for a yes that never came, then went through at once with its real path."""
    made = {os.path.normcase(str(m)) for m in getattr(ctx, "made", ()) or () if m}
    if os.path.normcase(str(p)) in made:
        return False
    if kind == "user":
        from .files import _users_root

        try:
            root = _users_root()
            rel = p.relative_to(root)
            return not rel.parts or (root / rel.parts[0]).exists()
        except (ValueError, OSError):
            return True
    return True


def _source_paths(args: dict[str, Any]) -> list[Any]:
    """Every file path in a skill's arguments: path, attachments and slide images."""
    raws: list[Any] = [args.get("path")]
    attachments = args.get("attachments")
    if isinstance(attachments, list):
        raws.extend(attachments)
    slides = args.get("slides")
    if isinstance(slides, list):
        raws.extend(s.get("image") for s in slides if isinstance(s, dict))
    return raws


def _sources_risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    return _source_risk(_source_paths(args), ctx)


def _found(raw: Any, ctx: SkillContext) -> Any:
    """A bare name found the way the run will find it; left as it is when it cannot be (the run says why). A path
    that leads to no file ("C:\\Users\\User\\Desktop\\Summary.docx", a folder guessed wrong) means the file of that
    name Voxling made in this conversation, else the one in the user's Desktop, Documents or Downloads, when there
    is exactly one."""
    if not isinstance(raw, str) or not raw.strip():
        return raw
    try:
        found = ctx.find_existing(raw)
    except (ValueError, OSError):
        return raw
    try:
        if found.exists():
            return str(found)
        name = PureWindowsPath(raw.strip().strip("\"'")).name
        if not name or name == raw.strip().strip("\"'"):
            return str(found)  # a bare name: find_existing looked for it already
        made = [Path(m) for m in getattr(ctx, "made", ()) or () if m and Path(m).name.casefold() == name.casefold()]
        if made and made[-1].is_file():
            return str(made[-1])
        again = ctx.find_existing(name)
        return str(again) if again.is_file() else str(found)
    except (ValueError, OSError):
        return str(found)


async def _prepare_sources(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    """Resolve the files once, off the event loop (bare names may ask File Explorer), so the risk check and the
    run see the same files."""

    def work() -> dict[str, Any]:
        out = dict(args)
        if "path" in out:
            out["path"] = _found(out["path"], ctx)
        if isinstance(out.get("attachments"), list):
            out["attachments"] = [_found(a, ctx) for a in out["attachments"]]
        if isinstance(out.get("paths"), list):  # office.word_read's several documents
            out["paths"] = [_found(a, ctx) for a in out["paths"]]
        if isinstance(out.get("slides"), list):
            out["slides"] = [{**s, "image": _found(s["image"], ctx)} if isinstance(s, dict) and "image" in s else s
                             for s in out["slides"]]
        return out

    return await asyncio.to_thread(work)


def _from_internet(path: Path) -> bool:
    """The Mark of the Web: Windows tagged the file as downloaded from the internet or an untrusted site."""
    try:
        with open(f"{path}:Zone.Identifier", "rb") as fh:
            raw = fh.read(4096)
    except OSError:
        return False
    text = raw.decode("utf-16", "replace") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("latin-1")
    m = re.search(r"^\s*ZoneId\s*=\s*(\d+)", text, re.MULTILINE)
    return bool(m) and int(m.group(1)) >= 3  # 3: internet, 4: restricted sites


_PROTECTED_NOTE = (" It came from the internet, so it opened in Protected View (read-only); to change it, the user "
                   "clicks Enable Editing in the yellow bar.")


def _open_protected(com: ComLayer, app: Any, path: Path, label: str) -> Any:
    """Open a downloaded file the way a double-click does: in Protected View, sandboxed and read-only.

    ``Workbooks.Open``/``Documents.Open`` skip Protected View, which would let a downloaded file fetch remote
    templates or linked objects without the user's say."""
    try:
        if label == "Word":
            # FileName, AddToRecentFiles, PasswordDocument, Visible: a private test copy stays hidden.
            window = app.ProtectedViewWindows.Open(str(path), False, com.missing, not com.private)
        else:
            window = app.ProtectedViewWindows.Open(str(path))
    except Exception as exc:  # noqa: BLE001 - Office 2007, or Protected View turned off by policy
        log.warning("%s could not open a file in Protected View: %s", label, type(exc).__name__)
        raise OfficeError(fmt("{name} came from the internet, and {app} could not open it in Protected View. "
                              "Open it yourself from File Explorer.", name=path.name, app=label)) from None
    if not com.private:
        try:
            app.Visible = True
            window.Activate()
            if label == "Excel":
                com.front(int(app.Hwnd))
            else:
                app.Activate()
        except Exception as exc:  # noqa: BLE001 - the file is open either way
            log.debug("could not show the Protected View window: %s", type(exc).__name__)
    return window


def _same_file(a: str, b: Path) -> bool:
    try:
        return bool(a) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(str(b))
    except (OSError, ValueError):
        return False


def _str(args: dict[str, Any], key: str) -> str | None:
    v = args.get(key)
    if v is None:
        return None
    v = str(v).strip()
    return v or None


# =========================================================================== Excel

_WB_PARAM = {"type": "string", "description": "Name of an open workbook (e.g. Budget.xlsx). Default: the active one."}
_SHEET_PARAM = {"type": "string", "description": "Sheet name. Default: the active sheet."}


class _FillPlan:
    """What a fill writes, worked out (and checked) before Excel is touched."""

    def __init__(self, rows: list[list[Any]], formats: dict[int, str], header: bool, autofit: bool,
                 top: int, left: int, generated: bool) -> None:
        self.rows, self.formats, self.header, self.autofit = rows, formats, header, autofit
        self.top, self.left, self.generated = top, left, generated
        self.nrows, self.ncols = len(rows), len(rows[0])
        self.address = range_address(top, left, self.nrows, self.ncols)


def _plan_fill(args: dict[str, Any], *, required: bool) -> _FillPlan | None:
    """``values`` or ``generate`` (with ``columns``, ``start``, ``header``, ``autofit``) -> a plan."""
    values = args.get("values")
    gen = args.get("generate")
    if gen is False:
        gen = None
    if values is not None and gen is not None:
        raise OfficeError(N_("Give either values (rows of cells) or generate (dummy data), not both."))
    if values is None and gen is None:
        if args.get("columns"):
            gen = {}  # columns alone: dummy data with those columns
        elif required:
            raise OfficeError(N_('Give values (rows of cells) or generate, such as {"kind": "customers", '
                                 '"rows": 10}.'))
        else:
            return None
    top, left = parse_cell(_str(args, "start") or "A1")
    if gen is not None:
        kind, count, seed, columns = resolve_generate(gen, args.get("columns"))
        rows, formats = generate_rows(kind, count, seed, top=top, left=left, columns=columns)
        return _FillPlan(normalize_rows(rows), formats, bool(args.get("header", True)),
                         bool(args.get("autofit", True)), top, left, True)
    if args.get("columns"):
        raise OfficeError(N_("columns is for generated dummy data; with values, the first row is the header."))
    return _FillPlan(normalize_rows(values), {}, bool(args.get("header", False)), bool(args.get("autofit", True)),
                     top, left, False)


def _write_plan(com: ComLayer, ws: Any, plan: _FillPlan) -> None:
    rng = ws.Range(plan.address)
    rng.Value2 = com.array2d(plan.rows)  # every cell in one call
    body = 1 if plan.generated else 0  # generated data always has its header row
    if plan.nrows > body:
        for offset, number_format in plan.formats.items():
            ws.Range(range_address(plan.top + body, plan.left + offset, plan.nrows - body, 1)).NumberFormat = \
                number_format
    if plan.header:
        ws.Range(range_address(plan.top, plan.left, 1, plan.ncols)).Font.Bold = True
    if plan.autofit:
        rng.Columns.AutoFit()


_XL_ERRORS = range(-2146826288, -2146826245)  # how Value2 reads #NULL! .. #N/A through pywin32


def _cell_holds(wanted: Any, got: Any) -> bool | None:
    """Does a cell read back as the value written? None when Excel stores it its own way (a formula, a date,
    text Excel reads as a number) and the two cannot be compared."""
    if got is None or got == "":
        return False
    if isinstance(wanted, bool):
        return isinstance(got, bool) and got == wanted
    if isinstance(wanted, (int, float)):
        if isinstance(got, (int, float)) and not isinstance(got, bool):
            return abs(float(got) - float(wanted)) <= 1e-9 * max(1.0, abs(float(wanted)))
        return None
    if isinstance(wanted, str):
        if wanted.startswith("'"):  # kept as text: Excel shows it without the quote
            return str(got) in (wanted[1:], wanted)
        if wanted[:1] in _FORMULA_START or not isinstance(got, str):
            return None
        return got == wanted
    return None


def _fill_seen(app: Any, ws: Any, plan: _FillPlan) -> tuple[bool | None, str]:
    """Read a fill back: how many of its cells hold something, and its first and last values."""
    cells = [(plan.top + i, plan.left + j, v) for i, row in enumerate(plan.rows) for j, v in enumerate(row)
             if v is not None and v != ""]
    filled = _filled(app, ws.Range(plan.address))
    seen = f"{plan.address} on {ws.Name} has {filled} filled cell{'s' if filled != 1 else ''}"
    if not cells:
        return filled == 0, seen
    verified: bool | None = filled >= len(cells)
    samples = [cells[0]] if len(cells) == 1 else [cells[0], cells[-1]]
    for r, c, wanted in samples:
        got = ws.Range(cell_address(r, c)).Value2
        seen += f"; {cell_address(r, c)} reads {_excerpt(got, 24)!r}" if got is not None else \
            f"; {cell_address(r, c)} is empty"
        holds = _cell_holds(wanted, got)
        if holds is False:
            verified = False
    return verified, seen


async def _excel_new(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    sheet = _str(args, "sheet")
    if sheet:
        sheet = _check_sheet_name(sheet)
    plan = _plan_fill(args, required=False)

    def work(com: ComLayer) -> dict[str, Any]:
        t0 = time.perf_counter()
        app, _ = _get_app(com, EXCEL, start=True)
        wb = app.Workbooks.Add()
        ws = wb.ActiveSheet
        if sheet:
            ws.Name = sheet
        out = {"workbook": wb.Name, "sheet": ws.Name}
        if plan is not None:
            _write_plan(com, ws, plan)
            out.update(range=plan.address, rows=plan.nrows, columns=plan.ncols)
        _show_excel(com, app, wb)

        def read() -> tuple[bool | None, str]:
            name = str(wb.Name)
            is_open = any(str(b.Name) == name for b in app.Workbooks)
            verified: bool | None = is_open and (not sheet or str(ws.Name) == sheet)
            seen = f"{name} is open in Excel with sheet {ws.Name}" if is_open else f"{name} is not open in Excel"
            if plan is not None:
                filled, fill_seen = _fill_seen(app, ws, plan)
                verified = False if (verified is False or filled is False) else (verified and filled)
                seen += "; " + fill_seen
            return verified, seen

        out[_READ_BACK] = _look("office.excel_new", read)
        out["ms"] = round((time.perf_counter() - t0) * 1000)
        return out

    data = await _job("Excel", work)
    back = _read_back(data)
    if plan is None:
        return SkillResult(True, f"Created {data['workbook']} with sheet {data['sheet']} in Excel.", data, **back)
    return SkillResult(True, f"Created {data['workbook']} and filled {data['range']} on {data['sheet']}.", data,
                       **back)


_EXCEL_OPEN_TYPES = ("xlsx", "xlsm", "xls", "xlsb", "csv", "txt", "ods", "xltx")


async def _excel_open(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    path = await asyncio.to_thread(_source_file, args.get("path", ""), ctx, _EXCEL_OPEN_TYPES, "Excel")
    untrusted = await asyncio.to_thread(_from_internet, path)

    def opened(wb: Any, where: str) -> tuple[bool | None, str]:
        """The workbook Excel has open is this file."""
        same = _same_file(str(wb.FullName), path)
        return same, (f"{wb.Name} is open in Excel{where}" if same else f"Excel's open workbook is not {path.name}")

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, EXCEL, start=True)
        for wb in app.Workbooks:
            if _same_file(wb.FullName, path):
                _show_excel(com, app, wb)
                return {"workbook": wb.Name, "already_open": True, "sheets": [s.Name for s in wb.Worksheets][:50],
                        _READ_BACK: _look("office.excel_open", lambda: opened(wb, ""))}
        if untrusted:
            window = _open_protected(com, app, path, "Excel")
            wb = window.Workbook
            return {"workbook": wb.Name, "already_open": False, "protected_view": True,
                    "sheets": [s.Name for s in wb.Worksheets][:50],
                    _READ_BACK: _look("office.excel_open", lambda: opened(wb, " in Protected View"))}
        previous = app.AutomationSecurity
        app.AutomationSecurity = _MSO_FORCE_DISABLE  # macros in the file never run
        try:
            wb = app.Workbooks.Open(str(path), 0)  # UpdateLinks = 0: no external links refreshed
        finally:
            app.AutomationSecurity = previous
        _show_excel(com, app, wb)

        def read() -> tuple[bool | None, str]:
            listed = any(_same_file(str(b.FullName), path) for b in app.Workbooks)
            return (opened(wb, "") if listed else (False, f"{path.name} is not among Excel's open workbooks"))

        return {"workbook": wb.Name, "already_open": False, "sheets": [s.Name for s in wb.Worksheets][:50],
                _READ_BACK: _look("office.excel_open", read)}

    data = await _job("Excel", work, FILE_TIMEOUT_S)
    back = _read_back(data)
    verb = "was already open" if data["already_open"] else "is open"
    return SkillResult(True, f"{data['workbook']} {verb} in Excel ({len(data['sheets'])} sheets)."
                       + _PROTECTED_NOTE * bool(data.get("protected_view")), data, **back)


async def _excel_fill(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    plan = _plan_fill(args, required=True)
    assert plan is not None
    replace = bool(args.get("replace", False))
    new_wb = bool(args.get("new_workbook", False))
    wb_name, sheet_name = _str(args, "workbook"), _str(args, "sheet")
    if new_wb and wb_name:
        raise OfficeError(N_("Give a workbook name or ask for a new workbook, not both."))
    if sheet_name:
        _check_sheet_name(sheet_name)
    address = plan.address

    def work(com: ComLayer) -> dict[str, Any]:
        t0 = time.perf_counter()
        app, _ = _get_app(com, EXCEL, start=True)
        if new_wb:
            wb, wb_created = app.Workbooks.Add(), True
        else:
            wb, wb_created = _workbook(app, wb_name, create=True)
        ws, sheet_created = _sheet(com, wb, sheet_name, create=True, new_workbook=wb_created)
        if not (wb_created or sheet_created or replace) and _filled(app, ws.Range(address)):
            raise OfficeError(fmt("{range} on {sheet} already has data. Ask again with replace set to true "
                                  "to write over it.", range=address, sheet=ws.Name))
        _write_plan(com, ws, plan)
        if wb_created or sheet_created:
            try:
                ws.Activate()
            except Exception:  # noqa: BLE001 - only the view
                pass
        if wb_created:
            _show_excel(com, app, wb)
        return {"workbook": wb.Name, "sheet": ws.Name, "range": address, "rows": plan.nrows, "columns": plan.ncols,
                "new_workbook": wb_created, "new_sheet": sheet_created,
                _READ_BACK: _look("office.excel_fill", lambda: _fill_seen(app, ws, plan)),
                "ms": round((time.perf_counter() - t0) * 1000)}

    data = await _job("Excel", work)
    back = _read_back(data)
    return SkillResult(True, f"Filled {data['range']} on {data['sheet']} of {data['workbook']}.", data, **back)


async def _excel_read(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    raw = _str(args, "range")
    wanted = parse_range(raw) if raw else None
    wb_name, sheet_name = _str(args, "workbook"), _str(args, "sheet")

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, EXCEL, start=False)
        wb, _ = _workbook(app, wb_name, create=False)
        ws, _ = _sheet(com, wb, sheet_name, create=False)
        top, left, nrows, ncols = wanted if wanted else _bounds(ws.UsedRange)
        rows_out, cols_out = min(nrows, READ_MAX_ROWS), min(ncols, READ_MAX_COLS)
        address = range_address(top, left, rows_out, cols_out)
        grid = _as_2d(ws.Range(address).Value())
        values = [[_cell_out(v) for v in row] for row in grid]
        if not wanted:  # the used range of an empty sheet is A1
            if nrows == 1 and ncols == 1 and values == [[None]]:
                values = []
        return {"workbook": wb.Name, "sheet": ws.Name, "range": address, "values": values,
                "rows": len(values), "columns": cols_out if values else 0,
                "truncated": rows_out < nrows or cols_out < ncols,
                "total_range": range_address(top, left, nrows, ncols)}

    data = await _job("Excel", work)
    if not data["values"]:
        return SkillResult(True, f"{data['sheet']} of {data['workbook']} is empty.", data)
    more = f" (the data is larger: {data['total_range']}; read more with a range)" if data["truncated"] else ""
    return SkillResult(True, f"Read {data['range']} from {data['sheet']} of {data['workbook']}{more}.", data)


async def _excel_formula_column(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    header = _str(args, "header")
    formula = _str(args, "formula")
    if not header or not formula or not formula.startswith("="):
        raise OfficeError(N_("Give a header and a formula that starts with =, written for the first data row."))
    col_arg = _str(args, "column")
    col_fixed = col_number(col_arg) if col_arg else None
    header_row_arg = args.get("header_row")
    last_row_arg = args.get("last_row")
    replace = bool(args.get("replace", False))
    wb_name, sheet_name = _str(args, "workbook"), _str(args, "sheet")

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, EXCEL, start=False)
        wb, _ = _workbook(app, wb_name, create=False)
        ws, _ = _sheet(com, wb, sheet_name, create=False)
        top, left, nrows, ncols = _bounds(ws.UsedRange)
        header_row = int(header_row_arg) if header_row_arg else top
        last_row = int(last_row_arg) if last_row_arg else top + nrows - 1
        if last_row <= header_row:
            raise OfficeError(N_("There are no data rows below the header row."))
        col = col_fixed or (left + ncols)
        letter = col_letters(col)
        target = ws.Range(f"{letter}{header_row}:{letter}{last_row}")
        if not replace and _filled(app, target):
            raise OfficeError(fmt("Column {column} already has data. Ask again with replace set to true "
                                  "to write over it.", column=letter))
        head = ws.Range(f"{letter}{header_row}")
        head.Value2 = header
        ws.Range(f"{letter}{header_row + 1}:{letter}{last_row}").Formula = formula  # Excel adjusts each row
        if col > 1:
            try:
                if ws.Range(cell_address(header_row, col - 1)).Font.Bold:
                    head.Font.Bold = True
            except Exception:  # noqa: BLE001 - cosmetic
                pass
        target.Columns.AutoFit()
        body = f"{letter}{header_row + 1}:{letter}{last_row}"

        def read() -> tuple[bool | None, str]:
            rows = last_row - header_row
            head_now = ws.Range(f"{letter}{header_row}").Value2
            filled = _filled(app, ws.Range(body))
            verified: bool | None = _cell_holds(header, head_now) is not False and filled == rows
            seen = (f"{letter}{header_row} reads {_excerpt(head_now, 24)!r}; {filled} of {rows} cells in {body} "
                    "hold a value")
            first = ws.Range(f"{letter}{header_row + 1}").Formula
            if isinstance(first, str):
                seen += f"; {letter}{header_row + 1} holds {_excerpt(first, 40)!r}"
                if not first.startswith("="):
                    verified = False
            return verified, seen

        return {"workbook": wb.Name, "sheet": ws.Name, "column": letter, "range": body, "rows": last_row - header_row,
                _READ_BACK: _look("office.excel_formula_column", read)}

    data = await _job("Excel", work)
    back = _read_back(data)
    return SkillResult(True, f"Added column {data['column']} with a formula in {data['range']} "
                             f"on {data['sheet']} of {data['workbook']}.", data, **back)


def _formula_column_risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    r = _formula_risk([args.get("formula"), args.get("header")])
    if r:
        return r
    if args.get("replace"):
        return Risk("confirm", N_("This writes over cells that already have data; Excel cannot undo it."), "files",
                    permission="overwrite")
    return SAFE


async def _excel_table(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    raw = _str(args, "range")
    if raw:
        parse_range(raw)
    style = _str(args, "style")
    name = _str(args, "name")
    has_header = args.get("has_header", True)
    wb_name, sheet_name = _str(args, "workbook"), _str(args, "sheet")

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, EXCEL, start=False)
        wb, _ = _workbook(app, wb_name, create=False)
        ws, _ = _sheet(com, wb, sheet_name, create=False)
        if raw:
            top, left, nrows, ncols = parse_range(raw)
        else:
            top, left, nrows, ncols = _bounds(ws.UsedRange)
        address = range_address(top, left, nrows, ncols)
        table = ws.ListObjects.Add(_XL_SRC_RANGE, ws.Range(address), com.missing, _XL_YES if has_header else _XL_NO)
        if style:
            table.TableStyle = style
        if name:
            table.Name = name

        def read() -> tuple[bool | None, str]:
            tables = ws.ListObjects
            names = [str(tables.Item(i).Name) for i in range(1, int(tables.Count) + 1)]
            if str(table.Name) not in names:
                return False, f"{ws.Name} has no table called {table.Name}"
            t_top, t_left, t_rows, t_cols = _bounds(table.Range)
            # Without a header row Excel adds one above the data, so the table is one row longer.
            verified = (t_top, t_left, t_cols) == (top, left, ncols) and t_rows in (nrows, nrows + 1)
            seen = f"table {table.Name} on {ws.Name} covers {range_address(t_top, t_left, t_rows, t_cols)}"
            if name and str(table.Name) != name:
                verified = False
            if style:
                now = table.TableStyle
                now = str(getattr(now, "Name", now) or "")
                seen += f" in style {now or 'none'}"
                verified = verified and now.casefold() == style.casefold()
            return verified, seen

        return {"workbook": wb.Name, "sheet": ws.Name, "range": address, "table": table.Name,
                _READ_BACK: _look("office.excel_table", read)}

    data = await _job("Excel", work)
    back = _read_back(data)
    return SkillResult(True, f"Made {data['range']} on {data['sheet']} a table ({data['table']}).", data, **back)


# --------------------------------------------------------------------------- sorting
#
# "Sort by the second column": rows of a table, or of the block of data the sheet starts with, are put in order
# by one to three columns, through Excel's own sort (numbers, dates and text keep their type and format; a
# formula that only uses its own row moves with it). What the sort works on is decided here, not by the model:
# - the table (ListObject) the selection is in, else the sheet's first table: sorted by the table's own sort,
#   which keeps its header and its totals row;
# - else the block of data at the top of the sheet (Excel's current region: up to the first empty row and
#   column). A title alone above the header is left out, and so are totals under the data: bottom rows whose
#   formulas add up the rows above them. Sorting those along (the used range, before) moved the sums into the
#   data and Excel worked them out again, so the column came out of order and the job failed.
# The read-back checks the header row is where it was, every row is still whole (the same rows, only in
# another order), and the key columns now run in order.

_SORT_MAX_KEYS = 3
_SORT_READ_ROWS = 20000  # a sort is read back over its first rows at most (one call)
_SORT_CHECK_CELLS = 200_000  # whole rows are compared before and after up to this many cells
_SORT_SCAN = 100  # rows and columns read to find where the data starts
_SORT_TOTALS = 5  # bottom rows looked at for totals
_XL_TOP_TO_BOTTOM = 1
_ORDINALS = {
    "first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5,
    "5th": 5, "sixth": 6, "6th": 6, "seventh": 7, "7th": 7, "eighth": 8, "8th": 8, "ninth": 9, "9th": 9,
    "tenth": 10, "10th": 10,
}
_A1_REF = re.compile(r"(?<![A-Za-z0-9_.!$:'\]@\[])\$?([A-Za-z]{1,3})\$?(\d{1,7})(?::\$?([A-Za-z]{1,3})\$?(\d{1,7}))?"
                     r"(?![A-Za-z0-9_(!])")
_COL_REF = re.compile(r"(?<![A-Za-z0-9_.!$:'\]@\[])\$?([A-Za-z]{1,3}):\$?([A-Za-z]{1,3})(?![A-Za-z0-9_(!])")
_ROW_REF = re.compile(r"(?<![A-Za-z0-9_.!$:'\]@\[])\$?(\d{1,7}):\$?(\d{1,7})(?![A-Za-z0-9_(!])")
_QUOTED = re.compile(r'"[^"]*"')
# Functions whose result depends on where the cell is (a column of them cannot be sorted by), and functions
# that change on every calculation (left out when the rows are compared before and after).
_POSITIONAL = re.compile(r"(?<![A-Za-z0-9_.])(ROW|COLUMN|OFFSET|INDIRECT|SEQUENCE)\s*\(", re.I)
_VOLATILE = re.compile(r"(?<![A-Za-z0-9_.])(RAND|RANDBETWEEN|RANDARRAY|NOW|TODAY|CELL|INFO)\s*\(", re.I)


def _formula_refs(formula: str) -> list[tuple[int, int, int, int]]:
    """``(top, left, bottom, right)`` of every cell or range a formula names on its own sheet."""
    text = _QUOTED.sub('""', formula)
    out: list[tuple[int, int, int, int]] = []
    for m in _COL_REF.finditer(text):
        try:
            a, b = col_number(m.group(1)), col_number(m.group(2))
        except OfficeError:
            continue
        out.append((1, min(a, b), MAX_ROWS, max(a, b)))
    for m in _ROW_REF.finditer(text):
        a, b = int(m.group(1)), int(m.group(2))
        out.append((min(a, b), 1, max(a, b), MAX_COLS))
    for m in _A1_REF.finditer(text):
        try:
            c1, r1 = col_number(m.group(1)), int(m.group(2))
            c2, r2 = (col_number(m.group(3)), int(m.group(4))) if m.group(3) else (c1, r1)
        except OfficeError:
            continue  # a name such as LOG10 or TAX2024, not a cell
        out.append((min(r1, r2), min(c1, c2), max(r1, r2), max(c1, c2)))
    return out


def _uses_other_rows(formula: Any, row: int, rows: tuple[int, int], cols: tuple[int, int]) -> bool:
    """A formula in ``row`` uses cells of other rows within ``rows`` and ``cols`` (a sum, a running total)."""
    if not (isinstance(formula, str) and formula.startswith("=")):
        return False
    for top, left, bottom, right in _formula_refs(formula):
        if right < cols[0] or left > cols[1] or bottom < rows[0] or top > rows[1]:
            continue
        if not top == bottom == row:
            return True
    return False


def _sort_column(spec: Any, heads: list[Any] | None, left: int, ncols: int) -> int:
    """The sheet column a key names: header text, a column letter, or a place in the data (2, "2nd", "second")."""
    text = " ".join(str(spec if spec is not None else "").split())
    if not text:
        raise OfficeError(N_("Say which column to sort by: its header, its letter, or its place (2 for the second "
                             "column)."))
    key = text.casefold()
    for i, h in enumerate(heads or []):
        if h is not None and " ".join(str(h).split()).casefold() == key:
            return left + i
    bare = re.sub(r"^(?:the\s+)?(?:col(?:umn)?\.?\s*)?", "", key).strip()
    bare = re.sub(r"\s*col(?:umn)?$", "", bare).strip()
    place = int(bare) if bare.isdigit() else _ORDINALS.get(bare)
    if bare in ("last",):
        place = ncols
    if place is not None:
        if not 1 <= place <= ncols:
            raise OfficeError(fmt_n("The data has only {n} column.", "The data has only {n} columns.", ncols, n=ncols))
        return left + place - 1
    try:
        col = col_number(bare)
    except OfficeError:
        raise OfficeError(fmt("No column is called {column}.", column=text)) from None
    if not left <= col < left + ncols:
        raise OfficeError(fmt("Column {column} is outside the data ({range}).",
                              column=col_letters(col), range=f"{col_letters(left)}:{col_letters(left + ncols - 1)}"))
    return col


def _sort_keys(args: dict[str, Any]) -> list[tuple[Any, bool]]:
    """``[(column, descending)]``: the column, then ``then_by``."""
    def desc(order: Any) -> bool:
        return str(order or "ascending").strip().lower().startswith(("desc", "z", "high", "large", "new"))

    keys = [(args.get("column"), desc(args.get("order")))]
    for extra in args.get("then_by") or []:
        if isinstance(extra, dict):
            keys.append((extra.get("column"), desc(extra.get("order"))))
        else:
            keys.append((extra, False))
    if len(keys) > _SORT_MAX_KEYS:
        raise OfficeError(fmt("Sort by at most {n} columns at once.", n=_SORT_MAX_KEYS))
    if any(c is None or not str(c).strip() for c, _ in keys):
        raise OfficeError(N_("Say which column to sort by: its header, its letter, or its place (2 for the second "
                             "column)."))
    return keys


def _active_table(app: Any, ws: Any) -> Any:
    """The table the selection is in on this sheet, else the sheet's first table, else None."""
    tables = ws.ListObjects
    if not int(tables.Count):
        return None
    try:
        cell = app.ActiveCell
        if cell is not None and str(cell.Worksheet.Name) == str(ws.Name):
            r, c = int(cell.Row), int(cell.Column)
            for i in range(1, int(tables.Count) + 1):
                top, left, nrows, ncols = _bounds(tables.Item(i).Range)
                if top <= r < top + nrows and left <= c < left + ncols:
                    return tables.Item(i)
    except Exception:  # noqa: BLE001 - no selection (a chart sheet, a hidden window): the first table
        pass
    return tables.Item(1)


def _row_filled(row: tuple) -> int:
    return sum(1 for v in row if v is not None and v != "")


def _data_block(ws: Any) -> tuple[int, int, int, int]:
    """The block of data the sheet starts with: Excel's current region around its first filled cell, past a
    title or a note standing alone above it (a block of fewer than three rows)."""
    u_top, u_left, u_rows, u_cols = _bounds(ws.UsedRange)
    rows, cols = min(u_rows, _SORT_SCAN), min(u_cols, _SORT_SCAN)
    grid = _as_2d(ws.Range(range_address(u_top, u_left, rows, cols)).Value2)
    starts = [(u_top + i, u_left + next(j for j, v in enumerate(row) if v is not None and v != ""))
              for i, row in enumerate(grid) if _row_filled(row)]
    if not starts:
        raise OfficeError(N_("The sheet is empty."))
    best = None
    below = 0
    for r, c in starts:
        if r <= below:
            continue
        block = _bounds(ws.Range(cell_address(r, c)).CurrentRegion)
        best = best or block
        if block[2] >= 3:
            best = block
            break
        below = block[0] + block[2] - 1
    top, left, nrows, ncols = best
    if nrows >= 3 and ncols >= 2:  # a title on its own row, right above the header: not part of the data
        first_two = _as_2d(ws.Range(range_address(top, left, 2, ncols)).Value2)
        if _row_filled(first_two[0]) == 1 and _row_filled(first_two[1]) >= 2:
            top, nrows = top + 1, nrows - 1
    return top, left, nrows, ncols


_TOTAL_WORDS = frozenset({"total", "totals", "grand total", "subtotal", "sum", "totaal", "gesamt", "somme", "suma",
                          "totale", "المجموع", "الإجمالي", "المجموع الكلي", "الاجمالي"})


def _is_total_label(row: tuple) -> bool:
    first = next((v for v in row if v not in (None, "")), None)
    return isinstance(first, str) and first.strip().rstrip(":").strip().casefold() in _TOTAL_WORDS


def _totals_under(ws: Any, top: int, left: int, nrows: int, ncols: int, body: int) -> int:
    """How many rows at the bottom of a block are totals: their formulas use the rows above them, or they start
    with a label such as "Total"."""
    scan = min(_SORT_TOTALS, nrows - body - 2)  # at least two rows stay to sort
    if scan <= 0:
        return 0
    first = top + nrows - scan
    formulas = _as_2d(ws.Range(range_address(first, left, scan, ncols)).Formula)
    cut = 0
    for i in reversed(range(scan)):
        r = first + i
        if any(_uses_other_rows(f, r, (top + body, r - 1), (left, left + ncols - 1)) for f in formulas[i]) or (
                _is_total_label(formulas[i])):
            cut += 1
        else:
            break
    return cut


def _cell_key(v: Any) -> Any:
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _key_cmp(a: Any, b: Any, descending: bool) -> int | None:
    """Where Excel puts ``a`` against ``b`` on one key: -1 before, 0 a tie, 1 after; None when unsure (text is
    ordered by the user's language, and a formula showing nothing sorts as text). Blanks go last either way."""
    if a is None or b is None:
        return 0 if a is b else (1 if a is None else -1)
    if a == "" or b == "":
        return 0 if a == b else None
    ra, rb = _sort_rank(a), _sort_rank(b)
    step = -1 if descending else 1
    if ra != rb:
        return step * (-1 if ra < rb else 1)
    if ra == 0:
        x, y = float(a), float(b)
    elif ra == 1:
        x, y = (re.sub(r"['\-]", "", s).casefold() for s in (a, b))
    elif ra == 2:
        x, y = bool(a), bool(b)
    else:
        return 0
    if x == y:
        return 0
    order = step * (-1 if x < y else 1)
    return None if ra == 1 and order > 0 else order


def _sort_seen(ws: Any, body: str, header: str | None, before: dict[str, Any], keys: list[tuple[int, bool]],
               letters: str, filtered: bool) -> tuple[bool | None, str]:
    """Read a sort back: the header row is where it was, the rows are the same rows, the keys run in order."""
    order = ", ".join(f"{col_letters(c)} {'descending' if d else 'ascending'}" for c, d in keys)
    left = before["left"]
    if header is not None and before.get("header") is not None:
        if _as_2d(ws.Range(header).Value2)[0] != before["header"]:
            return False, f"the header row ({header}) is not what it was"
    if before.get("rows") is not None:
        rows = [tuple(r) for r in _as_2d(ws.Range(body).Value2)]
        keep = [i for i in range(len(rows[0]) if rows else 0) if left + i not in before["moving"]]

        def whole(rs: list[tuple]) -> collections.Counter:
            return collections.Counter(tuple(_cell_key(r[i]) for i in keep) for r in rs)

        if whole(rows) != whole(before["rows"]):
            return False, f"the rows of {body} changed while sorting, not only their order"
        values = [[r[c - left] for c, _ in keys] for r in rows]
        same = rows == before["rows"]
    else:  # a very large sort: its key columns, over their first rows
        top = int(ws.Range(body).Row)
        n = min(int(ws.Range(body).Rows.Count), _SORT_READ_ROWS)
        cols = [_as_2d(ws.Range(range_address(top, c, n, 1)).Value2) for c, _ in keys]
        values = [[col[i][0] for col in cols] for i in range(n)]
        same = False
    seen = f"{len(values)} rows of {body} are whole and run by {letters} ({order})"
    if values:
        seen += f", from {_excerpt(values[0][0], 20)!r} to {_excerpt(values[-1][0], 20)!r}"
    if same:
        seen += "; they were already in that order"
    verified: bool | None = True
    for a, b in zip(values, values[1:]):
        for k, (_, descending) in enumerate(keys):
            c = _key_cmp(a[k], b[k], descending)
            if c == 0:
                continue
            if c is None:
                verified = None
            elif c > 0:
                if filtered:  # a filter on the sheet: Excel sorts only the rows it shows
                    return None, seen + "; a filter hides some rows"
                return False, seen + f"; {_excerpt(a[k], 20)!r} comes before {_excerpt(b[k], 20)!r}"
            break
    return verified, seen


async def _excel_sort(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    wanted = _sort_keys(args)
    raw = _str(args, "range")
    if raw:
        parse_range(raw)
    has_header = args.get("has_header", True)
    wb_name, sheet_name = _str(args, "workbook"), _str(args, "sheet")

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, EXCEL, start=False)
        wb, _ = _workbook(app, wb_name, create=False)
        ws, _ = _sheet(com, wb, sheet_name, create=False)
        table = None if raw else _active_table(app, ws)
        left_out = ""
        if table is not None:
            header = bool(table.ShowHeaders)
            data = table.DataBodyRange
            if data is None:
                raise OfficeError(N_("There is nothing to sort."))
            b_top, left, b_rows, ncols = _bounds(data)
            top, nrows = b_top - header, b_rows + header
        else:
            header = bool(has_header)
            top, left, nrows, ncols = parse_range(raw) if raw else _data_block(ws)
            if not raw:
                cut = _totals_under(ws, top, left, nrows, ncols, int(header))
                if cut:
                    left_out = range_address(top + nrows - cut, left, cut, ncols)
                    nrows -= cut
        body_top, body_rows = top + header, nrows - header
        if body_rows < 2:
            raise OfficeError(N_("There is nothing to sort."))
        heads = list(_as_2d(ws.Range(range_address(top, left, 1, ncols)).Value2)[0]) if header else None
        keys = [(_sort_column(c, heads, left, ncols), d) for c, d in wanted]
        body = range_address(body_top, left, body_rows, ncols)
        # Formulas that use other rows of the data work out new values once the rows move.
        moving: set[int] = set()
        changing: set[int] = set()
        before: dict[str, Any] = {"left": left, "moving": changing, "header": tuple(heads) if heads else None,
                                  "rows": None}
        if body_rows * ncols <= _SORT_CHECK_CELLS:
            formulas = _as_2d(ws.Range(body).Formula)
            for i, row in enumerate(formulas):
                for j, f in enumerate(row):
                    if not (isinstance(f, str) and f.startswith("=")) or left + j in moving:
                        continue
                    if _uses_other_rows(f, body_top + i, (body_top, body_top + body_rows - 1),
                                        (left, left + ncols - 1)) or _POSITIONAL.search(f):
                        moving.add(left + j)
                        changing.add(left + j)
                    elif _VOLATILE.search(f):
                        changing.add(left + j)
            before["rows"] = [tuple(r) for r in _as_2d(ws.Range(body).Value2)]
        for c, _ in keys:
            if c in moving:
                raise OfficeError(fmt("Column {column} is worked out from other rows, so sorting by it would "
                                      "change its values. Sort by another column.", column=col_letters(c)))
        if table is not None:
            sort = table.Sort
        else:
            sort = ws.Sort
        sort.SortFields.Clear()
        for c, d in keys:
            sort.SortFields.Add(ws.Range(range_address(body_top, c, body_rows, 1)), 0,
                                _XL_DESCENDING if d else _XL_ASCENDING)
        if table is None:
            sort.SetRange(ws.Range(range_address(top, left, nrows, ncols)))
        sort.Header = _XL_YES if header else _XL_NO
        sort.MatchCase = False
        sort.Orientation = _XL_TOP_TO_BOTTOM
        sort.Apply()
        try:
            filtered = bool(ws.FilterMode)
        except Exception:  # noqa: BLE001
            filtered = False
        letters = " then ".join(col_letters(c) for c, _ in keys)
        head_at = range_address(top, left, 1, ncols) if header else None
        out = {"workbook": wb.Name, "sheet": ws.Name, "range": range_address(top, left, nrows, ncols),
               "header_row": head_at or "",
               "column": col_letters(keys[0][0]), "rows": body_rows, "descending": keys[0][1],
               "keys": [{"column": col_letters(c), "order": "descending" if d else "ascending",
                         **({"header": _excerpt(heads[c - left], 40)} if heads and heads[c - left] is not None
                            else {})} for c, d in keys],
               _READ_BACK: _look("office.excel_sort",
                                 lambda: _sort_seen(ws, body, head_at, before, keys, letters, filtered))}
        if table is not None:
            out["table"] = str(table.Name)
        if left_out:
            out["left_in_place"] = left_out
        if moving:
            out["recalculated_columns"] = [col_letters(c) for c in sorted(moving)]
        return out

    data = await _job("Excel", work)
    back = _read_back(data)
    order = ", then ".join(f"{k['column']} ({k['order']})" for k in data["keys"])
    summary = f"Sorted {data['rows']} rows of {data['range']} on {data['sheet']} by column {order}"
    summary += f", keeping the header row ({data['header_row']}) on top." if data["header_row"] else "."
    if data.get("table"):
        summary = summary[:-1] + f" (table {data['table']})."
    if data.get("left_in_place"):
        summary += f" The totals under the data ({data['left_in_place']}) stayed where they were."
    if data.get("recalculated_columns"):
        summary += (f" Formulas in column {', '.join(data['recalculated_columns'])} use other rows, so their "
                    "results follow the new order.")
    return SkillResult(True, summary, data, **back)


# --------------------------------------------------------------------------- a total row
#
# "Add a total row": under the data block (or the selected table), one row with a label ("Total") and a total
# under each column of numbers. In a table it is the table's own totals row (ListObject.ShowTotals, SUBTOTAL
# formulas); under a plain range, =SUM(B2:B13) style formulas in bold. Columns of dates, years and IDs are not
# summed unless named. Each total is read back and compared with the column's own numbers. Before 0.4.1 there
# was no skill for it: the model tried office.excel_fill without a start cell, which landed on the header and
# was refused ("already has data").

TOTAL_FUNCTIONS = {"sum": ("SUM", 1), "average": ("AVERAGE", 2), "count": ("COUNT", 4), "min": ("MIN", 5),
                   "max": ("MAX", 6)}  # name -> (worksheet function, XlTotalsCalculation)
_XL_TOTALS_NONE = 0
_DATE_FORMAT = re.compile(r'(?:^|[^\\"])(?:[dy]|mmm)', re.I)  # a number format that shows a date
_NOT_TOTALLED = re.compile(r"^(year|yr|id|#|no\.?|nr\.?|number|code|zip|postcode|phone|month|day|date|week|"
                           r"quarter|السنة|العام|año|année|jaar)$|[\s_]id$", re.I)
_MAX_TOTAL_COLUMNS = 50


def _aggregate(func: str, numbers: list[float]) -> float | None:
    if func == "count":
        return float(len(numbers))
    if not numbers:
        return 0.0 if func == "sum" else None
    if func == "sum":
        return float(math.fsum(numbers))
    if func == "average":
        return float(math.fsum(numbers)) / len(numbers)
    return float(min(numbers) if func == "min" else max(numbers))


def _numbers(column: list[Any]) -> list[float]:
    return [float(v) for v in column if isinstance(v, (int, float)) and not isinstance(v, bool)
            and not (isinstance(v, int) and v in _XL_ERRORS)]


def _totals_columns(ws: Any, heads: list[Any] | None, rows: tuple, left: int, b_top: int, b_rows: int,
                    wanted: list[Any]) -> list[int]:
    """The columns to total: the named ones, else every column of numbers that is not dates, years or IDs."""
    ncols = len(rows[0]) if rows else 0
    if wanted:
        cols = []
        for w in wanted:
            c = _sort_column(w, heads, left, ncols)
            if c not in cols:
                cols.append(c)
        return cols
    out = []
    for j in range(ncols):
        values = [r[j] for r in rows if r[j] is not None and r[j] != ""]
        if not values or len(_numbers(values)) != len(values):
            continue
        head = heads[j] if heads else None
        if isinstance(head, str) and _NOT_TOTALLED.search(head.strip()):
            continue
        fmt_ = ws.Range(range_address(b_top, left + j, b_rows, 1)).NumberFormat
        if isinstance(fmt_, str) and _DATE_FORMAT.search(fmt_.replace("[Red]", "")):
            continue
        out.append(left + j)
    return out


async def _excel_total_row(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    func = str(args.get("function") or "sum").strip().lower()
    if func not in TOTAL_FUNCTIONS:
        raise OfficeError(fmt("A total can be: {kinds}.", kinds=", ".join(TOTAL_FUNCTIONS)))
    label = _str(args, "label") or "Total"
    if len(label) > 255 or label.startswith(("=", "+", "-", "@")):
        raise OfficeError(N_("The label is plain text of at most 255 characters."))
    wanted = list(args.get("columns") or [])
    if len(wanted) > _MAX_TOTAL_COLUMNS:
        raise OfficeError(fmt("Total at most {n} columns at once.", n=_MAX_TOTAL_COLUMNS))
    raw = _str(args, "range")
    if raw:
        parse_range(raw)
    wb_name, sheet_name = _str(args, "workbook"), _str(args, "sheet")
    name, calc = TOTAL_FUNCTIONS[func]

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, EXCEL, start=False)
        wb, _ = _workbook(app, wb_name, create=False)
        ws, _ = _sheet(com, wb, sheet_name, create=False)
        table = None if raw else _active_table(app, ws)
        out: dict[str, Any] = {"workbook": wb.Name, "sheet": ws.Name, "function": func}
        if table is not None:
            data = table.DataBodyRange
            if data is None:
                raise OfficeError(N_("There is nothing to total."))
            b_top, left, b_rows, ncols = _bounds(data)
            header = bool(table.ShowHeaders)
            out["table"] = str(table.Name)
            if bool(table.ShowTotals):
                out.update(unchanged=True, range=range_address(b_top - header, left, b_rows + header, ncols),
                           total_row=range_address(b_top + b_rows, left, 1, ncols))
                return out
        else:
            header = True
            top, left, nrows, ncols = parse_range(raw) if raw else _data_block(ws)
            cut = 0 if raw else _totals_under(ws, top, left, nrows, ncols, 1)
            b_top, b_rows = top + 1, nrows - 1 - cut
            if cut:
                out.update(unchanged=True, range=range_address(top, left, nrows - cut, ncols),
                           total_row=range_address(b_top + b_rows, left, cut, ncols))
                return out
        if b_rows < 1:
            raise OfficeError(N_("There is nothing to total."))
        top = b_top - header
        heads = list(_as_2d(ws.Range(range_address(top, left, 1, ncols)).Value2)[0]) if header else None
        rows = _as_2d(ws.Range(range_address(b_top, left, b_rows, ncols)).Value2)
        cols = _totals_columns(ws, heads, rows, left, b_top, b_rows, wanted)
        if not cols:
            raise OfficeError(N_("There is no column of numbers to total. Say which columns to total."))
        label_col = left if left not in cols else (left - 1 if left > 1 else None)
        r = b_top + b_rows  # the total row
        expected = {c: _aggregate(func, _numbers([row[c - left] for row in rows])) for c in cols}
        if table is not None:
            if label_col is not None and label_col < left:
                label_col = None  # a table's totals row has no cell left of the table
            table.ShowTotals = True
            columns = table.ListColumns
            for i in range(1, ncols + 1):
                c = left + i - 1
                if c in cols:
                    columns.Item(i).TotalsCalculation = calc
                elif c == label_col or c != left:
                    columns.Item(i).TotalsCalculation = _XL_TOTALS_NONE
            if label_col is not None:
                ws.Range(cell_address(r, label_col)).Value2 = label
        else:
            first = label_col if label_col is not None else left
            span = range_address(r, first, 1, left + ncols - first)
            under = _as_2d(ws.Range(span).Formula)[0]
            if any(v not in (None, "") for v in under):
                raise OfficeError(fmt("The row under the data ({range}) is not empty, so there is no room for a "
                                      "total row. Give the range of the data.", range=span))
            for c in cols:
                body = range_address(b_top, c, b_rows, 1)
                cell = ws.Range(cell_address(r, c))
                cell.Formula = f"={name}({body})"
                number_format = ws.Range(body).NumberFormat
                if isinstance(number_format, str) and number_format and func != "count":
                    cell.NumberFormat = number_format
            if label_col is not None:
                ws.Range(cell_address(r, label_col)).Value2 = label
            ws.Range(span).Font.Bold = True
        row_at = range_address(r, label_col if label_col is not None else left, 1,
                               left + ncols - (label_col if label_col is not None else left))

        def read() -> tuple[bool | None, str]:
            parts, ok = [], True
            if label_col is not None:
                now = ws.Range(cell_address(r, label_col)).Value2
                ok = ok and str(now or "") == label
                parts.append(f"{cell_address(r, label_col)} reads {_excerpt(now, 20)!r}")
            for c in cols:
                at = ws.Range(cell_address(r, c))
                value, want = at.Value2, expected[c]
                formula = str(at.Formula or "")
                good = formula.startswith("=") and (
                    want is None or isinstance(value, (int, float)) and not isinstance(value, bool)
                    and abs(float(value) - want) <= 1e-9 * max(1.0, abs(want)))
                ok = ok and good
                parts.append(f"{cell_address(r, c)} = {_excerpt(value, 20)}" + ("" if good else
                                                                                 f" (expected {_excerpt(want, 20)})"))
            return ok, "total row " + row_at + ": " + ", ".join(parts)

        out.update(range=range_address(top, left, b_rows + header, ncols), total_row=row_at,
                   columns=[col_letters(c) for c in cols], label=label if label_col is not None else "",
                   totals={col_letters(c): expected[c] for c in cols},
                   **{_READ_BACK: _look("office.excel_total_row", read)})
        return out

    data = await _job("Excel", work)
    if data.get("unchanged"):
        where = f"table {data['table']}" if data.get("table") else data["range"]
        return SkillResult(True, f"{where} on {data['sheet']} already has a total row ({data['total_row']}); "
                                 "nothing changed.", data, verified=True, seen=f"total row at {data['total_row']}")
    back = _read_back(data)
    what = ", ".join(f"{k} = {_excerpt(v, 20)}" for k, v in data["totals"].items())
    where = f"table {data['table']}" if data.get("table") else data["range"]
    summary = (f"Added a total row ({data['total_row']}) under {where} on {data['sheet']}: {func} of column "
               f"{what}.")
    if data["label"]:
        summary += f" It is labelled {data['label']!r}."
    return SkillResult(True, summary, data, **back)


def _chart_source(ws: Any, raw_range: str | None) -> tuple[int, int, int, int]:
    """The cells a new chart shows: as ``_data_region``, without a total row under the data (a table's own
    totals row, or bottom rows that add up the rows above them): a total is not one more point."""
    if raw_range:
        return parse_range(raw_range)
    tables = ws.ListObjects
    if int(tables.Count):
        table = tables.Item(1)
        top, left, nrows, ncols = _bounds(table.Range)
        try:
            if bool(table.ShowTotals):
                nrows -= 1
        except Exception:  # noqa: BLE001
            pass
        return top, left, nrows, ncols
    top, left, nrows, ncols = _data_region(ws, None)
    return top, left, nrows - _totals_under(ws, top, left, nrows, ncols, 1), ncols


# --------------------------------------------------------------------------- a chart's data: ranges and series
#
# 21 Dec: "a chart for debts and a chart for assets" was made as one chart of both columns, then a Debts one;
# the model's own retries sent cells as "A1:A61,C1:C61" (the runner's own hint), which no range parser here
# took, so they failed before Excel was touched. Series are now named by their header, a range may have several
# parts, whole columns or the sheet's name, and each chart's series are read back from Excel.

_AREA_RE = re.compile(r"(?:(?:'((?:[^']|'')+)'|([^'!]+))!)?\$?([A-Za-z]{1,3})(?:\$?(\d+))?"
                      r"(?::\$?([A-Za-z]{1,3})(?:\$?(\d+))?)?")
_RANGE_JOINS = {"and", "y", "et", "en", "و"}
_CATEGORY_HEADER = re.compile(r"(?i)\b(?:year|month|date|day|week|quarter|period|time|name|label|category|item|"
                              r"product|region|country|city|año|mes|fecha|día|semana|trimestre|nombre|année|mois|"
                              r"jour|semaine|nom|jaar|maand|datum|dag|week|kwartaal|naam)s?\b|سنة|شهر|تاريخ|يوم|اسم|"
                              r"فترة|ربع")
MAX_CHART_SERIES = 25  # charts one call makes with separate, and series in one chart


def chart_range(text: Any) -> tuple[str | None, list[tuple[int, int, int, int]]]:
    """A chart's cells as a model or the user wrote them: ``(sheet or None, areas)``. Each area is ``(top, left,
    rows, columns)``; a whole column ("C:C", "C") has top and rows 0, to be filled from the sheet's data.
    Takes "A1:C61", "A1:A61,C1:C61", "A1:A61 and C1:C61", "Sheet1!A1:C61", "'My data'!$A$1:$A$61", "A:A,C:C"."""
    raw = " ".join(str(text or "").split())
    parts: list[str] = []
    buf, quoted = "", False
    for ch in raw:
        if ch == "'":
            quoted = not quoted
        if not quoted and (ch in ",;&+" or ch.isspace()):
            if buf:
                parts.append(buf)
            buf = ""
            continue
        buf += ch
    if buf:
        parts.append(buf)
    parts = [p for p in parts if p.casefold() not in _RANGE_JOINS]
    if not parts:
        raise OfficeError(N_("Give the chart's cells like A1:C61, or several like A1:A61,C1:C61, or name its "
                             "columns in series, such as [\"Sales\"]."))
    sheets: set[str] = set()
    areas: list[tuple[int, int, int, int]] = []
    for part in parts[:MAX_CHART_SERIES * 2]:
        m = _AREA_RE.fullmatch(part)
        if not m:
            raise OfficeError(fmt("{cells} are not cells Voxling can chart. Give them like A1:C61, or several like "
                                  "A1:A61,C1:C61, or name the columns in series, such as [\"Sales\"].",
                                  cells=part[:40]))
        sheet = m.group(1).replace("''", "'") if m.group(1) else m.group(2)
        if sheet:
            sheets.add(sheet.strip())
        c1, r1, c2, r2 = m.group(3), m.group(4), m.group(5) or m.group(3), m.group(6) or m.group(4)
        if bool(r1) != bool(r2):
            raise OfficeError(fmt("{cells} are not cells Voxling can chart. Give them like A1:C61, or several like "
                                  "A1:A61,C1:C61, or name the columns in series, such as [\"Sales\"].",
                                  cells=part[:40]))
        if not (r1 or m.group(5)) and len(parts) == 1 and len(c1) > 1 and not sheet:
            # "AB" alone would be a column; a lone word ("Assets") is far likelier a header than column AB
            raise OfficeError(fmt("{cells} are not cells Voxling can chart. Give them like A1:C61, or several like "
                                  "A1:A61,C1:C61, or name the columns in series, such as [\"Sales\"].",
                                  cells=part[:40]))
        left, right = sorted((col_number(c1), col_number(c2)))
        if right > MAX_COLS:
            raise OfficeError(N_("That data does not fit on the sheet from that cell."))
        if r1:
            top, bottom = sorted((int(r1), int(r2)))
            if not 1 <= top <= bottom <= MAX_ROWS:
                raise OfficeError(fmt("Row {row} is outside the sheet.", row=bottom))
            areas.append((top, left, bottom - top + 1, right - left + 1))
        else:
            areas.append((0, left, 0, right - left + 1))
    if len(sheets) > 1:
        raise OfficeError(N_("A chart's cells are all on one sheet."))
    return (sheets.pop() if sheets else None), areas


def _plain_name(text: Any) -> str:
    """A header as words to match: "Debt ($M)" -> "debt", "Total Assets" -> "total assets"."""
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", str(text or "")).casefold()
    words = [w for w in re.findall(r"\w+", text) if not w.isdigit() or len(w) == 4]
    out = []
    for w in words:
        if len(w) > 3 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 3 and w.endswith(("ses", "xes", "ches", "shes")):
            w = w[:-2]
        elif len(w) > 2 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return " ".join(out)


def header_column(want: Any, headers: list[tuple[int, str]]) -> int:
    """The column (number) whose header is ``want``: the same text, else the same words ("Debts" is "Debt ($M)"),
    else the only header holding all of its words; a column letter ("C") when no header is called that."""
    text = " ".join(str(want or "").split())
    if not text:
        raise OfficeError(N_("A series is a column's header, such as \"Sales\"."))
    for col, head in headers:
        if head.strip().casefold() == text.casefold():
            return col
    plain = _plain_name(text)
    same = [col for col, head in headers if plain and _plain_name(head) == plain]
    if len(same) == 1:
        return same[0]
    words = set(plain.split())
    holding = [col for col, head in headers if words and words <= set(_plain_name(head).split())]
    if len(holding) == 1:
        return holding[0]
    if re.fullmatch(r"\$?[A-Za-z]{1,3}", text):
        col = col_number(text.strip("$"))
        if any(c == col for c, _ in headers):
            return col
    names = ", ".join(head for _, head in headers if head)[:300]
    if len(holding) > 1 or len(same) > 1:
        raise OfficeError(fmt("More than one column could be {name}: {columns}. Give its header exactly.",
                              name=text[:40], columns=names))
    raise OfficeError(fmt("No column is called {name}. The columns are: {columns}.", name=text[:40], columns=names))


def _series_names(raw: Any) -> list[str]:
    """``series`` as given: a list, or one text with commas or "and"."""
    if raw is None or raw == "" or raw == []:
        return []
    if isinstance(raw, dict):
        raw = raw.get("names") or raw.get("name") or list(raw.values())
    items = raw if isinstance(raw, (list, tuple)) else re.split(r"\s*(?:[,;&+]|\band\b|\bet\b|\by\b|\ben\b)\s*",
                                                                 str(raw))
    names: list[str] = []
    for item in items:
        if isinstance(item, dict):
            item = item.get("name") or item.get("header") or item.get("column") or ""
        name = " ".join(str(item).split())
        if name and name.casefold() not in [n.casefold() for n in names]:
            names.append(name)
    if len(names) > MAX_CHART_SERIES:
        raise OfficeError(fmt("At most {n} series go in one call.", n=MAX_CHART_SERIES))
    return names


def _is_category(ws: Any, col: int, header_row: int, first: int, last: int) -> bool:
    """A column that labels the points (months, names, years) rather than one more series of numbers."""
    head = ws.Range(cell_address(header_row, col)).Value2 if header_row else None
    if isinstance(head, str) and _CATEGORY_HEADER.search(head):
        return True
    if last < first:
        return False
    values = ws.Range(range_address(first, col, last - first + 1, 1)).Value2
    if not isinstance(values, (list, tuple)):
        values = [values]
    flat = [v[0] if isinstance(v, (list, tuple)) else v for v in values]
    return any(isinstance(v, str) and v.strip() for v in flat)


def _chart_spec(ws: Any, args: dict[str, Any], areas: list[tuple[int, int, int, int]],
                names: list[str]) -> dict[str, Any]:
    """What to draw: the header row, the rows of values, the category column (or 0) and each series' column."""
    top, left, nrows, ncols = _chart_source(ws, None)
    if areas and all(a[0] for a in areas):
        a_top = min(a[0] for a in areas)
        a_bottom = max(a[0] + a[2] - 1 for a in areas)
        header_row, first, last = a_top, a_top + 1, a_bottom
        if a_top > top and all(isinstance(ws.Range(cell_address(a_top, a[1] + a[3] - 1)).Value2, (int, float))
                               for a in areas):
            header_row, first = top, a_top  # values without their header ("B2:B61"): the data's header row names them
        elif a_top == a_bottom:
            raise OfficeError(N_("A chart needs a header row and at least one row of values."))
    else:
        header_row, first, last = top, top + 1, top + nrows - 1
    given = {c for a in areas for c in range(a[1], a[1] + a[3])}
    # the data's own columns are read too: a named series, or the labels column, may be outside the cells given
    head_cols = sorted(given | set(range(left, left + ncols)))
    header_vals = ws.Range(range_address(header_row, head_cols[0], 1, head_cols[-1] - head_cols[0] + 1)).Value2
    row_vals = header_vals[0] if isinstance(header_vals, (list, tuple)) and header_vals and \
        isinstance(header_vals[0], (list, tuple)) else (header_vals if isinstance(header_vals, (list, tuple))
                                                         else [header_vals])
    headers = [(c, "" if row_vals[c - head_cols[0]] is None else str(row_vals[c - head_cols[0]]).strip())
               for c in head_cols if c - head_cols[0] < len(row_vals)]
    category = 0
    raw_cat = _str(args, "category")
    if raw_cat:
        category = header_column(raw_cat, headers)
    if names:
        series = [header_column(n, headers) for n in names]
    else:
        series = [c for c, _ in headers if not areas or c in given]
    if not category:  # the data's first column labels the points when it holds text, dates or a "Month" header
        first_col = min((c for c, _ in headers), default=0)
        if areas and not names and first_col in given:
            first_col = min(series)  # "A1:A61,C1:C61": A labels C when it holds labels
        if first_col and (first_col not in series or len(series) > 1) and \
                _is_category(ws, first_col, header_row, first, last):
            category = first_col
    series = [c for c in dict.fromkeys(series) if c != category]
    if not series:
        raise OfficeError(N_("Those cells hold no series to chart: only the labels column."))
    if len(series) > MAX_CHART_SERIES:
        raise OfficeError(fmt("At most {n} series go in one call.", n=MAX_CHART_SERIES))
    titles = {c: h for c, h in headers}
    return {"header_row": header_row, "first": first, "last": last, "category": category, "series": series,
            "titles": titles}


def _sheet_ref(ws: Any, address: str) -> str:
    """Sheet1 and B2:B61 -> 'Sheet1'!$B$2:$B$61, for a =SERIES formula."""
    name = str(ws.Name).replace("'", "''")
    return f"'{name}'!" + ":".join(f"${a}${b}" for a, b in re.findall(r"([A-Z]+)(\d+)", address))


def _add_series(ws: Any, chart: Any, spec: dict[str, Any], cols: list[int]) -> None:
    """The chart's series: exactly the columns asked for, each named by its header, over the category column.
    Excel fills a new chart from the selection; those series go only after the new ones are in: a chart left with
    no series takes no new one in a hidden Excel (its =SERIES stayed empty, seen on Excel 365)."""
    coll = chart.SeriesCollection()
    old = int(coll.Count)
    n = spec["last"] - spec["first"] + 1
    cats = _sheet_ref(ws, range_address(spec["first"], spec["category"], n, 1)) if spec["category"] else ""
    for i, col in enumerate(cols, start=old + 1):
        name = _sheet_ref(ws, cell_address(spec["header_row"], col)) if spec["header_row"] else ""
        values = _sheet_ref(ws, range_address(spec["first"], col, n, 1))
        coll.NewSeries().Formula = f"=SERIES({name},{cats},{values},{i})"
    for _ in range(old):
        coll.Item(1).Delete()


def _series_formula_parts(formula: str) -> list[str]:
    """=SERIES(name,categories,values,order) -> its parts, commas inside quotes or brackets kept."""
    body = formula.strip()
    m = re.match(r"(?i)^=?SERIES\((.*)\)$", body)
    if not m:
        return []
    parts, buf, depth, quoted = [], "", 0, False
    for ch in m.group(1):
        if ch == "'" or ch == '"':
            quoted = not quoted
        elif not quoted and ch == "(":
            depth += 1
        elif not quoted and ch == ")":
            depth -= 1
        if ch == "," and not quoted and depth == 0:
            parts.append(buf)
            buf = ""
            continue
        buf += ch
    parts.append(buf)
    return parts


def _cells_of(ref: str) -> str:
    """Sheet1!$B$2:$B$61 -> B2:B61 (the parts of a union joined with commas)."""
    ref = ref.strip().strip("()")
    out = []
    for part in ref.split(","):
        part = part.rsplit("!", 1)[-1]
        out.append(part.replace("$", ""))
    return ",".join(p for p in out if p)


def chart_contents(chart: Any) -> list[dict[str, str]]:
    """Each series of a chart, read from Excel: its name and the cells of its values and categories."""
    out: list[dict[str, str]] = []
    try:
        parts = _series(chart)
    except Exception:  # noqa: BLE001 - a chart Excel will not list the series of: nothing to tell
        return out
    for part in parts[:MAX_CHART_SERIES * 2]:
        entry = {"name": "", "values": "", "categories": ""}
        bits: list[str] = []
        try:
            bits = _series_formula_parts(str(part.Formula))
            if len(bits) >= 3:
                entry["categories"], entry["values"] = _cells_of(bits[1]), _cells_of(bits[2])
        except Exception:  # noqa: BLE001 - a series of typed-in values has no formula cells
            pass
        try:
            # The name Excel shows is its header cell's text: read from the cell, as Excel's own Name lags behind
            # a series just made in a hidden Excel (it read "Series1" while the formula named Sheet1!$B$1).
            entry["name"] = _name_cell(chart, bits[0]) if bits and "!" in bits[0] else ""
        except Exception:  # noqa: BLE001
            entry["name"] = ""
        if not entry["name"]:
            try:
                entry["name"] = " ".join(str(part.Name).split())
            except Exception:  # noqa: BLE001
                pass
        out.append(entry)
    return out


def _name_cell(chart: Any, ref: str) -> str:
    """The text of a series' name cell ("Sheet1!$B$1", "'My data'!$B$1") on the chart's own workbook."""
    sheet, _, cell = ref.strip().lstrip("=").rpartition("!")
    sheet = sheet.strip()
    if sheet.startswith("'") and sheet.endswith("'"):
        sheet = sheet[1:-1].replace("''", "'")
    ws = chart.Parent.Parent  # the chart object's sheet
    if str(ws.Name) != sheet:
        ws = ws.Parent.Worksheets(sheet)
    value = ws.Range(cell.replace("$", "")).Value2
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return "" if value is None else " ".join(str(value).split())


def chart_line(name: str, title: str, series: list[dict[str, str]]) -> str:
    """"Chart 2 'Assets': series Assets ($M)" - what one chart holds, for the model and the request check."""
    names = ", ".join(s["name"] or "?" for s in series) or "none"
    head = f"{name} {_excerpt(title, 40)!r}" if title else f"{name} (no title)"
    return f"{head}: series {names}"


def _place_group(ws: Any, objs: list[Any], x: float, y: float, gap: float | None = None) -> str:
    """New charts side by side from (x, y), the row moved down under any chart already there (never on it). The
    chart they went under, or ""."""
    gap = ARRANGE_GAP if gap is None else gap
    under = ""
    others = [o for o in _chart_objects(ws) if str(o.Name) not in {str(n.Name) for n in objs}]
    for _ in range(len(others) + 1):
        boxes, cx = [], x
        for obj in objs:
            boxes.append((cx, y, float(obj.Width), float(obj.Height)))
            cx += float(obj.Width) + gap
        hit = [o for o in others if any(_overlap(b, _chart_box(o)) for b in boxes)]
        if not hit:
            break
        lowest = max(hit, key=lambda o: float(o.Top) + float(o.Height))
        y = float(lowest.Top) + float(lowest.Height) + gap
        under = str(lowest.Name)
    cx = x
    for obj in objs:
        obj.Left, obj.Top = _chart_left(ws, obj, cx), y
        cx += float(obj.Width) + gap
    return under


def _sort_rank(v: Any) -> int:
    """Excel's sort order across kinds: numbers, text, true/false, errors (blanks always last)."""
    if isinstance(v, bool):
        return 2
    if isinstance(v, int) and v in _XL_ERRORS:
        return 3
    if isinstance(v, (int, float)):
        return 0
    if isinstance(v, str):
        return 1
    return 3


def _flag(raw: Any) -> bool:
    """A yes/no argument as models send it: true, "true", "yes", 1."""
    if isinstance(raw, str):
        return raw.strip().casefold() in ("true", "yes", "1", "on", "y", "separate", "separately", "each")
    return bool(raw)


async def _excel_chart(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    kind = (_str(args, "type") or "column").lower()
    if kind not in CHART_TYPES:
        raise OfficeError(fmt("A chart can be: {types}.", types=", ".join(CHART_TYPES)))
    raw = _str(args, "range")
    range_sheet, areas = chart_range(raw) if raw else (None, [])
    names = _series_names(args.get("series"))
    separate = _flag(args.get("separate"))
    # one column ("C1:C61"): that series over the data's labels column, not a chart with no labels
    by_series = bool(names) or separate or len(areas) > 1 or any(not a[0] or a[3] == 1 for a in areas) or \
        bool(_str(args, "category"))
    title = _str(args, "title")
    plan = _chart_plan(args, creating=True)
    wb_name, sheet_name = _str(args, "workbook"), _str(args, "sheet") or range_sheet
    if by_series:
        return await _excel_charts_by_series(args, kind, areas, names, separate, title, plan, wb_name, sheet_name)
    single = range_address(*areas[0]) if areas else None

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, EXCEL, start=False)
        wb, _ = _workbook(app, wb_name, create=False)
        ws, _ = _sheet(com, wb, sheet_name, create=False)
        top, left, nrows, ncols = _chart_source(ws, single)
        address = range_address(top, left, nrows, ncols)
        x = float(ws.Range(cell_address(top, min(left + ncols, MAX_COLS))).Left) + 15
        y = float(ws.Range(cell_address(top, left)).Top)
        try:
            chart = ws.Shapes.AddChart2(-1, CHART_TYPES[kind], x, y, 480, 288).Chart
        except AttributeError:  # Excel 2010
            chart = ws.ChartObjects().Add(x, y, 480, 288).Chart
            chart.ChartType = CHART_TYPES[kind]
        chart.SetSourceData(ws.Range(address))
        if title:
            chart.HasTitle = True
            chart.ChartTitle.Text = title
        done, failed = _apply_chart(ws, chart.Parent, plan) if plan else ([], [])
        under = ""
        if "move_to" not in plan and "shift" not in plan:
            try:
                under = _clear_of_charts(ws, chart.Parent)
            except Exception as exc:  # noqa: BLE001 - where it goes is a nicety; the chart is made
                log.info("office.excel_chart: could not keep it clear of the other charts (%s)", type(exc).__name__)
        try:
            state = _chart_state(chart.Parent)
        except Exception:  # noqa: BLE001 - where it is is a nicety; the chart is made
            state = {}
        contents = chart_contents(chart)
        out = {"workbook": wb.Name, "sheet": ws.Name, "range": address, "type": kind, "chart": chart.Parent.Name,
               "changed": done, "not_changed": failed, "cells": state.get("cells", ""),
               "title": state.get("title", ""), "under": under, "series": [s["name"] for s in contents]}
        out["charts"] = [{"chart": str(chart.Parent.Name), "title": out["title"], "series": contents,
                          "cells": out["cells"]}]
        if state.get("title_at"):
            out["title_at"] = state["title_at"]

        def read() -> tuple[bool | None, str]:
            obj_name = str(chart.Parent.Name)
            if obj_name not in [str(o.Name) for o in _chart_objects(ws)]:
                return False, f"{ws.Name} has no chart called {obj_name}"
            now_title = _chart_title(chart)
            seen = f"{obj_name} is on {ws.Name}" + (f" at {state['cells']}" if state.get("cells") else "")
            seen += f", title {_excerpt(now_title)!r}" if now_title else ", no title"
            if contents:
                seen += "; series " + ", ".join(s["name"] or "?" for s in contents)
            verified: bool | None = True
            if (title and now_title != title) or int(chart.ChartType) != CHART_TYPES[kind]:
                verified = None  # the chart is there, but not all of it as asked: no duplicate from a retry
            if failed:
                verified = None
                seen += "; not taken: " + ", ".join(str(f) for f in failed)
            return verified, seen

        out[_READ_BACK] = _look("office.excel_chart", read)
        return out

    data = await _job("Excel", work)
    back = _read_back(data)
    if data["series"]:
        summary = fmt("Added a {type} chart of {range} on {sheet}: {contents}.", type=data["type"],
                      range=data["range"], sheet=data["sheet"],
                      contents=chart_line(str(data["chart"]), data["title"], data["charts"][0]["series"]))
    else:
        summary = f"Added a {data['type']} chart of {data['range']} on {data['sheet']} ({data['chart']})."
    if data.get("cells"):
        summary += " " + fmt("It covers {cells}.", cells=data["cells"])
    if data.get("under"):
        summary += " " + fmt("It went under {chart}, so the charts don't overlap.", chart=data["under"])
    if data["changed"]:
        summary += " " + fmt("Styled: {changes}.", changes="; ".join(str(c) for c in data["changed"]))
    if _title_said(plan, data):
        summary += " " + _title_said(plan, data)
    if data["not_changed"]:
        summary += " " + fmt("Excel did not take: {failed}. Tell the user those parts are not done.",
                             failed=", ".join(str(c) for c in data["not_changed"]))
    return SkillResult(True, summary, data, **back)


async def _excel_charts_by_series(args: dict[str, Any], kind: str, areas: list[tuple[int, int, int, int]],
                                  names: list[str], separate: bool, title: str | None, plan: dict[str, Any],
                                  wb_name: str | None, sheet_name: str | None) -> SkillResult:
    """office.excel_chart with series named by their headers, cells in several parts, or one chart per series
    (separate). Each chart holds exactly its series, named by their headers, over the labels column; each is
    titled with its series unless a title was given for one chart; several are put side by side right of the data
    (or from move_to), under any chart already there. What each chart holds is read back from Excel."""
    style = {k: v for k, v in plan.items() if k not in ("move_to", "shift")}

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, EXCEL, start=False)
        wb, _ = _workbook(app, wb_name, create=False)
        ws, _ = _sheet(com, wb, sheet_name, create=False)
        spec = _chart_spec(ws, args, [_whole(ws, a) for a in areas], names)
        groups = [[c] for c in spec["series"]] if separate else [spec["series"]]
        heads = spec["titles"]
        top, left, nrows, ncols = _chart_source(ws, None)
        row, col = top, min(left + ncols, MAX_COLS)
        x = float(ws.Range(cell_address(row, col)).Left) + 15
        y = float(ws.Range(cell_address(row, left)).Top)
        where = plan.get("move_to")
        if where == "below":
            x = float(ws.Range(cell_address(top, left)).Left)
            y = float(ws.Range(cell_address(min(top + nrows, MAX_ROWS), left)).Top) + 15
        elif where and where != "right":
            x, y = float(ws.Range(where).Left), float(ws.Range(where).Top)
        elif "shift" in plan:
            d_rows, d_cols = plan["shift"]
            cell = ws.Range(cell_address(max(1, min(row + d_rows, MAX_ROWS)), max(1, min(col + d_cols, MAX_COLS))))
            x, y = float(cell.Left), float(cell.Top)
        objs: list[Any] = []
        wanted: list[tuple[list[str], str]] = []
        done: list[str] = []
        failed: list[str] = []
        for cols in groups:
            try:
                chart = ws.Shapes.AddChart2(-1, CHART_TYPES[kind], x, y, 480, 288).Chart
            except AttributeError:  # Excel 2010
                chart = ws.ChartObjects().Add(x, y, 480, 288).Chart
                chart.ChartType = CHART_TYPES[kind]
            objs.append(chart.Parent)
            _add_series(ws, chart, spec, cols)
            text = title if title and len(groups) == 1 else ", ".join(heads.get(c) or col_letters(c) for c in cols)
            chart.HasTitle = True
            chart.ChartTitle.Text = text
            wanted.append(([heads.get(c, "") for c in cols], text))
            if style:
                ok, bad = _apply_chart(ws, chart.Parent, style)
                done += [c for c in ok if c not in done]
                failed += [c for c in bad if c not in failed]
        under = ""
        try:
            under = _place_group(ws, objs, x, y)
        except Exception as exc:  # noqa: BLE001 - where they go is a nicety; the charts are made
            log.info("office.excel_chart: could not place the charts (%s)", type(exc).__name__)
        charts: list[dict[str, Any]] = []
        problems: list[str] = []

        def read() -> tuple[bool | None, str]:
            there = {str(o.Name) for o in _chart_objects(ws)}
            for obj, (want, text) in zip(objs, wanted):
                name = str(obj.Name)
                if name not in there:
                    problems.append(fmt("{chart} is not on the sheet", chart=name))
                    continue
                contents = chart_contents(obj.Chart)
                now_title = _chart_title(obj.Chart)
                charts.append({"chart": name, "title": now_title, "series": contents, "cells": _chart_cells(obj)})
                got = [s["name"] for s in contents]
                if [g.casefold() for g in got] != [w.casefold() for w in want] and all(want):
                    problems.append(fmt("{chart} holds {got}, not {want}", chart=name, got=", ".join(got) or "nothing",
                                        want=", ".join(want)))
                if now_title != text:
                    problems.append(fmt("{chart}'s title is {now}, not {title}", chart=name, now=now_title or "none",
                                        title=text))
                if int(obj.Chart.ChartType) != CHART_TYPES[kind]:
                    problems.append(fmt("{chart} is not a {type} chart", chart=name, type=kind))
            boxes = [_chart_box(o) for o in objs]
            if any(_overlap(a, b) for i, a in enumerate(boxes) for b in boxes[i + 1:]):
                problems.append(N_("the new charts overlap"))
            seen = "; ".join(chart_line(c["chart"], c["title"], c["series"]) for c in charts)
            if problems:
                seen += "; not as asked: " + ", ".join(problems)
            if failed:
                seen += "; not taken: " + ", ".join(str(f) for f in failed)
            return (None if problems or failed else True), seen

        verdict = _look("office.excel_chart", read)
        first = charts[0] if charts else {"chart": str(objs[0].Name), "title": "", "cells": ""}
        n = spec["last"] - spec["first"] + 1
        return {"workbook": wb.Name, "sheet": ws.Name, "type": kind, "separate": separate,
                "range": ",".join(range_address(spec["header_row"], c, n + 1, 1) for c in
                                  ([spec["category"]] if spec["category"] else []) + spec["series"]),
                "category": heads.get(spec["category"], "") if spec["category"] else "",
                "chart": first["chart"], "title": first["title"], "cells": first["cells"], "charts": charts,
                "series": [s["name"] for c in charts for s in c["series"]], "changed": done, "not_changed": failed,
                "problems": problems, "under": under, _READ_BACK: verdict}

    data = await _job("Excel", work)
    back = _read_back(data)
    lines = "; ".join(chart_line(c["chart"], c["title"], c["series"]) for c in data["charts"])
    if len(data["charts"]) > 1:
        summary = fmt("Made {n} {type} charts on {sheet}, one per series: {contents}.", n=len(data["charts"]),
                      type=data["type"], sheet=data["sheet"], contents=lines)
    else:
        summary = fmt("Added a {type} chart on {sheet}: {contents}.", type=data["type"], sheet=data["sheet"],
                      contents=lines)
    if data["category"]:
        summary += " " + fmt("Labels: {column}.", column=data["category"])
    cells = ", ".join(f"{c['chart']} {c['cells']}" for c in data["charts"] if c.get("cells"))
    if cells:
        summary += " " + fmt("Placed side by side: {cells}.", cells=cells) if len(data["charts"]) > 1 else \
            " " + fmt("It covers {cells}.", cells=data["charts"][0]["cells"])
    if data.get("under"):
        summary += " " + fmt("They went under {chart}, so no chart overlaps another.", chart=data["under"])
    if data["changed"]:
        summary += " " + fmt("Styled: {changes}.", changes="; ".join(str(c) for c in data["changed"]))
    if data["problems"]:
        summary += " " + fmt("Read back, not as asked: {problems}. Tell the user; fix it with "
                             "office.excel_chart_update or say it is not done.", problems="; ".join(data["problems"]))
    if data["not_changed"]:
        summary += " " + fmt("Excel did not take: {failed}. Tell the user those parts are not done.",
                             failed=", ".join(str(c) for c in data["not_changed"]))
    return SkillResult(True, summary, data, **back)


def _whole(ws: Any, area: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """A whole column ("C:C") as the rows of the sheet's data."""
    if area[0]:
        return area
    top, _left, nrows, _ncols = _chart_source(ws, None)
    return top, area[1], nrows, area[3]


def color_code(raw: Any, what: str) -> int:
    """A colour for Office (0xBBGGRR) from a six-digit hex code or a basic name such as orange."""
    text = " ".join(str(raw or "").strip().lower().replace("-", " ").replace("_", " ").split())
    code = NAMED_COLORS.get(text, text).removeprefix("#").lower()
    if not re.fullmatch(r"[0-9a-f]{6}", code):
        raise OfficeError(fmt("{color} is not a color Voxling knows. Use a six-digit hex code or a basic color "
                              "name, such as #F57C00 or orange.", color=str(raw or "")[:30]))
    red, green, blue = bytes.fromhex(code)
    return red | (green << 8) | (blue << 16)


def _hex(bgr: int) -> str:
    bgr = int(bgr)
    return f"#{bgr & 0xFF:02X}{(bgr >> 8) & 0xFF:02X}{(bgr >> 16) & 0xFF:02X}"


_CHART_STYLE_KEYS = ("type", "title", "show_title", "title_position", "title_size", "title_size_change",
                     "title_bold", "x_axis_title", "y_axis_title", "move_to", "shift_columns", "shift_rows",
                     "size", "scale", "width", "height", "color", "colors", "background", "text_color", "legend",
                     "data_labels", "data_label_position")


_MOVE_UNITS = {"row", "rows", "column", "columns", "col", "cols", "cell", "cells", "place", "places", "step", "steps"}
_CELL_TEXT = re.compile(r"\$?[A-Za-z]{1,3}\$?\d+(?::\$?[A-Za-z]{1,3}\$?\d+)?")


def _is_range(text: str) -> bool:
    try:
        parse_range(text.strip())
    except OfficeError:
        return False
    return True


def _direction_amounts(tokens: list[str]) -> dict[str, int]:
    """``{"right": 2, "down": 0}`` from ["right", "2", "down"]: each number belongs to the direction just
    before it, else to the next one; 0 is "not said". A number with no direction of its own is refused."""
    amounts: dict[str, int] = {}
    given: set[str] = set()
    waiting: list[int] = []
    last = ""
    for token in tokens:
        if token[0].isdigit():
            if not token.isdigit():
                raise OfficeError(N_("Move a chart by a whole number of rows or columns, such as right 2."))
            if last and last not in given:
                amounts[last] = int(token)
                given.add(last)
            else:
                waiting.append(int(token))
            continue
        last = token
        amounts.setdefault(token, 0)
        if waiting and token not in given:
            amounts[token] = waiting.pop(0)
            given.add(token)
    if waiting:
        raise OfficeError(N_("Give each number in a move next to its direction, such as right 2 or down 5."))
    return amounts


_LABEL_WORDS = {  # what a model or the user says (fillers dropped, words joined by _) -> Excel's place
    "inside": "inside_end", "in": "inside_end", "inner": "inside_end", "inner_end": "inside_end",
    "inside_top": "inside_end", "just_inside": "inside_end", "inside_end": "inside_end", "end_inside": "inside_end",
    "outside": "outside_end", "out": "outside_end", "outer": "outside_end", "outer_end": "outside_end",
    "end": "outside_end", "top": "outside_end", "outside_top": "outside_end", "beyond": "outside_end",
    "beyond_end": "outside_end", "past_end": "outside_end", "end_outside": "outside_end", "outward": "outside_end",
    "outsideend": "outside_end", "insideend": "inside_end", "insidebase": "inside_base", "bestfit": "best_fit",
    "middle": "center", "centre": "center", "centered": "center", "centred": "center", "mid": "center",
    "inside_middle": "center", "inside_center": "center", "inside_centre": "center", "middle_center": "center",
    "base": "inside_base", "bottom": "inside_base", "inside_bottom": "inside_base", "inside_start": "inside_base",
    "start": "inside_base", "inner_base": "inside_base", "base_inside": "inside_base",
    "over": "above", "up": "above", "higher": "above", "upper": "above", "atop": "above", "top_center": "above",
    "under": "below", "beneath": "below", "underneath": "below", "down": "below", "lower": "below",
    "bottom_center": "below", "left_side": "left", "right_side": "right",
    "best": "best_fit", "fit": "best_fit", "auto": "best_fit", "automatic": "best_fit", "default": "best_fit",
    "smart": "best_fit", "best_position": "best_fit",
}
_LABEL_FILLER = {"the", "a", "an", "at", "on", "of", "to", "data", "label", "labels", "value", "values", "position",
                 "positioned", "place", "placed", "put", "show", "shown", "them", "it", "each", "bar", "bars",
                 "point", "points", "line", "lines", "slice", "slices", "column", "columns", "chart", "side_of"}


def label_place(raw: Any) -> str:
    """Where data labels go, from what a model or the user says: "outside end", "OutsideEnd",
    "xlLabelPositionOutsideEnd", "inside", "on top", "centre", "under the points", "best fit"; unknown words come
    back as given (the skill then says what they can be)."""
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(raw or "").strip())
    text = re.sub(r"^xl\s*", "", text.lower().replace("-", " ").replace("_", " "))
    words = [w for w in re.findall(r"[a-z]+", text) if w not in _LABEL_FILLER]
    where = "_".join(words)
    if where in _DATA_LABEL_POSITIONS:
        return where
    if where in _LABEL_WORDS:
        return _LABEL_WORDS[where]
    if words and words[-1] in ("of", "the"):
        words = words[:-1]
    return _LABEL_WORDS.get("_".join(words), "_".join(str(raw or "").strip().lower().split()))


# The data-label places each kind of chart has in Excel; a place it has not is the nearest one it has ("outside
# end" on a line is above it). Area and doughnut charts keep their values in Excel's one place.
_LABEL_FITS = {
    "bars": {"above": "outside_end", "below": "inside_base", "left": "outside_end", "right": "outside_end",
             "best_fit": "outside_end"},
    "stacked": {"outside_end": "inside_end", "above": "inside_end", "below": "inside_base", "left": "center",
                "right": "center", "best_fit": "center"},
    "lines": {"outside_end": "above", "inside_end": "below", "inside_base": "below", "best_fit": "above"},
    "pie": {"above": "outside_end", "below": "inside_end", "left": "best_fit", "right": "best_fit",
            "inside_base": "inside_end"},
}


def _label_family(kind: int) -> str:
    if kind in (51, 57):  # clustered column, clustered bar
        return "bars"
    if kind in (52, 53, 58, 59):  # stacked and 100% stacked columns and bars
        return "stacked"
    if kind in (4, 65, 63, 64, 66, 67, -4169, 72, 73, 74, 75):  # lines and scatter
        return "lines"
    if kind in (5, 69, 70):  # pies
        return "pie"
    return ""


def label_fit(where: str, kind: int) -> str:
    """The data-label place for a chart of this type: ``where`` if it has it, else the nearest it has."""
    return _LABEL_FITS.get(_label_family(kind), {}).get(where, where)


def title_place(raw: Any) -> str:
    """The title place asked for (one of TITLE_POSITIONS), from words such as "top centre" or "centered"."""
    text = str(raw or "").strip().lower()
    if text in TITLE_POSITIONS:
        return text
    found = {_TITLE_WORDS[w] for w in re.findall(r"[a-z]+", text.replace("_", " ")) if w in _TITLE_WORDS}
    if "middle" in found and found & {"top", "above"}:  # "top middle": centred at the top
        found = (found - {"middle"}) | {"center"}
    for place in ("left", "right", "middle", "overlay", "center", "top", "above"):  # "top right" is right
        if place in found:
            return place
    raise OfficeError(fmt("A chart title goes center (at the top, the usual place), middle (over the middle of "
                          "the plot), left, right, top, above or overlay, not {place}.", place=text[:30]))


def _chart_plan(args: dict[str, Any], *, creating: bool) -> dict[str, Any]:
    """The changes asked for, checked before Excel is touched."""
    plan: dict[str, Any] = {}
    kind = (_str(args, "type") or "").lower().replace(" ", "_")
    if kind and not creating:
        if kind not in CHART_TYPES:
            raise OfficeError(fmt("A chart can be: {types}.", types=", ".join(CHART_TYPES)))
        plan["type"] = kind
    if "title" in args and args.get("title") is not None and not creating:
        plan["title"] = " ".join(str(args["title"]).split())
    if args.get("show_title") is not None:
        plan["show_title"] = bool(args["show_title"])
    if _str(args, "title_position"):
        plan["title_position"] = title_place(args["title_position"])
    if args.get("title_size") is not None:
        try:
            points = float(args["title_size"])
        except (TypeError, ValueError):
            points = 0.0
        if not 6 <= points <= 72:
            raise OfficeError(N_("A chart title's size is from 6 to 72 points (14 is usual)."))
        plan["title_size"] = round(points * 2) / 2  # Excel keeps half points
    if args.get("title_size_change") is not None:
        try:
            change = float(args["title_size_change"])
        except (TypeError, ValueError):
            change = 0.0
        if not change or abs(change) > 60:
            raise OfficeError(N_("Change a chart title's size by some points: 4 makes it bigger, -4 smaller."))
        if "title_size" in plan:
            raise OfficeError(N_("Give the title a size or change its size, not both."))
        plan["title_size_change"] = round(change * 2) / 2
    if args.get("title_bold") is not None:
        plan["title_bold"] = bool(args["title_bold"])
    styled = [k for k in ("title_position", "title_size", "title_size_change", "title_bold") if k in plan]
    if styled and (plan.get("show_title") is False or plan.get("title") == ""):
        raise OfficeError(N_("Hide the title or place and style it, not both."))
    for key, _code in _AXES:
        if args.get(key) is not None:
            plan[key] = " ".join(str(args[key]).split())[:255]
    where = label_place(_str(args, "data_label_position") or "")
    if where:
        if where not in _DATA_LABEL_POSITIONS:
            raise OfficeError(N_("Data labels go center, inside_end, inside_base or outside_end on bars; above, "
                                 "below, left, right or center on lines; best_fit on a pie."))
        if args.get("data_labels") is False:
            raise OfficeError(N_("Hide the data labels or place them, not both."))
        plan["data_label_position"] = where
    shift = [0, 0]  # rows, columns
    limits = (500, 100)
    for i, key in ((0, "shift_rows"), (1, "shift_columns")):
        if args.get(key) is not None:
            try:
                n = int(round(float(args[key])))
            except (TypeError, ValueError, OverflowError):
                n = None
            if n is None or abs(n) > limits[i]:
                raise OfficeError(N_("Shift a chart by a whole number of rows (up to 500) or columns (up to 100); "
                                     "negative moves it up or left."))
            shift[i] = n  # 0: no move that way
    place = _str(args, "move_to")
    if place:
        words = re.findall(r"[a-z]+", place.lower())
        key = "".join(w for w in words if w not in ("the", "a", "an"))
        tokens = [t for t in re.findall(r"\d+(?:[.,]\d+)?|[a-z]+", place.lower())
                  if t not in _MOVE_FILLER and t not in _MOVE_UNITS]
        moves = [t for t in tokens if not t[0].isdigit()]
        if _CELL_TEXT.fullmatch(place.strip()) and _is_range(place):  # UP2 is a cell, not "up"
            top, left, _rows, _cols = parse_range(place)
            plan["move_to"] = cell_address(top, left)
        elif key in _CHART_PLACES:
            plan["move_to"] = _CHART_PLACES[key]
        elif moves and all(w in _CHART_DIRECTIONS for w in moves):
            for w, amount in _direction_amounts(tokens).items():  # "up" and "right" both apply
                d_rows, d_cols = _CHART_DIRECTIONS[w]
                axis = 0 if d_rows else 1
                size = abs(shift[axis]) or amount or (CHART_SHIFT_ROWS if axis == 0 else CHART_SHIFT_COLUMNS)
                if size > limits[axis]:
                    raise OfficeError(N_("Shift a chart by a whole number of rows (up to 500) or columns (up to "
                                         "100); negative moves it up or left."))
                shift[axis] = (d_rows or d_cols) * size
        else:
            try:
                top, left, rows, cols = parse_range(place)
            except OfficeError:
                raise OfficeError(fmt("Move a chart to a cell such as H2, to right of data or below data, or by a "
                                      "direction (right, left, up, down), not {place}.", place=place[:30])) from None
            plan["move_to"] = cell_address(top, left)
    if shift != [0, 0]:
        if "move_to" in plan:
            raise OfficeError(N_("Move a chart to a place or shift it from where it is, not both."))
        plan["shift"] = tuple(shift)
    size = (_str(args, "size") or "").lower()
    if size:
        if size not in _CHART_SIZES:
            raise OfficeError(N_("A chart size is small, medium or large."))
        plan["size"] = _CHART_SIZES[size]
    if args.get("scale") is not None:
        try:
            scale = float(args["scale"])
        except (TypeError, ValueError):
            scale = 0.0
        if not 0.2 <= scale <= 5:
            raise OfficeError(N_("Scale a chart by a number from 0.2 to 5, such as 1.5 for half as big again."))
        plan["scale"] = scale
    for side, low, high in (("width", 120.0, 2000.0), ("height", 80.0, 1400.0)):
        if args.get(side) is not None:
            try:
                value = float(args[side])
            except (TypeError, ValueError):
                value = 0.0
            if not low <= value <= high:
                text = (N_("A chart's width is from {low} to {high} points.") if side == "width"
                        else N_("A chart's height is from {low} to {high} points."))
                raise OfficeError(fmt(text, low=int(low), high=int(high)))
            plan[side] = value
    if sum(k in plan for k in ("size", "scale")) + (("width" in plan or "height" in plan)) > 1:
        raise OfficeError(N_("Give a size or a scale for the chart, not both."))
    if args.get("color"):
        plan["colors"] = [color_code(args["color"], "the chart")]
    if args.get("colors"):
        raw = args["colors"]
        if isinstance(raw, str):
            raw = [part for part in re.split(r"[,;]", raw) if part.strip()]
        if not isinstance(raw, list) or not raw:
            raise OfficeError(N_("colors is a list of colors, one for each series or slice."))
        if "colors" in plan:
            raise OfficeError(N_("Give color or colors for the chart, not both."))
        plan["colors"] = [color_code(c, "the chart") for c in raw[:50]]
    if args.get("background"):
        plan["background"] = color_code(args["background"], "the background")
    if args.get("text_color"):
        plan["text_color"] = color_code(args["text_color"], "the text")
    legend = (_str(args, "legend") or "").lower()
    if legend:
        if legend not in _LEGEND_POSITIONS and legend not in ("none", "hide", "off"):
            raise OfficeError(N_("The legend goes right, left, top or bottom, or none to hide it."))
        plan["legend"] = "none" if legend in ("hide", "off") else legend
    if args.get("data_labels") is not None:
        plan["data_labels"] = bool(args["data_labels"])
    return plan


def _chart_objects(ws: Any) -> list[Any]:
    objs = ws.ChartObjects()
    return [objs.Item(i) for i in range(1, int(objs.Count) + 1)]


def _chart_title(chart: Any) -> str:
    try:
        return str(chart.ChartTitle.Text) if chart.HasTitle else ""
    except Exception:  # noqa: BLE001 - a chart without a title object
        return ""


def _chart_label(obj: Any) -> str:
    title = _chart_title(obj.Chart)
    return f"{obj.Name} ({title})" if title else str(obj.Name)


def _find_chart(app: Any, ws: Any, name: str | None) -> Any:
    """The chart object to change: the named one (name or title), else the selected one, else the newest."""
    items = _chart_objects(ws)
    if not items:
        raise OfficeError(fmt("There is no chart on {sheet}.", sheet=ws.Name))
    if name:
        for obj in items:
            if _same_name(str(obj.Name), name):
                return obj
        wanted = name.strip().casefold()
        for obj in items:
            if _chart_title(obj.Chart).strip().casefold() == wanted:
                return obj
        if wanted.isdigit() and 1 <= int(wanted) <= len(items):  # "chart": 1, the first chart on the sheet
            return items[int(wanted) - 1]
        raise OfficeError(fmt("No chart on {sheet} is called {name}. Charts there: {charts}.", sheet=ws.Name,
                              name=name[:40], charts=", ".join(_chart_label(o) for o in items)[:300]))
    if len(items) > 1:
        try:
            active = app.ActiveChart
        except Exception:  # noqa: BLE001 - no chart is selected
            active = None
        if active is not None:
            try:
                picked = str(active.Parent.Name)
            except Exception:  # noqa: BLE001
                picked = ""
            for obj in items:
                if str(obj.Name) == picked:
                    return obj
    return items[-1]


def _series(chart: Any) -> list[Any]:
    coll = chart.SeriesCollection()
    return [coll.Item(i) for i in range(1, int(coll.Count) + 1)]


def _fill_of(part: Any, line: bool) -> int:
    fmt_ = part.Format
    return int(fmt_.Line.ForeColor.RGB if line else fmt_.Fill.ForeColor.RGB)


def _paint(part: Any, bgr: int, line: bool) -> None:
    fmt_ = part.Format
    if line:
        fmt_.Line.Visible = True
        fmt_.Line.ForeColor.RGB = bgr
        try:  # the markers of a line chart follow the line
            part.MarkerBackgroundColor = bgr
            part.MarkerForegroundColor = bgr
        except Exception:  # noqa: BLE001 - no markers
            pass
    else:
        fmt_.Fill.Visible = True
        fmt_.Fill.Solid()
        fmt_.Fill.ForeColor.RGB = bgr


def _near(a: Any, b: float) -> bool:
    return abs(float(a) - float(b)) < 1.5


def _right_to_left(ws: Any) -> bool:
    try:
        return bool(ws.DisplayRightToLeft)
    except Exception:  # noqa: BLE001
        return False


def _chart_left(ws: Any, obj: Any, cell_left: float) -> float:
    """The chart's Left that lines its first column up with a cell whose Left is ``cell_left``. On a
    right-to-left sheet a cell's Left counts from column A (on the right) but a chart's Left counts from
    the far end of the sheet (on the left). That far out Excel keeps positions in steps of 1/16 point: rounded
    up, the chart's edge would lie in the next column, and Excel would name that one as the chart's cell."""
    if not _right_to_left(ws):
        return cell_left
    last = ws.Cells(1, MAX_COLS)
    return math.floor((float(last.Left) + float(last.Width) - cell_left - float(obj.Width)) * 16) / 16


def _apply_chart(ws: Any, obj: Any, plan: dict[str, Any],
                 placed: dict[str, str] | None = None) -> tuple[list[str], list[str]]:
    """Make each change, then read it back: what holds is done, what does not is failed. ``placed`` gets the
    labels of the move (``move``) and the resize (``size``), for a caller that compares before and after."""
    placed = {} if placed is None else placed
    chart = obj.Chart
    done: list[str] = []
    failed: list[str] = []

    def step(label: str, change: Callable[[], None], holds: Callable[[], bool]) -> None:
        try:
            change()
            ok = holds()
        except Exception as exc:  # noqa: BLE001 - Excel refused this one change
            log.info("chart change refused: %s (%s)", label, type(exc).__name__)
            ok = False
        (done if ok else failed).append(label)

    if "type" in plan:
        code = CHART_TYPES[plan["type"]]
        step(fmt("type {type}", type=plan["type"].replace("_", " ")),
             lambda: setattr(chart, "ChartType", code), lambda: int(chart.ChartType) == code)
    if "title" in plan:
        text = plan["title"]

        def set_title() -> None:
            chart.HasTitle = bool(text)
            if text:
                chart.ChartTitle.Text = text
        step(fmt("title {title}", title=text) if text else N_("title removed"), set_title,
             lambda: (_chart_title(chart) == text) if text else not chart.HasTitle)
    if "show_title" in plan and "title" not in plan:
        show = plan["show_title"]
        step(N_("title shown") if show else N_("title hidden"), lambda: setattr(chart, "HasTitle", show),
             lambda: bool(chart.HasTitle) == show)
    if "title_size" in plan or "title_size_change" in plan:
        if "title_size" in plan:
            points = plan["title_size"]
        else:  # "make the title bigger": from the size it has now
            chart.HasTitle = True
            points = min(72.0, max(6.0, float(chart.ChartTitle.Font.Size) + plan["title_size_change"]))

        def size_title() -> None:
            chart.HasTitle = True
            chart.ChartTitle.Font.Size = points
        step(fmt("title size {size} points", size=f"{points:g}"), size_title,
             lambda: abs(float(chart.ChartTitle.Font.Size) - points) < 0.3)
    if "title_bold" in plan:
        bold = plan["title_bold"]

        def bold_title() -> None:
            chart.HasTitle = True
            chart.ChartTitle.Font.Bold = bold
        step(N_("title bold") if bold else N_("title not bold"), bold_title,
             lambda: bool(chart.ChartTitle.Font.Bold) == bold)
    for key, code in _AXES:
        if key not in plan:
            continue
        text = plan[key]

        def axis_title(code: int = code, text: str = text) -> None:
            axis = chart.Axes(code)
            axis.HasTitle = bool(text)
            if text:
                axis.AxisTitle.Text = text

        def axis_holds(code: int = code, text: str = text) -> bool:
            axis = chart.Axes(code)
            return (bool(axis.HasTitle) and str(axis.AxisTitle.Text) == text) if text else not axis.HasTitle
        if key == "x_axis_title":
            label = fmt("category axis title {title}", title=text) if text else N_("category axis title removed")
        else:
            label = fmt("value axis title {title}", title=text) if text else N_("value axis title removed")
        step(label, axis_title, axis_holds)
    if "size" in plan or "scale" in plan or "width" in plan or "height" in plan:
        if "size" in plan:
            width, height = plan["size"]
        elif "scale" in plan:
            width, height = float(obj.Width) * plan["scale"], float(obj.Height) * plan["scale"]
        else:  # one side alone keeps the chart's proportions
            ratio = float(obj.Height) / max(float(obj.Width), 1.0)
            width = plan.get("width") or plan["height"] / ratio
            height = plan.get("height") or plan["width"] * ratio
        width, height = max(120.0, min(width, 2000.0)), max(80.0, min(height, 1400.0))

        def resize() -> None:
            obj.Width, obj.Height = width, height
        placed["size"] = fmt("size {width} x {height} points", width=round(width), height=round(height))
        step(placed["size"], resize, lambda: _near(obj.Width, width) and _near(obj.Height, height))
    if "shift" in plan:
        d_rows, d_cols = plan["shift"]  # as the user sees it: positive columns go right
        flip = -1 if _right_to_left(ws) else 1  # column A on the right: going right means fewer columns
        corner = obj.TopLeftCell
        start_row, start_col = int(corner.Row), int(corner.Column)
        row = max(1, min(start_row + d_rows, MAX_ROWS))
        col = max(1, min(start_col + d_cols * flip, MAX_COLS))
        edge = (row, col) != (start_row + d_rows, start_col + d_cols * flip)
        d_rows, d_cols = row - start_row, (col - start_col) * flip  # what is left after the sheet's edge
        target = ws.Range(cell_address(row, col))
        x = _chart_left(ws, obj, float(target.Left)) if plan["shift"][1] else float(obj.Left)
        y = float(target.Top) if plan["shift"][0] else float(obj.Top)
        parts = []
        if d_cols:
            parts.append(fmt_n("{n} column right", "{n} columns right", d_cols) if d_cols > 0
                         else fmt_n("{n} column left", "{n} columns left", -d_cols))
        if d_rows:
            parts.append(fmt_n("{n} row down", "{n} rows down", d_rows) if d_rows > 0
                         else fmt_n("{n} row up", "{n} rows up", -d_rows))
        if edge:
            parts.append(N_("to the sheet's edge"))

        def shift_chart() -> None:
            obj.Left, obj.Top = x, y
        if not d_rows and not d_cols:
            failed.append(N_("a move: it is already at the sheet's edge"))
        else:
            placed["move"] = fmt("moved {how}", how=", ".join(str(part) for part in parts))
            step(placed["move"], shift_chart, lambda: _near(obj.Left, x) and _near(obj.Top, y))
    if "move_to" in plan:
        where = plan["move_to"]
        if where in ("right", "below"):
            top, left, nrows, ncols = _data_region(ws, None)
            if where == "right":
                x = float(ws.Range(cell_address(top, min(left + ncols, MAX_COLS))).Left) + 15
                y = float(ws.Range(cell_address(top, left)).Top)
                label = N_("moved right of the data")
            else:
                x = float(ws.Range(cell_address(top, left)).Left)
                y = float(ws.Range(cell_address(min(top + nrows, MAX_ROWS), left)).Top) + 15
                label = N_("moved below the data")
        else:
            cell = ws.Range(where)
            x, y = float(cell.Left), float(cell.Top)
            label = fmt("moved to {cell}", cell=where)
        x = _chart_left(ws, obj, x)

        def move() -> None:
            obj.Left, obj.Top = x, y
        placed["move"] = label
        step(label, move, lambda: _near(obj.Left, x) and _near(obj.Top, y))
    if "colors" in plan:
        colors = plan["colors"]
        kind = int(chart.ChartType)
        line = kind in _LINE_CHARTS
        series = _series(chart)
        by_point = bool(series) and (kind in _ROUND_CHARTS or (len(series) == 1 and len(colors) > 1))
        if not series:
            failed.append(N_("colors (the chart has no data)"))
        elif by_point and int(series[0].Points().Count) > MAX_CHART_POINTS:  # one COM call per point: capped
            failed.append(fmt("colors (the chart has {n} points; Voxling colors at most {limit} one by one)",
                              n=int(series[0].Points().Count), limit=MAX_CHART_POINTS))
        elif by_point:
            points = series[0].Points()
            count = int(points.Count)
            parts = [points.Item(i) for i in range(1, count + 1)]
            wanted = [colors[i % len(colors)] for i in range(count)]

            def paint_points() -> None:
                for part, bgr in zip(parts, wanted):
                    _paint(part, bgr, line)
            step(fmt("colors {colors}", colors=", ".join(dict.fromkeys(_hex(c) for c in wanted))), paint_points,
                 lambda: all(_fill_of(p, line) == c for p, c in zip(parts, wanted)))
        else:
            wanted = [colors[i % len(colors)] for i in range(len(series))]

            def paint_series() -> None:
                for part, bgr in zip(series, wanted):
                    _paint(part, bgr, line)
            step(fmt("colors {colors}", colors=", ".join(dict.fromkeys(_hex(c) for c in wanted))), paint_series,
                 lambda: all(_fill_of(p, line) == c for p, c in zip(series, wanted)))
    if "background" in plan:
        bgr = plan["background"]

        def set_background() -> None:
            area = chart.ChartArea.Format.Fill
            area.Visible = True
            area.Solid()
            area.ForeColor.RGB = bgr
            try:  # the plot area lets the background show through
                chart.PlotArea.Format.Fill.Visible = False
            except Exception:  # noqa: BLE001
                pass
        step(fmt("background {color}", color=_hex(bgr)), set_background,
             lambda: int(chart.ChartArea.Format.Fill.ForeColor.RGB) == bgr)
    if "text_color" in plan:
        bgr = plan["text_color"]
        step(fmt("text {color}", color=_hex(bgr)), lambda: setattr(chart.ChartArea.Font, "Color", bgr),
             lambda: int(chart.ChartArea.Font.Color) == bgr)
    if "legend" in plan:
        where = plan["legend"]
        if where == "none":
            step(N_("legend hidden"), lambda: setattr(chart, "HasLegend", False), lambda: not chart.HasLegend)
        else:
            code = _LEGEND_POSITIONS[where]

            def place_legend() -> None:
                chart.HasLegend = True
                chart.Legend.Position = code
            label = {"right": N_("legend on the right"), "left": N_("legend on the left"),
                     "top": N_("legend at the top"), "bottom": N_("legend at the bottom")}[where]
            step(label, place_legend,
                 lambda: bool(chart.HasLegend) and int(chart.Legend.Position) == code)
    if "data_labels" in plan:
        show = plan["data_labels"]
        series = _series(chart)

        def labels() -> None:
            for part in series:
                part.HasDataLabels = show
        step(N_("data labels shown") if show else N_("data labels hidden"), labels,
             lambda: bool(series) and all(bool(p.HasDataLabels) == show for p in series))
    if "data_label_position" in plan:
        asked = plan["data_label_position"]
        try:
            where = label_fit(asked, int(chart.ChartType))
        except Exception:  # noqa: BLE001 - the type unread: as asked
            where = asked
        code = _DATA_LABEL_POSITIONS[where]
        series = _series(chart)

        def place_labels() -> None:
            for part in series:
                part.HasDataLabels = True
                part.DataLabels().Position = code
        label = fmt("data labels {position}", position=where.replace("_", " "))
        if where != asked:  # "outside end" on a line chart: above, its nearest place
            label = fmt("data labels {position} (this chart type has no {asked}; {position} is nearest)",
                        position=where.replace("_", " "), asked=asked.replace("_", " "))
        step(label, place_labels,
             lambda: bool(series) and all(int(p.DataLabels().Position) == code for p in series))
    if "title_position" in plan:  # last: the title's size, the chart's size and the legend all move it
        where = plan["title_position"]
        step(_TITLE_LABELS[where], lambda: _place_title(chart, where), lambda: _title_at(chart, where))
    return done, failed


_TITLE_LABELS = {"center": N_("title centred at the top"), "top": N_("title centred at the top"),
                 "above": N_("title centred at the top"), "overlay": N_("title centred over the top of the plot"),
                 "middle": N_("title in the middle of the plot"), "left": N_("title at the top left"),
                 "right": N_("title at the top right")}
_TITLE_WHERE = {  # where the title is, read from Excel, as the result says it
    "top center": N_("The title is now centred at the top of the chart."),
    "top left": N_("The title is now at the top left of the chart."),
    "top right": N_("The title is now at the top right of the chart."),
    "middle center": N_("The title is now in the middle of the chart."),
    "middle left": N_("The title is now at the middle left of the chart."),
    "middle right": N_("The title is now at the middle right of the chart."),
    "bottom center": N_("The title is now centred at the bottom of the chart."),
    "bottom left": N_("The title is now at the bottom left of the chart."),
    "bottom right": N_("The title is now at the bottom right of the chart."),
}


def _title_box(chart: Any) -> tuple[float, float, float, float, float, float]:
    """The title's left, top, width and height, and the chart area's width and height, in points."""
    title, area = chart.ChartTitle, chart.ChartArea
    return (float(title.Left), float(title.Top), float(title.Width), float(title.Height), float(area.Width),
            float(area.Height))


def _title_layout(chart: Any, overlay: bool) -> None:
    """Excel's own title place, centred at the top: above the plot, or over it (``overlay``)."""
    try:
        chart.SetElement(1 if overlay else 2)  # msoElementChartTitleCenteredOverlay / AboveChart
    except Exception:  # noqa: BLE001 - Excel 2007 and older builds: the same by hand
        chart.HasTitle = True
        chart.ChartTitle.Position = -4105  # xlChartElementPositionAutomatic
        chart.ChartTitle.IncludeInLayout = not overlay


def _place_title(chart: Any, where: str) -> None:
    _title_layout(chart, where in ("overlay", "middle"))
    title = chart.ChartTitle
    _left, _top, width, height, area_w, _area_h = _title_box(chart)
    if where == "left":
        title.Left = _TITLE_MARGIN
    elif where == "right":
        title.Left = max(_TITLE_MARGIN, area_w - width - _TITLE_MARGIN)
    elif where == "middle":
        plot = chart.PlotArea
        title.Left = float(plot.InsideLeft) + (float(plot.InsideWidth) - width) / 2
        title.Top = float(plot.InsideTop) + (float(plot.InsideHeight) - height) / 2


def _title_at(chart: Any, where: str) -> bool:
    """Whether the title now is where it was put, read back from Excel."""
    if not chart.HasTitle:
        return False
    left, top, width, height, area_w, area_h = _title_box(chart)
    middle_x, middle_y = left + width / 2, top + height / 2
    overlay = not bool(chart.ChartTitle.IncludeInLayout)
    if where == "left":
        return _near(left, _TITLE_MARGIN) and middle_y < area_h / 4
    if where == "right":
        return abs(left + width + _TITLE_MARGIN - area_w) < 1.5 and middle_y < area_h / 4
    if where == "middle":
        plot = chart.PlotArea
        return (overlay and abs(middle_x - (float(plot.InsideLeft) + float(plot.InsideWidth) / 2)) < 2.5
                and abs(middle_y - (float(plot.InsideTop) + float(plot.InsideHeight) / 2)) < 2.5)
    # Excel centres its own title to within a point or two of the chart's middle
    return overlay == (where == "overlay") and abs(middle_x - area_w / 2) < 2.5 and middle_y < area_h / 4


def _title_where(chart: Any) -> str:
    """Where the chart's title is, as "top center", "middle left" and so on; "" with no title."""
    try:
        if not chart.HasTitle:
            return ""
        left, top, width, height, area_w, area_h = _title_box(chart)
    except Exception:  # noqa: BLE001 - no title object, or an Excel without its size (2010)
        return ""
    middle_x, middle_y = left + width / 2, top + height / 2
    near = max(2.5, area_w * 0.06)  # over the middle of the plot, beside an axis title, is still the middle
    across = "center" if abs(middle_x - area_w / 2) < near else ("left" if middle_x < area_w / 2 else "right")
    down = "top" if middle_y < area_h / 4 else ("bottom" if middle_y > area_h * 3 / 4 else "middle")
    return f"{down} {across}"


def _chart_box(obj: Any) -> tuple[float, float, float, float]:
    """Where a chart object is and how big, in points: left, top, width, height."""
    return (round(float(obj.Left), 1), round(float(obj.Top), 1), round(float(obj.Width), 1),
            round(float(obj.Height), 1))


def _chart_state(obj: Any) -> dict[str, Any]:
    chart = obj.Chart
    out: dict[str, Any] = {"chart": str(obj.Name), "title": _chart_title(chart),
                           "left": round(float(obj.Left)), "top": round(float(obj.Top)),
                           "width": round(float(obj.Width)), "height": round(float(obj.Height))}
    for key, corner in (("top_left_cell", "TopLeftCell"), ("bottom_right_cell", "BottomRightCell")):
        try:
            address = getattr(obj, corner).Address
            out[key] = str(address(False, False) if callable(address) else address).replace("$", "")
        except Exception:  # noqa: BLE001
            pass
    if out.get("top_left_cell") and out.get("bottom_right_cell"):
        out["cells"] = f"{out['top_left_cell']}:{out['bottom_right_cell']}"
    where = _title_where(chart)
    if where:
        out["title_at"] = where
    return out


def _title_said(plan: dict[str, Any], data: dict[str, Any]) -> str:
    """Where the title is now, read from Excel, when the call placed or styled it; else ""."""
    if not any(k in plan for k in ("title_position", "title_size", "title_size_change", "title_bold")):
        return ""
    where = data.get("title_at")
    if where in _TITLE_WHERE:
        return _TITLE_WHERE[where]
    return N_("The chart has no title now.") if not data.get("title") else ""


async def chart_at_point(sx: int, sy: int, timeout: float = 1.5) -> dict[str, Any] | None:
    """The chart in the user's open Excel under a screen point (screen px), or None.

    Read-only: Excel's own hit test (``Window.RangeFromPoint``). None when no Excel is open, the point
    is on a cell, or Excel does not answer in time - the caller then goes on as if there were no chart.
    """
    def work(com: ComLayer) -> dict[str, Any] | None:
        app = com.active(EXCEL)  # only an Excel the user has open; never start one for this
        if app is None:
            return None
        win = app.ActiveWindow
        if win is None:
            return None
        hit = win.RangeFromPoint(int(sx), int(sy))
        if hit is None:
            return None
        try:
            name = str(hit.Name)
        except Exception:  # noqa: BLE001 - a cell (a Range has no plain name)
            return None
        ws = app.ActiveSheet
        objs = ws.ChartObjects()
        for i in range(1, int(objs.Count) + 1):
            obj = objs.Item(i)
            if str(obj.Name) == name:
                return {"sheet": str(ws.Name), **_chart_state(obj)}
        return None

    try:
        return await _job("Excel", work, timeout)
    except Exception:  # noqa: BLE001 - busy, closed or slow: no answer, no chart
        return None


async def _excel_chart_update(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    plan = _chart_plan(args, creating=False)
    if not plan:
        raise OfficeError(N_("Nothing changed: the call said nothing to change. To move the chart, give shift_columns "
                             "(3 moves it right, -3 left) or shift_rows (5 moves it down, -5 up), or move_to a cell; "
                             "or give its size, colors, background, text color, type, title, legend or data labels; "
                             "to move its title, give title_position (center, middle, left, right)."))
    wb_name, sheet_name, name = _str(args, "workbook"), _str(args, "sheet"), _str(args, "chart")

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, EXCEL, start=False)
        wb, _ = _workbook(app, wb_name, create=False)
        ws, _ = _sheet(com, wb, sheet_name, create=False)
        obj = _find_chart(app, ws, name)
        before = _peek(lambda: _chart_box(obj))
        placed: dict[str, str] = {}
        done, failed = _apply_chart(ws, obj, plan, placed)
        after = _peek(lambda: _chart_box(obj))
        if before is not None and after is not None:
            # Each step reads itself back against where it meant to put the chart. That target can be where
            # the chart already is (hidden columns, a cell it is on), so a move or a resize is also compared
            # with before: a chart that did not move was not moved, whatever the step read back.
            moved = abs(after[0] - before[0]) >= 0.5 or abs(after[1] - before[1]) >= 0.5
            sized = abs(after[2] - before[2]) >= 0.5 or abs(after[3] - before[3]) >= 0.5
            for key, changed, why in (("move", moved, "the chart did not move"),
                                      ("size", sized, "the chart's size did not change")):
                label = placed.get(key)
                if label is not None and label in done and not changed:
                    done.remove(label)
                    failed.append(fmt("{change} (read back, {why})", change=label, why=why))
        state = _chart_state(obj)

        def read() -> tuple[bool | None, str]:
            seen = f"{state['chart']} at {state.get('cells') or 'its place'}"
            if after is not None:
                seen += f": left {after[0]:g}, top {after[1]:g}, {after[2]:g} x {after[3]:g} points"
                if before is not None and before != after:
                    seen += f" (before: left {before[0]:g}, top {before[1]:g}, {before[2]:g} x {before[3]:g})"
                elif before is not None:
                    seen += " (not moved or resized)"
            if state.get("title"):
                seen += f"; title {_excerpt(state['title'])!r}"
            if not done:  # every step read itself back, and none holds
                return False, seen
            if (before is None or after is None) and any(placed.get(k) in done for k in ("move", "size")):
                return None, seen  # a move or resize not compared with before: no evidence either way
            if failed:  # part of it holds: what does not, the summary says
                return None, seen + "; not taken: " + ", ".join(str(f) for f in failed)
            return True, seen

        contents = chart_contents(obj.Chart)
        verdict = _look("office.excel_chart_update", read)
        if contents and verdict[1]:
            verdict = (verdict[0], verdict[1] + "; series " + ", ".join(c["name"] or "?" for c in contents))
        return {"workbook": wb.Name, "sheet": ws.Name, **state, "changed": done, "not_changed": failed,
                "series": [c["name"] for c in contents], "contents": contents, _READ_BACK: verdict}

    data = await _job("Excel", work)
    back = _read_back(data)
    label = data["chart"] + (f" ({data['title']})" if data["title"] else "")
    if data["series"]:  # what the chart holds, read from Excel: "Chart 2 (Assets; series Debt, Assets)"
        label = data["chart"] + f" ({data['title'] + '; ' if data['title'] else ''}series " + \
            ", ".join(n or "?" for n in data["series"]) + ")"
    if not data["changed"]:
        return SkillResult(False, fmt("Nothing on {chart} changed: Excel did not take {failed}. Tell the user it "
                                      "is not done; don't say it is.", chart=label,
                                      failed=", ".join(data["not_changed"])), data, **back)
    summary = fmt("Changed {chart} on {sheet}: {changes}.", chart=label, sheet=data["sheet"],
                  changes="; ".join(str(c) for c in data["changed"]))
    if data.get("cells"):
        summary += " " + fmt("It now covers {cells}.", cells=data["cells"])
    if _title_said(plan, data):
        summary += " " + _title_said(plan, data)
    if data["not_changed"]:
        summary += " " + fmt("Excel did not take: {failed}. Tell the user those parts are not done.",
                             failed=", ".join(str(c) for c in data["not_changed"]))
    return SkillResult(True, summary, data, **back)


# ----------------------------------------------------------------- several charts: side by side, never overlapping

ARRANGE_GAP = 15.0  # points between arranged charts (about one row)
_ARRANGE_LAYOUTS = {"row": "row", "rows": "row", "sidebyside": "row", "nexttoeachother": "row", "beside": "row",
                    "besideeachother": "row", "horizontal": "row", "across": "row", "inarow": "row",
                    "column": "column", "columns": "column", "stack": "column", "stacked": "column",
                    "vertical": "column", "undereachother": "column", "oneundertheother": "column",
                    "oneunderanother": "column", "belowoneanother": "column", "inacolumn": "column"}
_ARRANGE_FILLER = {"the", "a", "an", "to", "of", "it", "them", "chart", "charts", "move", "put", "place", "all",
                   "both", "data", "table", "tables", "values", "numbers", "cells", "side", "my", "and", "please"}
_ARRANGE_RIGHT = {"right", "beside", "next", "besides", "nextto"}
_ARRANGE_BELOW = {"below", "under", "underneath", "beneath", "down", "bottom"}
_ARRANGE_HOW = {("right", "column"): N_("one under another, right of the data"),
                ("right", "row"): N_("side by side, right of the data"),
                ("below", "row"): N_("side by side, below the data"),
                ("below", "column"): N_("one under another, below the data")}


def arrange_layout(raw: Any) -> str:
    """row (side by side) or column (one under another), from words such as "next to each other" or "stacked",
    the user's own words included ("put them side by side"); "" if none."""
    key = "".join(re.findall(r"[a-z]+", str(raw or "").lower()))
    if not key and not str(raw or "").strip():
        return ""
    if key in _ARRANGE_LAYOUTS:
        return _ARRANGE_LAYOUTS[key]
    found = layout_in(str(raw))
    if not found:
        raise OfficeError(N_("Charts go in a row (side by side) or a column (one under another)."))
    return found


def arrange_place(raw: Any) -> tuple[str, Any]:
    """Where arranged charts start: ("right" | "below", None), ("cell", "H2") or ("shift", (rows, columns)).
    "To the right" with no amount is right of the data, "below the table" below it; "right 3" or "up" move
    the group from where it is now, as a single chart's move does."""
    text = " ".join(str(raw or "").split())
    if not text:
        return "right", None
    if _CELL_TEXT.fullmatch(text) and _is_range(text):
        top, left, _rows, _cols = parse_range(text)
        return "cell", cell_address(top, left)
    words = [w for w in re.findall(r"\d+|[a-z]+", text.lower()) if w not in _ARRANGE_FILLER]
    if not any(w[0].isdigit() for w in words):
        if words and set(words) <= _ARRANGE_RIGHT:
            return "right", None
        if words and set(words) <= _ARRANGE_BELOW:
            return "below", None
    plan = _chart_plan({"move_to": text}, creating=False)
    if plan.get("move_to") in ("right", "below"):
        return plan["move_to"], None
    if "move_to" in plan:
        return "cell", plan["move_to"]
    return "shift", plan["shift"]


def _overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    """Two boxes (left, top, width, height) share some area; touching edges are not an overlap."""
    return (a[0] < b[0] + b[2] - 0.5 and b[0] < a[0] + a[2] - 0.5
            and a[1] < b[1] + b[3] - 0.5 and b[1] < a[1] + a[3] - 0.5)


def _used_cells(ws: Any) -> tuple[int, int, int, int] | None:
    """The sheet's used range (top, left, rows, columns), or None on an empty sheet."""
    top, left, nrows, ncols = _bounds(ws.UsedRange)
    if nrows == 1 and ncols == 1 and ws.Range(cell_address(top, left)).Value2 is None:
        return None
    return top, left, nrows, ncols


def _cells_box(ws: Any, top: int, left: int, nrows: int, ncols: int) -> tuple[float, float, float, float]:
    """Where cells are, in a chart's points (left, top, width, height): on a right-to-left sheet a chart's Left
    counts from the far end of the sheet (see _chart_left)."""
    x0 = float(ws.Range(cell_address(top, left)).Left)
    y0 = float(ws.Range(cell_address(top, left)).Top)
    x1 = float(ws.Range(cell_address(top, min(left + ncols, MAX_COLS))).Left)
    y1 = float(ws.Range(cell_address(min(top + nrows, MAX_ROWS), left)).Top)
    if _right_to_left(ws):
        last = ws.Cells(1, MAX_COLS)
        end = float(last.Left) + float(last.Width)
        x0, x1 = end - x1, end - x0
    return x0, y0, max(0.0, x1 - x0), max(0.0, y1 - y0)


def _chart_cells(obj: Any) -> str:
    try:
        corners = []
        for corner in ("TopLeftCell", "BottomRightCell"):
            address = getattr(obj, corner).Address
            corners.append(str(address(False, False) if callable(address) else address).replace("$", ""))
        return ":".join(corners)
    except Exception:  # noqa: BLE001 - where it is in points is what counts
        return ""


def _clear_of_charts(ws: Any, obj: Any, gap: float = ARRANGE_GAP) -> str:
    """A new chart put where another chart already is goes under it, so no chart hides another (two charts of
    the same data were both put right of it, one on top of the other). The chart it went under, or ""."""
    others = [o for o in _chart_objects(ws) if str(o.Name) != str(obj.Name)]
    under = ""
    for _ in range(len(others) + 1):
        box = _chart_box(obj)
        hit = [o for o in others if _overlap(box, _chart_box(o))]
        if not hit:
            return under
        lowest = max(hit, key=lambda o: float(o.Top) + float(o.Height))
        obj.Top = float(lowest.Top) + float(lowest.Height) + gap
        under = str(lowest.Name)
    return under


ARRANGE_LEVEL = 2.0  # points: tops in a row (or left edges in a column) this close are level


def _layout_problems(boxes: list[tuple[float, float, float, float]], layout: str, gap: float) -> list[str]:
    """What the read-back boxes (left, top, width, height) show against the layout asked for: a row has every top
    level and each chart right of the one before, a gap apart; a column has every left edge lined up and each chart
    under the one before. Excel's own numbers, never the ones just set."""
    if len(boxes) < 2:
        return []
    along, across = (0, 1) if layout == "row" else (1, 0)  # a row runs along the lefts, a column along the tops
    level = [b[across] for b in boxes]
    problems: list[str] = []
    if max(level) - min(level) > ARRANGE_LEVEL:
        problems.append(fmt("the charts are not side by side: their tops are {tops} points", tops=", ".join(
            f"{t:g}" for t in level)) if layout == "row" else
            fmt("the charts are not one under another: their left edges are {lefts} points",
                lefts=", ".join(f"{x:g}" for x in level)))
        return problems
    ordered = sorted(boxes, key=lambda b: b[along])
    size = 2 if layout == "row" else 3  # width for a row, height for a column
    for a, b in zip(ordered, ordered[1:]):
        if b[along] - (a[along] + a[size]) < min(gap, ARRANGE_GAP) - ARRANGE_LEVEL:
            problems.append(N_("the charts are not a gap apart in a row") if layout == "row" else
                            N_("the charts are not a gap apart in a column"))
            break
    return problems


def _arrange_plan(args: dict[str, Any]) -> dict[str, Any]:
    """The arrangement asked for, checked before Excel is touched."""
    place = arrange_place(args.get("place"))
    layout = arrange_layout(args.get("layout")) or ("row" if place[0] == "below" else "column")
    gap = ARRANGE_GAP
    if args.get("gap") is not None:
        try:
            gap = float(args["gap"])
        except (TypeError, ValueError):
            gap = -1.0
        if not 0 <= gap <= 300:
            raise OfficeError(N_("The gap between charts is from 0 to 300 points (15 is about one row)."))
    sizes = _chart_plan({k: args[k] for k in ("size", "width", "height") if args.get(k) is not None},
                        creating=False)
    names = args.get("charts")
    if isinstance(names, str):
        names = [n for n in re.split(r"[,;]", names) if n.strip()]
    if names is not None and not isinstance(names, list):
        raise OfficeError(N_("charts is a list of chart names or titles, such as [\"Chart 1\", \"Chart 2\"]."))
    names = [str(n).strip() for n in names or [] if str(n).strip()][:50]
    return {"place": place, "layout": layout, "gap": gap, "size": sizes, "charts": names}


async def charts_on_sheet(workbook: str, sheet: str) -> set[str] | None:
    """The names of the charts on a sheet now (the runner checks the charts a request made are still there);
    None when that can't be told (Excel closed, the workbook or sheet gone)."""
    def work(com: ComLayer) -> set[str]:
        app, _ = _get_app(com, EXCEL, start=False)
        wb, _ = _workbook(app, workbook, create=False)
        ws, _ = _sheet(com, wb, sheet, create=False)
        return {str(o.Name) for o in _chart_objects(ws)}

    try:
        return await _job("Excel", work)
    except Exception:  # noqa: BLE001 - can't tell
        return None


def chart_kind(code: Any) -> str:
    """Excel's chart type number as the kind a person names: a stacked or 3-D bar chart is a bar chart; "" for others."""
    try:
        code = int(code)
    except (TypeError, ValueError):
        return ""
    return next((k for k, codes in _KIND_CODES.items() if code in codes), "")


_KIND_CODES = {  # XlChartType
    "column": (51, 52, 53, 54, 55, 56, -4100), "bar": (57, 58, 59, 60, 61, 62), "line": (4, 63, 64, 65, 66, 67, -4101),
    "pie": (5, 68, 69, 70, 71, -4102), "doughnut": (-4120, 80), "area": (1, 76, 77, 78, 79, -4098),
    "scatter": (-4169, 72, 73, 74, 75),
}


async def charts_there(workbook: str = "", sheet: str = "") -> list[dict[str, Any]] | None:
    """Every chart in an open workbook (or on one of its sheets), read now: what it is called, its kind, its title and
    the names of its series. For the look at the end of a job (``end_state``): it changes nothing, starts nothing and
    never brings Excel to the front. None when that can't be told (Excel closed, the workbook or sheet gone)."""
    def work(com: ComLayer) -> list[dict[str, Any]]:
        app, _ = _get_app(com, EXCEL, start=False)
        wb, _ = _workbook(app, workbook or None, create=False)
        sheets = [_sheet(com, wb, sheet, create=False)[0]] if sheet else \
            [wb.Worksheets.Item(i) for i in range(1, min(int(wb.Worksheets.Count), 30) + 1)]
        return [{"workbook": str(wb.Name), "sheet": str(ws.Name), "chart": str(o.Name), "title": _chart_title(o.Chart),
                 "type": chart_kind(o.Chart.ChartType), "series": [s["name"] for s in chart_contents(o.Chart)]}
                for ws in sheets for o in _chart_objects(ws)[:50]]

    try:
        return await _job("Excel", work)
    except Exception:  # noqa: BLE001 - can't tell
        return None


def _describe_arrange(a: dict[str, Any]) -> str:
    """The receipt's line: the layout the skill will use (below the data with none given is a row)."""
    try:
        plan = _arrange_plan(a)
        layout, place = plan["layout"], plan["place"][0]
    except OfficeError:
        layout, place = str(a.get("layout") or ""), str(a.get("place") or "")
    how = {"row": "side by side", "column": "one under another"}.get(layout, layout or "one under another")
    where = {"right": "right of the data", "below": "below the data"}.get(place, str(a.get("place") or place))
    return f"Arrange {', '.join(map(str, a.get('charts') or [])) or 'the charts'} on {_where(a)} ({how}, {where})."


async def _excel_charts_arrange(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    plan = _arrange_plan(args)
    wb_name, sheet_name = _str(args, "workbook"), _str(args, "sheet")
    kind, where = plan["place"]
    layout, gap = plan["layout"], plan["gap"]

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, EXCEL, start=False)
        wb, _ = _workbook(app, wb_name, create=False)
        ws, _ = _sheet(com, wb, sheet_name, create=False)
        every = _chart_objects(ws)
        if not every:
            raise OfficeError(fmt("There is no chart on {sheet}.", sheet=ws.Name))
        objs: list[Any] = []
        for name in plan["charts"]:
            obj = _find_chart(app, ws, name)
            if all(str(o.Name) != str(obj.Name) for o in objs):
                objs.append(obj)
        objs = objs or every
        before = {str(o.Name): _chart_box(o) for o in objs}
        size = plan["size"]
        first = objs[0]
        if "size" in size:
            width, height = size["size"]
        else:  # one size for all: the first chart's, or what was asked for one side (proportions kept)
            ratio = float(first.Height) / max(float(first.Width), 1.0)
            width = size.get("width") or (size["height"] / ratio if "height" in size else float(first.Width))
            height = size.get("height") or (size["width"] * ratio if "width" in size else float(first.Height))
        data = _used_cells(ws)
        if kind in ("right", "below") and data is not None:
            top, left, nrows, ncols = data
            if kind == "right":
                x = float(ws.Range(cell_address(top, min(left + ncols, MAX_COLS))).Left) + gap
                y = float(ws.Range(cell_address(top, left)).Top)
            else:
                x = float(ws.Range(cell_address(top, left)).Left)
                y = float(ws.Range(cell_address(min(top + nrows, MAX_ROWS), left)).Top) + gap
            start = ""
        elif kind == "shift":
            d_rows, d_cols = where
            flip = -1 if _right_to_left(ws) else 1
            # the group's corner nearest A1 (on a right-to-left sheet too: column A is where its charts start)
            row = min(int(o.TopLeftCell.Row) for o in objs)
            col = min(int(o.TopLeftCell.Column) for o in objs)
            row, col = max(1, min(row + d_rows, MAX_ROWS)), max(1, min(col + d_cols * flip, MAX_COLS))
            start = cell_address(row, col)
            x, y = float(ws.Range(start).Left), float(ws.Range(start).Top)
        else:  # a cell, or right of / below an empty sheet's A1
            start = where if kind == "cell" else "A1"
            x, y = float(ws.Range(start).Left), float(ws.Range(start).Top)
        targets: dict[str, tuple[float, float]] = {}
        for i, obj in enumerate(objs):
            try:  # the size first: on a right-to-left sheet the chart's Left depends on its width
                obj.Width, obj.Height = width, height
            except Exception as exc:  # noqa: BLE001 - the read-back below says so
                log.info("chart arrange: resize refused (%s)", type(exc).__name__)
            cx = x + i * (width + gap) if layout == "row" else x
            cy = y if layout == "row" else y + i * (height + gap)
            tx = _chart_left(ws, obj, cx)
            targets[str(obj.Name)] = (tx, cy)
            try:
                obj.Left, obj.Top = tx, cy
            except Exception as exc:  # noqa: BLE001
                log.info("chart arrange: move refused (%s)", type(exc).__name__)

        def read() -> tuple[bool | None, str]:
            # Every chart's box read again from Excel, never the numbers just set.
            boxes = {str(o.Name): _chart_box(o) for o in every}
            mine = [str(o.Name) for o in objs]
            problems: list[str] = []
            for name in mine:
                tx, ty = targets[name]
                bx = boxes[name]
                if not (_near(bx[0], tx) and _near(bx[1], ty) and _near(bx[2], width) and _near(bx[3], height)):
                    problems.append(fmt("{chart} is not where it was put", chart=name))
            names = list(boxes)
            for i, a in enumerate(names):
                for b in names[i + 1:]:
                    if (a in mine or b in mine) and _overlap(boxes[a], boxes[b]):
                        problems.append(fmt("{a} and {b} overlap", a=a, b=b))
            if data is not None:
                cells = _cells_box(ws, *data)
                for name in mine:
                    if _overlap(boxes[name], cells):
                        problems.append(fmt("{chart} covers the data", chart=name))
            problems.extend(_layout_problems([boxes[n] for n in mine], layout, gap))
            seen = "; ".join(f"{n} left {boxes[n][0]:g}, top {boxes[n][1]:g}, {boxes[n][2]:g} x {boxes[n][3]:g}"
                             for n in mine)
            seen += "; " + (", ".join(problems) if problems else
                            f"{'side by side, tops level' if layout == 'row' else 'one under another, lined up'}; "
                            "no chart overlaps another or the data")
            result["problems"] = problems
            result["charts"] = [{"chart": n, "title": _chart_title(o.Chart), "left": boxes[n][0],
                                 "top": boxes[n][1], "width": boxes[n][2], "height": boxes[n][3],
                                 "cells": _chart_cells(o), "series": [c["name"] for c in chart_contents(o.Chart)]}
                                for n, o in zip(mine, objs)]
            return not problems, seen

        result: dict[str, Any] = {"workbook": wb.Name, "sheet": ws.Name, "layout": layout, "place": kind,
                                  "start": start, "gap": gap, "before": before, "charts": [], "problems": []}
        if data is not None:
            result["data"] = range_address(*data)
        result[_READ_BACK] = _look("office.excel_charts_arrange", read)
        if result[_READ_BACK] == (None, ""):
            result["problems"] = [N_("the charts' places could not be read back")]
        return result

    data = await _job("Excel", work)
    back = _read_back(data)
    if kind in ("right", "below") and data.get("data"):
        how = marked(_ARRANGE_HOW[(kind, layout)])
    elif layout == "row":
        how = fmt("side by side from {cell}", cell=data["start"] or "A1")
    else:
        how = fmt("one under another from {cell}", cell=data["start"] or "A1")
    where_now = ", ".join(f"{c['chart']} at {c['cells']}" if c.get("cells") else c["chart"] for c in data["charts"])
    if data["problems"]:
        return SkillResult(False, fmt("Tried to arrange the charts on {sheet} {how}, but the read-back from Excel "
                                      "shows: {problems}. Tell the user it is not done; don't say it is.",
                                      sheet=data["sheet"], how=how, problems=", ".join(data["problems"])),
                           data, **back)
    summary = fmt_n("Arranged {n} chart on {sheet} {how}: {where}.", "Arranged {n} charts on {sheet} {how}, {gap} "
                    "points apart: {where}.", len(data["charts"]), sheet=data["sheet"], how=how,
                    gap=f"{gap:g}", where=where_now)
    if len(data["charts"]) >= 2:
        summary += " " + (N_("Read back from Excel: side by side, their tops level, and no chart overlaps another "
                             "or the data.") if layout == "row" else
                          N_("Read back from Excel: one under another, their left edges lined up, and no chart "
                             "overlaps another or the data."))
    else:
        summary += " " + N_("Read back from Excel: no chart overlaps another or the data.")
    return SkillResult(True, summary, data, **back)


_EXCEL_SAVE_TYPES = ("xlsx", "csv", "pdf")


async def _excel_save(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    raw = _str(args, "path")
    target = _save_target(raw, args.get("format"), ctx, _EXCEL_SAVE_TYPES) if raw else None
    if target:
        _ready_to_write(target[0])
    wb_name, sheet_name = _str(args, "workbook"), _str(args, "sheet")

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, EXCEL, start=False)
        wb, _ = _workbook(app, wb_name, create=False)
        since = time.time()
        if target is None:
            if not wb.Path:
                raise OfficeError(fmt("{name} has never been saved. Give a path to save it to.", name=wb.Name))
            wb.Save()
            return {"workbook": wb.Name, "path": str(wb.FullName), "format": "same",
                    _READ_BACK: _look("office.excel_save", lambda: _saved_in_place(wb, "Excel"))}
        path, kind = target
        alerts = app.DisplayAlerts
        app.DisplayAlerts = False  # the yes for replacing a file was asked before this ran
        try:
            if kind == "xlsx":
                wb.SaveAs(str(path), _XL_OPENXML)
            elif kind == "pdf":
                if sheet_name:
                    ws, _ = _sheet(com, wb, sheet_name, create=False)
                    ws.ExportAsFixedFormat(_XL_PDF, str(path))
                else:
                    wb.ExportAsFixedFormat(_XL_PDF, str(path))
            else:  # csv: one sheet, written from a copy so the workbook stays as it is
                ws, _ = _sheet(com, wb, sheet_name, create=False)
                updating = app.ScreenUpdating
                app.ScreenUpdating = False
                try:
                    ws.Copy()
                    copy = app.ActiveWorkbook
                    try:
                        try:
                            copy.SaveAs(str(path), _XL_CSV_UTF8)
                        except Exception:  # noqa: BLE001 - Excel before 2016 has no UTF-8 CSV
                            copy.SaveAs(str(path), _XL_CSV)
                    finally:
                        copy.Close(False)
                    wb.Activate()
                finally:
                    app.ScreenUpdating = updating
        finally:
            app.DisplayAlerts = alerts
        # A copy (CSV, PDF) leaves the workbook as it was; Save As makes the workbook that file.
        return {"workbook": wb.Name, "path": str(path), "format": kind,
                _READ_BACK: _look("office.excel_save", lambda: _saved_as(wb, path, since, kind == "xlsx"))}

    data = await _job("Excel", work, FILE_TIMEOUT_S)
    back = _read_back(data)
    if data["format"] == "same":
        return SkillResult(True, f"Saved {data['workbook']}.", data, **back)
    return SkillResult(True, f"Saved {data['workbook']} as {data['format'].upper()} to {data['path']}.", data,
                       **back)


def _saved_in_place(doc: Any, label: str) -> tuple[bool | None, str]:
    """Read a save back: the app has no unsaved changes, and the file is on disk."""
    full = str(doc.FullName)
    saved = bool(doc.Saved)
    if _is_url(full):  # a OneDrive or SharePoint file: the app's own word is all there is to read
        on_disk, seen = True, f"{doc.Name} is saved to the cloud"
    else:
        on_disk, seen = _file_written(Path(full), 0.0)
        seen = seen.replace(", written just now", "")
    seen += "; " + (f"{label} reports no unsaved changes" if saved else f"{label} still reports unsaved changes")
    return saved and on_disk, seen


def _saved_as(doc: Any, path: Path, since: float, becomes: bool) -> tuple[bool | None, str]:
    """Read a save to a file back: the file was written now, and (``becomes``) the document is that file."""
    verified, seen = _file_written(path, since)
    if becomes:
        full = str(doc.FullName)
        # In a OneDrive folder the document's name becomes a web address: then its file name is what matches.
        same = str(doc.Name).casefold() == path.name.casefold() if _is_url(full) else _same_file(full, path)
        seen += f"; the open document is now {doc.Name}"
        verified = verified and same
    return verified, seen


def _is_url(name: str) -> bool:
    return name.lower().startswith(("http://", "https://"))


async def _excel_list(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    def work(com: ComLayer) -> dict[str, Any]:
        app = _open_app(com, EXCEL)
        if app is None:
            return {"running": False, "workbooks": []}
        active = app.ActiveWorkbook
        active_name = active.Name if active is not None else None
        books = []
        for wb in app.Workbooks:
            name = wb.Name
            if name.upper().startswith("PERSONAL."):
                continue  # the hidden macro workbook
            try:
                active_sheet = wb.ActiveSheet.Name
            except Exception:  # noqa: BLE001
                active_sheet = None
            books.append({"name": name, "path": str(wb.FullName) if wb.Path else "",
                          "sheets": [s.Name for s in wb.Worksheets][:50], "active_sheet": active_sheet,
                          "saved": bool(wb.Saved), "active": name == active_name})
            if len(books) >= 30:
                break
        return {"running": True, "workbooks": books}

    data = await _job("Excel", work)
    if not data["running"]:
        return SkillResult(True, "Excel is not open.", data)
    n = len(data["workbooks"])
    return SkillResult(True, f"Excel has {n} workbook{'s' if n != 1 else ''} open.", data)


def _fill_risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    r = _formula_risk(args.get("values"))
    if r:
        return r
    if args.get("replace"):
        return Risk("confirm", N_("This writes over cells that already have data; Excel cannot undo it."), "files",
                    permission="overwrite")
    return SAFE


def _where(args: dict[str, Any]) -> str:
    parts = []
    if args.get("sheet"):
        parts.append(f"sheet {args['sheet']}")
    if args.get("new_workbook"):
        parts.append("a new workbook")
    elif args.get("workbook"):
        parts.append(str(args["workbook"]))
    else:
        parts.append("the active workbook")
    return " of ".join(parts)


def _describe_data(args: dict[str, Any]) -> str:
    """"10 rows of dummy customers", "3 rows x 4 columns", or "" when there is no data."""
    gen = args.get("generate")
    if gen is not None and gen is not False or args.get("columns") and args.get("values") is None:
        try:
            kind, rows, _seed, columns = resolve_generate({} if gen is None else gen, args.get("columns"))
        except OfficeError:
            return "dummy data"
        return f"{rows} rows of dummy {kind} ({', '.join(columns)})"
    values = args.get("values")
    if not values:
        return ""
    width = max((len(r) for r in values if isinstance(r, list)), default=0)
    return f"{len(values)} rows x {width} columns"


def _describe_fill(args: dict[str, Any]) -> str:
    what = _describe_data(args) or "cells"
    return f"Fill {what} from {args.get('start') or 'A1'} on {_where(args)} in Excel."


def _describe_new(args: dict[str, Any]) -> str:
    sheet = f" with sheet {args['sheet']}" if args.get("sheet") else ""
    what = _describe_data(args)
    return f"Create a new Excel workbook{sheet}" + (f" filled with {what}." if what else ".")


_DATA_PROPS: dict[str, Any] = {
    "values": {"type": "array", "items": {"type": "array", "items": {"type": ["string", "number", "boolean", "null"]}},
               "description": "A list of rows, each row a list of cells, first row first (usually the header): "
                              "[[\"Name\", \"Age\"], [\"Ana\", 31]]. Never a flat list or objects. Text starting "
                              "with = is a formula."},
    "generate": {"type": ["object", "boolean", "string"],
                 "description": "Dummy data instead of values: {\"kind\", \"rows\" (default 10), \"seed\"}. "
                                + "; ".join(f"{k}: {v}" for k, v in GENERATE_KINDS.items()) + ".",
                 "properties": {
                     "kind": {"type": "string", "enum": list(GENERATE_KINDS)},
                     "rows": {"type": "integer", "minimum": 1, "maximum": MAX_GENERATE_ROWS,
                              "description": "Data rows; a header row is added."},
                     "seed": {"type": "integer", "description": "Change it for different data."},
                     "columns": {"type": "array", "items": {"type": "string"}}}},
    "columns": {"type": "array", "items": {"type": "string"},
                "description": "For dummy data: the columns to include, in order, e.g. [\"name\", \"email\", \"city\", "
                               "\"age\"]. The kind is guessed from them when it is not given."},
    "start": {"type": "string", "description": "Top-left cell. Default A1."},
    "header": {"type": "boolean", "description": "Make the first row bold. Default: true for dummy data."},
    "autofit": {"type": "boolean", "description": "Fit column widths. Default true."},
}

_add("office.excel_new",
     "Create a NEW Excel workbook, visible and in front, optionally filled in the same call (values, or dummy data "
     "with generate and columns). values is a list of rows, each row a list of cells, header first: "
     "[[\"Name\", \"Age\"], [\"Ana\", 31]] (one row is [[\"Name\", \"Age\"]]). It does not save: to save, call "
     "office.excel_save with a path afterwards. Use this for \"a new sheet with ...\"; to fill a workbook that is "
     "already open, use office.excel_fill.",
     {"type": "object", "properties": {**_DATA_PROPS,
                                       "sheet": {"type": "string", "description": "Name for the first sheet."}}},
     _excel_new, _describe_new, _fill_risk)

_add("office.excel_open",
     "Open a workbook file in Excel (macros stay off; a downloaded file opens in Protected View).",
     {"type": "object", "properties": {"path": {"type": "string", "description": "The file, e.g. Documents\\Budget.xlsx."}},
      "required": ["path"]},
     _excel_open, lambda a: f"Open {a.get('path')} in Excel.", _sources_risk, _prepare_sources)

_add("office.excel_fill",
     "Fill cells of the workbook that is ALREADY OPEN in Excel (the active one, or a named one), in one go: rows "
     "of values or dummy data (generate, columns). For a new workbook use office.excel_new instead. Refuses to "
     "write over cells that have data unless replace is true.",
     {"type": "object", "properties": {
         **_DATA_PROPS,
         "workbook": _WB_PARAM,
         "sheet": {"type": "string", "description": "Sheet name; created if it does not exist. Default: active sheet."},
         "new_workbook": {"type": "boolean", "description": "Same as office.excel_new: put the data in a new workbook."},
         "replace": {"type": "boolean", "description": "Allow writing over cells that have data."}}},
     _excel_fill, _describe_fill, _fill_risk)

_add("office.excel_read",
     f"Read cell values from Excel so you can answer questions about a sheet (at most {READ_MAX_ROWS} rows x "
     f"{READ_MAX_COLS} columns; default: the used range of the active sheet).",
     {"type": "object", "properties": {"range": {"type": "string", "description": "e.g. A1:D20."},
                                       "workbook": _WB_PARAM, "sheet": _SHEET_PARAM}},
     _excel_read, lambda a: f"Read {a.get('range') or 'the used cells'} from {_where(a)}.")

_add("office.excel_formula_column",
     "Add a column with a header and one formula filled down every data row (write the formula for the first data "
     "row, e.g. =B2*C2). Default column: the first empty one right of the data.",
     {"type": "object", "properties": {
         "header": {"type": "string"}, "formula": {"type": "string", "description": "Starts with =."},
         "column": {"type": "string", "description": "Column letter."},
         "header_row": {"type": "integer", "description": "Default: the first used row."},
         "last_row": {"type": "integer", "description": "Default: the last used row."},
         "replace": {"type": "boolean", "description": "Allow writing over a column that has data."},
         "workbook": _WB_PARAM, "sheet": _SHEET_PARAM},
      "required": ["header", "formula"]},
     _excel_formula_column,
     lambda a: f"Add the column {a.get('header')} with the formula {a.get('formula')} on {_where(a)}.",
     _formula_column_risk)

_add("office.excel_table",
     "Format a range as an Excel table (filter buttons, banded rows). Default: the used range.",
     {"type": "object", "properties": {
         "range": {"type": "string"}, "style": {"type": "string", "description": "e.g. TableStyleMedium2."},
         "name": {"type": "string"}, "has_header": {"type": "boolean", "description": "Default true."},
         "workbook": _WB_PARAM, "sheet": _SHEET_PARAM}},
     _excel_table, lambda a: f"Format {a.get('range') or 'the data'} on {_where(a)} as a table.")

_SORT_COLUMN = {"type": ["string", "integer"],
                "description": "Header text, column letter (C), or the place in the data: 2 for \"the second column\"."}
_SORT_ORDER = {"type": "string", "enum": ["ascending", "descending"],
               "description": "Default ascending: A to Z, smallest or oldest first."}

_add("office.excel_sort",
     "Sort rows by one to three columns (header, letter or place: 2 = the second column), keeping the header on "
     "top and any totals under the data. Default: the selected table or the sheet's data block.",
     {"type": "object", "properties": {
         "column": _SORT_COLUMN, "order": _SORT_ORDER,
         "then_by": {"type": "array", "maxItems": _SORT_MAX_KEYS - 1, "description": "More keys, for ties.",
                     "items": {"type": "object", "properties": {"column": _SORT_COLUMN, "order": _SORT_ORDER},
                               "required": ["column"]}},
         "range": {"type": "string", "description": "Only when the user names the cells (header row included)."},
         "has_header": {"type": "boolean", "description": "Default true."},
         "workbook": _WB_PARAM, "sheet": _SHEET_PARAM},
      "required": ["column"]},
     _excel_sort, lambda a: f"Sort {a.get('range') or 'the data'} on {_where(a)} by {a.get('column')} "
                            f"({a.get('order') or 'ascending'})"
                            + "".join(f", then {k.get('column')} ({k.get('order') or 'ascending'})"
                                      for k in a.get("then_by") or [] if isinstance(k, dict)) + ".")

_add("office.excel_total_row",
     "Add a total row under the data or the selected table: a label (Total) and the sum (or average, count, min, "
     "max) of each column of numbers, read back. A new chart leaves it out.",
     {"type": "object", "properties": {
         "function": {"type": "string", "enum": list(TOTAL_FUNCTIONS), "description": "Default sum."},
         "columns": {"type": "array", "maxItems": _MAX_TOTAL_COLUMNS, "items": _SORT_COLUMN,
                     "description": "Default: every column of numbers (not dates, years or IDs)."},
         "label": {"type": "string", "description": "Default \"Total\"; in the user's language."},
         "range": {"type": "string", "description": "Only when the user names the cells (header row included)."},
         "workbook": _WB_PARAM, "sheet": _SHEET_PARAM}},
     _excel_total_row, lambda a: f"Add a total row ({a.get('function') or 'sum'}) under {a.get('range') or 'the data'} "
                                 f"on {_where(a)}.")

_CHART_STYLE_PROPS: dict[str, Any] = {
    "move_to": {"type": "string", "description": "Where the chart's top-left corner goes: a cell such as H2, "
                                                 "\"right of data\" or \"below data\". For \"move it right / left / "
                                                 "up / down\" give the direction (right, left, up, down): it moves "
                                                 "from where it is now. Never guess a cell for a move in a direction."},
    "shift_columns": {"type": "integer", "description": "Move it this many columns from where it is now: "
                                                        "positive right, negative left."},
    "shift_rows": {"type": "integer", "description": "Move it this many rows from where it is now: positive down, "
                                                     "negative up."},
    "size": {"type": "string", "enum": list(_CHART_SIZES)},
    "scale": {"type": "number", "description": "Resize by a factor: 1.5 is half as big again, 0.5 is half."},
    "width": {"type": "number", "description": "Width in points (480 is medium); alone, the height follows."},
    "height": {"type": "number", "description": "Height in points (288 is medium); alone, the width follows."},
    "color": {"type": "string", "description": "One color for every series (bars, line), as #F57C00 or a basic "
                                               "name such as orange."},
    "colors": {"type": "array", "items": {"type": "string"},
               "description": "One color per series in order; for a pie or doughnut, or a chart with one series, "
                              "one per slice or bar (repeated as needed)."},
    "background": {"type": "string", "description": "The chart's background color."},
    "text_color": {"type": "string", "description": "Color of all the chart's text: title, axes, legend."},
    "legend": {"type": "string", "enum": [*_LEGEND_POSITIONS, "none"]},
    "data_labels": {"type": "boolean", "description": "Show the values on the bars, points or slices."},
    "data_label_position": {"type": "string", "enum": list(_DATA_LABEL_POSITIONS),
                            "description": "Where the values sit (shows them): on bars center, inside_end, "
                                           "inside_base or outside_end; on lines above, below, left, right or "
                                           "center; on a pie best_fit."},
    "title_position": {"type": "string", "enum": list(TITLE_POSITIONS),
                       "description": "Where the chart's title goes. \"Move the title to the center\" is center "
                                      "(centred at the top, Excel's usual place); middle is over the middle of "
                                      "the plot; left or right is the top left or right corner; overlay is "
                                      "centred over the top of the plot. Shows the title if it was hidden."},
    "title_size": {"type": "number", "description": "The title's font size in points (6 to 72; 14 is usual)."},
    "title_size_change": {"type": "number", "description": "Points to add to the title's size now: 4 for "
                                                           "\"make the title bigger\", -4 for smaller."},
    "title_bold": {"type": "boolean", "description": "Make the title bold (true) or not (false)."},
    "x_axis_title": {"type": "string", "description": "Title of the category axis (under a column chart's bars); "
                                                      "empty removes it."},
    "y_axis_title": {"type": "string", "description": "Title of the value axis (beside a column chart's "
                                                      "numbers); empty removes it."},
}

def _describe_chart(a: dict[str, Any]) -> str:
    """The receipt's line for office.excel_chart."""
    kind = a.get("type") or "column"
    try:
        names = _series_names(a.get("series"))
    except OfficeError:
        names = []
    if names and _flag(a.get("separate")):
        return f"Add a {kind} chart for each of {', '.join(names)} on {_where(a)}."
    if names:
        return f"Add a {kind} chart of {', '.join(names)} on {_where(a)}."
    each = " (one chart per series)" if _flag(a.get("separate")) else ""
    return f"Add a {kind} chart of {a.get('range') or 'the data'}{each} on {_where(a)}."


_add("office.excel_chart",
     "Add charts of named series or a range next to the data, styled in the same call if asked (colors, background, "
     "text color, legend, data labels, place, size, the title's place and size, axis titles). series: the columns' "
     "headers (\"Debts\"); separate true makes one chart per series, side by side, each titled with its series "
     "(\"a chart for debts and one for assets\", \"separately\", \"each its own chart\"). The result reads back "
     "each chart's series. Default range: the sheet's table or used range. To change a chart that is already there, "
     "use office.excel_chart_update.",
     {"type": "object", "properties": {
         "series": {"type": "array", "items": {"type": "string"},
                    "description": "Headers of the columns to chart, e.g. [\"Debts\"]; no cells needed."},
         "separate": {"type": "boolean", "description": "One chart per series instead of one chart of all."},
         "type": {"type": "string", "enum": list(CHART_TYPES)},
         "category": {"type": "string", "description": "Header of the labels column (months, names). Default: "
                                                       "the data's first column when it holds labels."},
         "range": {"type": "string", "description": "Cells such as A1:C61, or A1:A61,C1:C61."},
         "title": {"type": "string", "description": "Default: the series' names."},
         **_CHART_STYLE_PROPS, "workbook": _WB_PARAM, "sheet": _SHEET_PARAM}},
     _excel_chart, lambda a: _describe_chart(a))

_add("office.excel_chart_update",
     "Change a chart that is ALREADY in Excel, all in one call. To move it right, left, up or down, give "
     "shift_columns and/or shift_rows: it moves from where it is now (you do not know its cells, so never guess "
     "one). move_to puts it at a named cell or right of / below the data. It can also resize it, recolor its "
     "bars, lines or slices, set its background and text colors, change its type, title, legend or data labels, "
     "and move or style the parts inside it: the title's place (title_position: \"move the title to the center\" "
     "is center), size and bold, the axis titles and where the data labels sit. Each change is read back from Excel, so the result says exactly what changed. "
     "Default chart: the selected one, else the newest on the sheet. Colors are names or #RRGGBB: color for one "
     "color, colors for a list. There is no theme: for a dark look give background and text_color. Use this for "
     "any change to an existing chart or to anything inside it (title, axis titles, labels); never drag it with "
     "the mouse or click through the ribbon.",
     {"type": "object", "properties": {
         "chart": {"type": "string", "description": "The chart's name (e.g. Chart 1) or its title. Default: the "
                                                    "selected chart, else the newest."},
         "type": {"type": "string", "enum": list(CHART_TYPES)},
         "title": {"type": "string", "description": "New title text; empty removes it. To move the title, "
                                                    "use title_position."},
         "show_title": {"type": "boolean"},
         **_CHART_STYLE_PROPS, "workbook": _WB_PARAM, "sheet": _SHEET_PARAM}},
     _excel_chart_update,
     lambda a: "Change " + (a.get("chart") or "the chart") + f" on {_where(a)}: "
               + (", ".join(k.replace("_", " ") for k in _CHART_STYLE_KEYS if a.get(k) not in (None, "", []))
                  or "nothing") + ".")

_add("office.excel_charts_arrange",
     "Lay charts in a row or column. Arrange charts ALREADY on a sheet; layout row: side by side, next to "
     "each other, in a row; column: one under another, stacked, above each other; always give layout, or the "
     "user's own words for it. None overlaps "
     "another or the data; right of or below the data, a gap apart, one size; read back, layout included. Use it "
     "for \"separate them\", \"put them side by side\", \"move the charts below the table\". Default: every chart on "
     "the sheet, right of the data.",
     {"type": "object", "properties": {
         "layout": {"type": "string",
                    "description": "row: side by side (\"next to each other\", \"in a row\"); column: one under "
                                   "another (\"stacked\", \"above each other\"). Or the user's own words for it."},
         "charts": {"type": "array", "items": {"type": "string"},
                    "description": "Chart names or titles, in order. Default: every chart on the sheet."},
         "place": {"type": "string", "description": "\"right\" (right of the data, the default), \"below\" (below "
                                                    "the data), a cell such as H2, or a move from where they are "
                                                    "now (\"right 3\", \"up\")."},
         "gap": {"type": "number", "description": "Points between charts (default 15, about one row)."},
         "size": {"type": "string", "enum": list(_CHART_SIZES)},
         "width": {"type": "number", "description": "Width of every chart in points. Default: the first chart's."},
         "height": {"type": "number", "description": "Height of every chart in points."},
         "workbook": _WB_PARAM, "sheet": _SHEET_PARAM}},
     _excel_charts_arrange, _describe_arrange)

_add("office.excel_save",
     "Save a workbook: no path saves it in place; a path saves as xlsx, csv (one sheet) or pdf.",
     {"type": "object", "properties": {
         "path": {"type": "string", "description": "e.g. Documents\\Report.xlsx."},
         "format": {"type": "string", "enum": list(_EXCEL_SAVE_TYPES)},
         "workbook": _WB_PARAM, "sheet": {"type": "string", "description": "For csv or pdf: the sheet to save."}}},
     _excel_save,
     lambda a: f"Save {a.get('workbook') or 'the active workbook'}" + (f" to {a['path']}." if a.get("path") else "."),
     _save_risk("Excel", _EXCEL_SAVE_TYPES))

_add("office.excel_list",
     "List the workbooks open in Excel and their sheets.",
     {"type": "object", "properties": {}},
     _excel_list, lambda a: "List the open Excel workbooks.")


# =========================================================================== Word


def _paragraphs(args: dict[str, Any]) -> list[tuple[int | str | None, str]]:
    """``[(style, text)]`` from ``paragraphs`` ([{style, text}]) or ``text`` (one paragraph per line)."""
    out: list[tuple[int | str | None, str]] = []
    if args.get("title"):
        out.extend((_WORD_STYLES["title"], line) for line in _lines(args.get("title")) if line.strip())
    items = args.get("paragraphs")
    if items:
        if not isinstance(items, list):
            raise OfficeError(N_("paragraphs is a list of {style, text}."))
        for item in items:
            if isinstance(item, str):
                item = {"text": item}
            if not isinstance(item, dict):
                raise OfficeError(N_("paragraphs is a list of {style, text}."))
            style = _word_style(item.get("style"))
            for line in _lines(item.get("text")):
                out.append((style, line))
    if args.get("text"):
        out.extend((None, line) for line in _lines(args.get("text")))
    if not out:
        raise OfficeError(N_("Give the text to write."))
    if sum(len(t) + 1 for _, t in out) > MAX_DOC_CHARS:
        raise OfficeError(fmt("At most {n} characters can be written at once.", n=f"{MAX_DOC_CHARS:,}"))
    return out


def _lines(text: Any) -> list[str]:
    text = "" if text is None else str(text)
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _word_style(name: Any) -> int | str | None:
    if not name:
        return None
    key = " ".join(str(name).strip().casefold().replace("_", " ").split())
    return _WORD_STYLES.get(key, str(name).strip())


def _word_write(doc: Any, paras: list[tuple[int | str | None, str]]) -> tuple[int, int]:
    """Write paragraphs at the end of a document in one text call, then set styles. Returns the count and the
    number of the first paragraph written."""
    text = "\r".join(t for _, t in paras)
    content = doc.Content
    if int(content.End) <= 1:  # an empty document
        content.Text = text
        first = 1
    else:
        first = int(doc.Paragraphs.Count) + 1
        content.InsertAfter("\r" + text)
    start = int(doc.Paragraphs.Item(first).Range.Start)
    doc.Range(start, int(doc.Content.End)).Style = -1  # Normal; new text does not inherit a heading
    for i, (style, _) in enumerate(paras):
        if style is not None and style != -1:
            try:
                doc.Paragraphs.Item(first + i).Style = style
            except Exception:  # noqa: BLE001 - an unknown style name: leave the paragraph Normal
                log.debug("a Word style was not found")
    rtl = _rtl_paragraphs([t for _, t in paras])
    if any(rtl):  # after the styles: Arabic or Hebrew paragraphs read right to left, the others left to right
        most = sum(rtl) * 2 >= len(rtl)
        doc.Range(start, int(doc.Content.End)).ParagraphFormat.ReadingOrder = \
            _WD_READING_RTL if most else _WD_READING_LTR
        for i, r in enumerate(rtl):
            if r != most:
                doc.Paragraphs.Item(first + i).ReadingOrder = _WD_READING_RTL if r else _WD_READING_LTR
    return len(paras), first


# Letters of the scripts written right to left: Hebrew, Arabic, Syriac, Thaana, N'Ko and their presentation forms.
_RTL_LETTER = re.compile(r"[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc]")
_LETTER = re.compile(r"[^\W\d_]")
_RTL_CHECKED = 200  # paragraphs whose direction a read-back looks at


def _rtl_paragraphs(texts: list[str]) -> list[bool]:
    """Which paragraphs read right to left: those with more Arabic or Hebrew letters than other letters. A line
    without letters (a number, a date) goes the way of the whole text."""
    counts = []
    for t in texts:
        rtl = len(_RTL_LETTER.findall(t))
        counts.append((rtl, len(_LETTER.findall(t)) - rtl))
    whole = sum(r for r, _ in counts) > sum(o for _, o in counts)
    return [r > o if (r or o) else whole for r, o in counts]


def _word_written(doc: Any, paras: list[tuple[int | str | None, str]], first: int) -> tuple[bool | None, str]:
    """Read a write back: the document has the paragraphs, its last one reads as written, and Arabic or Hebrew
    paragraphs read right to left."""
    count = int(doc.Paragraphs.Count)
    wanted = first - 1 + len(paras)
    last = str(doc.Paragraphs.Last.Range.Text)
    clean = lambda t: " ".join(t.replace("\r", " ").replace("\x07", " ").replace("\x0b", " ").split())  # noqa: E731
    verified = count >= wanted and clean(last) == clean(paras[-1][1])
    seen = f"{doc.Name} has {count} paragraph{'s' if count != 1 else ''}; the last reads {_excerpt(last)!r}"
    rtl = _rtl_paragraphs([t for _, t in paras])
    if any(rtl) and verified:
        wrong = [first + i for i, r in enumerate(rtl[:_RTL_CHECKED])
                 if (int(doc.Paragraphs.Item(first + i).ReadingOrder) == _WD_READING_RTL) != r]
        if wrong:
            verified = False
            seen += f"; paragraph {wrong[0]} does not read in the direction of its language"
        else:
            n = sum(rtl)
            seen += f"; {n} paragraph{'s' if n != 1 else ''} read{'s' if n == 1 else ''} right to left"
    return verified, seen


def _document(app: Any, name: str | None) -> Any:
    docs = app.Documents
    if name:
        for doc in docs:
            if _same_doc(doc.Name, name):
                return doc
        raise _nothing_open(fmt("No open document is called {name}.", name=name), WORD)
    if not docs.Count:
        raise _nothing_open(N_("No document is open in Word."), WORD)
    return app.ActiveDocument


def _show_word(com: ComLayer, app: Any, doc: Any) -> None:
    if com.private:
        return
    try:
        app.Visible = True
        doc.Activate()
        window = app.ActiveWindow
        try:
            hwnd = int(window.Hwnd)
        except Exception:  # noqa: BLE001 - Word before 2013
            hwnd = 0
        # A minimised window comes back in ``front``, at the size it had. "Normal" (0) made a maximised one small.
        if not hwnd and window.WindowState == 2:
            window.WindowState = 0
        app.Activate()
        com.front(hwnd)
    except Exception as exc:  # noqa: BLE001
        log.debug("could not show the document: %s", type(exc).__name__)


async def _word_new(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    paras = _paragraphs(args)
    raw = _str(args, "path")
    # Where a new document is saved: the same place every save goes (``_save_target``: a bare name lands in
    # Documents), so a later choice of folder changes it for all of them at once.
    target = _save_target(raw, None, ctx, _WORD_SAVE_TYPES) if raw else None
    if target:
        _ready_to_write(target[0])

    into = _str(args, "document")
    if args.get("file_only") is True and target and target[1] == "docx" and not into:
        written = await _word_file(paras, target[0], str(args.get("title") or ""))
        if written is not None:
            return written
        # Voxling may not write there itself (Windows' controlled folder access lets Word write on the Desktop
        # and no program it does not know): Word makes this one, as it made every document before.

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, WORD, start=not into)
        if into:
            # The document this conversation already made (``SkillRunner.same_document``): its text is replaced,
            # so asking again ("more detailed", "in Arabic") changes it instead of opening a second one.
            doc = _document(app, into)
            doc.Content.Text = ""
        else:
            doc = app.Documents.Add()
        n, first = _word_write(doc, paras)
        out: dict[str, Any] = {"document": doc.Name, "paragraphs": n}
        if into:
            out["replaced"] = True
        since = time.time()
        if target:
            _word_save_as(app, doc, *target)
            out.update(document=doc.Name, path=str(target[0]), format=target[1])
        _show_word(com, app, doc)

        def read() -> tuple[bool | None, str]:
            verified, seen = _word_written(doc, paras, first)
            if target:
                saved, where = _saved_as(doc, target[0], since, target[1] == "docx")
                verified, seen = verified and saved, f"{seen}; {where}"
            return verified, seen

        out[_READ_BACK] = _look("office.word_new", read)
        return out

    data = await _job("Word", work, FILE_TIMEOUT_S if target else CALL_TIMEOUT_S)
    back = _read_back(data)
    said = f"Created {data['document']} in Word with {data['paragraphs']} paragraphs"
    if data.get("replaced"):
        said = (f"Replaced the text of {data['document']}, the Word document made earlier in this conversation, with "
                f"{data['paragraphs']} paragraphs (no second document was made)")
    if data.get("format") == "pdf":
        said += f", and saved a PDF of it to {data['path']}"
    elif data.get("path"):
        said += f", saved to {data['path']}"
    return SkillResult(True, said + ".", data, **back)


FILE_WRITE_TIMEOUT_S = 20.0  # one document written as its file (a slow or sleeping disk)


async def _word_file(paras: list[tuple[int | str | None, str]], path: Path, title: str) -> SkillResult | None:
    """The document written as its ``.docx`` file, without Word (``docx_write``), and read back from the file:
    every paragraph is there as written, the Arabic or Hebrew ones right to left. Used for several documents made
    in one go (``office.word_many``): Word took about 2.4 s for each on 24 Dec 2026, this takes hundredths.

    None when the file cannot be written here (the folder refuses this program, or something holds the file): the
    caller makes the document through Word. Undo moves the file to the Recycle Bin while it is unchanged."""
    import threading

    from . import docx_write
    from .undo import stamp, step

    texts = [docx_write.clean(t) for _style, t in paras]
    rtl = _rtl_paragraphs(texts)
    since = time.time()
    give_up = threading.Event()
    made: list[list[int]] = []

    def work() -> tuple[bool | None, str]:
        docx_write.write(path, paras, rtl, title, give_up=give_up)
        try:
            made.append(stamp(path))
        except OSError:
            pass

        def read() -> tuple[bool | None, str]:
            back = docx_write.read_paragraphs(path)
            tidy = lambda t: " ".join(t.split())  # noqa: E731
            same = len(back) == len(paras) and all(tidy(b[1]) == tidy(t) for b, t in zip(back, texts))
            seen = (f"{path.name} has {len(back)} paragraph{'s' if len(back) != 1 else ''}; the last reads "
                    f"{_excerpt(back[-1][1] if back else '')!r}")
            if same and any(rtl):
                wrong = [i + 1 for i, (b, r) in enumerate(zip(back, rtl)) if b[2] != r]
                if wrong:
                    same = False
                    seen += f"; paragraph {wrong[0]} does not read in the direction of its language"
                else:
                    n = sum(rtl)
                    seen += f"; {n} paragraph{'s' if n != 1 else ''} read{'s' if n == 1 else ''} right to left"
            written, where = _file_written(path, since)
            return same and written, f"{seen}; {where}"

        return _look("office.word_new", read)

    try:
        verified, seen = await asyncio.wait_for(asyncio.to_thread(work), FILE_WRITE_TIMEOUT_S)
    except asyncio.TimeoutError:
        give_up.set()  # the thread may still be at it: from now on it leaves no file
        raise OfficeError(fmt("Saving {file} took too long.", file=path.name)) from None
    except OSError as exc:
        log.info("office.word_new: the file could not be written as a file (%s); Word makes it", type(exc).__name__)
        return None
    data = {"document": path.name, "paragraphs": len(paras), "path": str(path), "format": "docx", "file_only": True}
    undo = [step("undo.recycle_created", paths=[str(path)], stamps=[made[0]])] if made else None
    return SkillResult(True, f"Created {path.name} with {len(paras)} paragraphs, saved to {path} (written as a "
                             "file: it is not open in Word).", data, verified=verified, seen=seen, undo=undo)


_WORD_OPEN_TYPES = ("docx", "doc", "docm", "rtf", "txt", "odt", "dotx")


async def _word_open(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    path = await asyncio.to_thread(_source_file, args.get("path", ""), ctx, _WORD_OPEN_TYPES, "Word")
    untrusted = await asyncio.to_thread(_from_internet, path)

    def opened(doc: Any, where: str) -> tuple[bool | None, str]:
        """The document Word has open is this file."""
        same = _same_file(str(doc.FullName), path)
        return same, (f"{doc.Name} is open in Word{where}" if same else f"Word's open document is not {path.name}")

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, WORD, start=True)
        for doc in app.Documents:
            if _same_file(doc.FullName, path):
                _show_word(com, app, doc)
                return {"document": doc.Name, "already_open": True,
                        _READ_BACK: _look("office.word_open", lambda: opened(doc, ""))}
        if untrusted:
            window = _open_protected(com, app, path, "Word")
            return {"document": window.Document.Name, "already_open": False, "protected_view": True,
                    _READ_BACK: _look("office.word_open", lambda: opened(window.Document, " in Protected View"))}
        previous = app.AutomationSecurity
        app.AutomationSecurity = _MSO_FORCE_DISABLE
        try:
            doc = app.Documents.Open(str(path), False, False, False)  # no conversion prompt, not read-only, not in recent
        finally:
            app.AutomationSecurity = previous
        _show_word(com, app, doc)

        def read() -> tuple[bool | None, str]:
            listed = any(_same_file(str(d.FullName), path) for d in app.Documents)
            return opened(doc, "") if listed else (False, f"{path.name} is not among Word's open documents")

        return {"document": doc.Name, "already_open": False, _READ_BACK: _look("office.word_open", read)}

    data = await _job("Word", work, FILE_TIMEOUT_S)
    back = _read_back(data)
    verb = "was already open" if data["already_open"] else "is open"
    return SkillResult(True, f"{data['document']} {verb} in Word." + _PROTECTED_NOTE * bool(data.get("protected_view")),
                       data, **back)


async def _word_append(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    paras = _paragraphs(args)
    name = _str(args, "document")

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, WORD, start=False)
        doc = _document(app, name)
        n, first = _word_write(doc, paras)
        return {"document": doc.Name, "paragraphs": n,
                _READ_BACK: _look("office.word_append", lambda: _word_written(doc, paras, first))}

    data = await _job("Word", work)
    back = _read_back(data)
    return SkillResult(True, f"Added {data['paragraphs']} paragraphs to the end of {data['document']}.", data,
                       **back)


# office.word_replace only swaps words a document already has. A model that reaches for it to write a summary
# into Word gets this, and the right skill, back.
_WRITE_HINT = N_("office.word_replace only changes words already in an open document. To write new text, use "
                 "office.word_new for a new document or office.word_append for the end of an open one.")


def _count_matches(text: str, find: str, match_case: bool, whole_word: bool) -> int:
    pattern = re.escape(find)
    if whole_word:
        pattern = rf"(?<!\w){pattern}(?!\w)"
    return len(re.findall(pattern, text, 0 if match_case else re.IGNORECASE))


async def _word_replace(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    find = args.get("find") or ""
    replacement = args.get("replace")
    replacement = "" if replacement is None else str(replacement)
    if not find or "\n" in find or "\r" in find or "\n" in replacement:
        raise OfficeError(join(N_("Give the text to find on one line."), _WRITE_HINT))
    if len(find) > 255 or len(replacement) > 255:
        raise OfficeError(join(N_("Word finds and replaces at most 255 characters at a time."), _WRITE_HINT))
    match_case = bool(args.get("match_case", False))
    whole_word = bool(args.get("whole_word", False))
    name = _str(args, "document")

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, WORD, start=False)
        doc = _document(app, name)
        count = _count_matches(str(doc.Content.Text or ""), find, match_case, whole_word)
        if count:
            finder = doc.Content.Find
            finder.ClearFormatting()
            finder.Replacement.ClearFormatting()
            # FindText, MatchCase, MatchWholeWord, MatchWildcards, MatchSoundsLike, MatchAllWordForms, Forward,
            # Wrap (stop), Format, ReplaceWith, Replace (all). "^" is Word's escape character.
            finder.Execute(find.replace("^", "^^"), match_case, whole_word, False, False, False, True, 0, False,
                           replacement.replace("^", "^^"), 2)

        def read() -> tuple[bool | None, str]:
            if not count:  # the text was counted just now: there was nothing to replace
                return True, f"{_excerpt(find)!r} is not in {doc.Name}; nothing to replace"
            if _count_matches(replacement, find, match_case, whole_word):
                # The new text holds the old (cat -> cats): the new text is what to find.
                there = _word_has(doc, replacement, match_case, False)
                return there, f"{_excerpt(replacement)!r} is {'now' if there else 'not'} found in {doc.Name}"
            gone = not _word_has(doc, find, match_case, whole_word)
            return gone, f"{_excerpt(find)!r} is {'no longer' if gone else 'still'} found in {doc.Name}"

        return {"document": doc.Name, "replaced": count, _READ_BACK: _look("office.word_replace", read)}

    data = await _job("Word", work)
    back = _read_back(data)
    n = data["replaced"]
    if not n:
        return SkillResult(True, f"Found no matches in {data['document']}; nothing changed. (To write new text, "
                                 "use office.word_new for a new document or office.word_append.)", data, **back)
    return SkillResult(True, f"Replaced {n} match{'es' if n != 1 else ''} in {data['document']}.", data, **back)


def _word_has(doc: Any, text: str, match_case: bool, whole_word: bool) -> bool:
    """Word's own search of the document for a text, without reading the document out (and without replacing)."""
    finder = doc.Content.Find
    finder.ClearFormatting()
    # FindText, MatchCase, MatchWholeWord, MatchWildcards, MatchSoundsLike, MatchAllWordForms, Forward,
    # Wrap (stop), Format, ReplaceWith, Replace (none).
    return bool(finder.Execute(text.replace("^", "^^"), match_case, whole_word, False, False, False, True, 0, False,
                               "", 0))


_WORD_SAVE_TYPES = ("docx", "pdf")


def _word_save_as(app: Any, doc: Any, path: Path, kind: str) -> None:
    """Save ``doc`` to ``path`` as docx (it becomes that file), or export a PDF of it, without Word's prompts."""
    alerts = app.DisplayAlerts
    app.DisplayAlerts = _WD_ALERTS_NONE
    try:
        if kind == "pdf":
            doc.ExportAsFixedFormat(str(path), _WD_EXPORT_PDF)
        else:
            try:
                doc.SaveAs2(str(path), _WD_FORMAT_DOCX)
            except AttributeError:  # Word 2007
                doc.SaveAs(str(path), _WD_FORMAT_DOCX)
    finally:
        app.DisplayAlerts = alerts


async def _word_save(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    raw = _str(args, "path")
    target = _save_target(raw, args.get("format"), ctx, _WORD_SAVE_TYPES) if raw else None
    if target:
        _ready_to_write(target[0])
    name = _str(args, "document")

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, WORD, start=False)
        doc = _document(app, name)
        was = str(doc.Name)
        since = time.time()
        if target is None:
            if not doc.Path:
                raise OfficeError(fmt("{name} has never been saved. Give a path to save it to.", name=doc.Name))
            doc.Save()
            return {"document": doc.Name, "path": str(doc.FullName), "format": "same",
                    _READ_BACK: _look("office.word_save", lambda: _saved_in_place(doc, "Word"))}
        path, kind = target
        _word_save_as(app, doc, path, kind)
        return {"document": doc.Name, "was": was, "path": str(path), "format": kind,
                _READ_BACK: _look("office.word_save", lambda: _saved_as(doc, path, since, kind == "docx"))}

    data = await _job("Word", work, FILE_TIMEOUT_S)
    back = _read_back(data)
    if data["format"] == "same":
        return SkillResult(True, f"Saved {data['document']}.", data, **back)
    return SkillResult(True, f"Saved the document as {data['format'].upper()} to {data['path']}.", data, **back)


_PARAS_PARAM = {"type": "array", "description": "Paragraphs in order, each an object: {\"style\": \"Heading 1\", "
                                                "\"text\": \"...\"}. style: Title, Subtitle, Heading 1-4, Normal, "
                                                "List Bullet, List Number or Quote (default Normal).",
                "items": {"type": "object", "properties": {"style": {"type": "string"}, "text": {"type": "string"}},
                          "required": ["text"]}}
_TEXT_PARAM = {"type": "string", "description": "Plain text; each line becomes a paragraph."}
_DOC_PARAM = {"type": "string", "description": "Name of an open document. Default: the active one."}

_add("office.word_new",
     "Create a NEW Word document and write text into it: a title, headings, paragraphs and bullet points (style List "
     "Bullet). The skill for a summary, notes, a letter or a report the user wants in Word, written in the user's "
     "language; Arabic or Hebrew paragraphs are set right to left. paragraphs is a list of objects: "
     "[{\"style\": \"Heading 1\", \"text\": \"Sales\"}, {\"text\": \"Up 4%.\"}]; or give text, one paragraph per "
     "line. With path it is also saved (docx, or a pdf copy); without, it stays open and unsaved.",
     {"type": "object", "properties": {
         "title": {"type": "string", "description": "The document's title, first, in Word's Title style."},
         "paragraphs": _PARAS_PARAM, "text": _TEXT_PARAM,
         "path": {"type": "string", "description": "Optional: save it there too, e.g. Documents\\Summary.docx; "
                                                   "a bare name goes in Documents."},
         "document": {"type": "string", "x-unlisted": True,
                      "description": "Voxling's own: an open document whose text is replaced instead of making a "
                                     "new one (set by the runner for the document this conversation made)."},
         "file_only": {"type": "boolean", "x-unlisted": True,
                       "description": "Voxling's own: with path, write the .docx file itself and do not open it "
                                      "in Word (several documents made in one go)."}}},
     _word_new,
     lambda a: (f"Replace the text of {a['document']} with {len(_safe_paras(a))} paragraphs" if a.get("document")
                else f"Create a Word document with {len(_safe_paras(a))} paragraphs")
               + (f" and save it to {a['path']}." if a.get("path") else "."),
     lambda a, ctx: _save_risk("Word", _WORD_SAVE_TYPES)(a, ctx) if a.get("path") else SAFE)

_add("office.word_open",
     "Open a document file in Word (macros stay off; a downloaded file opens in Protected View).",
     {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
     _word_open, lambda a: f"Open {a.get('path')} in Word.", _sources_risk, _prepare_sources)

_add("office.word_append",
     "Add paragraphs to the end of an open Word document (headings and bullet points too).",
     {"type": "object", "properties": {"paragraphs": _PARAS_PARAM, "text": _TEXT_PARAM, "document": _DOC_PARAM}},
     _word_append, lambda a: f"Add {len(_safe_paras(a))} paragraphs to {a.get('document') or 'the active document'}.")

_add("office.word_replace",
     "Find and replace words already in an open Word document, everywhere in its body (one line, at most 255 "
     "characters). Not for writing new text: that is office.word_new (a new document) or office.word_append.",
     {"type": "object", "properties": {
         "find": {"type": "string"}, "replace": {"type": "string"},
         "match_case": {"type": "boolean"}, "whole_word": {"type": "boolean"}, "document": _DOC_PARAM},
      "required": ["find", "replace"]},
     _word_replace,
     lambda a: f"Replace \"{a.get('find')}\" with \"{a.get('replace')}\" in {a.get('document') or 'the active document'}.")

_add("office.word_save",
     "Save a Word document: no path saves it in place; a path saves as docx or pdf.",
     {"type": "object", "properties": {"path": {"type": "string"}, "format": {"type": "string", "enum": list(_WORD_SAVE_TYPES)},
                                       "document": _DOC_PARAM}},
     _word_save,
     lambda a: f"Save {a.get('document') or 'the active document'}" + (f" to {a['path']}." if a.get("path") else "."),
     _save_risk("Word", _WORD_SAVE_TYPES))


# Near-misses a model writes for office.word_new and office.word_append, made into their arguments.
_TEXT_ALIASES = ("content", "contents", "body", "summary")
_BULLET_ALIASES = ("bullets", "bullet_points", "points")
_PATH_ALIASES = ("file", "filename", "file_name", "save_as", "save_path", "save_to")


def _normalize_word_text(args: dict[str, Any], *, has_title: bool, has_path: bool) -> dict[str, Any]:
    """``content``/``body`` -> ``text``; ``bullets: [...]`` -> List Bullet paragraphs; paragraphs given as
    strings, or as ``{"heading": "..."}``/``{"bullet": "..."}``, -> ``{style, text}``; for office.word_append a
    ``title`` becomes the first paragraph; ``filename`` -> ``path``. Anything else is left for the check."""
    if not args.get("text"):
        for key in _TEXT_ALIASES:
            if isinstance(args.get(key), str) and args[key].strip():
                args["text"] = args.pop(key)
                break
    items = args.get("paragraphs")
    if isinstance(items, str):
        args["text"] = items + ("\n" + str(args["text"]) if args.get("text") else "")
        items = None
        args.pop("paragraphs")
    out: list[Any] = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str):
            item = {"text": item}
        elif isinstance(item, dict) and "text" not in item:
            for key in list(item):
                value = item[key]
                low = " ".join(str(key).casefold().replace("_", " ").split())
                if low in _TEXT_ALIASES and isinstance(value, str):
                    item = {**{k: v for k, v in item.items() if k != key}, "text": value}
                    break
                if low in _BULLET_ALIASES and isinstance(value, list):
                    out.extend({"style": "List Bullet", "text": str(v)} for v in value if str(v).strip())
                    item = None
                    break
                if low in _WORD_STYLES and low not in ("text", "normal") and isinstance(value, str):
                    item = {"style": key, "text": value}
                    break
        if isinstance(item, dict) and "type" in item and "style" not in item and "text" in item:
            item = {"style": item["type"], "text": item["text"]}
        if item is not None:
            out.append(item)
    for key in _BULLET_ALIASES:
        value = args.get(key)
        if isinstance(value, list) and all(isinstance(v, (str, int, float)) for v in value):
            args.pop(key)
            out.extend({"style": "List Bullet", "text": str(v)} for v in value if str(v).strip())
    if not has_title and isinstance(args.get("title"), str):
        out.insert(0, {"style": "Title", "text": args.pop("title")})
    if out or isinstance(items, list):
        args["paragraphs"] = out
    if has_path and not args.get("path"):
        for key in _PATH_ALIASES:
            if isinstance(args.get(key), str) and args[key].strip():
                args["path"] = args.pop(key)
                break
    return args


def _safe_paras(args: dict[str, Any]) -> list:
    try:
        return _paragraphs(args)
    except OfficeError:
        return []


# =========================================================================== PowerPoint


_PP_TEXT_ROLES = ("title", "subtitle", "bullets")


def _slides(args: dict[str, Any], *, updating: bool = False) -> dict[int, dict[str, Any]]:
    """``{number: {title, subtitle, bullets (text), image (path text), rtl}}``, only the keys that were given."""
    items = args.get("slides") or []
    if not isinstance(items, list) or (not items and not updating):
        raise OfficeError(N_("Give the slides as a list of slide descriptions."))
    if len(items) > MAX_SLIDES:
        raise OfficeError(fmt("At most {n} slides can be written at once.", n=MAX_SLIDES))
    out: dict[int, dict[str, Any]] = {}
    for index, item in enumerate(items, 1):
        number = item.get("number", index)
        if number in out:
            raise OfficeError(fmt("Slide {number} is listed more than once.", number=number))
        slide: dict[str, Any] = {role: " ".join(item[role].split()) for role in ("title", "subtitle") if role in item}
        bullets = item.get("bullets") or []
        if "bullets" in item:
            slide["bullets"] = "\r".join(" ".join(b.split()) for b in bullets if b.strip())
        if item.get("image"):
            slide["image"] = str(item["image"])
        layout = str(item.get("image_layout") or "").strip().lower()
        if layout:
            slide["image_layout"] = picture_layout(layout) or layout
            if slide["image_layout"] not in ("auto", "full", "poster"):
                raise OfficeError(fmt("{layout} is not a picture layout. Use beside, full or poster.", layout=layout[:20]))
        if not slide:
            raise OfficeError(fmt("Give the text to update on slide {number}.", number=number))
        if item.get("rtl") is not None:
            slide["rtl"] = bool(item["rtl"])
        out[number] = slide
    return out


async def _slide_images(slides: dict[int, dict[str, Any]], ctx: SkillContext) -> int:
    """Find and check every slide image before PowerPoint is touched, as office.add_image does. Returns the count."""
    for content in slides.values():
        if "image" in content:
            path = await asyncio.to_thread(_source_file, content["image"], ctx, _IMAGE_TYPES, "Office")
            await asyncio.to_thread(_check_image, path)
            content["image"] = path
    return sum("image" in content for content in slides.values())


def _ppt_theme(args: dict[str, Any]) -> dict[str, int]:
    colors = {}
    for role, raw in args.get("theme", {}).items():
        code = raw.strip().removeprefix("#")
        if not re.fullmatch(r"[0-9a-fA-F]{6}", code):
            raise OfficeError(fmt("Use a six-digit hex color for {role}, such as #F57C00.", role=role))
        red, green, blue = bytes.fromhex(code)
        colors[role] = red | (green << 8) | (blue << 16)
    return colors


def _presentation(app: Any, name: str | None) -> Any:
    pres = app.Presentations
    if name:
        for p in pres:
            if _same_doc(p.Name, name):
                return p
        raise _nothing_open(fmt("No open presentation is called {name}.", name=name), POWERPOINT)
    if not pres.Count:
        raise _nothing_open(N_("No presentation is open in PowerPoint."), POWERPOINT)
    try:
        return app.ActivePresentation
    except Exception:  # noqa: BLE001 - none is active (no window has focus): the newest one
        return pres.Item(pres.Count)


def _ppt_text_role(shape: Any) -> str | None:
    if shape.Type == _MSO_PLACEHOLDER:
        kind = shape.PlaceholderFormat.Type
        if kind in _PP_TITLE_PLACEHOLDERS:
            return "title"
        if kind == _PP_SUBTITLE_PLACEHOLDER:
            return "subtitle"
        if kind in _PP_BODY_PLACEHOLDERS:
            return "bullets"
    return next((role for role, name in _PP_SLIDE_TEXT_NAMES.items() if shape.Name == name), None)


def _write_ppt_slide(pres: Any, slide: Any, content: dict[str, Any]) -> None:
    shapes = slide.Shapes
    slots = {}
    for shape in shapes:
        if shape.HasTextFrame == _MSO_TRUE and (role := _ppt_text_role(shape)) in content:
            slots.setdefault(role, shape)
    for role in _PP_TEXT_ROLES:
        if role not in content:
            continue
        text = content[role]
        shape = slots.get(role)
        if shape is None:
            if not text:
                continue
            # Layouts without a matching placeholder keep their layout and get an editable text box.
            width, height = pres.PageSetup.SlideWidth, pres.PageSetup.SlideHeight
            top, span, points = {"title": (.05, .13, 32), "subtitle": (.18, .10, 23),
                                 "bullets": (.30, .62, 22)}[role]
            shape = shapes.AddTextbox(_MSO_HORIZONTAL_TEXT, .07 * width, top * height, .86 * width, span * height)
            shape.Name = _PP_SLIDE_TEXT_NAMES[role]
            shape.TextFrame.TextRange.Font.Size = points
            if role == "bullets":
                shape.TextFrame.TextRange.ParagraphFormat.Bullet.Visible = _MSO_TRUE
        shape.TextFrame.TextRange.Text = text


def _add_ppt_slide(pres: Any, number: int, content: dict[str, Any], rtl: bool | None = None,
                   pictures: "_DeckPictures | None" = None) -> Any:
    text = any(role in content for role in _PP_TEXT_ROLES)
    if content.get("bullets"):
        layout = _PP_LAYOUT_TEXT
    elif "image" in content:  # the title on top and the picture large under it (a title slide centres its title)
        layout = _PP_LAYOUT_TITLE_ONLY if text else _PP_LAYOUT_BLANK
    elif text and (number == 1 or content.get("subtitle")):
        layout = _PP_LAYOUT_TITLE
    else:
        layout = _PP_LAYOUT_TITLE_ONLY if text else _PP_LAYOUT_BLANK
    slide = pres.Slides.Add(number, layout)
    _fill_ppt_slide(pres, slide, content, rtl, pictures, number)
    return slide


def _fill_ppt_slide(pres: Any, slide: Any, content: dict[str, Any], rtl: bool | None,
                    pictures: "_DeckPictures | None" = None, number: int = 0) -> bool:
    """The slide's text, then its picture laid out around that text (or with the text drawn into it). True: its
    picture was placed or laid out."""
    wrote = any(role in content for role in _PP_TEXT_ROLES)
    if wrote:
        _write_ppt_slide(pres, slide, content)
    direction = content.get("rtl", rtl)
    was = next((_tag(s, _TAG_LAYOUT) for s in slide.Shapes if getattr(s, "Name", "") == _PP_IMAGE_NAME), "")
    layout = content.get("image_layout") or was or "auto"
    if "image" in content:
        _place_ppt_image(pres, slide, content["image"], bool(direction), layout, pictures, number, direction)
        return True
    if "image_layout" in content:
        return _relayout_slide_picture(pres, slide, bool(direction), layout, pictures, number, direction)
    if was == "poster" and (wrote or "rtl" in content):  # its words changed: they are drawn into its picture again
        return _relayout_slide_picture(pres, slide, bool(direction), "poster", pictures, number, direction)
    return False


_PP_IMAGE_NAME = "Voxling slide image"
_MSO_AUTOSIZE_TEXT_TO_FIT = 2  # msoAutoSizeTextToFitShape: shrink the text, never the shape onto the picture


# The three ways a slide's picture and its words go together, and the names models reach for:
#   auto ("beside"): the picture beside the text, or large under the title;
#   full: the picture covers the whole slide, behind real slide text on dark see-through bands;
#   poster: the picture covers the whole slide and carries the words, drawn into the picture file itself
#           (``skills.poster``); the slide's own text stays, hidden, for screen readers and later changes.
_IMAGE_LAYOUTS = {"full": "full", "fullscreen": "full", "full screen": "full", "cover": "full", "full bleed": "full",
                  "fullbleed": "full", "background": "full", "fill": "full", "behind": "full", "behind text": "full",
                  "auto": "auto", "beside": "auto", "side": "auto", "below": "auto", "normal": "auto",
                  "next to text": "auto", "beside text": "auto",
                  "poster": "poster", "text in picture": "poster", "text in image": "poster", "in picture": "poster",
                  "in image": "poster", "text inside": "poster", "inside": "poster", "baked": "poster",
                  "text in the picture": "poster", "text in the image": "poster", "text inside picture": "poster",
                  "text inside image": "poster", "words in picture": "poster", "embedded": "poster"}
_MSO_PICTURE, _MSO_LINKED_PICTURE, _MSO_SEND_TO_BACK = 13, 11, 1
_TAG_LAYOUT, _TAG_KEY, _TAG_SIZE, _TAG_NOTES = "VOXLINGLAYOUT", "VOXLINGPICTURE", "VOXLINGSIZE", "VOXLINGNOTES"


def picture_layout(value: Any) -> str:
    """auto, full or poster for a layout however it was written ("Full-screen", "text_in_image"); "" when none."""
    words = " ".join(re.sub(r"[^a-z]+", " ", str(value or "").lower()).split())
    return _IMAGE_LAYOUTS.get(words, "")


def _tag(obj: Any, name: str) -> str:
    try:
        return str(obj.Tags.Item(name) or "")
    except Exception:  # noqa: BLE001 - an object without tags
        return ""


def _set_tag(obj: Any, name: str, value: Any) -> None:
    try:
        obj.Tags.Add(name, str(value))
    except Exception:  # noqa: BLE001
        pass


def _rgb_of(color: int | None) -> tuple[int, int, int] | None:
    return None if color is None else (color & 0xFF, (color >> 8) & 0xFF, (color >> 16) & 0xFF)


class _DeckPictures:
    """The poster slides of one call: draws a slide's words into its picture, and keeps what it made."""

    def __init__(self, ctx: SkillContext, accent: int | None = None) -> None:
        self.ctx, self.accent = ctx, _rgb_of(accent)
        self.files: dict[int, Path] = {}  # slide number -> the picture file with its words
        self.problems: dict[int, str] = {}  # slide number -> why it is no poster
        self.seconds = 0.0

    def _folder(self, source: Path) -> Path:
        """Beside the picture; where Voxling may not write, its own folder."""
        from ..core import save_place
        from .files import _deny_write

        try:
            if _deny_write(source.parent, self.ctx) is None and os.access(source.parent, os.W_OK):
                return source.parent
        except OSError:
            pass
        return save_place.default_folder(self.ctx.settings, self.ctx) / save_place.SLIDE_PICTURES

    def make(self, number: int, source: Path, words: Any, rtl: bool | None, ratio: float) -> Path:
        """The picture at ``source`` with ``words`` drawn into it. ``poster.PosterError``: it cannot be drawn."""
        from . import poster

        started = time.perf_counter()
        source = Path(source)
        already = poster.read(source)
        if already is not None:  # a picture that carries words already: the one without them is drawn on
            clean = poster.source_of(source)
            if clean is None:
                if poster.words_in(source) == words:
                    self.files[number] = source
                    return source
                raise poster.PosterError(N_("That picture already has words drawn into it. Give the picture without them."))
            source = clean
        direction = poster.is_rtl(" ".join(words.all())) if rtl is None else bool(rtl)
        mark = hashlib.sha1(json.dumps([words.as_dict(), direction, round(ratio, 3), self.accent],
                                       ensure_ascii=False).encode("utf-8")).hexdigest()[:8]
        dest = self._folder(source) / f"{source.stem} - poster {mark}.png"
        record = poster.read(dest) if dest.is_file() else None
        if not (record and poster.words_in(dest) == words and bool(record.get("rtl")) == direction):
            poster.compose(source, dest, words, rtl=direction, ratio=ratio, accent=self.accent, number=number)
        poster.remember(source, dest)
        self.files[number] = dest
        self.seconds += time.perf_counter() - started
        return dest

    def prepare(self, slides: dict[int, dict[str, Any]], rtl: bool | None, ratio: float = 16 / 9) -> None:
        """Draw every poster slide before PowerPoint is touched: words that do not fit stop the call there."""
        from . import poster

        for number, content in slides.items():
            if content.get("image_layout") != "poster" or "image" not in content:
                continue
            words = poster.Words.of(content.get("title"), content.get("subtitle"), content.get("bullets", ""))
            if not words:
                continue
            try:
                self.make(number, content["image"], words, content.get("rtl", rtl), ratio)
            except poster.PosterError as exc:
                raise OfficeError(exc.message) from None



def _slide_pictures(slide: Any) -> list[Any]:
    """The pictures Voxling placed on a slide; else the slide's pictures, largest first."""
    shapes = list(slide.Shapes)
    mine = [s for s in shapes if getattr(s, "Name", "") == _PP_IMAGE_NAME]
    if mine:
        return mine
    pictures = [s for s in shapes if getattr(s, "Type", None) in (_MSO_PICTURE, _MSO_LINKED_PICTURE)]
    return sorted(pictures, key=lambda s: -float(s.Width) * float(s.Height))


def _relayout_slide_picture(pres: Any, slide: Any, rtl: bool, layout: str, pictures: "_DeckPictures | None" = None,
                            number: int = 0, direction: bool | None = None) -> bool:
    """Lay out the picture already on a slide again (e.g. "make the pictures full screen", "put the text inside the
    pictures"). False: none there, or it could not be done (``pictures.problems`` says why)."""
    from . import poster

    found = _slide_pictures(slide)
    if not found:
        return False
    picture = found[0]
    was = _tag(picture, _TAG_LAYOUT)
    if layout == "poster" or was == "poster":
        # The picture file itself changes: the one with the words drawn in, or the one without them again.
        if layout == "poster" and not _slide_words(slide):
            _set_tag(picture, _TAG_LAYOUT, layout)
            _layout_ppt_picture(pres, slide, picture, rtl, layout)
            return True
        source = poster.recall(_tag(picture, _TAG_KEY))
        if source is None:
            if pictures is not None:
                pictures.problems[number] = (
                    "Voxling has no file of this slide's picture without words; give its picture file as image"
                    if layout == "poster" else "the picture without its words is no longer on this PC; give a picture file as image")
            return False
        _place_ppt_image(pres, slide, source, rtl, layout, pictures, number, direction)
        return True
    _set_tag(picture, _TAG_LAYOUT, layout)
    _layout_ppt_picture(pres, slide, picture, rtl, layout)
    return True


def _text_shapes(slide: Any) -> list[tuple[str, Any]]:
    """The slide's own text: its title, subtitle and body, each with the shape that holds it."""
    out = []
    for shape in slide.Shapes:
        if shape.HasTextFrame == _MSO_TRUE and (role := _ppt_text_role(shape)) is not None:
            out.append((role, shape))
    return out


def _slide_words(slide: Any) -> Any:
    """What the slide says (``poster.Words``), from its text shapes, shown or hidden."""
    from . import poster

    found: dict[str, str] = {}
    for role, shape in _text_shapes(slide):
        if role not in found:
            found[role] = str(shape.TextFrame.TextRange.Text or "")
    return poster.Words.of(found.get("title"), found.get("subtitle"),
                           found.get("bullets", "").replace("\x0b", "\r").replace("\n", "\r").split("\r"))


def _show_text(slide: Any, shown: bool) -> None:
    """Show or hide the slide's own text boxes. Hidden text is still the slide's title and text for a screen reader
    and for a later change; an empty placeholder is hidden with them (it would say "Click to add text")."""
    for _role, shape in _text_shapes(slide):
        try:
            shape.Visible = _MSO_TRUE if shown else _MSO_FALSE
        except Exception:  # noqa: BLE001
            pass


def _notes_range(slide: Any) -> Any:
    """The text of the slide's notes, or None when it has no notes box."""
    try:
        shapes = slide.NotesPage.Shapes
        for shape in shapes:
            if (shape.Type == _MSO_PLACEHOLDER and shape.PlaceholderFormat.Type in _PP_BODY_PLACEHOLDERS
                    and shape.HasTextFrame == _MSO_TRUE):
                return shape.TextFrame.TextRange
        return shapes.Placeholders(2).TextFrame.TextRange
    except Exception:  # noqa: BLE001
        return None


def _note_words(slide: Any, words: str) -> None:
    """The slide's words in its notes: what Voxling wrote there before is replaced, the user's own notes are kept."""
    notes = _notes_range(slide)
    if notes is None:
        return
    try:
        now, before = str(notes.Text or ""), _tag(slide, _TAG_NOTES)
        if not _ppt_clean(now) or _ppt_clean(now) == _ppt_clean(before):
            notes.Text = words.replace("\n", "\r")
        elif before and before.replace("\n", "\r") in now:
            notes.Text = now.replace(before.replace("\n", "\r"), words.replace("\n", "\r"))
        elif _ppt_clean(words) not in _ppt_clean(now):
            notes.Text = now.rstrip("\r") + "\r" + words.replace("\n", "\r")
        _set_tag(slide, _TAG_NOTES, words)
    except Exception:  # noqa: BLE001
        pass


def _cover_slide(pres: Any, slide: Any, picture: Any, bands: bool = True) -> None:
    """The picture fills the whole slide (cropped to the slide's shape, never stretched), behind the text,
    and the text gets a dark see-through band so it stays readable over any picture (``bands`` False: a poster,
    whose words are in the picture)."""
    width, height = float(pres.PageSetup.SlideWidth), float(pres.PageSetup.SlideHeight)
    try:
        crop = picture.PictureFormat
        crop.CropLeft = crop.CropRight = crop.CropTop = crop.CropBottom = 0
        picture.ScaleHeight(1, _MSO_TRUE)  # back to the picture's own size: crops count in its points
        picture.ScaleWidth(1, _MSO_TRUE)
    except Exception:  # noqa: BLE001 - PowerPoint versions or doubles without these
        crop = None
    w, h = max(float(picture.Width), 1.0), max(float(picture.Height), 1.0)
    scale = max(width / w, height / h)
    picture.LockAspectRatio = _MSO_FALSE
    if crop is not None:
        cx, cy = (w * scale - width) / (2 * scale), (h * scale - height) / (2 * scale)
        crop.CropLeft = crop.CropRight = cx
        crop.CropTop = crop.CropBottom = cy
        picture.Left, picture.Top, picture.Width, picture.Height = 0.0, 0.0, width, height
    else:
        picture.Width, picture.Height = w * scale, h * scale
        picture.Left, picture.Top = (width - w * scale) / 2, (height - h * scale) / 2
    picture.LockAspectRatio = _MSO_TRUE
    try:
        picture.ZOrder(_MSO_SEND_TO_BACK)
    except Exception:  # noqa: BLE001
        pass
    if not bands:
        return
    for shape in slide.Shapes:
        if shape.HasTextFrame == _MSO_TRUE and _ppt_text_role(shape) is not None and shape.TextFrame.HasText == _MSO_TRUE:
            try:
                fill = shape.Fill
                fill.Visible = _MSO_TRUE
                fill.Solid()
                fill.ForeColor.RGB = 0x000000
                fill.Transparency = _SCRIM_TRANSPARENCY
                shape.TextFrame.TextRange.Font.Color.RGB = 0xFFFFFF
            except Exception:  # noqa: BLE001
                pass


_SCRIM_TRANSPARENCY = 0.45  # the dark see-through band behind text on a full-screen picture


def _has_scrim(shape: Any) -> bool:
    """Whether a slide's text box has the dark band Voxling puts behind text on a full-screen picture."""
    try:
        if shape.HasTextFrame != _MSO_TRUE or _ppt_text_role(shape) is None:
            return False
        fill = shape.Fill
        return (fill.Visible == _MSO_TRUE and int(fill.ForeColor.RGB) == 0
                and abs(float(fill.Transparency) - _SCRIM_TRANSPARENCY) < 0.02)
    except Exception:  # noqa: BLE001 - a shape without a fill
        return False


def _master_text_color(pres: Any, role: str) -> int | None:
    """The colour the deck's master gives text in this role (the title's or the body's), or None."""
    try:
        master = next(iter(pres.Designs)).SlideMaster
        style = _PP_TEXT_STYLES["title" if role == "title" else "body"]
        color = master.TextStyles.Item(style).Levels.Item(1).Font.Color.RGB
        return None if color is None else int(color)
    except Exception:  # noqa: BLE001
        return None


def _remove_scrims(pres: Any, slide: Any) -> None:
    """Back from full screen: no dark bands, and the text in the deck's own colours again."""
    for shape in slide.Shapes:
        if not _has_scrim(shape):
            continue
        try:
            shape.Fill.Visible = _MSO_FALSE
            color = shape.TextFrame.TextRange.Font.Color
            master = _master_text_color(pres, _ppt_text_role(shape) or "")
            if master is not None:
                color.RGB = master
            else:
                color.ObjectThemeColor = 13  # msoThemeColorText1: follows the deck's theme
        except Exception:  # noqa: BLE001
            pass


def _layout_ppt_picture(pres: Any, slide: Any, picture: Any, rtl: bool, layout: str = "auto") -> None:
    if layout == "poster":  # the words are in the picture: it covers the slide, and no text box shows
        _remove_scrims(pres, slide)
        _cover_slide(pres, slide, picture, bands=False)
        _show_text(slide, False)
        words = _slide_words(slide).spoken()
        if words:
            picture.AlternativeText = words  # a screen reader says the words the picture shows
            _note_words(slide, words)
        return
    _show_text(slide, True)
    if layout == "full":
        _cover_slide(pres, slide, picture)
        title = _ppt_clean(_slide_words(slide).title)
        if title:
            picture.AlternativeText = title
        return
    _beside_text(pres, slide, picture, rtl)


def _place_ppt_image(pres: Any, slide: Any, path: Path, rtl: bool, layout: str = "auto",
                     pictures: "_DeckPictures | None" = None, number: int = 0, direction: bool | None = None) -> Any:
    """Put a picture on a slide: beside its text, keeping the picture's shape (``auto``), over the whole slide
    behind the text (``full``), or over the whole slide with the slide's words drawn into the picture (``poster``).

    Beside: under the title (and subtitle); with body text, the text takes one half and the picture the other (the
    picture on the left for right-to-left text); without, the picture is large below the title. A picture Voxling
    placed before on this slide is replaced, not stacked. A poster whose words do not fit, or cannot be drawn, is
    laid out ``full`` instead, and ``pictures.problems`` says so.
    """
    from . import poster

    shapes = slide.Shapes
    for old in [s for s in shapes if s.Name == _PP_IMAGE_NAME]:
        old.Delete()
    shown, source = Path(path), Path(path)
    if layout == "poster":
        words = _slide_words(slide)
        if words and pictures is not None:
            ratio = float(pres.PageSetup.SlideWidth) / float(pres.PageSetup.SlideHeight)
            try:
                shown = pictures.make(number, source, words, direction, ratio)
                source = poster.source_of(shown) or source
            except poster.PosterError as exc:
                pictures.problems[number] = exc.message
                layout = "full"
        elif words:
            layout = "full"
    picture = shapes.AddPicture(str(shown), _MSO_FALSE, _MSO_TRUE, 0, 0, -1, -1)  # not linked, saved in the deck
    picture.Name = _PP_IMAGE_NAME
    _set_tag(picture, _TAG_LAYOUT, layout)
    _set_tag(picture, _TAG_SIZE, f"{float(picture.Width):.3f},{float(picture.Height):.3f}")
    _set_tag(picture, _TAG_KEY, poster.remember(source, shown if shown != source else None))
    _layout_ppt_picture(pres, slide, picture, rtl, layout)
    return picture


def _picture_covers(pres: Any, picture: Any) -> str:
    """"" when the picture covers the whole slide in its own proportions; else what is wrong, in a few words."""
    width, height = float(pres.PageSetup.SlideWidth), float(pres.PageSetup.SlideHeight)
    left, top, w, h = float(picture.Left), float(picture.Top), float(picture.Width), float(picture.Height)
    if left > .75 or top > .75 or left + w < width - .75 or top + h < height - .75:
        return "its picture does not cover the whole slide"
    natural = _tag(picture, _TAG_SIZE).split(",")
    if len(natural) == 2:
        nw, nh = float(natural[0]), float(natural[1])
        try:
            crop = picture.PictureFormat
            nw, nh = nw - float(crop.CropLeft) - float(crop.CropRight), nh - float(crop.CropTop) - float(crop.CropBottom)
        except Exception:  # noqa: BLE001 - no crop: the whole picture shows, part of it past the slide's edges
            pass
        if nw > 0 and nh > 0 and h > 0 and abs((nw / nh) / (w / h) - 1) > 0.01:
            return "its picture is stretched"
    return ""


def _beside_text(pres: Any, slide: Any, picture: Any, rtl: bool) -> None:
    """Beside the body text, or large under the title, keeping the picture's shape and off the text."""
    width, height = float(pres.PageSetup.SlideWidth), float(pres.PageSetup.SlideHeight)
    margin, gap = .05 * width, .03 * width
    shapes = slide.Shapes
    try:  # a picture that was full screen before: undo the crop and the bands
        crop = picture.PictureFormat
        crop.CropLeft = crop.CropRight = crop.CropTop = crop.CropBottom = 0
        picture.ScaleHeight(1, _MSO_TRUE)
        picture.ScaleWidth(1, _MSO_TRUE)
    except Exception:  # noqa: BLE001
        pass
    _remove_scrims(pres, slide)
    roles: dict[str, Any] = {}
    for shape in shapes:
        if shape.HasTextFrame == _MSO_TRUE and (role := _ppt_text_role(shape)) is not None:
            roles.setdefault(role, shape)
    title, subtitle, body = roles.get("title"), roles.get("subtitle"), roles.get("bullets")
    top = margin
    if title is not None:
        top = float(title.Top) + float(title.Height) + gap / 2
    if subtitle is not None:
        if subtitle.Name == _PP_SLIDE_TEXT_NAMES["subtitle"]:  # Voxling's own text box: straight under the title
            subtitle.Top = top
        top = max(top, float(subtitle.Top) + float(subtitle.Height) + gap / 2)
    bottom = height - margin
    if body is not None:
        column = (width - 2 * margin - gap) / 2
        text_left, box_left = (margin + column + gap, margin) if rtl else (margin, margin + column + gap)
        body.Left, body.Top, body.Width, body.Height = text_left, top, column, bottom - top
        try:
            body.TextFrame2.AutoSize = _MSO_AUTOSIZE_TEXT_TO_FIT
        except Exception:  # noqa: BLE001 - PowerPoint before 2007 or a shape without TextFrame2
            pass
        box_width = column
    else:
        box_left, box_width = margin, width - 2 * margin
    box_height = max(bottom - top, 1.0)  # a very tall title leaves a small picture, never one over the text
    picture.LockAspectRatio = _MSO_TRUE
    scale = min(box_width / float(picture.Width), box_height / float(picture.Height))
    picture.Width = float(picture.Width) * scale  # the height follows: the aspect ratio is locked
    if float(picture.Height) > box_height + .5:
        picture.Height = box_height
    picture.Left = box_left + (box_width - float(picture.Width)) / 2
    picture.Top = top + (box_height - float(picture.Height)) / 2
    alt = " ".join(str(title.TextFrame.TextRange.Text or "").split()) if title is not None else ""
    if alt:
        picture.AlternativeText = alt  # screen readers say what the slide is about


def _ppt_text_ranges(shapes: Any):
    for shape in shapes:
        if shape.Type == _MSO_GROUP:
            yield from _ppt_text_ranges(shape.GroupItems)
        elif shape.HasTable == _MSO_TRUE:
            table = shape.Table
            for row in range(1, table.Rows.Count + 1):
                for column in range(1, table.Columns.Count + 1):
                    yield table.Cell(row, column).Shape.TextFrame.TextRange, None
        elif shape.HasTextFrame == _MSO_TRUE and shape.TextFrame.HasText == _MSO_TRUE:
            yield shape.TextFrame.TextRange, _ppt_text_role(shape)


def _ppt_background(obj: Any, color: int) -> None:
    fill = obj.Background.Fill
    fill.Solid()
    fill.ForeColor.RGB = color


def _format_ppt_text(text: Any, color: int | None, rtl: bool | None) -> None:
    if color is not None:
        text.Font.Color.RGB = color
    if rtl is not None:
        paragraph = text.ParagraphFormat
        paragraph.TextDirection = _PP_DIRECTION_RTL if rtl else _PP_DIRECTION_LTR
        paragraph.Alignment = _PP_ALIGN_RIGHT if rtl else _PP_ALIGN_LEFT


def _apply_ppt_style(pres: Any, theme: dict[str, int], rtl: bool | None, count: int) -> None:
    if not theme and rtl is None:
        return
    if rtl is not None:
        pres.LayoutDirection = _PP_DIRECTION_RTL if rtl else _PP_DIRECTION_LTR
    background, foreground = theme.get("background"), theme.get("foreground")
    title_color = theme.get("accent", foreground)
    for design in pres.Designs:
        master = design.SlideMaster
        scheme = master.Theme.ThemeColorScheme
        for role, color in theme.items():
            scheme.Colors(_THEME_COLORS[role]).RGB = color
        if background is not None:
            _ppt_background(master, background)
        for role, index in _PP_TEXT_STYLES.items():
            color = title_color if role == "title" else foreground
            if color is not None or rtl is not None:
                levels = master.TextStyles.Item(index).Levels
                for number in range(1, levels.Count + 1):
                    _format_ppt_text(levels.Item(number), color, rtl)
    for number in range(1, count + 1):
        slide = pres.Slides.Item(number)
        if background is not None:
            slide.FollowMasterBackground = _MSO_FALSE
            _ppt_background(slide, background)
        for text, role in _ppt_text_ranges(slide.Shapes):
            _format_ppt_text(text, title_color if role == "title" else foreground, rtl)
        for shape in slide.Shapes:  # text on a dark band over a full-screen picture stays white
            if _has_scrim(shape):
                shape.TextFrame.TextRange.Font.Color.RGB = 0xFFFFFF


def _ppt_undo_entry(app: Any) -> None:
    try:
        app.StartNewUndoEntry()
    except Exception:  # noqa: BLE001 - some windows (for example hidden presentations) have no undo stack
        log.debug("PowerPoint could not start an undo entry")


async def _ppt_new(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    slides = _slides(args)
    theme, rtl = _ppt_theme(args), args.get("rtl")
    deck_layout = picture_layout(args.get("image_layout"))
    if deck_layout:
        for content in slides.values():
            content.setdefault("image_layout", deck_layout)
    images = await _slide_images(slides, ctx)
    pictures = _DeckPictures(ctx, theme.get("accent"))
    # A poster's words are drawn into its picture before PowerPoint is touched: words that do not fit stop here.
    await asyncio.to_thread(pictures.prepare, slides, rtl)

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, POWERPOINT, start=True)
        if not com.private:
            app.Visible = _MSO_TRUE
        pres = app.Presentations.Add(_MSO_FALSE if com.private else _MSO_TRUE)  # WithWindow
        for number, content in slides.items():
            _add_ppt_slide(pres, number, content, rtl, pictures)
        _apply_ppt_style(pres, theme, rtl, len(slides))
        _apply_slide_directions(pres, slides)
        if not com.private:
            try:
                com.front(int(app.HWND))
            except Exception:  # noqa: BLE001
                pass
        return {"presentation": pres.Name, "slides": len(slides), "images": images,
                **_picture_facts(pres, len(slides), pictures),
                _READ_BACK: _look("office.ppt_new", lambda: _deck_seen(pres, len(slides), slides, pictures))}

    data = await _job("PowerPoint", work)
    back = _read_back(data)
    if pictures.files:
        log.info("office.ppt_new: the words of %d slide(s) drawn into their pictures in %.0f ms", len(pictures.files),
                 pictures.seconds * 1000)
    return SkillResult(True, f"Created {data['presentation']} in PowerPoint with {data['slides']} slides"
                       + (f" and {_count(images, 'picture')}." if images else ".") + _layouts_said(data), data, **back)


def _picture_facts(pres: Any, count: int, pictures: "_DeckPictures") -> dict[str, Any]:
    """How each slide's picture is laid out now (``layouts``: slide number -> beside, full or poster), the picture
    files with the words drawn in (``posters``), and the slides that could not be made posters (``not_poster``)."""
    layouts: dict[str, str] = {}
    for number in range(1, count + 1):
        try:
            mine = [s for s in pres.Slides.Item(number).Shapes if getattr(s, "Name", "") == _PP_IMAGE_NAME]
        except Exception:  # noqa: BLE001
            continue
        if mine:
            layouts[str(number)] = {"auto": "beside", "": "beside"}.get(_tag(mine[0], _TAG_LAYOUT), _tag(mine[0], _TAG_LAYOUT))
    out: dict[str, Any] = {"layouts": layouts} if layouts else {}
    if pictures.files:
        out["posters"] = [str(path) for _n, path in sorted(pictures.files.items())]
    if pictures.problems:
        out["not_poster"] = {str(n): why for n, why in sorted(pictures.problems.items())}
    return out


def _slide_numbers(numbers: list[int]) -> str:
    return ", ".join(map(str, sorted(numbers)))


def _layouts_said(data: dict[str, Any], only: set[int] | None = None) -> str:
    """One or two sentences for the model about how the pictures are laid out, so it tells the user the truth."""
    by: dict[str, list[int]] = {}
    for number, layout in (data.get("layouts") or {}).items():
        if only is None or int(number) in only:
            by.setdefault(layout, []).append(int(number))
    said = ""
    if by.get("poster"):
        said += (f" On slide{'s' if len(by['poster']) != 1 else ''} {_slide_numbers(by['poster'])} the picture fills the slide "
                 "and carries the slide's words, drawn into the picture file itself (data.posters); no text box "
                 "shows, and the words are also in the alt text and the notes.")
    if by.get("full"):
        said += (f" On slide{'s' if len(by['full']) != 1 else ''} {_slide_numbers(by['full'])} the picture fills the slide "
                 "behind the slide's text.")
    for number, why in (data.get("not_poster") or {}).items():
        said += f" Slide {number} is NOT a poster: {why} Tell the user."
    return said


def _ppt_clean(text: Any) -> str:
    return " ".join(str(text or "").replace("\r", " ").replace("\n", " ").replace("\x0b", " ").split())


def _slide_seen(slide: Any, content: dict[str, Any], pres: Any = None, pictures: "_DeckPictures | None" = None,
                number: int = 0) -> tuple[bool | None, str]:
    """Read one written slide back: each text it was given, in the shape that holds it, and its picture: one that
    covers the slide in its own proportions where it should, and for a poster no text box showing, the words in
    the alt text and the notes, and the words really in the picture file."""
    wanted = {role: content[role] for role in _PP_TEXT_ROLES if role in content}
    found: dict[str, str] = {}
    if wanted:
        for shape in slide.Shapes:
            if shape.HasTextFrame == _MSO_TRUE and (role := _ppt_text_role(shape)) in wanted and role not in found:
                found[role] = str(shape.TextFrame.TextRange.Text)
    for role, text in wanted.items():
        if _ppt_clean(found.get(role, "")) != _ppt_clean(text):
            return False, f"its {role} reads {_excerpt(found.get(role, ''), 30)!r}"
    mine = [s for s in slide.Shapes if getattr(s, "Name", "") == _PP_IMAGE_NAME]
    if "image" in content and not mine:
        return False, "it has no picture from Voxling"
    layout = (_tag(mine[0], _TAG_LAYOUT) if mine else "") or content.get("image_layout", "")
    if mine and layout in ("full", "poster") and ("image" in content or "image_layout" in content or layout == "poster"):
        if len(mine) != 1:
            return False, f"it has {len(mine)} pictures from Voxling"
        wrong = _picture_covers(pres, mine[0]) if pres is not None else ""
        if wrong:
            return False, wrong
        if layout == "poster":
            return _poster_seen(slide, mine[0], pictures, number)
        return True, "its picture covers the whole slide, behind its text"
    if "title" in found:
        return True, f"its title reads {_excerpt(found['title'], 30)!r}"
    return True, ""


def _poster_seen(slide: Any, picture: Any, pictures: "_DeckPictures | None", number: int) -> tuple[bool | None, str]:
    """A poster slide read back: no text box shows; its words are in the alt text, the notes and the picture file."""
    from . import poster

    for role, shape in _text_shapes(slide):
        try:
            hidden = shape.Visible == _MSO_FALSE
        except Exception:  # noqa: BLE001
            hidden = False
        if not hidden:
            return False, f"its {role} still shows in a text box"
    words = _slide_words(slide)
    if not words:
        return True, "its picture covers the whole slide; it has no words"
    said = _ppt_clean(words.spoken())
    if said not in _ppt_clean(getattr(picture, "AlternativeText", "")):
        return False, "its picture's alt text does not have its words"
    notes = _notes_range(slide)
    if notes is not None and said not in _ppt_clean(notes.Text):
        return False, "its notes do not have its words"
    path = (pictures.files.get(number) if pictures is not None else None) or poster.recall(_tag(picture, _TAG_KEY), made=True)
    if path is None:
        return None, "its picture covers the whole slide and no text box shows; the picture file was not read again"
    holds, seen = poster.verify(path, words)
    if holds is False:
        return False, f"the words are not in its picture ({seen})"
    if holds is None:
        return None, f"its picture covers the whole slide and no text box shows; {seen}"
    return True, "its picture covers the whole slide and carries its words; no text box shows"


def _deck_seen(pres: Any, count: int, slides: dict[int, dict[str, Any]],
               pictures: "_DeckPictures | None" = None) -> tuple[bool | None, str]:
    """Read a deck back: its slide count and each slide that was written."""
    now = int(pres.Slides.Count)
    seen = f"{pres.Name} has {now} slide{'s' if now != 1 else ''}"
    verified: bool | None = now == count
    notes, bad = [], []
    for number, content in sorted(slides.items()):
        if number > now:
            continue
        holds, said = _slide_seen(pres.Slides.Item(number), content, pres, pictures, number)
        if holds is False:
            verified = False
            bad.append(f"slide {number}: {said}")
        elif holds is None:
            verified = None if verified else verified
            bad.append(f"slide {number}: {said}")
        elif said and len(notes) < 2:
            notes.append(f"slide {number}: {said}")
    if pictures is not None and pictures.problems:  # asked to carry its words, and it does not
        verified = False
        bad += [f"slide {n}: its words are not in its picture" for n in sorted(pictures.problems)]
    return verified, "; ".join([seen, *(bad + notes)[:4]])


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'s' if n != 1 else ''}"


def _apply_slide_directions(pres: Any, slides: dict[int, dict[str, Any]]) -> None:
    """A slide's own rtl (an Arabic slide in an English deck) after the deck-wide direction."""
    for number, content in slides.items():
        if "rtl" in content:
            for text, _role in _ppt_text_ranges(pres.Slides.Item(number).Shapes):
                _format_ppt_text(text, None, content["rtl"])


def _deck_rtl(pres: Any) -> bool:
    try:
        return pres.LayoutDirection == _PP_DIRECTION_RTL
    except Exception:  # noqa: BLE001 - PowerPoint before 2010
        return False


async def _ppt_update(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    edits = _slides(args, updating=True)
    name, count = _str(args, "presentation"), args.get("slide_count")
    theme, rtl = _ppt_theme(args), args.get("rtl")
    deck_layout = picture_layout(args.get("image_layout"))
    last_edit = max(edits, default=0)
    if count is not None and last_edit > count:
        raise OfficeError(N_("A slide to update is beyond the requested slide count."))
    if not edits and count is None and not theme and rtl is None and not deck_layout:
        raise OfficeError(N_("Give the slide text, slide count, colors, text direction or picture layout to update."))
    if deck_layout:  # a picture placed in this update is laid out the deck-wide way too
        for content in edits.values():
            if "image" in content:
                content.setdefault("image_layout", deck_layout)
    images = await _slide_images(edits, ctx)
    pictures = _DeckPictures(ctx, theme.get("accent"))

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, POWERPOINT, start=False)
        pres = _presentation(app, name)
        original = pres.Slides.Count
        target = count if count is not None else max(original, last_edit)
        if target - original > MAX_SLIDES:
            raise OfficeError(fmt("At most {n} slides can be added at once.", n=MAX_SLIDES))
        if target < original and not args.get("remove_extra"):
            raise OfficeError(fmt("Reducing this presentation to {count} slides requires approval to remove slides.",
                                  count=target))
        _ppt_undo_entry(app)
        side = rtl if rtl is not None else _deck_rtl(pres)  # which side a picture goes beside the text
        laid_out = []
        for number, content in edits.items():
            if number <= original:
                done = _fill_ppt_slide(pres, pres.Slides.Item(number), content, side, pictures, number)
                if done and "image" not in content:
                    laid_out.append(number)
        for number in range(original + 1, target + 1):
            _add_ppt_slide(pres, number, edits.get(number, {}), side, pictures)
        _apply_ppt_style(pres, theme, rtl, target)
        _apply_slide_directions(pres, {n: c for n, c in edits.items() if n <= target})
        for number in range(original, target, -1):
            pres.Slides.Item(number).Delete()
        if deck_layout:  # "make the pictures full screen": every slide's picture, except ones just placed or laid out
            for number in range(1, target + 1):
                if "image" in edits.get(number, {}) or number in laid_out:
                    continue
                if _relayout_slide_picture(pres, pres.Slides.Item(number), side, deck_layout, pictures, number,
                                           None if rtl is None and deck_layout == "poster" else side):
                    laid_out.append(number)
        if rtl is not None and not deck_layout:  # the text's direction changed: posters are drawn again that way
            for number in range(1, target + 1):
                if number in edits or number in laid_out:
                    continue
                slide = pres.Slides.Item(number)
                if any(_tag(s, _TAG_LAYOUT) == "poster" for s in slide.Shapes if getattr(s, "Name", "") == _PP_IMAGE_NAME) \
                        and _relayout_slide_picture(pres, slide, side, "poster", pictures, number, side):
                    laid_out.append(number)
        laid_out = [n for n in laid_out if n <= target and n not in pictures.problems]
        out = {"presentation": pres.Name, "slides": target, "slides_updated": sorted(edits),
               "added": max(0, target - original), "removed": max(0, original - target),
               **_picture_facts(pres, target, pictures)}
        if images:
            out["images"] = images
        if laid_out:
            out["pictures_laid_out"] = sorted(set(laid_out))

        def read() -> tuple[bool | None, str]:
            verified: bool | None
            checked = {n: c for n, c in edits.items() if n <= target}
            for n in laid_out:  # a picture laid out again is read back too
                checked.setdefault(n, {"image_layout": out.get("layouts", {}).get(str(n), "")})
            verified, seen = _deck_seen(pres, target, checked, pictures)
            if rtl is not None:
                holds = _deck_rtl(pres) == bool(rtl)
                seen += f"; text runs {'right to left' if _deck_rtl(pres) else 'left to right'}"
                verified = verified and holds
            if theme:
                scheme = pres.Designs.Item(1).SlideMaster.Theme.ThemeColorScheme
                wrong = [role for role, color in theme.items()
                         if int(scheme.Colors(_THEME_COLORS[role]).RGB) != color]
                seen += f"; theme colours {'not ' + ', '.join(wrong) if wrong else 'as given'}"
                verified = verified and not wrong
            return verified, seen

        out[_READ_BACK] = _look("office.ppt_update", read)
        return out

    data = await _job("PowerPoint", work)
    back = _read_back(data)
    # Say exactly what changed: "Updated" with nothing changed let the model tell the user a job was done.
    changes = []
    if data["slides_updated"]:
        changes.append(f"slides {', '.join(map(str, data['slides_updated']))} edited")
    if data["added"]:
        changes.append(f"{_count(data['added'], 'slide')} added")
    if data["removed"]:
        changes.append(f"{_count(data['removed'], 'slide')} removed")
    how = {"full": "full screen", "poster": "full screen with the slide's words drawn into the picture",
           "beside": "beside the text"}
    layouts = data.get("layouts") or {}
    touched = {n for n, c in edits.items() if "image" in c} | set(data.get("pictures_laid_out") or [])
    if images:
        placed = {layouts.get(str(n), "beside") for n, c in edits.items() if "image" in c}
        changes.append(f"{_count(images, 'picture')} placed" + (f" {how[next(iter(placed))]}" if len(placed) == 1
                       and placed != {"beside"} else ""))
    if data.get("pictures_laid_out"):
        kinds = {layouts.get(str(n), "beside") for n in data["pictures_laid_out"]}
        changes.append(f"pictures on slides {_slide_numbers(data['pictures_laid_out'])} laid out "
                       + (how[next(iter(kinds))] if len(kinds) == 1 else "as asked (data.layouts)"))
    if theme:
        changes.append("colours applied")
    if rtl is not None:
        changes.append("text direction set")
    problems = "".join(f" Slide {n} is NOT a poster: {why}" for n, why in (data.get("not_poster") or {}).items())
    if not changes:
        hint = problems or (" There were no pictures to lay out." if deck_layout else "")
        return SkillResult(False, f"Nothing in {data['presentation']} changed.{hint} Tell the user; don't say it's done.",
                           data)
    said = _layouts_said({k: v for k, v in data.items() if k != "not_poster"},
                         {n for n in touched if layouts.get(str(n)) == "poster"})
    return SkillResult(True, f"Updated {data['presentation']}: {'; '.join(changes)}. It has {data['slides']} slides."
                       + said + (problems + " Tell the user." if problems else ""), data, **back)


def _ppt_update_risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    pictures = _sources_risk(args, ctx)
    if pictures.level == "deny":
        return pictures
    if args.get("remove_extra") and args.get("slide_count") is not None:
        return Risk("confirm", fmt("This can remove slides after slide {count} from the open presentation.",
                                   count=args["slide_count"]), "delete")
    return pictures


_PPT_SAVE_TYPES = ("pptx", "pdf")


async def _ppt_save(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    raw = _str(args, "path")
    target = _save_target(raw, args.get("format"), ctx, _PPT_SAVE_TYPES) if raw else None
    if target:
        _ready_to_write(target[0])
    name = _str(args, "presentation")

    def work(com: ComLayer) -> dict[str, Any]:
        app, _ = _get_app(com, POWERPOINT, start=False)
        pres = _presentation(app, name)
        since = time.time()
        if target is None:
            if not pres.Path:
                raise OfficeError(fmt("{name} has never been saved. Give a path to save it to.", name=pres.Name))
            pres.Save()
            return {"presentation": pres.Name, "path": str(pres.FullName), "format": "same",
                    _READ_BACK: _look("office.ppt_save", lambda: _saved_in_place(pres, "PowerPoint"))}
        path, kind = target
        alerts = app.DisplayAlerts
        app.DisplayAlerts = _PP_ALERTS_NONE
        try:
            pres.SaveAs(str(path), _PP_SAVE_PDF if kind == "pdf" else _PP_SAVE_PPTX)
        finally:
            app.DisplayAlerts = alerts
        return {"presentation": pres.Name, "path": str(path), "format": kind,
                _READ_BACK: _look("office.ppt_save", lambda: _saved_as(pres, path, since, kind == "pptx"))}

    data = await _job("PowerPoint", work, FILE_TIMEOUT_S)
    back = _read_back(data)
    if data["format"] == "same":
        return SkillResult(True, f"Saved {data['presentation']}.", data, **back)
    return SkillResult(True, f"Saved the presentation as {data['format'].upper()} to {data['path']}.", data,
                       **back)


_PPT_SLIDE_NUMBER = {"type": "integer", "minimum": 1}
_PPT_PRESENTATION_PARAM = {"type": "string", "description": "Name of an open presentation. Default: active."}
_PPT_SLIDE_TEXT = {"title": {"type": "string"}, "bullets": {"type": "array", "items": {"type": "string"}},
                   "subtitle": {"type": "string"},
                   "image": {"type": "string", "description": "A local picture for this slide, e.g. one of the paths "
                                                             "images.generate returned. Placed beside the bullets, or "
                                                             "large under the title, unless image_layout says more."},
                   "rtl": {"type": "boolean", "description": "This slide only: right-to-left text, picture on the "
                                                            "left."},
                   "image_layout": {"type": "string", "enum": ["beside", "full", "poster", "auto"],
                                    "description": "This slide only; see the deck's image_layout."}}
_PPT_IMAGE_LAYOUT_PARAM = {
    "type": "string", "enum": ["beside", "full", "poster", "auto"],
    "description": "How every slide's picture and words go together. poster: the picture fills the whole slide "
                   "and the slide's words are drawn INTO the picture (\"the text inside the picture\", \"text as "
                   "part of the image\"); still give title and bullets, Voxling draws exactly those words, so "
                   "the picture itself must have no words. full: the picture fills the whole slide behind the "
                   "slide's text (\"full screen\", \"as the background\"). beside (the default, also auto): "
                   "the picture next to the text."}
_PPT_THEME_PARAM = {"type": "object", "properties": {
    role: {"type": "string", "description": "Six-digit hex color, e.g. #F57C00."} for role in _THEME_COLORS
}}
_PPT_RTL_PARAM = {"type": "boolean", "description": "Use right-to-left paragraph direction and alignment."}


def _describe_pictures(args: dict[str, Any]) -> str:
    slides = args.get("slides") if isinstance(args.get("slides"), list) else []
    n = sum(1 for s in slides if isinstance(s, dict) and s.get("image"))
    return f" and {_count(n, 'picture')}" if n else ""


_add("office.ppt_new",
     "Create a new PowerPoint presentation in one call: every slide with its title, bullets, optional subtitle and "
     "optional image. Give each slide its picture as image (a local path, e.g. images.generate's data.paths[i]) in "
     "this same call, never one picture at a time. image_layout says how picture and words go together (beside, "
     "full, or poster: the words drawn into the picture). Supports right-to-left text and a whole-deck color theme.",
     {"type": "object", "properties": {
         "slides": {"type": "array", "maxItems": MAX_SLIDES, "items": {
             "type": "object", "properties": _PPT_SLIDE_TEXT, "required": ["title"]}},
         "separate": {"type": "boolean", "description": "Only when explicitly asked to create a separate deck."},
         "rtl": _PPT_RTL_PARAM, "theme": _PPT_THEME_PARAM, "image_layout": _PPT_IMAGE_LAYOUT_PARAM},
      "required": ["slides"]},
     _ppt_new,
     lambda a: f"Create a PowerPoint presentation with {len(a.get('slides') or [])} slides{_describe_pictures(a)}.",
     _sources_risk, _prepare_sources)

_add("office.ppt_update",
     "Revise the same open PowerPoint presentation. Set slide text, slide pictures (image on a slide replaces the "
     "picture Voxling put there before), how pictures and words go together (image_layout: beside, full, or "
     "poster with the words drawn into the picture), slide count, right-to-left text, or whole-deck theme colors. "
     "Pictures for several slides go in one call. Use remove_extra when the user asks to remove trailing slides.",
     {"type": "object", "properties": {
         "presentation": _PPT_PRESENTATION_PARAM,
         "slides": {"type": "array", "maxItems": MAX_SLIDES, "items": {"type": "object", "properties": {
             "number": {**_PPT_SLIDE_NUMBER, "description": "Slide to edit. Defaults to the entry's array position."},
             **_PPT_SLIDE_TEXT}}},
         "slide_count": {**_PPT_SLIDE_NUMBER, "description": "Target slide count. Can add blank slides."},
         "theme": _PPT_THEME_PARAM, "rtl": _PPT_RTL_PARAM, "image_layout": _PPT_IMAGE_LAYOUT_PARAM,
         "remove_extra": {"type": "boolean", "description": "Request approval to remove slides after slide_count."}}},
     _ppt_update,
     lambda a: f"Update {a.get('presentation') or 'the open PowerPoint presentation'}{_describe_pictures(a)}.",
     _ppt_update_risk, _prepare_sources)

_add("office.ppt_save",
     "Save a PowerPoint presentation: no path saves it in place; a path saves as pptx or pdf.",
     {"type": "object", "properties": {"path": {"type": "string"}, "format": {"type": "string", "enum": list(_PPT_SAVE_TYPES)},
                                       "presentation": {"type": "string", "description": "Default: the active one."}}},
     _ppt_save,
     lambda a: f"Save {a.get('presentation') or 'the active presentation'}" + (f" to {a['path']}." if a.get("path") else "."),
     _save_risk("PowerPoint", _PPT_SAVE_TYPES))


# =========================================================================== Inserting images


_IMAGE_TYPES = ("png", "jpg", "jpeg", "gif", "bmp", "tif", "tiff")


def _check_image(path: Path) -> None:
    from PIL import Image

    try:
        with Image.open(path, formats=["PNG", "JPEG", "GIF", "BMP", "TIFF"]) as image:
            image.verify()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise OfficeError(fmt("{name} is not a readable image file.", name=path.name)) from None


def _ppt_image_slide(app: Any, pres: Any, number: int | None) -> Any:
    if number is not None:
        if number > pres.Slides.Count:
            raise OfficeError(fmt("The presentation has no slide {number}.", number=number))
        return pres.Slides.Item(number)
    try:
        window = app.ActiveWindow
        if window.Presentation.FullName.casefold() == pres.FullName.casefold():
            try:
                selected = window.Selection.SlideRange
            except Exception:  # noqa: BLE001 - the selection might be text or a shape on the current slide
                return pres.Slides.Item(window.View.Slide.SlideIndex)
            if selected.Count == 1:
                return pres.Slides.Item(selected.Item(1).SlideIndex)
    except Exception:  # noqa: BLE001 - a presentation may be open without a normal view
        pass
    raise OfficeError(N_("Select one slide in PowerPoint or give its slide number."))


def _insert_ppt_image(com: ComLayer, path: Path, args: dict[str, Any]) -> dict[str, Any]:
    app, _ = _get_app(com, POWERPOINT, start=False)
    pres = _presentation(app, _str(args, "presentation"))
    slide = _ppt_image_slide(app, pres, args.get("slide"))
    _ppt_undo_entry(app)
    before = _peek(lambda: int(slide.Shapes.Count))
    width, height = pres.PageSetup.SlideWidth, pres.PageSetup.SlideHeight
    picture = slide.Shapes.AddPicture(str(path), _MSO_FALSE, _MSO_TRUE, 0, 0, -1, -1)
    picture.LockAspectRatio = _MSO_TRUE
    ratio = min(1, width * .60 / picture.Width, height * .60 / picture.Height)
    if ratio < 1:
        picture.Width *= ratio
    picture.Left = (width - picture.Width) / 2
    picture.Top = (height - picture.Height) / 2
    if "alt_text" in args:
        picture.AlternativeText = args["alt_text"]

    def read() -> tuple[bool | None, str]:
        if before is None:
            return None, ""
        now = int(slide.Shapes.Count)
        seen = (f"slide {slide.SlideIndex} now has {now} shapes (was {before}); the picture is "
                f"{float(picture.Width):g} x {float(picture.Height):g} points")
        return now == before + 1, seen

    return {"presentation": pres.Name, "slide": slide.SlideIndex, "path": str(path),
            _READ_BACK: _look("office.add_image", read)}


def _insert_word_image(com: ComLayer, path: Path, args: dict[str, Any]) -> dict[str, Any]:
    app, _ = _get_app(com, WORD, start=False)
    doc = _document(app, _str(args, "document"))
    try:
        insertion = doc.ActiveWindow.Selection.Range.Duplicate
        insertion.Collapse(_WD_COLLAPSE_END)
    except Exception:  # noqa: BLE001 - a document may be open without an editable window
        raise OfficeError(N_("Place the cursor where the picture should go in Word.")) from None
    before = _peek(lambda: int(doc.InlineShapes.Count))
    picture = doc.InlineShapes.AddPicture(str(path), False, True, insertion)
    if "alt_text" in args:
        picture.AlternativeText = args["alt_text"]

    def read() -> tuple[bool | None, str]:
        if before is None:
            return None, ""
        now = int(doc.InlineShapes.Count)
        return now == before + 1, f"{doc.Name} now has {now} pictures in its text (was {before})"

    return {"document": doc.Name, "path": str(path), _READ_BACK: _look("office.add_image", read)}


async def _add_image(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    if args["app"] == "word" and ("slide" in args or "presentation" in args):
        raise OfficeError(N_("Slide and presentation apply to PowerPoint pictures."))
    if args["app"] == "powerpoint" and "document" in args:
        raise OfficeError(N_("Document applies to Word pictures."))
    path = await asyncio.to_thread(_source_file, args["path"], ctx, _IMAGE_TYPES, "Office")
    await asyncio.to_thread(_check_image, path)
    if args["app"] == "powerpoint":
        data = await _job("PowerPoint", lambda com: _insert_ppt_image(com, path, args))
        back = _read_back(data)
        return SkillResult(True, f"Added {path.name} to slide {data['slide']} of {data['presentation']}.", data,
                           **back)
    data = await _job("Word", lambda com: _insert_word_image(com, path, args))
    back = _read_back(data)
    return SkillResult(True, f"Added {path.name} to {data['document']}.", data, **back)


_add("office.add_image",
     "Embed ONE local image file in the selected PowerPoint slide (or slide number) or at the Word cursor. Use the "
     "path returned by image generation. For pictures on several slides use office.ppt_new or office.ppt_update "
     "with an image on each slide instead.",
     {"type": "object", "properties": {
         "app": {"type": "string", "enum": ["powerpoint", "word"]},
         "path": {"type": "string", "description": "Local PNG, JPG, GIF, BMP or TIFF file."},
         "slide": _PPT_SLIDE_NUMBER, "presentation": _PPT_PRESENTATION_PARAM, "document": _DOC_PARAM,
         "alt_text": {"type": "string", "maxLength": 1000}},
      "required": ["app", "path"]},
     _add_image, lambda a: f"Insert {a.get('path')} into {a.get('app')}.", _sources_risk, _prepare_sources)

# The live model's near-misses, seen in use: slide_number, "image" for the path, no app beside a slide number.
_ALIASES = {"slide_number": "slide", "slide_index": "slide", "image": "path", "file": "path", "image_path": "path"}
_APP_NAMES = {"powerpoint": "powerpoint", "power point": "powerpoint", "ppt": "powerpoint", "pptx": "powerpoint",
              "slides": "powerpoint", "presentation": "powerpoint", "word": "word", "docx": "word", "doc": "word",
              "document": "word"}


def _normalize_add_image(args: dict[str, Any]) -> dict[str, Any]:
    for alias, key in _ALIASES.items():
        if alias in args:
            value = args.pop(alias)
            args.setdefault(key, value)
    if isinstance(args.get("slide"), str) and args["slide"].strip().isdigit():
        args["slide"] = int(args["slide"])
    app = args.get("app")
    if isinstance(app, str):
        key = " ".join(app.casefold().replace("microsoft", "").split())
        args["app"] = _APP_NAMES.get(key, key)
    if not args.get("app"):
        if "document" in args:
            args["app"] = "word"
        elif "slide" in args or "presentation" in args:
            args["app"] = "powerpoint"
    return args


_LAYOUT_ALIASES = ("picture_layout", "pictures_layout", "images_layout", "image_style", "picture_style", "layout")


def _normalize_layout(item: dict[str, Any]) -> dict[str, Any]:
    """The picture layout under another name ("picture_layout") or written another way ("Full-screen")."""
    if "image_layout" not in item:
        alias = next((a for a in _LAYOUT_ALIASES if isinstance(item.get(a), str) and picture_layout(item[a])), None)
        if alias:
            item = {**{k: v for k, v in item.items() if k != alias}, "image_layout": item[alias]}
    if isinstance(item.get("image_layout"), str) and picture_layout(item["image_layout"]):
        known = picture_layout(item["image_layout"])
        item = {**item, "image_layout": "beside" if known == "auto" else known}
    return item


def _normalize_slides(args: dict[str, Any]) -> dict[str, Any]:
    """A slide's picture under another name ("image_path", "picture", "path") is its image; so with the layout."""
    if not isinstance(args, dict):
        return args
    args = _normalize_layout(args)
    slides = args.get("slides")
    if isinstance(slides, list):
        fixed = []
        for slide in slides:
            if isinstance(slide, dict) and "image" not in slide:
                alias = next((a for a in ("image_path", "picture", "path") if a in slide), None)
                if alias:
                    slide = {**{k: v for k, v in slide.items() if k != alias}, "image": slide[alias]}
            fixed.append(_normalize_layout(slide) if isinstance(slide, dict) else slide)
        args["slides"] = fixed
    return args


_CHART_ALIASES = {  # names models reach for, mapped to the chart skills' own
    "series_color": "color", "bar_color": "color", "bars_color": "color", "line_color": "color", "fill": "color",
    "fill_color": "color", "colour": "color", "series_colors": "colors", "bar_colors": "colors", "colours": "colors",
    "palette": "colors", "background_color": "background", "chart_background": "background", "bg": "background",
    "background_colour": "background", "font_color": "text_color", "text_colour": "text_color",
    "font_colour": "text_color", "label_color": "text_color", "position": "move_to", "location": "move_to",
    "move": "move_to", "anchor": "move_to", "cell": "move_to", "chart_type": "type", "kind": "type",
    "legend_position": "legend", "show_legend": "legend", "labels": "data_labels", "show_data_labels": "data_labels",
    "name": "chart", "chart_name": "chart", "direction": "move_to", "shift_cols": "shift_columns",
    "columns": "shift_columns", "rows": "shift_rows", "offset_columns": "shift_columns", "offset_rows": "shift_rows",
    "move_columns": "shift_columns", "move_rows": "shift_rows",
    "title_align": "title_position", "title_alignment": "title_position", "title_placement": "title_position",
    "title_location": "title_position", "title_pos": "title_position", "title_place": "title_position",
    "move_title": "title_position", "title_font_size": "title_size", "title_fontsize": "title_size",
    "title_size_pt": "title_size", "title_size_delta": "title_size_change", "title_grow": "title_size_change",
    "title_font_bold": "title_bold", "bold_title": "title_bold",
    "chart_title": "title", "title_text": "title", "x_axis_label": "x_axis_title", "x_title": "x_axis_title",
    "horizontal_axis_title": "x_axis_title", "category_axis_title": "x_axis_title", "x_label": "x_axis_title",
    "y_axis_label": "y_axis_title", "y_title": "y_axis_title", "vertical_axis_title": "y_axis_title",
    "value_axis_title": "y_axis_title", "y_label": "y_axis_title", "label_position": "data_label_position",
    "data_labels_position": "data_label_position", "labels_position": "data_label_position",
    "label_placement": "data_label_position", "data_label_placement": "data_label_position",
    "data_label_location": "data_label_position", "labels_placement": "data_label_position",
    "series_names": "series", "data_series": "series", "series_columns": "series", "value_columns": "series",
    "y_columns": "series", "y": "series", "headers": "series", "fields": "series", "metrics": "series",
    "measures": "series", "data_columns": "series", "columns_to_chart": "series", "series_name": "series",
    "one_per_series": "separate", "each_series": "separate", "split": "separate", "separate_charts": "separate",
    "one_chart_per_series": "separate", "per_series": "separate", "individual": "separate",
    "category_column": "category", "categories": "category", "x": "category", "x_column": "category",
    "label_column": "category", "labels_column": "category", "x_axis": "category",
    "data_range": "range", "source": "range", "source_range": "range", "cells": "range", "data": "range",
}
_TITLE_PARTS = {  # a title given as an object: {"title": {"text": ..., "position": "center", "bold": true}}
    "text": "title", "title": "title", "position": "title_position", "align": "title_position",
    "alignment": "title_position", "placement": "title_position", "location": "title_position",
    "place": "title_position", "size": "title_size", "font_size": "title_size", "fontsize": "title_size",
    "bold": "title_bold", "show": "show_title", "visible": "show_title",
}


def _normalize_chart(args: dict[str, Any]) -> dict[str, Any]:
    """Flatten a nested style object and map near-miss names ({"style": {"series_color": "orange"}})."""
    if not isinstance(args, dict):
        return args
    out: dict[str, Any] = {}
    for key, value in args.items():
        if key in ("style", "format", "formatting", "styles", "options", "changes", "theme") and isinstance(value, dict):
            for inner, v in value.items():
                out.setdefault(_CHART_ALIASES.get(inner, inner), v)
            continue
        if _CHART_ALIASES.get(key, key) == "title" and isinstance(value, dict):
            for inner, v in value.items():
                inner = str(inner).lower()
                if inner in ("font", "style", "format") and isinstance(v, dict):  # {"font": {"size": 18}}
                    for part, w in v.items():
                        name = _TITLE_PARTS.get(str(part).lower())
                        if name in ("title_size", "title_bold"):
                            out.setdefault(name, w)
                elif inner in _TITLE_PARTS:
                    out.setdefault(_TITLE_PARTS[inner], v)
            continue
        if key in ("columns", "column") and (isinstance(value, list) or (
                isinstance(value, str) and not re.fullmatch(r"\s*[+-]?\d+\s*", value))):
            out.setdefault("series", value)  # "columns": ["Debts"] names the columns to chart, not a move
            continue
        out.setdefault(_CHART_ALIASES.get(key, key), value)
    if "series" in out:
        try:
            out["series"] = _series_names(out["series"])
        except OfficeError:  # left as it is: the skill says how many it takes
            pass
        if not out["series"]:
            del out["series"]
    if isinstance(out.get("separate"), (str, int, float)) and not isinstance(out.get("separate"), bool):
        out["separate"] = _flag(out["separate"])
    if isinstance(out.get("range"), list):  # ["A1:A61", "C1:C61"]
        out["range"] = ",".join(str(part) for part in out["range"])
    if isinstance(out.get("title_position"), str):
        try:
            out["title_position"] = title_place(out["title_position"])
        except OfficeError:  # left as it is: the skill says what it can be
            pass
    if isinstance(out.get("data_label_position"), str):
        out["data_label_position"] = label_place(out["data_label_position"])
    if isinstance(out.get("title_size"), str):  # "larger", "+4", "18pt"
        text = out["title_size"].strip().lower()
        number = re.fullmatch(r"([+-]?)\s*(\d+(?:\.\d+)?)\s*(?:pt|points?)?", text)
        if number and number.group(1):
            out.setdefault("title_size_change", float(number.group(1) + number.group(2)))
            del out["title_size"]
        elif number:
            out["title_size"] = float(number.group(2))
        elif text in _SIZE_WORDS:
            out.setdefault("title_size_change", _SIZE_WORDS[text])
            del out["title_size"]
    if isinstance(out.get("data_labels"), str):  # "data_labels": "outside end" is where they go
        text = out["data_labels"].strip().lower()
        shown = text not in ("none", "off", "hide", "hidden", "false", "no")
        if shown and text not in ("on", "show", "shown", "true", "yes", "values"):
            out.setdefault("data_label_position", label_place(text))
        out["data_labels"] = shown
    if isinstance(out.get("legend"), bool):
        out["legend"] = "right" if out["legend"] else "none"
    if isinstance(out.get("size"), str):
        out["size"] = {"big": "large", "bigger": "large", "larger": "large", "smaller": "small",
                       "normal": "medium", "default": "medium"}.get(out["size"].strip().lower(), out["size"].strip().lower())
    if isinstance(out.get("type"), str):
        out["type"] = out["type"].strip().lower().replace(" ", "_").replace("-", "_")
    if isinstance(out.get("chart"), (int, float)) and not isinstance(out["chart"], bool):
        out["chart"] = str(int(out["chart"]))  # "chart": 1 (Gemini's habit): its place on the sheet
    return out


_ARRANGE_ALIASES = {"move_to": "place", "position": "place", "location": "place", "where": "place",
                    "anchor": "place", "start": "place", "direction": "place", "arrangement": "layout",
                    "orientation": "layout", "arrange": "layout", "spacing": "gap", "space": "gap", "margin": "gap",
                    "padding": "gap", "names": "charts", "chart": "charts", "chart_names": "charts",
                    "items": "charts"}


_ARRANGE_PHRASES = ("nexttoeachother", "sidebyside", "besideeachother", "undereachother", "oneundertheother",
                    "oneunderanother", "belowoneanother", "inarow", "inacolumn", "stacked")
_LAYOUT_PHRASE = re.compile(r"(?i)\b(?:put|place|arrange|move|set|them|it|the charts|both|so they are|so they're|"
                            r"and)?\s*(?:next to each other|next to one another|side[- ]by[- ]side|beside each other|"
                            r"one (?:under|below|above|on top of) (?:the other|another)|(?:under|above|below|on top "
                            r"of) each other|stacked|in a (?:row|column)|in one (?:row|column))\b")


def _normalize_arrange(args: dict[str, Any]) -> dict[str, Any]:
    """Names models reach for; "next to each other" given as the place is the layout."""
    if not isinstance(args, dict):
        return args
    out: dict[str, Any] = {}
    for key, value in args.items():
        out.setdefault(_ARRANGE_ALIASES.get(key, key), value)
    if isinstance(out.get("charts"), (str, int, float)) and not isinstance(out["charts"], bool):
        out["charts"] = [n.strip() for n in re.split(r"[,;]", str(out["charts"])) if n.strip()]
    if isinstance(out.get("charts"), list):
        out["charts"] = [str(int(n)) if isinstance(n, (int, float)) and not isinstance(n, bool) else n
                         for n in out["charts"]]
    for key in ("place", "layout"):
        text = out.get(key)
        if isinstance(text, str):
            words = "".join(re.findall(r"[a-z]+", text.lower()))
            said = next((_ARRANGE_LAYOUTS[phrase] for phrase in _ARRANGE_PHRASES if phrase in words), "") or \
                layout_in(text)
            if said:  # "next to each other below the table", "put them side by side"
                if key == "layout" or not isinstance(out.get("layout"), str) or not out["layout"].strip():
                    out["layout"] = said
                if key == "place":
                    out["place"] = " ".join(_LAYOUT_PHRASE.sub(" ", text).split())
                    if not out["place"]:
                        del out["place"]
    if isinstance(out.get("layout"), str):
        try:
            out["layout"] = arrange_layout(out["layout"]) or out["layout"]
        except OfficeError:  # left as it is: the skill says what it can be
            pass
    if isinstance(out.get("size"), str):
        out["size"] = {"big": "large", "bigger": "large", "smaller": "small", "normal": "medium",
                       "default": "medium"}.get(out["size"].strip().lower(), out["size"].strip().lower())
    return out


REGISTRY["office.excel_charts_arrange"].normalize = _normalize_arrange  # type: ignore[attr-defined]
REGISTRY["office.excel_chart"].normalize = _normalize_chart  # type: ignore[attr-defined]
REGISTRY["office.excel_chart_update"].normalize = _normalize_chart  # type: ignore[attr-defined]
REGISTRY["office.add_image"].normalize = _normalize_add_image  # type: ignore[attr-defined]
REGISTRY["office.ppt_new"].normalize = _normalize_slides  # type: ignore[attr-defined]
REGISTRY["office.ppt_update"].normalize = _normalize_slides  # type: ignore[attr-defined]
REGISTRY["office.excel_read"].normalize = (  # type: ignore[attr-defined]
    lambda a: {**{k: v for k, v in a.items() if k != "path"}, "workbook": a["path"]}
    if isinstance(a.get("path"), str) and not a.get("workbook") else a)
REGISTRY["office.word_new"].normalize = (  # type: ignore[attr-defined]
    lambda a: _normalize_word_text(a, has_title=True, has_path=True))
REGISTRY["office.word_append"].normalize = (  # type: ignore[attr-defined]
    lambda a: _normalize_word_text(a, has_title=False, has_path=False))
REGISTRY["office.ppt_update"].normalize = _normalize_slides  # type: ignore[attr-defined]


# =========================================================================== Outlook


def _addresses(value: Any) -> list[str]:
    if value is None:
        return []
    items = value if isinstance(value, list) else re.split(r"[;,]", str(value))
    out = [" ".join(str(v).split()) for v in items if str(v).strip()]
    if len(out) > 100 or any(len(v) > 320 for v in out):
        raise OfficeError(N_("Too many or too long recipients."))
    return out


# An attachment named after an open Office document that was never saved ("Document2", "Book1.xlsx"): the model
# passes the name office.word_new reported. That document is saved first, the way its save skill saves (the folder
# Voxling saves new files in, asking where when the user wants to be asked), and the saved file is attached.
_UNSAVED_KINDS = ((WORD, "Documents", "office.word_save", "document", "docx"),
                  (EXCEL, "Workbooks", "office.excel_save", "workbook", "xlsx"),
                  (POWERPOINT, "Presentations", "office.ppt_save", "presentation", "pptx"))
SAVED_FIRST_KEY = "_saved_first"  # in prepared arguments: [(open document's name, saved path)]


def _file_name_from(text: str) -> str:
    """A file name from a document's first line (its title): letters, digits, spaces and - _ ( ) only."""
    line = next((ln.strip() for ln in re.split(r"[\r\n\v]", text or "") if ln.strip()), "")
    name = re.sub(r"[^\w\s()\-]", "", line, flags=re.UNICODE)
    return " ".join(name.split())[:60].strip()


def _first_slide_title(pres: Any) -> str:
    """A file name from the first slide's title ("" when it has none)."""
    try:
        slide = pres.Slides.Item(1)
        for shape in slide.Shapes:
            if shape.HasTextFrame == _MSO_TRUE and _ppt_text_role(shape) == "title":
                return _file_name_from(str(shape.TextFrame.TextRange.Text)[:200])
    except Exception:  # noqa: BLE001 - the presentation's own name will do
        pass
    return ""


def _unsaved_open(com: ComLayer, wanted: str) -> tuple[str, str, str, str] | None:
    """``(save skill, its document argument, the open document's name, file name)`` for an open Office document
    called ``wanted`` (with or without an extension) that has never been saved; None when there is none."""
    stem = PureWindowsPath(wanted).stem.casefold() if PureWindowsPath(wanted).suffix else wanted.casefold()
    for progid, collection, skill, key, ext in _UNSAVED_KINDS:
        try:
            app = com.active(progid)
        except Exception:  # noqa: BLE001 - not installed, not answering: nothing open there
            app = None
        if app is None:
            continue
        try:
            docs = list(getattr(app, collection))
        except Exception:  # noqa: BLE001
            continue
        for doc in docs:
            name = str(getattr(doc, "Name", "") or "")
            if str(getattr(doc, "Path", "") or "") or name.casefold() != stem:
                continue
            return skill, key, name, _title_file_name(progid, doc, name, ext)
    return None


def _title_file_name(progid: str, doc: Any, name: str, ext: str) -> str:
    """The file name for a never-saved document: from its title ("Financial summary.docx"), else its own name."""
    title = ""
    if progid == WORD:
        try:
            title = _file_name_from(str(doc.Content.Text)[:400])
        except Exception:  # noqa: BLE001 - the document's own name will do
            title = ""
    elif progid == POWERPOINT:
        title = _first_slide_title(doc)  # "Solar power.pptx", not "Presentation1.pptx"
    return f"{title or name}.{ext}"


_ACTIVE_DOC = {WORD: "ActiveDocument", EXCEL: "ActiveWorkbook", POWERPOINT: "ActivePresentation"}


def _never_saved(com: ComLayer, skill: str, wanted: str) -> tuple[str, str, str] | None:
    """(document argument, the open document's name, file name) when the document a save skill would save (the one
    named, else the active one) was never saved; None when it has a file, or nothing is open."""
    for progid, _collection, save_skill, key, ext in _UNSAVED_KINDS:
        if save_skill != skill:
            continue
        if wanted:
            hit = _unsaved_open(com, wanted)
            return (key, hit[2], hit[3]) if hit is not None and hit[0] == skill else None
        app = com.active(progid)
        if app is None:
            return None
        try:
            doc = getattr(app, _ACTIVE_DOC[progid])
            name, folder = str(doc.Name or ""), str(doc.Path or "")
        except Exception:  # noqa: BLE001 - nothing active
            return None
        if folder or not name:
            return None
        return key, name, _title_file_name(progid, doc, name, ext)
    return None


async def open_saved_document(text: str) -> tuple[str, str, str, str] | None:
    """``(save skill, its document argument, the open document's name, its file)`` for an Office document open in
    Word, Excel or PowerPoint that was saved before and is named by ``text`` (its full path, or its name); None when
    there is none (a never-saved one is saved by the draft's own step, ``save_unsaved_attachments``)."""
    text = str(text or "").strip()
    if not text:
        return None
    by_path = bool(PureWindowsPath(text).parent.name)
    want = os.path.normcase(os.path.normpath(text)) if by_path else text.casefold()

    def find(com: ComLayer) -> tuple[str, str, str, str] | None:
        for progid, collection, skill, key, _ext in _UNSAVED_KINDS:
            try:
                app = com.active(progid)
                docs = list(getattr(app, collection)) if app is not None else []
            except Exception:  # noqa: BLE001 - not installed, not answering
                continue
            for doc in docs:
                name, full = str(getattr(doc, "Name", "") or ""), str(getattr(doc, "FullName", "") or "")
                if not str(getattr(doc, "Path", "") or ""):
                    continue
                if (os.path.normcase(os.path.normpath(full)) == want if by_path else
                        want in (name.casefold(), PureWindowsPath(name).stem.casefold())):
                    return skill, key, name, full
        return None

    try:
        return await _job("Office", find)
    except Exception:  # noqa: BLE001 - can't tell
        return None


async def never_saved_file(skill: str, args: dict[str, Any]) -> tuple[str, str, str] | None:
    """For a save without a path (office.word_save, excel_save, ppt_save): (document argument, its open name, a file
    name) when that document has never been saved, so it has no file to save over: the runner then saves it as a
    new file, where Voxling saves new files (the place the user named, or the question where to save). None: it has
    a file (it is saved in place, which asks first), or this can't be told."""
    key = next((k for _p, _c, sk, k, _e in _UNSAVED_KINDS if sk == skill), "")
    if not key or args.get("path"):
        return None
    wanted = str(args.get(key) or "").strip()
    try:
        return await _job("Office", lambda com: _never_saved(com, skill, wanted))
    except Exception:  # noqa: BLE001 - cannot tell: the save goes as before
        return None


async def unsaved_attachment(raw: Any, ctx: SkillContext) -> tuple[str, str, str, str] | None:
    """``(save skill, its document argument, the open document's name, file name)`` when an attachment names a
    document that is open in Office and was never saved; None when it is a file, or nothing open has that name.

    A bare name ("Book1") is the open document's own name, so it means that one also when some folder holds an older
    "Book1.xlsx": looked up as a file it would be the wrong one."""
    text = str(raw or "").strip()
    wanted = PureWindowsPath(text).name
    if not wanted:
        return None
    bare = text == wanted and PureWindowsPath(text).suffix.lower() not in _OPEN_KINDS
    if not bare and await asyncio.to_thread(_is_a_file, text, ctx):
        return None
    try:
        return await _job("Office", lambda com: _unsaved_open(com, wanted))
    except OfficeError:
        return None


# A file saved a moment ago can still be held (a virus scanner, OneDrive, the Office app finishing): it is waited for.
READY_WAIT_S = 6.0
READY_STEP_S = 0.1


async def wait_for_file(path: Any, seconds: float | None = None) -> str:
    """Wait (at most ``seconds``, else ``READY_WAIT_S``) until a file just saved is on disk and can be read:
    "" when it is, else "missing" or "locked"."""

    def look() -> str:
        try:
            with open(path, "rb") as f:
                return "" if f.read(1) else "missing"  # empty: still being written
        except FileNotFoundError:
            return "missing"
        except OSError:
            return "locked"

    end = time.monotonic() + (READY_WAIT_S if seconds is None else seconds)
    while True:
        state = await asyncio.to_thread(look)
        if not state or time.monotonic() >= end:
            if state:
                log.info("the file just saved is still %s", state)
            return state
        await asyncio.sleep(READY_STEP_S)


async def save_unsaved_attachments(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any] | SkillResult:
    """``args`` with every attachment that names a never-saved open Office document replaced by the file it is
    saved to now (``SAVED_FIRST_KEY`` lists them); a ``SkillResult`` when that save must not or could not happen
    (Voxling needs to ask where to save, or the save failed). Practice saves nothing."""
    from voxling.core import save_place

    raws = args.get("attachments")
    if not isinstance(raws, list) or ctx.mode in ("dry-run", "guide"):
        return args
    out = dict(args)
    out["attachments"] = list(raws)
    saved: list[tuple[str, str]] = []
    for i, raw in enumerate(raws):
        hit = await unsaved_attachment(raw, ctx)
        if hit is None:
            continue
        skill, key, doc_name, file_name = hit
        log.info("an attachment is an open document that was never saved; saving it first (%s)", skill)
        await asyncio.to_thread(save_place.as_earlier, ctx.opened_tabs, ctx.settings)
        save_args, held = await save_place.settle(skill, {key: doc_name, "path": file_name}, ctx,
                                                  settings=ctx.settings, mode=ctx.mode)
        if held is not None:
            data = dict(held.get("data") or {})
            data.setdefault("reason", "needs_place" if data.get("needs_place") else "unsaved_document")
            return SkillResult(False, str(held.get("summary") or ""), data, held.get("error"))
        risk = REGISTRY[skill].risk(save_args, ctx)
        if risk.level != "safe":
            message = fmt("{name} is open and was never saved. Save it first, then attach the saved file.",
                          name=doc_name)
            return SkillResult(False, f"Not done: {doc_name} is open and was never saved, and saving it there needs "
                               f"the user's yes ({risk.reason}). Call {skill} with {key}={doc_name!r} and a path, then "
                               "attach data.path of its result.", {"reason": "unsaved_document"}, message)
        result = await REGISTRY[skill].run(save_args, ctx)
        path = result.data.get("path") if isinstance(result.data, dict) else None
        if not result.ok or not path:
            message = fmt("{name} is open and was never saved, and Voxling could not save it.", name=doc_name)
            return SkillResult(False, f"Not done: {doc_name} was never saved and saving it failed: "
                               f"{result.error or result.summary}", {"reason": "unsaved_document"}, message)
        await wait_for_file(path)  # one that stays held is attached as a copy, or refused with the reason
        out["attachments"][i] = str(path)
        saved.append((doc_name, str(path)))
    if saved:
        out[SAVED_FIRST_KEY] = saved
    return out


def _is_a_file(text: str, ctx: SkillContext) -> bool:
    try:
        return ctx.find_existing(text).is_file()
    except Exception:  # noqa: BLE001 - not a file Voxling can find
        return False


def saved_first_note(args: dict[str, Any]) -> str:
    """What the result says about documents saved before attaching (and pops the internal key)."""
    saved = args.pop(SAVED_FIRST_KEY, None) or []
    return "".join(f"{name} had never been saved, so Voxling saved it to {path} first. " for name, path in saved)


async def _prepare_attachments(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any] | SkillResult:
    prepared = await _prepare_sources(await asyncio.to_thread(_made_attachments, args, ctx), ctx)
    return await save_unsaved_attachments(prepared, ctx)


def _made_attachments(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    """An attachment given by the bare name of a file Voxling made in this conversation ("Sales deck.pptx", or
    without its extension) and that is no file Voxling can find by that name: the full path of the one it made."""
    made = [Path(p) for p in getattr(ctx, "made", ()) or () if p]
    raws = args.get("attachments")
    if not made or not isinstance(raws, list):
        return args
    out = None
    for i, raw in enumerate(raws):
        text = str(raw or "").strip().strip("\"'")
        if not text or any(sep in text for sep in ("\\", "/", ":")) or _is_a_file(text, ctx):
            continue
        wanted = text.casefold()
        hits = [p for p in made if wanted in (p.name.casefold(), p.stem.casefold()) and p.is_file()]
        if len({str(p).casefold() for p in hits}) == 1:
            out = out or {**args, "attachments": list(raws)}
            out["attachments"][i] = str(hits[-1])
    return out or args


# =========================================================================== a file open in Office, attached
#
# A file the user (or Voxling) has open in Word, Excel or PowerPoint is in use: the browser's file window then says
# so and takes nothing, and Outlook may not read it either. Before attaching, each Office file is looked for among
# the documents the running Office apps have open (Voxling's own instances included); an open one is attached as a
# copy with the same name, in a folder of Voxling's own (``attach_dir``): Excel and PowerPoint save it with
# SaveCopyAs, which holds edits not saved yet and leaves the open document as it is; Word, which has no
# SaveCopyAs, as a plain copy of the file (the version last saved). Only when no copy can be made is the document
# saved and closed, that one time, and the file itself attached; the result says so.

_OPEN_KINDS: dict[str, str] = {
    **{e: WORD for e in (".docx", ".docm", ".doc", ".dotx", ".dotm", ".rtf", ".odt")},
    **{e: EXCEL for e in (".xlsx", ".xlsm", ".xlsb", ".xls", ".csv", ".ods")},
    **{e: POWERPOINT for e in (".pptx", ".pptm", ".ppt", ".ppsx", ".ppsm", ".pps", ".odp")},
}
_OPEN_COLLECTIONS = {WORD: "Documents", EXCEL: "Workbooks", POWERPOINT: "Presentations"}
# PowerPoint's SaveCopyAs format for each extension (the copy keeps the original's format).
_PP_COPY_FORMATS = {".pptx": 24, ".pptm": 25, ".ppt": 1, ".ppsx": 28, ".ppsm": 29, ".pps": 7}
ATTACH_KEEP_S = 2 * 86400  # copies made for attaching are kept two days (a web upload may still be reading one)


def attach_dir() -> Path:
    """Where copies made for attaching go: the attach folder in Voxling's own data folder."""
    from ..core.config import data_dir

    return data_dir() / "attach"


def fresh_attach_folder() -> Path:
    """A new, empty folder for one attaching's copies (each keeps its own name); old ones are removed."""
    root = attach_dir()
    root.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - ATTACH_KEEP_S
    try:
        for old in root.iterdir():
            try:
                if old.is_dir() and old.stat().st_mtime < cutoff:
                    shutil.rmtree(old, ignore_errors=True)
            except OSError:
                continue
    except OSError:
        pass
    folder = root / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.urandom(3).hex()}"
    folder.mkdir()
    return folder


def plain_copy_for_attach(path: Path) -> Path | None:
    """A copy of ``path`` (same name) in a fresh attach folder; None when the file cannot be read (locked)."""
    try:
        folder = fresh_attach_folder()
        dest = folder / path.name
        shutil.copy2(path, dest)
        return dest
    except OSError as exc:
        log.info("attach: no copy of a file in use could be made (%s)", type(exc).__name__)
        return None


def _open_document(com: ComLayer, path: Path) -> tuple[str, Any] | None:
    """``(app, document)`` when ``path`` is open in the running Word, Excel or PowerPoint; never starts one."""
    progid = _OPEN_KINDS.get(path.suffix.lower())
    if progid is None:
        return None
    try:
        app = com.active(progid)
    except Exception:  # noqa: BLE001 - not installed, not answering: not open there
        return None
    if app is None:
        return None
    try:
        docs = list(getattr(app, _OPEN_COLLECTIONS[progid]))
    except Exception:  # noqa: BLE001 - busy (a dialog open in it): treated as not open; the dialog check follows
        return None
    for doc in docs:
        try:
            if _same_file(str(getattr(doc, "FullName", "") or ""), path):
                return progid, doc
        except Exception:  # noqa: BLE001
            continue
    return None


def _copy_open_document(com: ComLayer, path: Path, folder: Callable[[], Path]) -> dict[str, Any] | None:
    """A copy of ``path`` to attach when it is open in Office (see above); None when it is not open."""
    hit = _open_document(com, path)
    if hit is None:
        return None
    progid, doc = hit
    label = _LABELS[progid]
    out: dict[str, Any] = {"name": path.name, "app": label, "original": str(path)}
    dest = folder() / path.name
    if progid in (EXCEL, POWERPOINT):
        try:
            if progid == POWERPOINT and path.suffix.lower() in _PP_COPY_FORMATS:
                doc.SaveCopyAs(str(dest), _PP_COPY_FORMATS[path.suffix.lower()])
            else:
                doc.SaveCopyAs(str(dest))
        except Exception as exc:  # noqa: BLE001 - a plain copy next
            log.info("attach: %s would not save a copy (%s)", label, type(exc).__name__)
        if dest.is_file() and dest.stat().st_size > 0:
            return {**out, "how": "save_copy", "path": str(dest)}
        try:
            dest.unlink()
        except OSError:
            pass
    try:
        stale = progid == WORD and not bool(doc.Saved)
    except Exception:  # noqa: BLE001
        stale = False
    try:
        shutil.copy2(path, dest)
        return {**out, "how": "copy", "path": str(dest), "stale": stale}
    except OSError as exc:
        log.info("attach: no plain copy of an open %s file (%s)", label, type(exc).__name__)
    # No copy at all: save it and close it, this once, and attach the file itself.
    try:
        if progid == WORD:
            doc.Close(-1)  # wdSaveChanges
        elif progid == EXCEL:
            doc.Close(True)
        else:
            doc.Save()
            doc.Close()
    except Exception as exc:  # noqa: BLE001
        log.info("attach: %s would not save and close the file (%s)", label, type(exc).__name__)
        return {**out, "how": "in_use", "path": str(path)}
    return {**out, "how": "closed", "path": str(path)}


def _attach_com() -> ComLayer | None:
    return com_layer()


# Tests replace this (conftest: never the user's own running Office): the COM layer to look for open documents in.
ATTACH_COM: Callable[[], ComLayer | None] = _attach_com


def ready_to_attach(paths: list[Path], timeout: float = CALL_TIMEOUT_S) -> tuple[list[Path], list[dict[str, Any]]]:
    """``paths`` with each file that is open in Word, Excel or PowerPoint replaced by a copy to attach (see
    above), and what was done for each (``how``: save_copy, copy, closed or in_use). Blocking: call it off the
    event loop. Files of other kinds, and Office files that are not open, are left as they are."""
    office_files = [p for p in paths if p.suffix.lower() in _OPEN_KINDS]
    com = ATTACH_COM() if office_files else None
    if com is None:
        return list(paths), []
    made: list[Path] = []

    def folder() -> Path:
        if not made:
            made.append(fresh_attach_folder())
        return made[0]

    def work() -> list[dict[str, Any] | None]:
        return [_copy_open_document(com, p, folder) for p in office_files]

    try:
        found = com.call(work, timeout)
    except Exception as exc:  # noqa: BLE001 - attaching goes on; the file window's own answer is checked
        log.info("attach: could not check which files are open in Office (%s)", type(exc).__name__)
        return list(paths), []
    swap = {str(p): f for p, f in zip(office_files, found) if f}
    notes = [f for f in found if f]
    if notes:
        log.info("attach: %s", ", ".join(f"open in {f['app']}: {f['how']}" for f in notes))
    return [Path(swap[str(p)]["path"]) if str(p) in swap else p for p in paths], notes


def open_copies_note(notes: list[dict[str, Any]]) -> str:
    """What the result says about files that were open in Office when they were attached."""
    out = []
    for n in notes:
        if n.get("how") in ("save_copy", "copy"):
            out.append(f"{n['name']} is open in {n['app']}, so Voxling attached a copy of it saved just now, with the "
                       "same name; the open document is left as it is.")
            if n.get("stale"):
                out.append(f"{n['app']} had changes to it that are not saved yet, so the copy is the version last "
                           "saved: tell the user.")
        elif n.get("how") == "closed":
            out.append(f"{n['name']} was open in {n['app']} and no copy of it could be made, so Voxling saved it and "
                       "closed it this once, then attached it: tell the user it was closed.")
    return " ".join(out) + (" " if out else "")


def in_use_by_office(notes: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The first file that is open in Office and could be neither copied nor saved and closed."""
    return next((n for n in notes if n.get("how") == "in_use"), None)


FILE_IN_USE = N_('"{name}" is open in {app}, which keeps it locked, and Voxling could not make a copy of it. Save and '
                 "close it there, then ask Voxling to attach it again.")
FILE_IN_USE_ELSEWHERE = N_('"{name}" is open in another program, which keeps it locked, and Voxling could not make a '
                           "copy of it. Close it there, then ask Voxling to attach it again.")


def _outlook_desktop_windows() -> bool:
    """Classic Outlook is installed and set up: OUTLOOK.EXE is registered, it has a mail profile, and the user has
    not switched to the new Outlook (which has no automation)."""
    if sys.platform != "win32":
        return False
    import winreg

    def opens(root: Any, path: str) -> Any:
        try:
            return winreg.OpenKey(root, path)
        except OSError:
            return None

    exe = any(opens(winreg.HKEY_LOCAL_MACHINE, p) for p in (
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\OUTLOOK.EXE",
        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\OUTLOOK.EXE"))
    if not exe:
        return False
    for version in ("16.0", "15.0"):
        base = rf"Software\Microsoft\Office\{version}\Outlook"
        prefs = opens(winreg.HKEY_CURRENT_USER, base + r"\Preferences")
        if prefs is not None:
            try:
                if int(winreg.QueryValueEx(prefs, "UseNewOutlook")[0]) == 1:
                    return False
            except (OSError, ValueError, TypeError):
                pass
        profiles = opens(winreg.HKEY_CURRENT_USER, base + r"\Profiles")
        if profiles is not None:
            try:
                winreg.EnumKey(profiles, 0)
                return True
            except OSError:
                continue
    return False


# Tests replace this: is classic Outlook on this PC set up with an account?
OUTLOOK_DESKTOP: Callable[[], bool] = _outlook_desktop_windows


# The subject of the last draft Voxling opened in Outlook on this PC, to find its compose window again for a
# change (the subject is one of the fields Outlook's security prompt never guards). No email text is kept.
_LAST_OUTLOOK: dict[str, str] = {}
NO_OUTLOOK_DRAFT = N_("Voxling did not find the draft it opened in Outlook, so it changed nothing and opened no new "
                      "draft.")


def outlook_body_html(body: str, rtl: bool = True) -> str:
    """An HTML body for Outlook from light Markdown (``core.mail_markup``): its headings, lists, bold and links, every
    other line a paragraph; each block right to left and aligned right when ``rtl``."""
    from voxling.core.mail_markup import parse, to_html

    way = ' dir="rtl" style="direction:rtl;text-align:right"' if rtl else ""
    return f"<html><body{way}>{to_html(parse(body), rtl, word=True)}</body></html>"


def _outlook_rtl(args: dict[str, Any], body: str) -> bool:
    from voxling.win.input import rtl_text

    if isinstance(args.get("rtl"), bool):
        return bool(args["rtl"]) and bool(body)
    return bool(body) and rtl_text(body)


def _set_outlook_body(mail: Any, body: str, rtl: bool) -> None:
    from voxling.core.mail_markup import parse, structured

    if rtl or structured(parse(body)):
        mail.HTMLBody = outlook_body_html(body, rtl)
    else:
        mail.Body = body.replace("\r\n", "\n").replace("\n", "\r\n")


RTL_UNCHECKED = (" The body is set right to left, but Outlook's security guard keeps Voxling from reading it back: "
                 "tell the user you set it right to left but couldn't check it.")


async def _outlook_draft(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    saved_note = saved_first_note(args)
    if args.get("edit"):
        result = await _outlook_edit(args, ctx)
    else:
        result = await _outlook_draft_inner(args, ctx)
    if saved_note:
        result.summary = saved_note + result.summary
    return result


async def _outlook_draft_inner(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    to, cc, bcc = _addresses(args.get("to")), _addresses(args.get("cc")), _addresses(args.get("bcc"))
    given = mail_subject.missing(args, ctx)
    subject = given or str(args.get("subject") or "")
    body = str(args.get("body") or "")
    if len(subject) > 1000 or len(body) > MAX_DOC_CHARS:
        raise OfficeError(N_("The subject or the message is too long."))
    files = []
    for raw in args.get("attachments") or []:
        try:
            p = await asyncio.to_thread(ctx.find_existing, str(raw))
        except AmbiguousFileName:
            raise OfficeError(N_("More than one file in the current File Explorer folder matches that name. Give a full path.")) from None
        except UnsafePath as exc:
            raise OfficeError(exc.message) from None
        except ValueError:
            raise OfficeError(N_("An attachment path is empty.")) from None
        if not await asyncio.to_thread(p.is_file):
            raise OfficeError(fmt("There is no file to attach at {path}.", path=str(p)))
        _refuse_secret(p)  # a draft is one click from being sent
        files.append(p)
    # A file open in Word, Excel or PowerPoint goes in as a copy (it may be locked, or hold edits not saved yet).
    files, open_notes = await asyncio.to_thread(ready_to_attach, files)
    stuck = in_use_by_office(open_notes)
    if stuck is not None:
        message = fmt(FILE_IN_USE, name=stuck["name"], app=stuck["app"])
        return SkillResult(False, f"Not done: {stuck['name']} is open in {stuck['app']}, which keeps it locked, and "
                           "no copy of it could be made. No draft was opened. Tell the user to save and close it "
                           "there, then ask again.", {"draft_state": "not_displayed", "reason": "file_in_use"},
                           error=message)
    copied_note = open_copies_note(open_notes)

    rtl = _outlook_rtl(args, body)
    display_error = N_("Outlook may have opened the draft. Check the compose window before opening another.")
    unverified = SkillResult(False, display_error, {"draft_state": "uncertain"}, error=display_error)

    def work(com: ComLayer) -> SkillResult:
        try:
            app, _ = _get_app(com, OUTLOOK, start=True)
        except Exception as exc:  # noqa: BLE001
            if com.hresult(exc) in _NOT_INSTALLED:
                message = N_("Classic Outlook is unavailable. No compose window was opened.")
                return SkillResult(False, message, {"draft_state": "unavailable"}, error=message)
            message = exc.message if isinstance(exc, OfficeError) else _explain(com, exc, "Outlook")
            return SkillResult(False, message, {"draft_state": "not_displayed"}, error=message)

        try:
            mail = app.CreateItem(0)  # olMailItem
            if to:
                mail.To = "; ".join(to)
            if cc:
                mail.CC = "; ".join(cc)
            if bcc:
                mail.BCC = "; ".join(bcc)
            mail.Subject = subject
            if body:
                _set_outlook_body(mail, body, rtl)
            for p in files:
                try:
                    mail.Attachments.Add(str(p))
                except Exception:  # noqa: BLE001 - locked by another program: its copy, once
                    copy = plain_copy_for_attach(p)
                    if copy is None:
                        message = fmt(FILE_IN_USE_ELSEWHERE, name=p.name)
                        try:
                            mail.Close(1)  # olDiscard: the draft was never shown
                        except Exception:  # noqa: BLE001
                            pass
                        return SkillResult(False, f"Not done: Outlook could not read {p.name}; it is probably open "
                                           "in another program that keeps it locked, and no copy of it could be "
                                           "made. No draft was opened. Tell the user to close it there, then ask "
                                           "again.", {"draft_state": "not_displayed", "reason": "file_in_use"},
                                           error=message)
                    mail.Attachments.Add(str(copy))
        except Exception as exc:  # noqa: BLE001
            message = _explain(com, exc, "Outlook")
            return SkillResult(False, message, {"draft_state": "not_displayed"}, error=message)

        try:
            mail.Display(False)  # create one compose window once all fields are ready
        except Exception as exc:  # noqa: BLE001 - Outlook may have displayed it before returning an error
            log.warning("Outlook draft display failed: %s", type(exc).__name__)
            return unverified
        data = {"to": len(to), "cc": len(cc), "bcc": len(bcc), "attachments": len(files)}

        def read() -> tuple[bool | None, str]:
            # Only what Outlook's security prompt never guards: not the recipients, not the body.
            sent, now_subject, attached = bool(mail.Sent), str(mail.Subject or ""), int(mail.Attachments.Count)
            seen = (f"the draft is {'sent' if sent else 'not sent'}; its subject reads {_excerpt(now_subject)!r}; "
                    f"{attached} attachment{'s' if attached != 1 else ''}")
            return not sent and now_subject.strip() == subject.strip() and attached == len(files), seen

        verified, seen = _look("office.outlook_draft", read)
        _LAST_OUTLOOK["subject"] = subject
        if rtl:
            data["direction"] = "unchecked"
        return SkillResult(True, copied_note + (mail_subject.note(given) if given else "")
                           + "The draft email is open in Outlook for the user to review. It has not been sent." + (RTL_UNCHECKED if rtl else ""), data, verified=verified, seen=seen)

    try:
        return await _job("Outlook", work)
    except OfficeError:
        return unverified  # the COM worker can still finish and display the draft after a timeout


async def _outlook_edit(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    """Change the draft Voxling opened in Outlook on this PC, in its own compose window (found by its subject,
    else the only unsent email being written): body, subject, recipients, files, direction. Never a new draft."""
    to, cc, bcc = _addresses(args.get("to")), _addresses(args.get("cc")), _addresses(args.get("bcc"))
    subject = args.get("subject")
    body = args.get("body")
    rtl = _outlook_rtl(args, str(body or ""))
    if args.get("rtl") and body is None:
        return SkillResult(False, "Not changed: to make an Outlook draft right to left, pass the whole body again "
                           "with rtl true (Voxling cannot read the body back from Outlook).",
                           {"reason": "needs_body", "edit": True}, error=NO_OUTLOOK_DRAFT)
    files = []
    for raw in args.get("attachments") or []:
        try:
            p = await asyncio.to_thread(ctx.find_existing, str(raw))
        except (AmbiguousFileName, UnsafePath, ValueError):
            raise OfficeError(N_("An attachment path is empty.")) from None
        if not await asyncio.to_thread(p.is_file):
            raise OfficeError(fmt("There is no file to attach at {path}.", path=str(p)))
        _refuse_secret(p)
        files.append(p)
    files, _notes = await asyncio.to_thread(ready_to_attach, files)
    last = _LAST_OUTLOOK.get("subject")

    def work(com: ComLayer) -> SkillResult:
        missing = SkillResult(False, "Not changed: the draft Voxling opened is not open in Outlook any more. No new "
                              "draft was opened. Ask the user whether to open a new one.",
                              {"reason": "no_compose", "edit": True}, error=NO_OUTLOOK_DRAFT)
        try:
            app, _ = _get_app(com, OUTLOOK, start=False)
        except Exception:  # noqa: BLE001 - not open: nothing to change
            return missing
        target, unsent = None, []
        try:
            count = int(app.Inspectors.Count)
        except Exception:  # noqa: BLE001
            count = 0
        for i in range(count, 0, -1):
            try:
                item = app.Inspectors.Item(i).CurrentItem
                if int(getattr(item, "Class", 0)) != 43 or bool(item.Sent):  # olMail
                    continue
            except Exception:  # noqa: BLE001
                continue
            unsent.append(item)
            if last is not None and str(item.Subject or "").strip() == str(last).strip():
                target = item
                break
        if target is None and len(unsent) == 1:
            target = unsent[0]
        if target is None:
            return missing
        try:
            if to:
                target.To = "; ".join(to)
            if cc:
                target.CC = "; ".join(cc)
            if bcc:
                target.BCC = "; ".join(bcc)
            # A text written into a draft without a subject gets one; a subject that is there ("RE: ..." too) stays.
            there = " ".join(str(target.Subject or "").split())
            new_subject, given = mail_subject.for_edit(args, ctx, there, translates=mail_subject.translating(ctx))
            if new_subject is not None:
                target.Subject = str(new_subject)
            if body is not None:
                _set_outlook_body(target, str(body), rtl)
            for p in files:
                target.Attachments.Add(str(p))
        except Exception as exc:  # noqa: BLE001
            message = _explain(com, exc, "Outlook")
            return SkillResult(False, message, {"reason": "failed", "edit": True}, error=message)
        now_subject = str(target.Subject or "")
        if new_subject is not None:
            _LAST_OUTLOOK["subject"] = str(new_subject)
        checked = new_subject is None or now_subject.strip() == str(new_subject).strip()
        data: dict[str, Any] = {"edit": True, "attachments": int(target.Attachments.Count)}
        summary = "Changed the draft already open in Outlook; no new draft was opened. It has not been sent."
        if given:
            summary += " " + mail_subject.note(given).strip()
        elif subject is not None and new_subject is None and str(subject).strip() != there:
            summary += " " + mail_subject.kept_note(there).strip()
        if rtl:
            data["direction"] = "unchecked"
            summary += RTL_UNCHECKED
        return SkillResult(True, summary, data, verified=None if rtl or body is not None else checked,
                           seen=f"its subject reads {_excerpt(now_subject)!r}")

    try:
        return await _job("Outlook", work)
    except OfficeError as exc:
        return SkillResult(False, exc.message, {"reason": "failed", "edit": True}, error=exc.message)


def _describe_draft(args: dict[str, Any]) -> str:
    if args.get("edit"):
        return "Change the draft Voxling opened in Outlook, without sending it."
    to = ", ".join(_safe_addresses(args.get("to"))) or "no one yet"
    subject = args.get("subject")
    extra = f" with the subject \"{subject}\"" if subject else ""
    n = len(args.get("attachments") or [])
    files = f" and {n} attachment{'s' if n != 1 else ''}" if n else ""
    return f"Open a draft email to {to}{extra}{files} in Outlook, without sending it."


def _safe_addresses(value: Any) -> list[str]:
    try:
        return _addresses(value)
    except OfficeError:
        return []


_add("office.outlook_draft",
     "Draft one Outlook email. Opens one filled email draft in Classic Outlook: pass the finished message as body in "
     "this call. Recipients are optional. edit=true changes the draft already open instead. It is never sent here.",
     {"type": "object", "properties": {
         "to": {"type": "array", "items": {"type": "string"},
                "description": "Addresses, or names as the user said them (\"Sara\"): Voxling takes a name's address "
                               "from the user's people list. Never an address you made up."},
         "cc": {"type": "array", "items": {"type": "string"}},
         "bcc": {"type": "array", "items": {"type": "string"}},
         "subject": {"type": "string", "description": mail_subject.FIELD_EDIT},
         "body": {"type": "string", "description": "Light Markdown (## heading, - points, **bold**), any length."},
         "attachments": {"type": "array", "items": {"type": "string"},
                         "description": "Full paths of the files (a file Voxling just made: data.path of its result)."},
         "edit": {"type": "boolean",
                  "description": "true: change the draft Voxling already opened instead of opening a new one (only "
                                 "the fields given)."},
         "rtl": {"type": "boolean",
                 "description": "A right-to-left body (an Arabic body is by default)."}}},
     _outlook_draft, _describe_draft, _sources_risk, _prepare_attachments)

from . import recipients  # noqa: E402 - after the skill it serves is registered

# "Email Sara": her address from the user's people list. A name the list does not have stays as it was said, for
# Outlook's own address book.
recipients.serve("office.outlook_draft", keep_unknown=True)


# =========================================================================== reading presentations and documents
#
# The text comes out of the file format itself: .pptx and .docx are zip packages of XML, read here with
# ``zipfile`` and ``ElementTree`` (no Office needed, nothing shown, macros never run). Office is used only for
# what needs it: a copy the user has open (it may have unsaved changes) and the old .ppt/.doc formats.
# PowerPoint hands over an open presentation as a temporary .pptx copy (``SaveCopyAs``, deleted right after);
# Word hands over its document as Flat OPC XML (``WordOpenXML``). Neither touches the user's file.

READ_MAX_SLIDES = 200
READ_MAX_CHARS = 60_000
READ_MAX_BLOCKS = 5_000
_MAX_PACKAGE_BYTES = 300 * 1024 * 1024
_MAX_PART_BYTES = 60 * 1024 * 1024
_MAX_READ_BYTES = 400 * 1024 * 1024  # all parts of one read together: one big part listed 200 times stops here
_MAX_DEPTH = 64  # nested groups or content controls followed; Office nests a handful
_PP_SAVE_PPTX_COPY = 24

_PPT_READ_TYPES = ("pptx", "pptm", "ppsx", "ppsm", "potx", "potm", "ppt", "pps", "pot", "odp")
_PPT_XML_TYPES = ("pptx", "pptm", "ppsx", "ppsm", "potx", "potm")
_WORD_READ_TYPES = ("docx", "docm", "dotx", "dotm", "doc", "dot", "rtf", "odt")
_WORD_XML_TYPES = ("docx", "docm", "dotx", "dotm")

_NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "pkg": "http://schemas.microsoft.com/office/2006/xmlPackage",
}


def _q(tag: str) -> str:
    prefix, local = tag.split(":")
    return f"{{{_NS[prefix]}}}{local}"


class _DoctypeRefused(Exception):
    pass


class _NoDoctype(ET.TreeBuilder):
    """Office never writes a DOCTYPE, and entities can only be declared in one: any DOCTYPE, wherever it is
    (after kilobytes of comments, in UTF-16), stops the parse before an entity can be expanded."""

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise _DoctypeRefused()


def _parse_xml(data: bytes | str, name: str) -> ET.Element:
    raw = data.encode("utf-8", "replace") if isinstance(data, str) else data
    parser = ET.XMLParser(target=_NoDoctype())
    try:
        parser.feed(raw)
        return parser.close()
    except _DoctypeRefused:
        raise OfficeError(fmt("{name} contains XML that Voxling does not read.", name=name)) from None
    except ET.ParseError:
        raise OfficeError(fmt("{name} is damaged; its text could not be read.", name=name)) from None


class _Package:
    """An Office Open XML package (.pptx, .docx ...), read with size limits."""

    def __init__(self, path: Path) -> None:
        self.name = path.name
        try:
            too_big = path.stat().st_size > _MAX_PACKAGE_BYTES
        except OSError:
            raise OfficeError(fmt("{name} could not be read.", name=path.name)) from None
        if too_big:
            raise OfficeError(fmt("{name} is too large to read (over 300 MB).", name=path.name))
        try:
            self.zip = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, OSError):
            # A password-protected Office file is not a zip package either.
            raise OfficeError(fmt("{name} could not be read: it is damaged, protected with a password, or not "
                                  "really this kind of file.", name=path.name)) from None
        self.read_bytes = 0

    def close(self) -> None:
        self.zip.close()

    def xml(self, part: str | None) -> ET.Element | None:
        if not part:
            return None
        try:
            info = self.zip.getinfo(part)
        except KeyError:
            return None
        if info.file_size > _MAX_PART_BYTES or self.read_bytes + info.file_size > _MAX_READ_BYTES:
            raise OfficeError(fmt("{name} is too large to read.", name=self.name))
        try:
            # never more than the limit, whatever the header says, decompressed a little at a time (a
            # forged BZIP2 or LZMA part would otherwise grow in memory before any check)
            data = read_member(self.zip, info, _MAX_PART_BYTES)
        except ZipLimitError:
            raise OfficeError(fmt("{name} is damaged; its text could not be read.", name=self.name)) from None
        self.read_bytes += len(data)
        if len(data) > _MAX_PART_BYTES or self.read_bytes > _MAX_READ_BYTES:
            raise OfficeError(fmt("{name} is too large to read.", name=self.name))
        return _parse_xml(data, self.name)

    def rels(self, part: str) -> dict[str, tuple[str, str]]:
        """``{id: (type, target part)}`` for a part's internal relationships."""
        folder, base = posixpath.split(part)
        root = self.xml(posixpath.join(folder, "_rels", base + ".rels"))
        out: dict[str, tuple[str, str]] = {}
        if root is None:
            return out
        for rel in root.iterfind("rel:Relationship", _NS):
            if rel.get("TargetMode") == "External":
                continue
            target = rel.get("Target") or ""
            target = target[1:] if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
            out[rel.get("Id") or ""] = (rel.get("Type") or "", target)
        return out

    def main_part(self) -> str | None:
        for typ, target in self.rels("").values():
            if typ.endswith("/officeDocument"):
                return target
        return None


# ------------------------------------------------------------------ PowerPoint XML


def _drawing_text(tx_body: ET.Element | None) -> str:
    """The paragraphs of a DrawingML text body, one per line."""
    if tx_body is None:
        return ""
    lines = []
    for para in tx_body.iterfind("a:p", _NS):
        parts = []
        for node in para:
            if node.tag in (_q("a:r"), _q("a:fld")):
                t = node.find("a:t", _NS)
                if t is not None and t.text:
                    parts.append(t.text)
            elif node.tag == _q("a:br"):
                parts.append("\n")
        line = "".join(parts).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def _table_rows(tbl: ET.Element) -> list[list[str]]:
    return [[_drawing_text(tc.find("a:txBody", _NS)).replace("\n", " ") for tc in tr.iterfind("a:tc", _NS)]
            for tr in tbl.iterfind("a:tr", _NS)]


def _shape_texts(tree: ET.Element | None, titles: list[str], bodies: list[str], *, notes: bool = False,
                 depth: int = 0) -> None:
    """Text of every shape in reading order (the order of the shape tree), groups and tables included."""
    if tree is None or depth > _MAX_DEPTH:  # a crafted file nesting thousands of groups is not followed down
        return
    for child in tree:
        tag = child.tag
        if tag == _q("mc:AlternateContent"):
            choice = child.find("mc:Choice", _NS)
            _shape_texts(choice, titles, bodies, notes=notes, depth=depth + 1)
        elif tag == _q("p:grpSp"):
            _shape_texts(child, titles, bodies, notes=notes, depth=depth + 1)
        elif tag == _q("p:sp"):
            ph = child.find("p:nvSpPr/p:nvPr/p:ph", _NS)
            kind = ph.get("type", "body") if ph is not None else None
            if notes and kind != "body":
                continue  # a notes page also holds the slide image, number, header and footer
            if kind in ("sldNum", "dt", "ftr", "hdr"):
                continue
            text = _drawing_text(child.find("p:txBody", _NS))
            if text:
                (titles if kind in ("title", "ctrTitle") else bodies).append(text)
        elif tag == _q("p:graphicFrame") and not notes:
            tbl = child.find(".//a:tbl", _NS)
            if tbl is not None:
                rows = [" | ".join(cells) for cells in _table_rows(tbl) if any(cells)]
                if rows:
                    bodies.append("\n".join(rows))


def pptx_slides(path: Path, first: int = 1) -> tuple[list[dict[str, Any]], int]:
    """``(slides from number `first`, total slides)``; each ``{number, title, text, notes[, hidden]}``.

    Reads at most ``READ_MAX_SLIDES`` + 1 slides (one more tells the caller there is more).
    """
    pkg = _Package(path)
    try:
        main = pkg.main_part()
        pres = pkg.xml(main)
        if pres is None or pres.tag != _q("p:presentation"):
            raise OfficeError(fmt("{name} is not a presentation Voxling can read.", name=path.name))
        rels = pkg.rels(main)
        ids = pres.findall("p:sldIdLst/p:sldId", _NS)
        out: list[dict[str, Any]] = []
        for number, sid in enumerate(ids, 1):
            if number < first:
                continue
            if len(out) > READ_MAX_SLIDES:
                break
            target = rels.get(sid.get(_q("r:id")) or "", ("", ""))[1]
            slide = pkg.xml(target)
            if slide is None:
                continue
            titles: list[str] = []
            bodies: list[str] = []
            _shape_texts(slide.find("p:cSld/p:spTree", _NS), titles, bodies)
            notes: list[str] = []
            for typ, part in pkg.rels(target).values():
                if typ.endswith("/notesSlide"):
                    page = pkg.xml(part)
                    if page is not None:
                        _shape_texts(page.find("p:cSld/p:spTree", _NS), [], notes, notes=True)
            item: dict[str, Any] = {"number": number, "title": " / ".join(titles), "text": "\n".join(bodies),
                                    "notes": "\n".join(notes)}
            if slide.get("show") == "0":
                item["hidden"] = True
            out.append(item)
        return out, len(ids)
    finally:
        pkg.close()


# ------------------------------------------------------------------ Word XML


def _style_levels(styles: ET.Element | None) -> dict[str, int]:
    """styleId -> 0 (Title) or a heading level 1-9, following ``basedOn`` for custom heading styles.

    List styles (numbering set in the style, like "List Bullet") map to -1.
    """
    if styles is None:
        return {}
    own: dict[str, int | None] = {}
    based: dict[str, str] = {}
    for style in styles.iterfind("w:style", _NS):
        if style.get(_q("w:type")) not in (None, "paragraph"):
            continue
        sid = style.get(_q("w:styleId")) or ""
        name_el = style.find("w:name", _NS)
        name = (name_el.get(_q("w:val")) if name_el is not None else "") or ""
        name = name.strip().casefold()
        level: int | None = None
        m = re.fullmatch(r"heading\s*([1-9])", name)
        if m:
            level = int(m.group(1))
        elif name == "title":
            level = 0
        else:
            outline = style.find("w:pPr/w:outlineLvl", _NS)
            if outline is not None and (outline.get(_q("w:val")) or "").isdigit() and int(outline.get(_q("w:val"))) < 9:
                level = int(outline.get(_q("w:val"))) + 1
            elif style.find("w:pPr/w:numPr", _NS) is not None or name.startswith(("list bullet", "list number")):
                level = -1
        own[sid] = level
        base = style.find("w:basedOn", _NS)
        if base is not None and base.get(_q("w:val")):
            based[sid] = base.get(_q("w:val"))
    out: dict[str, int] = {}
    for sid in own:
        cur, seen = sid, set()
        while cur and cur not in seen:
            seen.add(cur)
            if own.get(cur) is not None:
                out[sid] = own[cur]  # type: ignore[assignment]
                break
            cur = based.get(cur, "")
    return out


_W_SKIP = None  # filled lazily: subtrees whose text is not part of the document as shown


def _w_text(node: ET.Element) -> str:
    global _W_SKIP
    if _W_SKIP is None:
        _W_SKIP = {_q("mc:Fallback"), _q("w:del"), _q("w:moveFrom"), _q("w:instrText"), _q("w:delText"),
                   _q("w:rPr"), _q("w:pPr")}
    parts: list[str] = []
    t_tag, tab, br, cr, hyphen, para = _q("w:t"), _q("w:tab"), _q("w:br"), _q("w:cr"), _q("w:noBreakHyphen"), _q("w:p")

    def walk(el: ET.Element, depth: int) -> None:
        for child in el:
            tag = child.tag
            if tag in _W_SKIP:
                continue
            if tag == t_tag:
                parts.append(child.text or "")
            elif tag == tab:
                parts.append("\t")
            elif tag in (br, cr):
                parts.append("\n")
            elif tag == hyphen:
                parts.append("-")
            else:
                if tag == para and depth < 50:
                    parts.append("\n")  # a paragraph in a text box inside this one
                if depth < 50:
                    walk(child, depth + 1)

    walk(node, 0)
    return "".join(parts).strip()


def _w_blocks(body: ET.Element | None, levels: dict[str, int], out: list[dict[str, Any]], depth: int = 0) -> None:
    if body is None or depth > _MAX_DEPTH:
        return
    for child in body:
        if len(out) > READ_MAX_BLOCKS:
            return
        tag = child.tag
        if tag == _q("w:p"):
            text = _w_text(child)
            if not text:
                continue
            ppr = child.find("w:pPr", _NS)
            level = None
            if ppr is not None:
                style = ppr.find("w:pStyle", _NS)
                if style is not None:
                    level = levels.get(style.get(_q("w:val")) or "")
                outline = ppr.find("w:outlineLvl", _NS)
                if level is None and outline is not None and (outline.get(_q("w:val")) or "").isdigit():
                    val = int(outline.get(_q("w:val")))
                    level = val + 1 if val < 9 else None
                if level == -1 or level is None and ppr.find("w:numPr", _NS) is not None:
                    text, level = "- " + text, None
            out.append({"heading": level, "text": text} if level is not None else {"text": text})
        elif tag == _q("w:tbl"):
            rows = []
            for tr in child.iterfind("w:tr", _NS):
                cells = [" ".join(_w_text(p) for p in tc.iter(_q("w:p")) if _w_text(p))
                         for tc in tr.iterfind("w:tc", _NS)]
                if any(cells):
                    rows.append(cells)
            if rows:
                out.append({"table": rows})
        elif tag == _q("w:sdt"):
            _w_blocks(child.find("w:sdtContent", _NS), levels, out, depth + 1)
        elif tag == _q("mc:AlternateContent"):
            _w_blocks(child.find("mc:Choice", _NS), levels, out, depth + 1)


def docx_blocks(path: Path) -> list[dict[str, Any]]:
    """Paragraphs (with heading levels), list items and tables of a .docx file, in order."""
    pkg = _Package(path)
    try:
        main = pkg.main_part()
        doc = pkg.xml(main)
        if doc is None or doc.tag != _q("w:document"):
            raise OfficeError(fmt("{name} is not a document Voxling can read.", name=path.name))
        styles = None
        for typ, part in pkg.rels(main).values():
            if typ.endswith("/styles"):
                styles = pkg.xml(part)
        out: list[dict[str, Any]] = []
        _w_blocks(doc.find("w:body", _NS), _style_levels(styles), out)
        return out
    finally:
        pkg.close()


def flat_opc_blocks(xml: str, name: str) -> list[dict[str, Any]]:
    """The same from Word's Flat OPC XML (``Document.WordOpenXML``)."""
    if len(xml) > _MAX_PART_BYTES:
        raise OfficeError(fmt("{name} is too large to read.", name=name))
    root = _parse_xml(xml, name)
    doc = styles = None
    for part in root.iterfind("pkg:part", _NS):
        data = part.find("pkg:xmlData", _NS)
        if data is None or not len(data):
            continue
        pname = part.get(_q("pkg:name")) or ""
        if pname == "/word/document.xml":
            doc = data[0]
        elif pname == "/word/styles.xml":
            styles = data[0]
    if doc is None:
        raise OfficeError(fmt("{name} could not be read.", name=name))
    out: list[dict[str, Any]] = []
    _w_blocks(doc.find("w:body", _NS), _style_levels(styles), out)
    return out


# ------------------------------------------------------------------ limits


def _clip(text: str, budget: int) -> str:
    """``text`` cut to at most ``budget`` characters, the cut marked " [...]"."""
    if len(text) <= budget:
        return text
    return text[:budget - 6].rstrip() + " [...]" if budget >= 12 else ""


def cap_slides(slides: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int, bool]:
    """At most ``READ_MAX_SLIDES`` slides and ``READ_MAX_CHARS`` characters: ``(slides, characters, cut)``."""
    out, used, cut = [], 0, len(slides) > READ_MAX_SLIDES
    for slide in slides[:READ_MAX_SLIDES]:
        # Resume at the first unread slide. Clipping the end of a page
        # and advancing past that slide used to lose its remaining notes.
        size = sum(len(slide.get(k) or "") for k in ("title", "text", "notes"))
        if out and used + size > READ_MAX_CHARS:
            cut = True
            break
        item = dict(slide)
        for key in ("title", "text", "notes"):
            text = item.get(key) or ""
            if used + len(text) > READ_MAX_CHARS:
                text, cut = _clip(text, READ_MAX_CHARS - used), True
            used += len(text)
            if text:
                item[key] = text
            else:
                item.pop(key, None)
        out.append(item)
    return out, used, cut


def cap_blocks(blocks: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int, bool]:
    out, used, cut = [], 0, len(blocks) > READ_MAX_BLOCKS
    for block in blocks[:READ_MAX_BLOCKS]:
        if used >= READ_MAX_CHARS:
            cut = True
            break
        if "table" in block:
            rows = []
            for row in block["table"]:
                size = sum(len(c) for c in row)
                if used + size > READ_MAX_CHARS:
                    cut = True
                    break
                rows.append(row)
                used += size
            if rows:
                out.append({**block, "table": rows})
            continue
        text = block["text"]
        if used + len(text) > READ_MAX_CHARS:
            text, cut = _clip(text, READ_MAX_CHARS - used), True
            if not text:
                break
        used += len(text)
        out.append({**block, "text": text})
    return out, used, cut


# ------------------------------------------------------------------ where the text comes from


_PROGID_INSTALLED: dict[str, bool] = {}


def office_installed(progid: str) -> bool:
    """Is this Office app registered on the PC? (Registry only; nothing is started.)"""
    if progid not in _PROGID_INSTALLED:
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, progid + "\\CLSID"):
                _PROGID_INSTALLED[progid] = True
        except (ImportError, OSError):
            _PROGID_INSTALLED[progid] = False
    return _PROGID_INSTALLED[progid]


def _app_running(progid: str) -> bool:
    try:
        return process_running(_IMAGES[progid])
    except Exception:  # noqa: BLE001 - not on Windows: no Office either
        return False


def _ppt_copy_of_open(com: ComLayer, name: str | None, path: Path | None, copy: Path) -> dict[str, Any] | None:
    """A presentation the user has open, as a temporary .pptx copy. None when ``path`` is not open."""
    app = _open_app(com, POWERPOINT)
    if app is None:
        if path is not None:
            return None
        raise OfficeError(N_("PowerPoint is not open. Give the path of the presentation to read."))
    if path is not None:
        pres = next((p for p in app.Presentations if _same_file(p.FullName, path)), None)
        if pres is None:
            return None
    else:
        pres = _presentation(app, name)
    pres.SaveCopyAs(str(copy), _PP_SAVE_PPTX_COPY)  # the open one is not changed
    return {"name": pres.Name}


def _ppt_copy_of_file(com: ComLayer, path: Path, copy: Path) -> dict[str, Any]:
    """An old-format presentation opened read-only without a window, copied to .pptx, then closed."""
    app = _open_app(com, POWERPOINT)
    # Not started here when it already runs hidden, with nothing open: it is used, but not quit.
    started = app is None and not com.in_background(POWERPOINT)
    if app is None:
        app = com.create(POWERPOINT)
    try:
        _ready(com, app, "PowerPoint")
        return _ppt_save_copy(app, path, copy)  # its presentation proxies are released when it returns
    finally:
        if started and not com.private:
            _quit_unused(app, POWERPOINT)  # it was started only for this, even when the read failed


def _ppt_save_copy(app: Any, path: Path, copy: Path) -> dict[str, Any]:
    for p in app.Presentations:
        if _same_file(p.FullName, path):
            p.SaveCopyAs(str(copy), _PP_SAVE_PPTX_COPY)
            return {"name": p.Name}
    alerts = app.DisplayAlerts
    app.DisplayAlerts = _PP_ALERTS_NONE  # a prompt in a window nobody sees would hang the read
    try:
        previous = app.AutomationSecurity
        app.AutomationSecurity = _MSO_FORCE_DISABLE
        try:
            pres = app.Presentations.Open(str(path), _MSO_TRUE, _MSO_FALSE, _MSO_FALSE)  # ReadOnly, Untitled, WithWindow
        finally:
            app.AutomationSecurity = previous
        try:
            pres.SaveCopyAs(str(copy), _PP_SAVE_PPTX_COPY)
            return {"name": pres.Name}
        finally:
            pres.Close()
            pres = None
    finally:
        app.DisplayAlerts = alerts


def _quit_unused(app: Any, progid: str) -> None:
    """Quit an app Voxling started for one read, unless the user has opened something in it meanwhile."""
    try:
        if progid == POWERPOINT:
            if not app.Presentations.Count:
                app.Quit()
        elif not app.Documents.Count:
            app.Quit(_WD_DO_NOT_SAVE)
    except Exception as exc:  # noqa: BLE001 - it may already be gone
        log.warning("%s started for a read did not quit: %s", _LABELS[progid], type(exc).__name__)


def _word_xml_of_open(com: ComLayer, name: str | None, path: Path | None) -> dict[str, Any] | None:
    app = _open_app(com, WORD)
    if app is None:
        if path is not None:
            return None
        raise OfficeError(N_("Word is not open. Give the path of the document to read."))
    if path is not None:
        doc = next((d for d in app.Documents if _same_file(d.FullName, path)), None)
        if doc is None:
            return None
    else:
        doc = _document(app, name)
    return {"name": doc.Name, "xml": str(doc.WordOpenXML)}


def _word_xml_of_file(com: ComLayer, path: Path) -> dict[str, Any]:
    """An old-format document opened read-only and invisible, read as XML, then closed."""
    app = _open_app(com, WORD)
    started = app is None
    if started:
        app = com.create(WORD)  # stays invisible: nothing here makes it visible
    try:
        _ready(com, app, "Word")
        return _word_xml(com, app, path)  # its document proxies are released when it returns
    finally:
        if started and not com.private:
            _quit_unused(app, WORD)  # it was started only for this, even when the read failed


def _word_xml(com: ComLayer, app: Any, path: Path) -> dict[str, Any]:
    for d in app.Documents:
        if _same_file(d.FullName, path):
            return {"name": d.Name, "xml": str(d.WordOpenXML)}
    alerts = app.DisplayAlerts
    app.DisplayAlerts = _WD_ALERTS_NONE  # a prompt in a window nobody sees would hang the read
    try:
        previous = app.AutomationSecurity
        app.AutomationSecurity = _MSO_FORCE_DISABLE
        try:
            # FileName, ConfirmConversions, ReadOnly, AddToRecentFiles, PasswordDocument, PasswordTemplate, Revert,
            # WritePasswordDocument, WritePasswordTemplate, Format (auto), Encoding, Visible. The empty passwords
            # make a protected file fail instead of asking for one on screen.
            doc = app.Documents.Open(str(path), False, True, False, "", "", False, "", "", 0, com.missing, False)
        finally:
            app.AutomationSecurity = previous
        try:
            return {"name": doc.Name, "xml": str(doc.WordOpenXML)}
        finally:
            doc.Close(_WD_DO_NOT_SAVE)
            doc = None
    finally:
        app.DisplayAlerts = alerts


def _needs_app(suffix: str, label: str, modern: str) -> OfficeError:
    return OfficeError(fmt("Reading .{suffix} files needs {app}, which is not installed here. Saved as .{modern}, "
                           "the file can be read without it.", suffix=suffix, app=label, modern=modern))


async def _refuse_downloaded(path: Path, label: str, modern: str) -> None:
    """Reading an old format means opening it in Office in the background, outside Protected View: a downloaded
    file could fetch remote templates or linked objects there. The .pptx/.docx formats are read without Office."""
    if await asyncio.to_thread(_from_internet, path):
        raise OfficeError(fmt("{name} came from the internet. Reading a .{suffix} file would open it in {app} "
                              "outside Protected View, so Voxling does not. Saved as .{modern}, it can be read "
                              "without {app}.", name=path.name, suffix=path.suffix.lower().lstrip("."), app=label,
                              modern=modern))


async def _ppt_read(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    raw, name = _str(args, "path"), _str(args, "presentation")
    if raw and name:
        raise OfficeError(N_("Give a file path or the name of an open presentation, not both."))
    first = max(1, int(args.get("from_slide") or 1))
    path = await asyncio.to_thread(_source_file, raw, ctx, _PPT_READ_TYPES, "PowerPoint") if raw else None
    folder = Path(tempfile.mkdtemp(prefix="voxling-read-"))
    copy = folder / "copy.pptx"
    try:
        source, label, where = path, path.name if path else "", "file"
        if path is None:
            info = await _job("PowerPoint", lambda com: _ppt_copy_of_open(com, name, None, copy), FILE_TIMEOUT_S)
            source, label, where = copy, info["name"], "open"
        elif path.suffix.lower().lstrip(".") in _PPT_XML_TYPES:
            if _app_running(POWERPOINT):  # the user may have it open, with changes not saved yet
                try:
                    info = await _job("PowerPoint", lambda com: _ppt_copy_of_open(com, None, path, copy),
                                      FILE_TIMEOUT_S)
                except OfficeError:
                    info = None  # PowerPoint did not answer: the saved file is read instead
                if info:
                    source, where = copy, "open"
        else:
            if not office_installed(POWERPOINT):
                raise _needs_app(path.suffix.lower().lstrip("."), "PowerPoint", "pptx")
            await _refuse_downloaded(path, "PowerPoint", "pptx")
            await _job("PowerPoint", lambda com: _ppt_copy_of_file(com, path, copy), FILE_TIMEOUT_S)
            source = copy
        slides, total = await asyncio.to_thread(pptx_slides, source, first)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    slides, chars, cut = cap_slides(slides)
    data: dict[str, Any] = {"presentation": label, "source": where, "slides": slides, "slide_count": total,
                            "characters": chars, "truncated": cut}
    if not slides:
        what = "has no slides" if total == 0 else f"has {total} slides, none from slide {first}"
        return SkillResult(True, f"{label} {what}.", data)
    n = len(slides)
    summary = f"Read {n} slide{'s' if n != 1 else ''} ({chars:,} characters)"
    if n < total or first > 1:
        summary += f": slides {slides[0]['number']}-{slides[-1]['number']} of {total}"
    summary += "."
    if cut:
        summary += " The text was cut to fit (truncated)."
        if slides[-1]["number"] < total:
            data["next_slide"] = slides[-1]["number"] + 1
            summary += f" Read on with from_slide {data['next_slide']}."
    return SkillResult(True, summary, data)


READ_MAX_DOCS = 20  # office.word_read's paths


async def _word_read_many(paths: list[str], ctx: SkillContext) -> SkillResult:
    """Several documents in one call ("make all five longer" reads all five), each as office.word_read reads one;
    the texts stop at twice one document's budget (the rest: another call)."""
    docs: list[dict[str, Any]] = []
    failed: list[str] = []
    used, left = 0, []
    for raw in paths:
        if used >= READ_MAX_CHARS * 2:
            left.append(raw)
            continue
        try:
            one = await _word_read({"path": raw}, ctx)
        except OfficeError as exc:
            failed.append(f"{PureWindowsPath(raw).name}: {exc.message}")
            continue
        used += int(one.data.get("characters") or 0)
        docs.append({"path": str(ctx.find_existing(raw)), **one.data})
    data: dict[str, Any] = {"documents": docs, "characters": used}
    summary = f"Read {len(docs)} Word document{'s' if len(docs) != 1 else ''} ({used:,} characters): " + ", ".join(
        str(d.get("document") or "") for d in docs) + "."
    if left:
        data["not_read"] = left
        summary += f" {len(left)} more were not read to keep the text short: read them in another call."
    if failed:
        data["failed"] = failed
        summary += " Not read: " + "; ".join(failed) + "."
    if not docs:
        return SkillResult(False, summary, data, error=failed[0] if failed else N_("Give the documents to read."))
    return SkillResult(True, summary, data)


def _word_read_risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    """As for one file; several (``paths``) only when each is one this conversation made or the request names."""
    many = [p for p in (args.get("paths") or []) if isinstance(p, str)] if isinstance(args.get("paths"), list) else []
    denied = _source_risk([args.get("path"), *many], ctx)
    if denied.level != "safe" or not many:
        return denied
    from .files import scope_risk

    return scope_risk(many, ctx, "read") or SAFE


def _describe_word_read(a: dict[str, Any]) -> str:
    if isinstance(a.get("paths"), list) and a["paths"]:
        names = [PureWindowsPath(str(x)).name for x in a["paths"]]
        more = ", ..." if len(names) > 3 else ""
        return f"Read the text of {len(names)} Word documents: {', '.join(names[:3])}{more}."
    return f"Read the text of {a.get('path') or a.get('document') or 'the open document'}."


async def _word_read(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    many = [p for p in (args.get("paths") or []) if isinstance(p, str) and p.strip()]
    if many:
        if _str(args, "path") or _str(args, "document"):
            raise OfficeError(N_("Give paths, or one path or document name, not both."))
        return await _word_read_many(many[:READ_MAX_DOCS], ctx)
    raw, name = _str(args, "path"), _str(args, "document")
    if raw and name:
        raise OfficeError(N_("Give a file path or the name of an open document, not both."))
    first = max(1, int(args.get("from_block") or 1))
    path = await asyncio.to_thread(_source_file, raw, ctx, _WORD_READ_TYPES, "Word") if raw else None
    label, where, xml = path.name if path else "", "file", None
    if path is None:
        info = await _job("Word", lambda com: _word_xml_of_open(com, name, None), FILE_TIMEOUT_S)
        label, where, xml = info["name"], "open", info["xml"]
    elif path.suffix.lower().lstrip(".") in _WORD_XML_TYPES:
        if _app_running(WORD):
            try:
                info = await _job("Word", lambda com: _word_xml_of_open(com, None, path), FILE_TIMEOUT_S)
            except OfficeError:
                info = None
            if info:
                where, xml = "open", info["xml"]
    else:
        if not office_installed(WORD):
            raise _needs_app(path.suffix.lower().lstrip("."), "Word", "docx")
        await _refuse_downloaded(path, "Word", "docx")
        info = await _job("Word", lambda com: _word_xml_of_file(com, path), FILE_TIMEOUT_S)
        xml = info["xml"]
    if xml is not None:
        blocks = await asyncio.to_thread(flat_opc_blocks, xml, label)
    else:
        blocks = await asyncio.to_thread(docx_blocks, path)
    xml = None
    total = len(blocks)
    numbered = [{"n": i, **b} for i, b in enumerate(blocks, 1)][first - 1:]
    kept, chars, cut = cap_blocks(numbered)
    tables = sum(1 for b in kept if "table" in b)
    data: dict[str, Any] = {"document": label, "source": where, "blocks": kept, "block_count": total,
                            "characters": chars, "truncated": cut}
    if not kept:
        return SkillResult(True, f"{label} has no text" + (f" from block {first}." if first > 1 else "."), data)
    paras = len(kept) - tables
    summary = f"Read {label}: {paras} paragraph{'s' if paras != 1 else ''}"
    if tables:
        summary += f" and {tables} table{'s' if tables != 1 else ''}"
    summary += f" ({chars:,} characters)."
    if cut:
        summary += f" The text was cut to fit (truncated); read on with from_block {kept[-1]['n'] + 1}."
    return SkillResult(True, summary, data)


_add("office.ppt_read",
     "Read PowerPoint slides and notes. When asked to open the file, use show=true with a path to bring it "
     "to the front. For a read-only question there is no need to open it on screen. Give a file path, or "
     "nothing for the presentation open in PowerPoint. .pptx files are read without PowerPoint.",
     {"type": "object", "properties": {
         "path": {"type": "string", "description": "The file, e.g. Desktop\\Plan.pptx."},
         "show": {"type": "boolean", "description": "Open this file in front before reading it."},
         "presentation": {"type": "string", "description": "Name of an open presentation (instead of a path)."},
         "from_slide": {"type": "integer", "minimum": 1,
                        "description": "Use next_slide from the previous result to continue a long deck."}}},
     _ppt_read, lambda a: (f"Open and read {a['path']}." if a.get("show") and a.get("path") else
                           f"Read the text of {a.get('path') or a.get('presentation') or 'the open presentation'}."),
     _sources_risk, _prepare_sources)

_add("office.word_read",
     "Read the text of a Word document: paragraphs with their heading levels (heading 0 is the title), list "
     "items and tables as rows. This is the way to get a document's content to summarise it, answer questions or "
     "copy it into an email; there is no need to open it on screen first. Give a file path, or nothing for the "
     "document open in Word. .docx files are read without Word.",
     {"type": "object", "properties": {
         "path": {"type": "string", "description": "The file, e.g. Documents\\Report.docx."},
         "document": {"type": "string", "description": "Name of an open document (instead of a path)."},
         "from_block": {"type": "integer", "minimum": 1,
                        "description": "First paragraph or table to read, counted as in the result's n."},
         "paths": {"type": "array", "items": {"type": "string"}, "maxItems": READ_MAX_DOCS,
                   "description": "Several documents in one call (instead of path), e.g. before "
                                  "office.word_rewrite."}}},
     _word_read, _describe_word_read, _word_read_risk, _prepare_sources)
