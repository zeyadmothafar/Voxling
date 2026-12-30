"""Tool calls whose arguments are written slightly wrong (speed audit Q4).

Only slips whose meaning is certain are fixed, each with a note for the model and the log; anything else is
refused with the field named. The four skills the log showed failing most are covered with real schemas."""
from __future__ import annotations

import asyncio
import logging

import pytest

from voxling.core.config import Settings
from voxling.skills.base import REGISTRY, FunctionSkill, Risk, SkillResult, load_all
from voxling.skills.runner import ARG_ALIASES, SkillRunner, check_args, settle_args

SECRET = "hunter2-private-folder"


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- the schema checker

TAGS = {"type": "object", "properties": {
    "text": {"type": "string"},
    "n": {"type": "integer", "minimum": 0, "maximum": 10},
    "x": {"type": "number"},
    "loud": {"type": "boolean"},
    "tags": {"type": "array", "items": {"type": "string"}},
    "rows": {"type": "array", "items": {"type": "array", "items": {"type": ["string", "number", "null"]}}},
    "items": {"type": "array", "items": {"type": "object", "properties": {"text": {"type": "string"}}}},
}, "additionalProperties": False}


def fixed(args):
    fixes: list = []
    value, error = check_args(TAGS, args, fixes=fixes)
    return value, error, fixes


def test_without_a_fixes_list_nothing_is_coerced():
    assert check_args(TAGS, {"n": "5"})[1] == "args.n must be a whole number."
    assert check_args(TAGS, {"tags": "a"})[1] == "args.tags must be a list."
    assert check_args(TAGS, {"text": ["a"]})[1] == "args.text must be text."


def test_a_single_value_where_a_list_is_expected_becomes_a_one_item_list():
    value, error, fixes = fixed({"tags": "pdf"})
    assert (value, error) == ({"tags": ["pdf"]}, "") and fixes == [("args.tags", "list")]
    value, error, fixes = fixed({"items": {"text": "one paragraph"}})
    assert error == "" and value == {"items": [{"text": "one paragraph"}]}


def test_a_text_that_might_be_several_items_is_not_wrapped():
    for text in ("pdf, docx", "a;b", "line one\nline two"):
        value, error, fixes = fixed({"tags": text})
        assert error == "args.tags must be a list." and fixes == []


def test_a_single_cell_becomes_a_table_but_a_flat_row_is_ambiguous():
    value, error, _ = fixed({"rows": "x"})
    assert error == "" and value == {"rows": [["x"]]}
    value, error, fixes = fixed({"rows": ["Name", "Age"]})  # one row, or one column? Not certain.
    assert error == "args.rows[0] must be a list." and fixes == []


def test_numbers_and_true_false_written_as_text_are_read_when_they_parse_exactly():
    value, error, fixes = fixed({"n": "5", "x": "2.5", "loud": "true"})
    assert error == "" and value == {"n": 5, "x": 2.5, "loud": True}
    assert sorted(fixes) == [("args.loud", "boolean"), ("args.n", "number"), ("args.x", "number")]
    assert fixed({"loud": "False"})[0] == {"loud": False}
    assert fixed({"n": "5.0"})[0] == {"n": 5}
    for bad in ("5.5", " 5", "5 ", "1e3", "007", "5 files", "", "0x10", "five", "+-1", "1,000"):
        assert fixed({"n": bad})[1], bad
    for bad in ("yes", "1", "on", "tru"):
        assert fixed({"loud": bad})[1] == "args.loud must be true or false.", bad


def test_a_coerced_value_is_still_checked_against_its_limits():
    assert fixed({"n": "11"})[1] == "args.n must be at most 10."


def test_a_list_of_one_where_a_single_value_is_expected_becomes_that_value():
    value, error, fixes = fixed({"text": ["Report"], "n": ["3"]})
    assert error == "" and value == {"text": "Report", "n": 3}
    assert ("args.text", "single") in fixes and ("args.n", "single") in fixes
    assert fixed({"text": ["a", "b"]})[1] == "args.text must be text."
    assert fixed({"text": []})[1] == "args.text must be text."


def test_a_coercion_that_does_not_lead_to_a_valid_value_is_not_kept():
    value, error, fixes = fixed({"tags": 5})  # [5] is still not a list of text
    assert error == "args.tags must be a list." and fixes == []


