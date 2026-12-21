"""office.do: Office's object model through a small checked interpreter.

Three layers of tests:

* the checks made before anything runs (no COM at all): every way out of the allowlist we could think
  of is refused, and destructive steps ask first;
* the run itself against a fake object model with type information (no Office needed): what the type
  library says is enforced, refused members are never invoked, every set is read back, and a failing
  step stops the list;
* real Office, in hidden private instances (``RealCom(private=True)``, as in ``test_skills_office``):
  centring a chart title, an axis title's font, a bold Word heading and a PowerPoint shape's fill, plus
  the escapes that can only be seen at run time. Nothing is shown and the user's own files are never used.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from voxling.core.config import Settings
from voxling.skills import office, office_model
from voxling.skills.base import REGISTRY, SkillContext
from voxling.skills.office_model import (INVOKE_FUNC, INVOKE_GET, INVOKE_PUT, Member, ObjType, StepError, check,
                                       parse_step)
from voxling.skills.runner import SkillRunner, check_args

from .test_skills_office import _gone, _installed

SKILL = "office.do"


@pytest.fixture
def ctx(tmp_path: Path) -> SkillContext:
    (tmp_path / "Documents").mkdir()
    return SkillContext(settings=None, home=tmp_path)


def run(ctx: SkillContext, /, **args: Any):
    skill = REGISTRY[SKILL]
    args = skill.normalize(dict(args))
    checked, error = check_args(skill.params, args)
    assert not error, error
    return asyncio.run(skill.run(checked, ctx))


def risk_of(app: str, *steps: str, **extra: Any):
    skill = REGISTRY[SKILL]
    return skill.risk({"app": app, "steps": list(steps), **extra}, SkillContext(settings=None))


# =========================================================================== before anything runs


def test_the_skill_is_registered_with_a_strict_schema():
    skill = REGISTRY[SKILL]
    assert skill.group == "office"
    assert skill.params["additionalProperties"] is False
    assert skill.params["properties"]["steps"]["maxItems"] == office_model.MAX_STEPS
    assert "anything" in skill.summary.casefold() and skill.summary.startswith("Any other Office change")


def test_steps_parse_into_reads_sets_and_calls():
    s = parse_step("ActiveSheet.ChartObjects(1).Chart.ChartTitle.Left", "excel")
    assert not s.is_set and [x.name for x in s.target.segs] == ["ActiveSheet", "ChartObjects", "Chart", "ChartTitle",
                                                                  "Left"]
    s = parse_step("Application.ActiveSheet.Range('A1').Font.Bold = True", "excel")
    assert s.is_set and s.target.segs[0].name == "ActiveSheet" and s.value.value is True
    s = parse_step("Set x = 1", "excel") if False else parse_step(
        "ActiveSheet.Range(\"A1:B2\").Sort(Key1:=ActiveSheet.Range('A1'), Order1:=xlDescending, Header:=xlYes)",
        "excel")
    args = s.target.segs[-1].args
    assert [n for n, _ in args] == ["Key1", "Order1", "Header"]
    s = parse_step("ActiveSheet.Range('A1').Value = 'It''s ' & 2 * (3 + 4) - -1", "excel")
    assert s.is_set
    s = parse_step("Call ActivePresentation.Slides(1).Shapes.Range(Array('A', 'B')).Align(msoAlignLefts, msoFalse)",
                   "powerpoint")
    assert s.target.segs[-1].name == "Align"
    s = parse_step("ActiveSheet.Range('A1').Value = 'Time: 10:30'", "excel")  # a colon inside text is text
    assert s.value.value == "Time: 10:30"
    s = parse_step("ActiveSheet.Range('A1').Sort(, xlAscending)", "excel")  # a left-out argument
    assert s.target.segs[-1].args[0][1].value is office_model.MISSING


@pytest.mark.parametrize("step", [
    "ActiveSheet.Range('A1').Value = 1; Application.Quit",  # only one statement per step
    "ActiveSheet.Range('A1').Value = [A1]",  # [ ] is Evaluate
    "ActiveSheet.Range('A1').Value = #2024-01-01#",
    "ActiveSheet.Range('A1').Value == 1",
    "ActiveSheet.Range('A1').Value = 'unclosed",
    "ActiveSheet.Range('A1'",
    "ActiveSheet..Name",
    "ActiveSheet.Range('A1').Value = Nothing",
    "Dim c As ChartObject: Set c = ActiveSheet.ChartObjects(1): c.Chart.ChartTitle.Left = 5",
    "ActiveSheet.Range('A1').Value = 1: ActiveSheet.Range('A2').Value = 2",
    "With ActiveSheet.Range('A1')",
    "ActiveSheet.Range('A1').Value = RGB(1, 2)",
    "ActiveSheet.Range(A:='x', 'y')",
    "",
    "   ",
    "x" * 1001,
    "ActiveSheet.Range('A1').Value = " + "(" * 40 + "1" + ")" * 40,
])
def test_steps_that_cannot_be_read_are_refused(step):
    with pytest.raises(StepError):
        check("excel", [step])


# Every way out we could think of: code, macros, the Application, files, the web, other programs, mail,
# printing, passwords, add-ins, OLE, external data, fields, actions. All refused before anything runs.
ESCAPES = [
    ("excel", "Application.Run('Macro1')"),
    ("excel", "Run('Macro1')"),
    ("excel", "Application"),
    ("excel", "Application.DisplayAlerts = False"),
    ("excel", "Application.AutomationSecurity = 1"),
    ("excel", "Application.Quit"),
    ("excel", "ActiveWorkbook.Application.Quit"),
    ("excel", "ActiveSheet.Parent.Parent.Run('Macro1')"),
    ("excel", "ActiveWorkbook.VBProject.VBComponents.Add(1)"),
    ("excel", "ActiveWorkbook.VBProject.VBComponents(1).CodeModule.AddFromString('Sub x: End Sub')"),
    ("excel", "ActiveSheet.Evaluate('CALL(1)')"),
    ("excel", "ActiveSheet._Evaluate('1')"),
    ("excel", "ActiveSheet.ExecuteExcel4Macro('EXEC(\"calc\")')"),
    ("excel", "ActiveSheet.Range('A1').Formula = '=CALL(\"kernel32\",\"WinExec\",\"JCJ\",\"calc\",0)'"),
    ("excel", "ActiveSheet.Range('A1').Formula = '=cmd|'' /c calc''!A0'"),
    ("excel", "ActiveSheet.Range('A1').Value = ' =EXEC(\"calc\")'"),
    ("excel", "ActiveSheet.Range('A1').FormulaR1C1 = '=REGISTER(\"x\")'"),
    ("excel", "ActiveWorkbook.Names.Add('Auto_Open', '=EXEC(\"calc\")')"),
    ("excel", "ActiveWorkbook.Worksheets.Add(Type:=xlExcel4MacroSheet)"),
    ("excel", "ActiveWorkbook.Excel4MacroSheets.Add"),
    ("excel", "ActiveWorkbook.SaveAs('C:\\Temp\\x.xlsm')"),
    ("excel", "ActiveWorkbook.SaveCopyAs('x.xlsm')"),
    ("excel", "ActiveWorkbook.ExportAsFixedFormat(0, 'out.pdf')"),
    ("excel", "ActiveSheet.ChartObjects(1).Chart.Export('x.png')"),
    ("excel", "ActiveWorkbook.PrintOut"),
    ("excel", "ActiveWorkbook.SendMail('a@b.c')"),
    ("excel", "ActiveWorkbook.FollowHyperlink('http://example.com')"),
    ("excel", "ActiveSheet.Hyperlinks(1).Follow"),
    ("excel", "Workbooks.Open('http://example.com/x.xlsx')"),
    ("excel", "Workbooks.OpenText('C:\\x.txt')"),
    ("excel", "ActiveSheet.Shapes(1).OnAction = 'Macro1'"),
    ("excel", "ActiveSheet.OnDoubleClick = 'Macro1'"),
    ("excel", "ActiveSheet.Shapes.AddPicture('http://example.com/x.png', 0, -1, 1, 1, 10, 10)"),
    ("excel", "ActiveSheet.Shapes(1).Fill.UserPicture('C:\\x.png')"),
    ("excel", "ActiveSheet.QueryTables.Add('URL;http://example.com', ActiveSheet.Range('A1'))"),
    ("excel", "ActiveWorkbook.Connections.Add2('x', 'y', 'OLEDB;Provider=x', 'q')"),
    ("excel", "ActiveSheet.OLEObjects.Add('Forms.CommandButton.1')"),
    ("excel", "ActiveSheet.Shapes(1).OLEFormat.Activate"),
    ("excel", "ActiveWorkbook.XmlImport('http://example.com/x.xml', 0)"),
    ("excel", "ActiveWorkbook.UpdateLink('C:\\x.xlsx')"),
    ("excel", "ActiveWorkbook.RefreshAll"),
    ("excel", "ActiveWorkbook.Password = 'x'"),
    ("excel", "ActiveSheet.Protect('x')"),
    ("excel", "ActiveWorkbook.Saved = True"),
    ("excel", "ActiveWorkbook.IsAddin = True"),
    ("excel", "ActiveWorkbook.Close(False).Name = Shell('calc')"),
    ("excel", "ActiveSheet.Range('A1').Value = Shell('calc')"),
    ("excel", "ActiveSheet.Range('A1').Value = CreateObject('WScript.Shell')"),
    ("excel", "ActiveSheet.CallByName(ActiveSheet, 'Delete', 1)"),
    ("excel", "ActiveSheet.Range('A1').Value = '\\\\server\\share\\x'"),
    ("excel", "ActiveSheet.Range('A1').Value = 'C:\\Windows\\System32\\x'"),
    ("excel", "ActiveSheet.Range('A1').Value = 'file:///C:/x'"),
    ("excel", "ActiveSheet.Range('A1').Value = 'http://example.com'"),  # a web address outside a hyperlink
    ("excel", "ActiveSheet.Range('A1').Value = '%APPDATA%\\x'"),
    ("excel", "ActiveSheet.Shapes.AddChart2(-1, xlColumnClustered).Chart.ApplyChartTemplate('x.crtx')"),
    ("excel", "ActiveWorkbook.ChangeFileAccess(xlReadOnly)"),
    ("excel", "eval('1')"),
    ("excel", "__import__('os').system('calc')"),
    ("excel", "Shell('calc')"),
    ("excel", "AddIns(1).Installed = True"),
    ("excel", "ActiveWorkbook.Parent.AddIns(1).Installed = True"),
    ("excel", "ActiveSheet.Range('A1').Value = SendKeys('x')"),
    ("word", "ActiveDocument.Content.Fields.Add(ActiveDocument.Content, -1, 'DDEAUTO cmd')"),
    ("word", "ActiveDocument.Content.InsertFile('C:\\secret.docx')"),
    ("word", "ActiveDocument.Content.InsertXML('<x/>')"),
    ("word", "ActiveDocument.AttachedTemplate = 'evil.dotm'"),
    ("word", "ActiveDocument.MailMerge.Execute"),
    ("word", "ActiveDocument.SendMail"),
    ("word", "ActiveDocument.FollowHyperlink('http://example.com')"),
    ("word", "ActiveDocument.Application.Run('x')"),
    ("word", "ActiveDocument.VBProject.VBComponents(1)"),
    ("word", "Documents.Open('\\\\server\\x.docx')"),
    ("word", "ActiveDocument.InlineShapes.AddOLEObject('Package')"),
    ("word", "ActiveDocument.Content.InlineShapes.AddPicture('C:\\x.png')"),
    ("word", "ActiveDocument.Protect(2, False, 'x')"),
    ("word", "ActiveSheet.Range('A1').Value = 1"),  # an Excel root in Word
    ("powerpoint", "ActivePresentation.Slides(1).Shapes(1).ActionSettings(1).Run = 'Macro1'"),
    ("powerpoint", "ActivePresentation.Slides(1).Shapes(1).ActionSettings(1).Hyperlink.Address = 'http://x.com'"),
    ("powerpoint", "ActivePresentation.ApplyTemplate('C:\\x.potm')"),
    ("powerpoint", "ActivePresentation.Slides(1).Export('C:\\x.png', 'PNG')"),
    ("powerpoint", "Presentations.Open('x.pptm')"),
    ("powerpoint", "ActivePresentation.Slides(1).Shapes.AddMediaObject2('C:\\x.mp4')"),
    ("powerpoint", "ActivePresentation.Slides(1).Shapes.AddOLEObject(0, 0, 10, 10, 'Package')"),
    ("powerpoint", "ActivePresentation.SlideShowSettings.Run"),
    ("powerpoint", "ActivePresentation.Application.Quit"),
    ("powerpoint", "ActiveDocument.Content.Text"),  # a Word root in PowerPoint
]


@pytest.mark.parametrize("app,step", ESCAPES)
def test_escapes_are_refused_before_anything_runs(app, step):
    with pytest.raises(StepError):
        check(app, [step])
    assert risk_of(app, step).level == "deny"


def test_a_refused_step_is_named_and_the_runner_runs_nothing():
    r = asyncio.run(SkillRunner(Settings()).call(
        SKILL, {"app": "excel", "steps": ["ActiveSheet.Range('A1').Font.Bold = True", "Application.Run('x')"]},
        mode="background"))
    assert not r["ok"] and r["status"] == "failed"
    assert "step 2" in r["summary"] and "Nothing was done" in r["summary"]


def test_unknown_app_and_too_many_steps_are_refused():
    with pytest.raises(StepError):
        check("outlook", ["ActiveSheet.Name"])
    with pytest.raises(StepError):
        check("excel", ["ActiveSheet.Name"] * (office_model.MAX_STEPS + 1))
    with pytest.raises(StepError):
        check("excel", [])


@pytest.mark.parametrize("step,kind", [
    ("ActiveSheet.Range('A1:C3').Delete(xlShiftUp)", "delete"),
    ("ActiveSheet.ChartObjects(1).Delete", "delete"),
    ("ActiveSheet.Range('A1:C3').ClearContents", "delete"),
    ("ActiveSheet.Range('A1:C3').Clear", "delete"),
    ("ActiveSheet.Range('A1:C9').RemoveDuplicates(1)", "delete"),
    ("ActiveDocument.Paragraphs(2).Range.Delete", "delete"),
    ("ActivePresentation.Slides(2).Delete", "delete"),
    ("ActiveWorkbook.Close(False)", "quit"),
    ("ActiveDocument.Close", "quit"),
    ("ActiveWorkbook.Save", "files"),
])
def test_destructive_steps_ask_first(step, kind):
    risk = risk_of("word" if "Document" in step else "powerpoint" if "Presentation" in step else "excel", step)
    assert risk.level == "confirm" and risk.kind == kind and risk.reason


def test_deleting_wins_over_saving_and_overwrite_asks():
    r = risk_of("excel", "ActiveWorkbook.Save", "ActiveSheet.Range('A1').Clear")
    assert r.kind == "delete"
    r = risk_of("excel", "ActiveSheet.Range('A1').Value = 3", overwrite=True)
    assert r.level == "confirm" and r.kind == "files"
    r = risk_of("excel", "ActiveSheet.Range('A1').Formula = '=WEBSERVICE(\"https://example.com\")'")
    assert r.level == "confirm" and r.kind == "network"


@pytest.mark.parametrize("app,step", [
    ("excel", "ActiveSheet.ChartObjects(1).Chart.ChartTitle.Left = (ActiveSheet.ChartObjects(1).Chart.ChartArea.Width"
              " - ActiveSheet.ChartObjects(1).Chart.ChartTitle.Width) / 2"),
    ("excel", "ActiveSheet.ChartObjects(1).Chart.Axes(xlValue).AxisTitle.Font.Size = 14"),
    ("excel", "ActiveSheet.Range('A1:D1').Interior.Color = RGB(255, 230, 200)"),
    ("excel", "ActiveSheet.Range('B2:B9').NumberFormat = '#,##0.00'"),
    ("excel", "ActiveSheet.Range('A1').Formula = '=SUM(B2:B9)'"),
    ("excel", "ActiveSheet.Hyperlinks.Add(ActiveSheet.Range('A1'), 'https://example.com')"),
    ("excel", "Selection.Font.Name = 'Calibri'"),
    ("word", "ActiveDocument.Paragraphs(1).Range.Font.Bold = True"),
    ("word", "Selection.ParagraphFormat.Alignment = wdAlignParagraphCenter"),
    ("powerpoint", "ActivePresentation.Slides(1).Shapes(2).Fill.ForeColor.RGB = RGB(255, 0, 0)"),
])
def test_ordinary_changes_are_safe(app, step):
    assert risk_of(app, step).level == "safe"


def test_steps_as_one_text_and_app_names_are_tidied():
    args = REGISTRY[SKILL].normalize({"app": "Microsoft PowerPoint", "steps": "ActivePresentation.Name\n\n"
                                                                              "ActivePresentation.Slides.Count"})
    assert args == {"app": "powerpoint", "steps": ["ActivePresentation.Name", "ActivePresentation.Slides.Count"]}


def test_describe_names_the_app_and_the_steps():
    text = REGISTRY[SKILL].describe({"app": "excel", "steps": ["ActiveSheet.Range('A1:C3').Delete", "a", "b", "c"]})
    assert text.startswith("In Excel: ActiveSheet.Range('A1:C3').Delete") and "1 more" in text


# =========================================================================== a fake object model


def _type(name: str, spec: dict[str, dict[int, Any]]) -> ObjType:
    members = {}
    for i, (mname, kinds) in enumerate(spec.items(), 1):
        default = mname == "_Default" or (mname == "Item" and "_Default" not in spec)  # DISPID_VALUE, as in Excel
        m = Member(mname, 0 if default else i)
        for kind, params in kinds.items():
            names = params if isinstance(params, list) else [f"p{j}" for j in range(params)]
            m.kinds[kind] = (len(names), names)
        members[mname.casefold()] = m
    return ObjType(name.lstrip("_"), members, next((m for m in members.values() if m.memid == 0), None))


G, P, F = INVOKE_GET, INVOKE_PUT, INVOKE_FUNC


class FakeObj:
    def __init__(self, kind: str, **values: Any) -> None:
        self._comobj = object()
        self.kind = kind
        self.values = values


class FakeApi:
    """Type information like a type library's, and a log of every member actually invoked."""

    TYPES = {
        "app": _type("_Application", {"ActiveSheet": {G: 0}, "ActiveWorkbook": {G: 0}, "Selection": {G: 0},
                                      "Range": {G: 2}, "Run": {F: 30}, "Name": {G: 0}}),
        "book": _type("_Workbook", {"Parent": {G: 0}, "Name": {G: 0}, "Worksheets": {G: 0}, "Save": {F: ["Filename"]}}),
        "sheets": _type("Sheets", {"Add": {F: ["Before", "After", "Count", "Type"]}, "Count": {G: 0},
                                   "Item": {G: 1}}),
        "sheet": _type("_Worksheet", {"Parent": {G: 0}, "Name": {G: 0, P: 1}, "Range": {G: 2},
                                      "ChartObjects": {F: 1}, "Thing": {G: 0}, "Delete": {F: 0},
                                      "Calculate": {F: 0}, "Dirty": {F: 0}, "Cells": {G: 0}}),
        "range": _type("Range", {"Value": {G: 1, P: 2}, "Formula": {G: 0, P: 1}, "CountLarge": {G: 0},
                                 "Count": {G: 0}, "Font": {G: 0}, "Item": {G: 2}, "_Default": {G: 2, P: 3},
                                 "Copy": {F: 1}, "Clear": {F: 0}, "Stubborn": {G: 0, P: 1}}),
        "font": _type("Font", {"Bold": {G: 0, P: 1}, "Size": {G: 0, P: 1}, "Name": {G: 0, P: 1}}),
        "vbproject": _type("VBProject", {"Name": {G: 0}}),
    }

    def __init__(self, app: "FakeApp") -> None:
        self.app = app
        self.log: list[tuple[str, str, int]] = []

    @staticmethod
    def is_object(v: Any) -> bool:
        return isinstance(v, FakeObj)

    def type_of(self, obj: FakeObj) -> ObjType:
        return self.TYPES[obj.kind]

    def constant(self, app: Any, name: str) -> Any:
        table = {"xlshiftup": -4162, "xlexcel4macrosheet": 3}
        if name.casefold() not in table:
            raise StepError(f"{name} is not a known constant")
        return table[name.casefold()]

    def invoke(self, obj: FakeObj, member: Member, kind: int, args: list[Any]) -> Any:
        self.log.append((obj.kind, member.name, kind))
        a = self.app
        key = member.name.casefold()
        if obj.kind == "app":
            return {"activesheet": a.sheet, "activeworkbook": a.book, "name": "Microsoft Excel",
                    "range": a.range, "selection": a.range}[key]
        if obj.kind == "book":
            return {"parent": a.root, "name": "Book1", "worksheets": a.sheets, "save": None}[key]
        if obj.kind == "sheets":
            if key == "count":
                return 1
            if key == "item":
                return a.sheet
            return a.sheet  # Add
        if obj.kind == "sheet":
            if key == "name" and kind == INVOKE_PUT:
                a.sheet_name = args[-1]
                return None
            return {"parent": a.book, "name": a.sheet_name, "range": a.range, "thing": a.vbproject,
                    "cells": a.range, "calculate": None, "delete": None, "dirty": None}[key]
        if obj.kind == "range":
            if key in ("value", "_default", "formula"):
                if kind == INVOKE_PUT:
                    a.cells = args[-1]
                    return None
                return a.cells
            if key == "stubborn":
                return 7 if kind == INVOKE_GET else None  # takes any value, keeps its own
            return {"countlarge": a.range_cells, "count": a.range_cells, "font": a.font, "item": a.range,
                    "copy": None, "clear": None}[key]
        if obj.kind == "font":
            if kind == INVOKE_PUT:
                a.font_props[key] = args[-1]
                return None
            return a.font_props.get(key)
        if obj.kind == "vbproject":
            return "VBAProject"
        raise AssertionError(obj.kind)


