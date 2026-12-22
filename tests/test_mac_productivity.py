from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from voxling.mac import productivity


@pytest.mark.parametrize(("bundle", "command"), [
    ("com.apple.iWork.Pages", "make new document"),
    ("com.apple.iWork.Numbers", "make new document"),
    ("com.apple.iWork.Keynote", "make new document"),
    ("com.microsoft.Word", "make new document"),
    ("com.microsoft.Excel", "make new workbook"),
    ("com.microsoft.Powerpoint", "make new presentation"),
    ("com.apple.Notes", 'make new note at draftFolder with properties {name:"Draft"'),
])
def test_executes_one_script_with_fixed_arguments(monkeypatch, bundle, command):
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(productivity.subprocess, "run", run)

    productivity.create_in_app(bundle, "Test app")

    (args, options), = calls
    assert args[:2] == ["/usr/bin/osascript", "-e"]
    assert len(args) == 3
    script = args[2]
    assert script.startswith(f'tell application id "{bundle}"\n')
    assert command in script
    assert script.count("make new ") == 1
    assert "do shell script" not in script
    assert "save " not in script
    assert options["stdin"] == subprocess.DEVNULL
    assert options["timeout"] == 30
    assert not options.get("shell", False)
    if bundle == "com.apple.Notes":
        assert 'default folder of account "On My Mac"' in script


def test_rejects_non_allowlisted_argument_before_starting_process(monkeypatch):
    monkeypatch.setattr(productivity.subprocess, "run", lambda *_: pytest.fail("Unexpected script"))

    with pytest.raises(productivity.ProductivityError, match="does not have a local creation action"):
        productivity.create_in_app('com.microsoft.Excel"\ndo shell script "invalid', "Microsoft Excel")


@pytest.mark.parametrize(("stderr", "message"), [
    ("denied (-1743)", "Allow Automation for Notes"),
    ("requires consent (-1744)", "Allow Automation for Notes"),
    ("timed out (-1712)", "Check the app before trying again"),
    ("no local account (-27001)", 'Enable the "On My Mac" account'),
    ("internal or private details (-10000)", "could not confirm creation"),
])
def test_returns_safe_error_and_does_not_retry(monkeypatch, stderr, message):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=1, stderr=stderr)

    monkeypatch.setattr(productivity.subprocess, "run", run)

    with pytest.raises(productivity.ProductivityError, match=message) as error:
        productivity.create_in_app("com.apple.Notes", "Notes")
    assert stderr not in str(error.value)
    assert len(calls) == 1


@pytest.mark.parametrize(("failure", "message"), [
    (subprocess.TimeoutExpired("osascript", 30), "Check the app before trying again"),
    (FileNotFoundError("local path"), "Could not start macOS Automation"),
])
def test_handles_subprocess_failures(monkeypatch, failure, message):
    def run(*args, **kwargs):
        raise failure

    monkeypatch.setattr(productivity.subprocess, "run", run)

    with pytest.raises(productivity.ProductivityError, match=message):
        productivity.create_in_app("com.apple.iWork.Pages", "Pages")
