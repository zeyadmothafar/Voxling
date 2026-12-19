"""The SkillRunner: argument checks, risk levels, confirmations, Practice and Show me how, timeouts,
exceptions and logging. Only dummy skills; no real skill module is imported."""
from __future__ import annotations

import asyncio
import logging

import pytest

from voxling.core.config import Settings
from voxling.skills.base import FunctionSkill, Risk, SkillResult
from voxling.skills.runner import (
    INTERNAL_ERROR,
    SkillRunner,
    args_hint,
    catalogue,
    check_args,
    parse_args_text,
    short_result,
)

SECRET = "hunter2-private-folder"


def run(coro):
    return asyncio.run(coro)


class Calls:
    def __init__(self):
        self.ran: list[dict] = []


def make_registry(calls: Calls) -> dict:
    async def echo(args, ctx):
        calls.ran.append(dict(args))
        return SkillResult(True, f"Echoed {len(args.get('text', ''))} characters.", data={"n": args.get("n", 0)})

    async def remove(args, ctx):
        calls.ran.append(dict(args))
        return SkillResult(True, "Moved it to the Recycle Bin.")

    async def touch(args, ctx):
        calls.ran.append(dict(args))
        return SkillResult(True, "Changed it.")

    async def slow(args, ctx):
        await asyncio.sleep(5)
        return SkillResult(True, "never")

    async def boom(args, ctx):
        raise RuntimeError(f"broke on {args.get('path')}")

    async def wrong(args, ctx):
        return {"ok": True}

    def bad_risk(args, ctx):
        raise KeyError("x")

    skills = [
        FunctionSkill(
            "files.echo", "Say text back. Used by tests only.",
            {"type": "object", "properties": {
                "text": {"type": "string", "maxLength": 20},
                "n": {"type": "integer", "minimum": 0, "maximum": 10},
                "kind": {"type": "string", "enum": ["a", "b"]},
                "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
                "loud": {"type": "boolean"},
            }, "required": ["text"]},
            echo, describe_fn=lambda a: f"Echo {a.get('text', '')!r}", read_only=True),
        FunctionSkill(
            "files.remove", "Move a file to the Recycle Bin.",
            {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
            remove, describe_fn=lambda a: "Move a file to the Recycle Bin",
            risk_fn=lambda a, ctx: Risk("confirm", "This deletes a file.", "delete")),
        FunctionSkill(
            "files.touch", "Change a file's date.",
            {"type": "object", "properties": {"path": {"type": "string"}}},
            touch, risk_fn=lambda a, ctx: Risk("confirm", "This changes a file.", "files")),
        FunctionSkill(
            "system.format", "Never runs.", {"type": "object", "properties": {}},
            touch, risk_fn=lambda a, ctx: Risk("deny", "Voxling never formats a drive.", "system")),
        FunctionSkill("system.slow", "Takes long.", {"type": "object", "properties": {}}, slow),
        FunctionSkill("system.boom", "Raises.", {"type": "object", "properties": {"path": {"type": "string"}}}, boom),
        FunctionSkill("system.wrong", "Returns a dict.", {"type": "object", "properties": {}}, wrong),
        FunctionSkill("system.unsure", "Its risk check raises.", {"type": "object", "properties": {}}, touch,
                      risk_fn=bad_risk),
    ]
    return {s.name: s for s in skills}


class Asker:
    def __init__(self, answer=True, hang=False):
        self.answer, self.hang = answer, hang
        self.requests: list[dict] = []

    async def __call__(self, request):
        self.requests.append(request)
        if self.hang:
            await asyncio.Event().wait()
        return self.answer


def runner(**settings) -> tuple[SkillRunner, Calls]:
    s = Settings()
    for k, v in settings.items():
        setattr(s, k, v)
    calls = Calls()
    return SkillRunner(s, registry=make_registry(calls)), calls


# --------------------------------------------------------------------------- arguments


def test_arguments_are_checked_against_params_with_plain_errors():
    r, calls = runner()

    def bad(args):
        out = run(r.call("files.echo", args, mode="background"))
        assert out["ok"] is False and out["status"] == "invalid" and out["skill"] == "files.echo"
        return out["summary"]

    assert "needs text" in bad({})
    assert "args.text must be text" in bad({"text": 5})
    assert "at most 20 characters" in bad({"text": "x" * 21})
    assert "at least 0" in bad({"text": "x", "n": -1})
    assert "at most 10" in bad({"text": "x", "n": 11})
    assert "whole number" in bad({"text": "x", "n": 1.5})
    assert 'one of "a", "b"' in bad({"text": "x", "kind": "c"})
    assert "args.tags[1] must be text" in bad({"text": "x", "tags": ["a", 2]})
    assert "too many items" in bad({"text": "x", "tags": ["a", "b", "c", "d"]})
    assert "true or false" in bad({"text": "x", "loud": "yes"})
    assert 'has no "colour"' in bad({"text": "x", "colour": "red"})
    assert "files.echo(text, n?:int, kind?:a|b, tags?:list, loud?:bool): Say text back. Used by" in bad({})
    assert "not valid JSON" in bad('{"text": ')
    assert "must be a JSON object" in bad("[1, 2]")
    assert calls.ran == []
    out = run(r.call("files.echo", '{"text": "hi", "n": 3.0}', mode="background"))  # JSON text, a whole float
    assert out["ok"] is True and calls.ran == [{"text": "hi", "n": 3}]


def test_the_schema_checker_on_its_own():
    assert check_args({"type": "object"}, {"anything": 1}) == ({"anything": 1}, "")
    assert check_args({"type": "object", "properties": {"a": {"type": "number"}}, "additionalProperties": True},
                      {"a": 1, "b": 2}) == ({"a": 1, "b": 2}, "")
    nested = {"type": "object", "properties": {"rows": {"type": "array", "items": {
        "type": "array", "items": {"type": ["string", "number"]}}}}}
    assert check_args(nested, {"rows": [["a", 1], ["b", 2.5]]})[1] == ""
    assert "args.rows[0][1]" in check_args(nested, {"rows": [["a", None]]})[1]
    assert check_args({"type": "boolean"}, 1)[1] and check_args({"type": "integer"}, True)[1]
    assert parse_args_text(None) == ({}, "") and parse_args_text("  ") == ({}, "")
    assert parse_args_text(5)[0] is None
    assert parse_args_text('{"n":' + '1' * 5000 + '}')[0] is None
    assert parse_args_text('[' * 1500 + ']' * 1500)[0] is None
    for value in (float("inf"), float("-inf"), float("nan")):
        assert check_args({"type": "number", "maximum": 100}, value)[1]


@pytest.mark.parametrize("change", ["guide", "dry-run", "disabled"])
def test_a_change_while_a_skill_is_being_approved_stops_real_actions(change):
    r, calls = runner()

    async def approve(_):
        if change == "disabled":
            r.settings.skills_enabled = False
        else:
            r.settings.mode = change
        return True

    out = run(r.call("files.remove", {"path": "a"}, mode="background", confirm=approve))
    assert not calls.ran and out["status"] in ("refused", "practice", "off")


def test_unknown_skills_are_refused_with_the_skills_of_that_group():
    r, _ = runner()
    out = run(r.call("files.wipe", {}, mode="background"))
    assert out["ok"] is False and out["status"] == "unknown" and "files.echo" in out["summary"]


# --------------------------------------------------------------------------- risk levels


def test_a_safe_skill_runs_and_the_result_is_for_the_model_plus_skill_and_risk():
    r, calls = runner()
    out = run(r.call("files.echo", {"text": "hello", "n": 2}, mode="background", confirm=Asker(False)))
    assert out == {"ok": True, "summary": "Echoed 5 characters.", "data": {"n": 2}, "skill": "files.echo",
                   "risk": "safe", "status": "done"}
    assert calls.ran == [{"text": "hello", "n": 2}]


def test_a_denied_skill_never_runs_and_says_why():
    r, calls = runner()
    ask = Asker(True)
    out = run(r.call("system.format", {}, mode="background", confirm=ask))
    assert out["ok"] is False and out["status"] == "denied" and out["risk"] == "deny"
    assert out["error"] == "Voxling never formats a drive." and "never formats" in out["summary"]
    assert calls.ran == [] and ask.requests == []


def test_a_confirm_skill_asks_with_the_executors_request_shape_and_runs_only_on_yes():
    r, calls = runner()
    ask = Asker(True)
    out = run(r.call("files.remove", {"path": "a.txt"}, mode="background", confirm=ask))
    assert out["ok"] is True and out["risk"] == "confirm" and calls.ran == [{"path": "a.txt"}]
    req = ask.requests[0]
    assert req["kind"] == "delete" and req["title"] == "Move a file to the Recycle Bin"
    assert req["detail"] == "This deletes a file." and req["x"] is None and req["skill"] == "files.remove"

    no = Asker(False)
    out = run(r.call("files.remove", {"path": "b.txt"}, mode="drive", confirm=no))
    assert out["ok"] is False and out["status"] == "declined" and "did not allow" in out["summary"]
    assert calls.ran == [{"path": "a.txt"}]


def test_an_unanswered_question_is_a_no():
    r, calls = runner()
    r.confirm_timeout_s = 0.05
    out = run(r.call("files.remove", {"path": "a.txt"}, mode="background", confirm=Asker(hang=True)))
    assert out["ok"] is False and out["status"] == "declined" and "nobody answered" in out["summary"]
    assert calls.ran == []
    out = run(r.call("files.remove", {"path": "a.txt"}, mode="background", confirm=None))  # no way to ask
    assert out["ok"] is False and out["status"] == "declined" and calls.ran == []


def test_confirmations_off_skips_only_files_and_system_questions():
    r, calls = runner(confirmations=False)
    ask = Asker(False)
    out = run(r.call("files.touch", {"path": "a"}, mode="background", confirm=ask))
    assert out["ok"] is True and ask.requests == []  # kind "files": not asked
    out = run(r.call("files.remove", {"path": "a"}, mode="background", confirm=ask))
    assert out["ok"] is False and len(ask.requests) == 1  # kind "delete": always asked
    assert calls.ran == [{"path": "a"}]


def test_a_risk_check_that_fails_asks_instead_of_running_blind():
    r, calls = runner(confirmations=False)
    ask = Asker(False)
    out = run(r.call("system.unsure", {}, mode="background", confirm=ask))
    assert out["ok"] is False and ask.requests and "could not tell" in ask.requests[0]["detail"]
    assert calls.ran == []


# --------------------------------------------------------------------------- modes


def test_practice_describes_and_never_runs():
    r, calls = runner()
    ask = Asker(True)
    out = run(r.call("files.remove", {"path": "a.txt"}, mode="dry-run", confirm=ask))
    assert out["ok"] is True and out["status"] == "practice" and out["data"] == {"practice": True}
    assert "Move a file to the Recycle Bin" in out["summary"] and "would ask the user first" in out["summary"]
    assert "would be refused" in run(r.call("system.format", {}, mode="dry-run"))["summary"]
    assert calls.ran == [] and ask.requests == []


def test_show_me_how_refuses_and_says_how_to_explain_it():
    r, calls = runner()
    out = run(r.call("files.echo", {"text": "x"}, mode="guide", confirm=Asker(True)))
    assert out["ok"] is False and out["status"] == "refused"
    assert "Show me how" in out["summary"] and "Explain to the user" in out["summary"] and "Echo 'x'" in out["summary"]
    assert "Show me how" in out["error"] and calls.ran == []


def test_an_unknown_mode_or_skills_turned_off_never_run():
    r, calls = runner()
    assert run(r.call("files.echo", {"text": "x"}, mode="turbo"))["status"] == "refused"
    r.settings.skills_enabled = False
    out = run(r.call("files.echo", {"text": "x"}, mode="background"))
    assert out["status"] == "off" and "Settings > Safety" in out["error"]
    assert r.names() == [] and r.catalogue() == ""
    assert calls.ran == []


# --------------------------------------------------------------------------- failures


def test_a_skill_that_takes_too_long_times_out():
    r, _ = runner()
    r.registry["system.slow"].timeout_s = 0.05
    out = run(r.call("system.slow", {}, mode="background"))
    assert out["ok"] is False and out["status"] == "timeout" and "longer than" in out["summary"]


def test_exceptions_become_plain_failed_results_without_their_message(caplog):
    r, _ = runner()
    with caplog.at_level(logging.DEBUG, logger="voxling.skills"):
        out = run(r.call("system.boom", {"path": SECRET}, mode="background"))
        assert out["ok"] is False and out["status"] == "failed" and out["error"] == INTERNAL_ERROR
        assert "RuntimeError" in out["summary"] and SECRET not in out["summary"]
        out = run(r.call("system.wrong", {}, mode="background"))
        assert out["ok"] is False and out["status"] == "failed"
    assert SECRET not in caplog.text and "RuntimeError" in caplog.text and "test_skills_runner.py:" in caplog.text


def test_cancelling_a_call_cancels_it():
    r, _ = runner()

    async def main():
        task = asyncio.ensure_future(r.call("system.slow", {}, mode="background"))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(main())


def test_one_info_line_per_call_with_no_arguments_or_results(caplog):
    r, _ = runner()
    with caplog.at_level(logging.INFO, logger="voxling.skills"):
        run(r.call("files.echo", {"text": "secret-x"}, mode="background"))
        run(r.call("files.remove", {"path": SECRET}, mode="background", confirm=Asker(False)))
        run(r.call("files.echo", {"text": "x"}, mode="dry-run"))
        run(r.call("nope." + SECRET.replace("-", "_"), {}, mode="background"))
    lines = [rec.getMessage() for rec in caplog.records if rec.name == "voxling.skills.runner"]
    assert len(lines) == 4
    assert lines[0].startswith("skill files.echo: risk safe,") and lines[0].endswith(" s, ok")
    assert lines[1].startswith("skill files.remove: risk confirm,") and lines[1].endswith("failed (declined)")
    assert lines[2].endswith("ok (practice)") and lines[3].startswith("skill unknown:")
    assert "secret-x" not in caplog.text and SECRET not in caplog.text and "Echoed" not in caplog.text


# --------------------------------------------------------------------------- the catalogue


def test_the_catalogue_groups_skills_and_hints_their_arguments():
    reg = make_registry(Calls())
    text = catalogue(reg)
    assert text.index("[files]") < text.index("[system]")
    assert "files.echo(text, n?:int, kind?:a|b, tags?:list, loud?:bool): Say text back. Used by tests only." in text
    assert "files.remove(path): Move a file to the Recycle Bin." in text
    assert args_hint({"type": "object", "properties": {}}) == ""
    assert len(text.encode()) < 700 and catalogue(reg, budget=700) == text
    shorter = catalogue(reg, budget=400)  # types and group descriptions go first
    assert "files.echo(text, n?, kind?, tags?, loud?): Say text back. Used by tests only.\n" in shorter
    assert "[files]\n" in shorter
    tight = catalogue(reg, budget=300)  # then the summary's first sentence, and a few arguments
    assert len(tight.encode()) <= 300 and "files.echo(text, n?, …): Say text back.\n" in tight
    assert "files.remove(path): Move a file to the…\n" in tight  # cut at a word
    assert catalogue({}) == ""


def test_short_result_is_compact_and_bounded():
    out = {"ok": True, "summary": "Read it.", "data": {"text": "x" * 5000}, "skill": "files.read", "risk": "safe"}
    line = short_result(out, 200)
    assert line.startswith('{"ok":true,"summary":"Read it."') and len(line) == 200 and "skill" not in line