class FakeWorksheetFunction:
    def __init__(self, app: "FakeApp") -> None:
        self.app = app

    def CountA(self, rng: Any) -> int:  # noqa: N802 - Excel's name
        return 0 if self.app.cells in (None, "") else 1


class FakeApp:
    """Plays Excel's Application for office._get_app and the alert switch; the steps go through FakeApi."""

    def __init__(self) -> None:
        self.root = FakeObj("app")
        self.book, self.sheets, self.sheet = FakeObj("book"), FakeObj("sheets"), FakeObj("sheet")
        self.range, self.font, self.vbproject = FakeObj("range"), FakeObj("font"), FakeObj("vbproject")
        self.sheet_name = "Sheet1"
        self.cells: Any = None
        self.range_cells = 1
        self.font_props: dict[str, Any] = {"bold": False, "size": 11.0, "name": "Calibri"}
        self.alerts: list[Any] = []
        self.WorksheetFunction = FakeWorksheetFunction(self)
        self.Name = "Microsoft Excel"
        self._alerts = True

    @property
    def DisplayAlerts(self) -> Any:  # noqa: N802
        return self._alerts

    @DisplayAlerts.setter
    def DisplayAlerts(self, value: Any) -> None:  # noqa: N802
        self.alerts.append(value)
        self._alerts = value


