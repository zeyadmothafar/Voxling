"""The text of a saved .xlsx/.xlsm workbook, read from the file without Excel: each sheet's cells (as rows of
tab-separated values) and its charts' titles and types. For a summary of a file about to be attached to an
email, so it describes exactly what the email carries (the saved file, not unsaved changes in Excel).

Read through ``office._Package``: the same size limits and safe decompression as the Word and PowerPoint
readers. Dates show as dates (the cell's number format says so); formulas as their last saved value.
"""
from __future__ import annotations

import datetime as _dt
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
CHART = "http://schemas.openxmlformats.org/drawingml/2006/chart"
DRAW = "http://schemas.openxmlformats.org/drawingml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

MAX_SHEETS = 10
MAX_ROWS = 200  # of each sheet
MAX_COLS = 30
MAX_CHARS = 12_000  # of the whole text
_DATE_IDS = frozenset({14, 15, 16, 17, 18, 19, 20, 21, 22, 45, 46, 47})
_CELL = re.compile(r"([A-Z]{1,3})(\d+)")


def _m(tag: str) -> str:
    return f"{{{MAIN}}}{tag}"


def _col(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _texts(node: ET.Element | None, ns: str = MAIN) -> str:
    if node is None:
        return ""
    return "".join(t.text or "" for t in node.iter(f"{{{ns}}}t"))


def _date_styles(styles: ET.Element | None) -> set[int]:
    """Indexes of cell formats that show a date or time."""
    if styles is None:
        return set()
    custom: set[int] = set()
    for fmt in styles.iter(_m("numFmt")):
        code = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", str(fmt.get("formatCode") or "")).casefold()
        if re.search(r"[dmy]", code) and "general" not in code:
            try:
                custom.add(int(fmt.get("numFmtId") or -1))
            except ValueError:
                pass
    out: set[int] = set()
    xfs = styles.find(_m("cellXfs"))
    for i, xf in enumerate(xfs if xfs is not None else []):
        try:
            fid = int(xf.get("numFmtId") or 0)
        except ValueError:
            continue
        if fid in _DATE_IDS or fid in custom:
            out.add(i)
    return out


def _number(raw: str, as_date: bool) -> str:
    try:
        value = float(raw)
    except ValueError:
        return raw
    if as_date and 0 < value < 2_958_466:
        day = _dt.datetime(1899, 12, 30) + _dt.timedelta(days=value)
        return day.strftime("%Y-%m-%d %H:%M") if value % 1 else day.strftime("%Y-%m-%d")
    if value.is_integer() and abs(value) < 1e15:
        return str(int(value))
    return f"{value:.10g}"


def _rows(sheet: ET.Element, shared: list[str], dates: set[int]) -> tuple[list[list[str]], bool]:
    rows: list[list[str]] = []
    more = False
    data = sheet.find(_m("sheetData"))
    for row in data if data is not None else []:
        if len(rows) >= MAX_ROWS:
            more = True
            break
        cells: dict[int, str] = {}
        for c in row.iter(_m("c")):
            m = _CELL.match(str(c.get("r") or ""))
            col = _col(m.group(1)) if m else len(cells)
            if col >= MAX_COLS:
                more = True
                continue
            kind = c.get("t") or "n"
            v = c.find(_m("v"))
            raw = v.text if v is not None and v.text is not None else ""
            if kind == "s":
                try:
                    text = shared[int(raw)]
                except (ValueError, IndexError):
                    text = ""
            elif kind == "inlineStr":
                text = _texts(c.find(_m("is")))
            elif kind == "b":
                text = "TRUE" if raw == "1" else "FALSE"
            elif kind in ("str", "e"):
                text = raw
            else:
                try:
                    style = int(c.get("s") or 0)
                except ValueError:
                    style = 0
                text = _number(raw, style in dates) if raw else ""
            if text.strip():
                cells[col] = " ".join(text.split())
        if cells:
            width = max(cells) + 1
            rows.append([cells.get(i, "") for i in range(width)])
    return rows, more


def _charts(pkg: Any, sheet_part: str) -> list[str]:
    """"<title> (<type> chart)" for each chart drawn on a sheet."""
    out: list[str] = []
    for typ, drawing in pkg.rels(sheet_part).values():
        if not typ.endswith("/drawing"):
            continue
        for ctyp, part in pkg.rels(drawing).values():
            if not ctyp.endswith("/chart"):
                continue
            root = pkg.xml(part)
            if root is None:
                continue
            title = " ".join(_texts(root.find(f".//{{{CHART}}}title"), DRAW).split())
            area = root.find(f".//{{{CHART}}}plotArea")
            kinds = [child.tag.split("}")[1].removesuffix("Chart") for child in (area if area is not None else [])
                     if child.tag.endswith("Chart")]
            kind = f"{'/'.join(kinds)} chart" if kinds else "chart"
            out.append(f"{title} ({kind})" if title else f"untitled {kind}")
    return out


def read(path: Path) -> dict[str, Any]:
    """``{"sheets": [{"name", "rows", "more", "charts"}], "text": ...}``. Raises ``OfficeError`` for a file it
    cannot read (damaged, protected with a password, too large)."""
    from .office import OfficeError, _Package

    pkg = _Package(path)
    try:
        main = pkg.main_part()
        book = pkg.xml(main)
        if book is None or book.tag != _m("workbook"):
            raise OfficeError(f"{path.name} is not a workbook Voxling can read.")
        rels = pkg.rels(main or "")
        shared: list[str] = []
        dates: set[int] = set()
        for typ, part in rels.values():
            if typ.endswith("/sharedStrings"):
                root = pkg.xml(part)
                shared = [_texts(si) for si in (root.iter(_m("si")) if root is not None else [])]
            elif typ.endswith("/styles"):
                dates = _date_styles(pkg.xml(part))
        sheets: list[dict[str, Any]] = []
        listed = book.find(_m("sheets"))
        for entry in list(listed if listed is not None else [])[:MAX_SHEETS]:
            target = rels.get(entry.get(f"{{{REL}}}id") or "", ("", ""))[1]
            sheet = pkg.xml(target)
            if sheet is None:  # a chart sheet or a missing part
                continue
            rows, more = _rows(sheet, shared, dates)
            sheets.append({"name": entry.get("name") or "", "rows": rows, "more": more,
                           "charts": _charts(pkg, target)})
    finally:
        pkg.close()
    return {"sheets": sheets, "text": as_text(sheets)}


def as_text(sheets: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for s in sheets:
        lines = [f"Sheet: {s['name']}"]
        lines += ["\t".join(r) for r in s["rows"]]
        if s.get("more"):
            lines.append("[the sheet has more cells than shown]")
        for chart in s.get("charts") or []:
            lines.append(f"Chart: {chart}")
        parts.append("\n".join(lines))
    text = "\n\n".join(parts)
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS] + "\n[cut]"


def values_text(values: list[list[Any]], *, sheet: str = "", charts: list[str] | None = None) -> str:
    """office.excel_read's values as the same text (rows of tab-separated cells)."""
    rows = []
    for row in values or []:
        cells = ["" if v is None else " ".join(str(v).split()) for v in (row if isinstance(row, list) else [row])]
        if any(cells):
            rows.append(cells)
    return as_text([{"name": sheet, "rows": rows, "charts": charts or []}])