def test_unknown_fields_are_all_named_with_the_valid_ones():
    _, error, _ = fixed({"text": "x", "colour": "red", "size": 3})
    assert error.startswith('args has no "colour" or "size"; it takes text, n, x, loud, tags, rows, items')


# --------------------------------------------------------------------------- the runner


class Calls:
    def __init__(self):
        self.ran: list[dict] = []
        self.risked: list[dict] = []


class Asker:
    def __init__(self, answer=True):
        self.answer = answer
        self.requests: list[dict] = []

    async def __call__(self, request):
        self.requests.append(request)
        return self.answer


def make_runner(**settings) -> tuple[SkillRunner, Calls]:
    calls = Calls()

    async def do(args, ctx):
        calls.ran.append(dict(args))
        return SkillResult(True, "Done it.")

    def risky(args, ctx):
        calls.risked.append(dict(args))
        return Risk("confirm", "This deletes a file.", "delete")

    def never(args, ctx):
        calls.risked.append(dict(args))
        return Risk("deny", "Voxling never touches that folder.", "files")

    skills = [
        FunctionSkill("files.remove", "Move a file to the Recycle Bin.",
                      {"type": "object", "properties": {"path": {"type": "string"},
                                                        "count": {"type": "integer"}},
                       "required": ["path"], "additionalProperties": False},
                      do, describe_fn=lambda a: f"Delete {a.get('path')}", risk_fn=risky),
        FunctionSkill("files.guarded", "Refused for one folder.",
                      {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
                      do, risk_fn=never),
        FunctionSkill("files.tag", "Tag files.",
                      {"type": "object", "properties": {"paths": {"type": "array", "items": {"type": "string"}},
                                                        "loud": {"type": "boolean"}},
                       "required": ["paths"], "additionalProperties": False},
                      do, describe_fn=lambda a: f"Tag {len(a.get('paths') or [])} files"),
    ]
    s = Settings()
    for key, value in settings.items():
        setattr(s, key, value)
    return SkillRunner(s, registry={sk.name: sk for sk in skills}), calls


def test_a_known_misspelling_is_read_as_the_real_name_with_a_note():
    r, calls = make_runner()
    asker = Asker(True)
    out = run(r.call("files.remove", {"file_path": "C:\\tmp\\a.txt"}, mode="background", confirm=asker))
    assert out["ok"] is True and calls.ran == [{"path": "C:\\tmp\\a.txt"}]
    assert "file_path as path" in out["args_note"]


def test_approvals_and_risk_see_the_corrected_arguments():
    r, calls = make_runner()
    asker = Asker(True)
    out = run(r.call("files.remove", {"file_path": ["C:\\tmp\\a.txt"], "count": "2"}, mode="background",
                     confirm=asker))
    assert out["ok"] is True
    assert calls.risked == [{"path": "C:\\tmp\\a.txt", "count": 2}]
    assert asker.requests[0]["title"] == "Delete C:\\tmp\\a.txt" and asker.requests[0]["kind"] == "delete"
    assert calls.ran == [{"path": "C:\\tmp\\a.txt", "count": 2}]


def test_a_refusal_still_refuses_after_a_fix_and_a_no_still_stops_it():
    r, calls = make_runner()
    out = run(r.call("files.guarded", {"filepath": "C:\\x"}, mode="background"))
    assert out["status"] == "denied" and calls.risked == [{"path": "C:\\x"}] and calls.ran == []
    out = run(r.call("files.remove", {"file_path": "C:\\x"}, mode="background", confirm=Asker(False)))
    assert out["status"] == "declined" and calls.ran == []
    out = run(r.call("files.remove", {"file_path": "C:\\x"}, mode="dry-run"))
    assert out["status"] == "practice" and "Delete C:\\x" in out["summary"] and calls.ran == []


def test_an_alias_and_its_real_name_together_are_refused():
    r, calls = make_runner()
    out = run(r.call("files.remove", {"path": "C:\\a", "file_path": "C:\\b"}, mode="background", confirm=Asker()))
    assert out["status"] == "invalid" and calls.ran == [] and calls.risked == []
    assert '"file_path"' in out["summary"] and '"path"' in out["summary"] and "only one" in out["summary"]


def test_an_unknown_field_is_refused_never_dropped():
    r, calls = make_runner()
    out = run(r.call("files.remove", {"path": "C:\\a", "folder": "Desktop"}, mode="background", confirm=Asker()))
    assert out["status"] == "invalid" and calls.ran == [] and calls.risked == []
    assert 'has no "folder"; it takes path, count' in out["summary"]


def test_an_alias_is_used_only_where_the_skill_has_that_field():
    r, calls = make_runner()
    out = run(r.call("files.tag", {"file_path": "C:\\a"}, mode="background"))
    assert out["status"] == "invalid" and 'has no "file_path"' in out["summary"] and calls.ran == []
    out = run(r.call("files.tag", {"file_paths": "C:\\a", "loud": "true"}, mode="background"))
    assert out["ok"] is True and calls.ran == [{"paths": ["C:\\a"], "loud": True}]
    note = out["args_note"]
    assert "file_paths as paths" in note and "paths" in note and "loud" in note


def test_a_call_with_nothing_to_fix_has_no_note():
    r, _ = make_runner()
    out = run(r.call("files.tag", {"paths": ["C:\\a"]}, mode="background"))
    assert out["ok"] is True and "args_note" not in out


def test_the_log_names_the_field_and_the_problem_never_the_value(caplog):
    r, _ = make_runner()
    with caplog.at_level(logging.INFO, logger="voxling.skills"):
        run(r.call("files.remove", {"path": SECRET, "count": SECRET}, mode="background"))
        run(r.call("files.remove", {"count": 1}, mode="background"))
        run(r.call("files.remove", {"path": "x", "hunter2_key": SECRET}, mode="background"))
        run(r.call("files.remove", {"path": "x", "my password is " + SECRET: 1}, mode="background"))
        run(r.call("files.tag", {"file_paths": SECRET, "loud": "true"}, mode="background"))
    lines = [rec.getMessage() for rec in caplog.records if rec.name == "voxling.skills.runner"]
    assert len(lines) == 5, lines
    assert lines[0].endswith("failed (invalid: count wrong type)"), lines[0]
    assert lines[1].endswith("failed (invalid: path missing)"), lines[1]
    assert lines[2].endswith("failed (invalid: hunter2_key unknown)"), lines[2]
    assert lines[3].endswith("failed (invalid: (a field with an odd name) unknown)"), lines[3]
    assert lines[4].endswith("ok; fixed: file_paths->paths (name), paths (one value as a list), "
                             "loud (text as true/false)"), lines[4]
    assert SECRET not in caplog.text and "password" not in caplog.text


def test_a_field_named_in_a_refusal_carries_its_description():
    skill = FunctionSkill("files.rows", "Fill rows.", {"type": "object", "properties": {
        "values": {"type": "array", "items": {"type": "array"},
                   "description": "Rows of cells, e.g. [[\"Name\", \"Age\"], [\"Ana\", 31]]."}},
        "additionalProperties": False}, lambda a, c: None)
    r = SkillRunner(Settings(), registry={"files.rows": skill})
    out = run(r.call("files.rows", {"values": ["Name", "Age"]}, mode="background"))
    assert out["status"] == "invalid"
    assert "args.values[0] must be a list. values: Rows of cells, e.g. [[" in out["summary"]


# --------------------------------------------------------------------------- the four skills that failed most

@pytest.fixture(scope="module")
def real():
    load_all()
    return REGISTRY


def settle(real, name, args):
    out = settle_args(real[name], args)
    return out.args, out.error, out.fixes


def test_files_find_real_slips(real):
    args, error, fixes = settle(real, "files.find", {"extensions": "pdf", "limit": "5", "path": "Downloads"})
    assert error == "" and args == {"extensions": ["pdf"], "limit": 5, "folder": "Downloads"}
    assert ("path", "alias:folder") in fixes
    args, error, _ = settle(real, "files.find", {"extension": ".xlsx", "file_name": "budget*",
                                                 "modified_within_days": "7", "include_hidden": "false"})
    assert error == "" and args == {"extensions": [".xlsx"], "name": "budget*", "modified_within_days": 7,
                                    "include_hidden": False}
    _, error, _ = settle(real, "files.find", {"query": "budget"})  # name or text? Not certain: refused
    assert error.startswith('args has no "query"; it takes folder, scope, name, extensions, text')
    _, error, _ = settle(real, "files.find", {"extensions": "pdf, docx"})
    assert error.startswith("args.extensions must be a list")


def test_excel_new_real_slips(real):
    args, error, fixes = settle(real, "office.excel_new", {"data": [["Name", "Age"], ["Ana", 31]],
                                                           "sheet_name": "People", "header": "true"})
    assert error == "" and args == {"values": [["Name", "Age"], ["Ana", 31]], "sheet": "People", "header": True}
    assert ("data", "alias:values") in fixes and ("sheet_name", "alias:sheet") in fixes
    _, error, _ = settle(real, "office.excel_new", {"values": ["Name", "Age"]})
    assert error.startswith("args.values[0] must be a list")
    _, error, _ = settle(real, "office.excel_new", {"values": [["a"]], "path": "Budget.xlsx"})
    assert error.startswith('args has no "path"')  # never dropped: the workbook would not be saved there


def test_excel_chart_update_real_slips(real):
    args, error, fixes = settle(real, "office.excel_chart_update", {"colors": "orange", "chart": 1,
                                                                    "shift_columns": "3", "title_bold": "true"})
    assert error == "" and args == {"colors": ["orange"], "chart": "1", "shift_columns": 3, "title_bold": True}
    assert ("colors", "list") in fixes
    _, error, _ = settle(real, "office.excel_chart_update", {"theme": "dark"})
    assert error.startswith('args has no "theme"; it takes chart, type, title')


def test_word_new_real_slips(real):
    args, error, fixes = settle(real, "office.word_new", {"title": ["Summary"], "paragraphs": ["One", "Two"],
                                                          "file_path": "Summary.docx"})
    assert error == "" and args["title"] == "Summary" and args["path"] == "Summary.docx"
    assert args["paragraphs"] == [{"text": "One"}, {"text": "Two"}]
    assert ("file_path", "alias:path") in fixes and ("title", "single") in fixes
    _, error, _ = settle(real, "office.word_new", {"path": "A.docx", "filename": "B.docx"})
    assert "only one" in error


def test_every_alias_points_at_a_real_field_and_never_shadows_one(real):
    for name, table in ARG_ALIASES.items():
        props = real[name].params["properties"]
        for alias, target in table.items():
            assert target in props, (name, alias)
            assert alias not in props, (name, alias)


def test_a_connected_apps_tool_gets_no_other_names_but_its_types_are_still_fixed():
    calls = Calls()

    async def do(args, ctx):
        calls.ran.append(dict(args))
        return SkillResult(True, "Done it.")

    tool = FunctionSkill("mcp.notes.save", "Save a note.",
                         {"type": "object", "properties": {"path": {"type": "string"}, "n": {"type": "integer"}},
                          "additionalProperties": False}, do)
    r = SkillRunner(Settings(), registry={tool.name: tool})
    out = run(r.call("mcp.notes.save", {"file_path": "x"}, mode="background"))
    assert out["status"] == "invalid" and 'has no "file_path"' in out["summary"] and calls.ran == []
    out = run(r.call("mcp.notes.save", {"path": "x", "n": "2"}, mode="background"))
    assert out["ok"] is True and calls.ran == [{"path": "x", "n": 2}] and "n was text" in out["args_note"]


def test_a_fixed_call_keeps_its_undo_steps_for_the_receipt():
    async def do(args, ctx):
        return SkillResult(True, "Changed it.", undo=[{"skill": "undo.files.restore", "args": {"path": "x"}}])

    skill = FunctionSkill("files.change", "Change a file.",
                          {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"],
                           "additionalProperties": False}, do)
    r = SkillRunner(Settings(), registry={skill.name: skill})
    noted: list = []
    r._note = lambda name, args, out, undo, unasked=False, **more: noted.append((args, undo))
    out = run(r.call("files.change", {"file_path": "x"}, mode="background"))
    assert out["ok"] is True and "args_note" in out
    assert noted == [({"path": "x"}, [{"skill": "undo.files.restore", "args": {"path": "x"}}])]
    assert r._undo_for == {}