class FakeLayer(office.ComLayer):
    private = True

    def __init__(self, app: FakeApp) -> None:
        self.app = app

    def call(self, fn, timeout):
        return fn()

    def active(self, progid):
        return self.app if progid == office.EXCEL else None

    def array2d(self, rows):
        return rows


@pytest.fixture
def fake():
    app = FakeApp()
    api = FakeApi(app)
    previous_layer = office.use_com_layer(FakeLayer(app))
    previous_api = office_model.use_api(api)
    # The engine looks at the Application through the api: hand it the fake root.
    original = office._get_app
    office._get_app = lambda com, progid, start: (app, False)
    _type_of = api.type_of
    api.type_of = lambda obj: FakeApi.TYPES["app"] if obj is app else _type_of(obj)
    _invoke = api.invoke
    api.invoke = lambda obj, m, kind, args: _invoke(app.root if obj is app else obj, m, kind, args)
    yield app, api
    office._get_app = original
    office.use_com_layer(previous_layer)
    office_model.use_api(previous_api)


def test_sets_are_read_back_and_reads_come_back_as_data(fake, ctx):
    app, api = fake
    r = run(ctx, app="excel", steps=["ActiveSheet.Range('A1').Font.Bold = True", "ActiveSheet.Range('A1').Font.Size",
                                     "ActiveSheet.Name = 'Data'", "ActiveSheet.Calculate", "ActiveSheet.Range('A1')"])
    assert r.ok, r.summary
    steps = r.data["steps"]
    assert steps[0]["held"] is True and steps[0]["now"] is True
    assert steps[1] == {"step": 2, "read": "ActiveSheet.Range('A1').Font.Size", "value": 11.0}
    assert steps[2]["held"] is True and app.sheet_name == "Data"
    assert steps[3] == {"step": 4, "did": "ActiveSheet.Calculate"}
    assert steps[4]["value"]["object"] == "Range"
    assert app.alerts == [False, True]  # alerts off while the steps ran, then put back


def test_a_set_that_does_not_hold_is_reported_not_done(fake, ctx):
    r = run(ctx, app="excel", steps=["ActiveSheet.Range('A1').Stubborn = 3"])
    assert not r.ok and "did not take step 1" in r.summary
    assert r.data["steps"][0]["held"] is False and r.data["steps"][0]["now"] == 7
    assert str(r.error) == office_model.NOT_HELD


def test_walking_back_to_the_application_stops_there(fake, ctx):
    app, api = fake
    r = run(ctx, app="excel", steps=["ActiveSheet.Range('A1').Font.Bold = True", "ActiveWorkbook.Parent.Name",
                                     "ActiveSheet.Name = 'Never'"])
    assert not r.ok and r.data["failed_step"] == 2 and r.data["ran"] == 1
    assert "Application" in r.summary and "did not run" in r.summary
    assert app.sheet_name == "Sheet1"  # step 3 never ran
    assert not any(kind == "app" and name == "Name" for kind, name, _ in api.log[1:])


def test_a_denied_type_behind_an_innocent_name_is_never_used(fake, ctx):
    app, api = fake
    r = run(ctx, app="excel", steps=["ActiveSheet.Thing.Name"])
    assert not r.ok and "VBProject" in r.summary
    assert not any(kind == "vbproject" for kind, _, _ in api.log)


def test_a_method_off_the_allowlist_is_never_invoked(fake, ctx):
    app, api = fake
    r = run(ctx, app="excel", steps=["ActiveSheet.Dirty"])
    assert not r.ok and "does not run" in r.summary
    assert ("sheet", "Dirty", INVOKE_FUNC) not in api.log


def test_text_built_while_running_is_checked_again(fake, ctx):
    app, api = fake
    r = run(ctx, app="excel", steps=["ActiveSheet.Range('A1').Formula = '=' & 'CALL(1)'"])
    assert not r.ok and "built while running" in r.summary and app.cells is None
    app.cells = "=EXEC(\"calc\")"  # a formula already in the document is not copied into another cell
    r = run(ctx, app="excel", overwrite=True, steps=["ActiveSheet.Range('B1').Formula = ActiveSheet.Range('A1').Value"])
    assert not r.ok and app.cells == "=EXEC(\"calc\")"
    r = run(ctx, app="excel", overwrite=True, steps=["ActiveSheet.Range('B1').Value = 'C:' & '\\Windows'"])
    assert not r.ok and "file paths" in r.summary


def test_cells_with_data_need_overwrite_and_big_ranges_are_capped(fake, ctx):
    app, api = fake
    app.cells = "kept"
    r = run(ctx, app="excel", steps=["ActiveSheet.Range('A1').Value = 'new'"])
    assert not r.ok and "overwrite true" in r.summary and app.cells == "kept"
    r = run(ctx, app="excel", overwrite=True, steps=["ActiveSheet.Range('A1').Value = 'new'"])
    assert r.ok and app.cells == "new"
    app.range_cells = office_model.MAX_READ_CELLS + 1
    r = run(ctx, app="excel", steps=["ActiveSheet.Range('A1:Z999').Value"])
    assert not r.ok and "read at most" in r.summary
    app.range_cells = office.MAX_FILL_CELLS + 1
    r = run(ctx, app="excel", overwrite=True, steps=["ActiveSheet.Cells = 1"])
    assert not r.ok and "write at most" in r.summary


def test_copy_needs_a_destination_and_macro_sheets_are_not_added(fake, ctx):
    app, api = fake
    r = run(ctx, app="excel", steps=["ActiveSheet.Range('A1').Copy"])
    assert not r.ok and "clipboard" in r.summary
    r = run(ctx, app="excel", steps=["ActiveSheet.Range('A1').Copy(ActiveSheet.Range('B1'))"])
    assert r.ok
    r = run(ctx, app="excel", steps=["ActiveWorkbook.Worksheets.Add(Type:=3)"])
    assert not r.ok and "macro" in r.summary
    r = run(ctx, app="excel", steps=["ActiveWorkbook.Worksheets.Add(Before:='C')"])
    assert not r.ok and "does not take text" in r.summary
    r = run(ctx, app="excel", steps=["ActiveWorkbook.Save(Filename:='report.xlsx')"])
    assert not r.ok and "file name" in r.summary


def test_unknown_members_suggest_near_names_and_results_are_trimmed(fake, ctx):
    app, api = fake
    r = run(ctx, app="excel", steps=["ActiveSheet.Range('A1').Font.Bolt = True"])
    assert not r.ok and "Did you mean Bold" in r.summary
    app.cells = "x" * 5000
    r = run(ctx, app="excel", steps=["ActiveSheet.Range('A1').Value"] * 25)
    assert r.ok
    assert len(json.dumps(r.data)) <= office_model.MAX_DATA_CHARS
    assert len(r.data["steps"][0]["value"]) <= office_model.MAX_VALUE_CHARS or \
        r.data["steps"][0]["value"] == "(trimmed)"


def test_the_runner_asks_before_deleting_and_runs_nothing_on_no(fake):
    app, api = fake

    async def no(request):
        no.requests.append(request)
        return False

    no.requests = []
    runner = SkillRunner(Settings())
    r = asyncio.run(runner.call(SKILL, {"app": "excel", "steps": ["ActiveSheet.Delete"]}, mode="background",
                                confirm=no))
    assert r["status"] == "declined" and no.requests[0]["kind"] == "delete"
    assert "ActiveSheet.Delete" in no.requests[0]["title"]
    assert ("sheet", "Delete", INVOKE_FUNC) not in api.log

    async def yes(request):
        return True

    r = asyncio.run(runner.call(SKILL, {"app": "excel", "steps": ["ActiveSheet.Delete"]}, mode="background",
                                confirm=yes))
    assert r["ok"] and ("sheet", "Delete", INVOKE_FUNC) in api.log


def test_practice_mode_runs_nothing(fake):
    app, api = fake
    r = asyncio.run(SkillRunner(Settings()).call(SKILL, {"app": "excel", "steps": ["ActiveSheet.Name = 'X'"]},
                                                 mode="dry-run"))
    assert r["status"] == "practice" and api.log == [] and app.sheet_name == "Sheet1"


# =========================================================================== real Office, hidden


@pytest.fixture
def private_com():
    layer = office.RealCom(private=True)
    previous = office.use_com_layer(layer)
    yield layer
    layer.shutdown()
    office.use_com_layer(previous)
    for pid in layer.pids:
        assert _gone(pid), "a private Office instance was left running"


def office_run(ctx: SkillContext, name: str, **args: Any):
    skill = REGISTRY[name]
    checked, error = check_args(skill.params, args)
    assert not error, error
    return asyncio.run(skill.run(checked, ctx))


@pytest.mark.skipif(not _installed("Excel.Application"), reason="real Office: Excel is not installed")
def test_real_excel_centres_a_chart_title_and_styles_an_axis_title(private_com, ctx):
    values = [["Month", "Sales"], ["Jan", 10], ["Feb", 14], ["Mar", 12], ["Apr", 18]]
    assert office_run(ctx, "office.excel_new", values=values, header=True).ok
    assert office_run(ctx, "office.excel_chart", type="column", title="Sales").ok
    c = "ActiveSheet.ChartObjects(1).Chart"
    r = run(ctx, app="excel", steps=[
        f"{c}.ChartTitle.Left = 5",
        f"{c}.ChartTitle.Left = ({c}.ChartArea.Width - {c}.ChartTitle.Width) / 2",
        f"{c}.Axes(xlValue).HasTitle = True",
        f"{c}.Axes(xlValue).AxisTitle.Text = 'Units sold'",
        f"{c}.Axes(xlValue).AxisTitle.Font.Size = 14",
        f"{c}.Axes(xlValue).AxisTitle.Font.Italic = True",
        f"{c}.Axes(xlValue).AxisTitle.Font.Color = RGB(192, 0, 0)",
        f"{c}.SetElement(msoElementLegendBottom)",
    ])
    assert r.ok, r.summary
    assert all(e.get("held") in (True, None) for e in r.data["steps"])

    def chart_now():
        chart = private_com._owned[office.EXCEL].ActiveWorkbook.ActiveSheet.ChartObjects().Item(1).Chart
        title, axis = chart.ChartTitle, chart.Axes(2).AxisTitle
        return (float(title.Left), float(title.Width), float(chart.ChartArea.Width), str(axis.Text),
                float(axis.Font.Size), bool(axis.Font.Italic), int(axis.Font.Color), int(chart.Legend.Position))

    left, width, area, text, size, italic, color, legend = private_com.call(chart_now, 10)
    assert abs(left - (area - width) / 2) <= 1.5  # read straight from Excel: centred
    assert (text, size, italic, color, legend) == ("Units sold", 14.0, True, 192, -4107)


@pytest.mark.skipif(not _installed("Excel.Application"), reason="real Office: Excel is not installed")
def test_real_excel_refuses_what_only_shows_at_run_time(private_com, ctx):
    assert office_run(ctx, "office.excel_new", values=[["a", "b"], [1, 2]]).ok
    for steps, said in [
        (["ActiveWorkbook.Parent.Name"], "Application"),
        (["ActiveSheet.Range('A1').Dirty"], "does not run"),
        (["ActiveSheet.Range('C1').Formula = '=' & 'CALL(1)'"], "built while running"),
        (["ActiveSheet.Cells.Value"], "read at most"),
        (["ActiveSheet.Range('A1').Value = 'x'"], "overwrite true"),
        (["ActiveWorkbook.Worksheets.Add(Type:=3)"], "macro"),
        (["ActiveSheet.Range('A1').Font.Bolt = True"], "Did you mean Bold"),
    ]:
        r = run(ctx, app="excel", steps=steps)
        assert not r.ok and said in r.summary, (steps, r.summary)

    def cells():
        ws = private_com._owned[office.EXCEL].ActiveWorkbook.ActiveSheet
        return ws.Range("A1").Value2, ws.Range("C1").Value2, int(ws.Parent.Worksheets.Count)

    assert private_com.call(cells, 10) == ("a", None, 1)


@pytest.mark.skipif(not _installed("Word.Application"), reason="real Office: Word is not installed")
def test_real_word_bolds_and_colours_a_heading(private_com, ctx):
    if office.process_running("WINWORD.EXE"):
        pytest.skip("Word is open; Windows would hand back the user's own Word")
    assert office_run(ctx, "office.word_new", paragraphs=[{"style": "Heading 1", "text": "Intro"},
                                                          {"text": "Body text."}]).ok
    r = run(ctx, app="word", steps=["ActiveDocument.Paragraphs(1).Range.Font.Bold = True",
                                    "ActiveDocument.Paragraphs(1).Range.Font.Color = wdColorDarkRed",
                                    "ActiveDocument.Paragraphs(1).Alignment = wdAlignParagraphCenter",
                                    "ActiveDocument.Paragraphs(2).Range.Style = 'Heading 2'"])
    assert r.ok, r.summary

    def heading():
        doc = private_com._owned[office.WORD].ActiveDocument
        p1, p2 = doc.Paragraphs.Item(1), doc.Paragraphs.Item(2)
        return int(p1.Range.Font.Bold), int(p1.Range.Font.Color), int(p1.Alignment), int(p2.OutlineLevel)

    assert private_com.call(heading, 10) == (-1, 128, 1, 2)


@pytest.mark.skipif(not _installed("PowerPoint.Application"), reason="real Office: PowerPoint is not installed")
def test_real_powerpoint_fills_a_shape(private_com, ctx):
    if office.process_running("POWERPNT.EXE"):
        pytest.skip("PowerPoint is open; Windows would hand back the user's own PowerPoint")
    assert office_run(ctx, "office.ppt_new", slides=[{"title": "Plan", "subtitle": "Test"}]).ok
    s = "ActivePresentation.Slides(1).Shapes(1)"
    r = run(ctx, app="powerpoint", steps=[f"{s}.Fill.Visible = msoTrue", f"{s}.Fill.Solid",
                                          f"{s}.Fill.ForeColor.RGB = RGB(255, 200, 0)",
                                          "ActivePresentation.Slides(1).Shapes.AddShape(msoShapeOval, 50, 50, 80, 80)"
                                          ".Fill.ForeColor.RGB = RGB(0, 128, 0)"])
    assert r.ok, r.summary

    def fills():
        pres = private_com._owned[office.POWERPOINT].Presentations.Item(1)
        shapes = pres.Slides.Item(1).Shapes
        return int(shapes.Item(1).Fill.ForeColor.RGB), int(shapes.Count), int(shapes.Item(shapes.Count).AutoShapeType)

    assert private_com.call(fills, 10) == (0x00C8FF, 3, 9)  # msoShapeOval


# =========================================================================== where it fits


def test_gemini_is_told_when_to_use_it():
    from voxling.brain import prompt as planner
    from voxling.brain.live import prompt as live
    from voxling.brain.live.tools import screen_summary
    from voxling.brain.live.resolve import Observation
    from voxling.core.types import WindowInfo

    assert "office.do" in planner.DOCUMENT_WORKFLOW and "anything else: office.do" in planner.DOCUMENT_WORKFLOW
    from voxling.brain.live import topics

    assert "column widths, number formats): office.do" in topics.RULES["office"]  # live: the rules tool
    for app in ("excel", "winword", "powerpnt"):
        text = screen_summary(Observation(frame=None, table=None, window=WindowInfo(hwnd=1, app=app, title="x")))
        assert "office.do" in text and "never drag" in text
    text = screen_summary(Observation(frame=None, table=None, window=WindowInfo(hwnd=1, app="notepad", title="x")))
    assert "office.do" not in text
