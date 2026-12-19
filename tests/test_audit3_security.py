"""Security findings of the second outside audit (C1-C4, H7-H9), each reproduced first.

Each claim is a test that failed before its fix; the tests beside them check that ordinary use still works.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from voxling.skills import command as cm
from voxling.skills.base import REGISTRY, SkillContext

PS, CMD = "powershell", "cmd"


def _ctx(policy: str = "quiet", home=None) -> SkillContext:
    return SkillContext(settings=SimpleNamespace(command_policy=policy), home=home)


# --------------------------------------------------------------------------- C1: Unicode quotes in cmd


@pytest.mark.parametrize("line", [
    "echo \u201c& whoami &\u201d",  # curly double quotes
    "echo \uff02& whoami &\uff02",  # fullwidth quote
    "echo \u2018& whoami &\u2019",
    "dir \u201cC:\\Users\u201d",
    "echo caf\u00e9",
])
def test_cmd_never_reads_a_unicode_quote_as_a_quote(line):
    # cmd.exe gets the line as typed: those are no quotes to it, so "& whoami &" would run
    assert cm.cmd_read_only(line) is False
    assert cm.command_risk(line, CMD, "quiet").level == "confirm"


def test_plain_cmd_lines_stay_quiet():
    for line in ('echo "a & b"', "ipconfig /all", "echo %USERPROFILE%", 'dir "C:\\Users"',
                 'dir | findstr /c:"foo bar"', 'tasklist /fi "imagename eq x.exe"'):
        assert cm.cmd_read_only(line), line


# --------------------------------------------------------------------------- C2: %CD% and the working folder


def test_cd_is_not_a_safe_variable():
    assert cm.cmd_read_only("echo %CD%") is False
    assert cm.cmd_read_only("dir %cd%") is False
    assert cm.command_risk("echo %CD%", CMD, "quiet").level == "confirm"


@pytest.mark.parametrize("name", ["a & calc & b", "p ^ q", "100%", "bang!", "Photos (2023)", "plain folder"])
def test_cmd_refuses_a_folder_with_metacharacters(tmp_path, name):
    folder = tmp_path / name
    folder.mkdir()
    risk = REGISTRY["command.run"].risk({"command": "echo hi", "shell": "cmd", "cwd": str(folder)},
                                        _ctx(home=tmp_path))
    if any(ch in name for ch in "&|<>^%!()"):
        assert risk.level == "deny"
        # the skill itself refuses too, before anything starts
        res = asyncio.run(REGISTRY["command.run"].run(
            {"command": "echo %CD%", "shell": "cmd", "cwd": str(folder)}, _ctx(home=tmp_path)))
        assert not res.ok
    else:
        assert risk.level != "deny"


def test_powershell_may_run_in_such_a_folder(tmp_path):
    folder = tmp_path / "a & b"
    folder.mkdir()
    risk = REGISTRY["command.run"].risk({"command": "Get-Date", "cwd": str(folder)}, _ctx(home=tmp_path))
    assert risk.level != "deny"


# --------------------------------------------------------------------------- H7: quiet-mode secret reads


@pytest.mark.parametrize("command,shell", [
    # findstr given a file name: /c: gives the search text, so the other word is a file
    ("dir | findstr /r /c:. id_rsa", CMD),
    ("gci a | findstr /r /c:. id_rsa", PS),
    # /g: reads search strings from a file, also as -g: and quoted
    ("dir | findstr -g:secret.txt", CMD),
    ('dir | findstr "/g:secret.txt"', CMD),
    ("gci a | findstr -g:secret.txt", PS),
    ('gci a | findstr "/g:secret.txt"', PS),
    ("gci a | findstr '/rg:secret.txt'", PS),
    # environment variables (API keys live there)
    ("Get-ChildItem 'Environment::'", PS),
    ("Get-ChildItem Env:", PS),
    ("Get-CimInstance Win32_Environment", PS),
    ("gwmi -Query 'select * from Win32_Environment'", PS),
    # credentials folders and key files
    ("Get-ChildItem ~\\.ssh", PS),
    ("gci ~\\'.ssh'", PS),
    ("gci /Users/me/.ssh", PS),
    ("Get-ChildItem -Path:~\\.ssh", PS),
    ("Get-Item C:\\Users\\me\\.aws\\credentials", PS),
    ("dir %USERPROFILE%\\.ssh", CMD),
    # another computer
    ('tasklist "/s" other', CMD),
    ("tasklist /s=other", CMD),
    ('tasklist "/s" other', PS),
    ("tasklist '/S' other", PS),
    ("systeminfo /s:other", CMD),
])
def test_quiet_mode_asks_before_reading_secrets(command, shell):
    assert cm.command_risk(command, shell, "quiet").level == "confirm"


def test_quiet_mode_still_runs_plain_reads():
    for command in ("Get-Process | findstr chrome", "gci | findstr /c:'foo bar'", "Get-ChildItem C:\\Users",
                    "Get-Service | where Status -eq 'Running'", "tasklist /fi 'imagename eq x.exe'", "Get-Date",
                    "Get-CimInstance Win32_OperatingSystem"):
        assert cm.command_risk(command, PS, "quiet").level == "safe", command


# --------------------------------------------------------------------------- H7: deny rules across lines


@pytest.mark.parametrize("command", [
    "Stop-Service -Name (\n'WinDefend'\n)",
    "Set-Service -Name (\n  'WinDefend'\n) -StartupType Disabled",
    "$b = [Convert]::FromBase64String('aGk=')\niex ([Text.Encoding]::UTF8.GetString($b))",
    "$s = [Convert]::FromBase64String($x)\n\n[ScriptBlock]::Create($s)",
    "Get-ChildItem C:\\Windows -Recurse | ForEach-Object { Remove-Item $_ }",
    "Get-ChildItem ~\\Documents -Recurse | ForEach-Object { Remove-Item $_.FullName -Force }",
    "gci ~\\Documents | % { ri $_ -Recurse -Force }",
    "Get-ChildItem C:\\ -Recurse | % { $_.Delete() }",
])
def test_deny_rules_read_the_command_as_powershell_does(command):
    assert cm.command_risk(command, PS, "ask").level == "deny"


def test_an_ordinary_multiline_script_still_only_asks():
    script = "Get-Process\n| Sort-Object CPU\nGet-ChildItem ~\\Documents\\old -Recurse | ForEach-Object { $_.Name }"
    assert cm.command_risk(script, PS, "ask").level == "confirm"


# --------------------------------------------------------------------------- C3.1: focus #N is a click

from voxling.brain.executor import Executor, TurnContext  # noqa: E402
from voxling.core.commands import parse_line  # noqa: E402
from voxling.core.safety import SafetyGate  # noqa: E402
from voxling.core.types import Command, Element, ElementTable  # noqa: E402
from voxling.win.shell import classify_target  # noqa: E402
from tests.test_audit2_safety import FRAME, Input, Shell, executor, send  # noqa: E402
from tests.test_audit2_safety import run as run_line  # noqa: E402


@pytest.mark.parametrize("mode", ["drive", "background"])
def test_focus_on_a_risky_button_asks(mode):
    verdict = SafetyGate(True).check(parse_line("focus #1"), mode=mode, element=send())
    assert (verdict.decision, verdict.risk) == ("confirm", "send")


def test_focus_in_drive_mode_never_clicks_send_unasked():
    table = ElementTable(elements=[send()])
    ex, ev = executor(approve=False)
    ctx = TurnContext(mode="drive", frame=FRAME, table=table, window=Shell().window)
    result = run_line(ex, "focus #1", ctx)
    assert result.error == "cancelled" and ev.confirms and ex.input.events == []


def test_focus_on_an_ordinary_field_stays_one_step():
    field = Element(n=1, role="field", name="Name", rect=(0, 0, 100, 20), actions=frozenset({"focus"}))
    assert SafetyGate(True).check(parse_line("focus #1"), mode="drive", element=field).decision == "allow"


# --------------------------------------------------------------------------- C3.2: Live, move then a bare click


def test_live_a_bare_click_after_move_reads_what_is_under_the_pointer():
    from tests.test_live_session import call_tool, make, run as run_async

    async def main():
        h = make(mode="drive")
        await h.session.start()
        h.cap.cursor_pos = lambda: (340, 115)  # over "Send"
        out = await call_tool(h, "act", lines=['move @"Send button"', "click"])
        assert out["ok"] is False and "needs_confirmation" in out, out
        assert h.ev.confirms and h.ev.confirms[-1]["kind"] == "risk"
        assert not any(e.kind in ("mouse_down", "mouse_up") for e in h.inp.events)
        await h.session.stop()

    run_async(main())


@pytest.mark.parametrize("line", ["click", "double", "hold mouse", "release mouse", "click right"])
def test_bare_pointer_lines_ask_for_the_element_table(line):
    from voxling.brain.live.tools import _acts_at_pointer

    assert _acts_at_pointer(line)


@pytest.mark.parametrize("line", ['click @"Send"', "press enter", 'type "x"', "move 10 10", "hold shift"])
def test_other_lines_do_not_need_it_for_the_pointer(line):
    from voxling.brain.live.tools import _acts_at_pointer

    assert not _acts_at_pointer(line)


# --------------------------------------------------------------------------- C4: whitespace inside link types


@pytest.mark.parametrize("target", [
    "ms-msdt:/id PCWDiagnostic", "ms-msdt:/id\tPCWDiagnostic", "search-ms:query=x crumb=location",
    "ms-msdt:/id　x", "ms-officecmd:x y",
])
def test_unicode_whitespace_never_hides_a_refused_link_type(target):
    # the shell reads any whitespace as a name, never as a link to hand to Windows
    assert classify_target(target) is None
    for confirmations in (True, False):
        gate = SafetyGate(confirmations)
        for mode in ("background", "drive"):
            assert gate.check(Command("open", text=target), mode=mode).decision == "deny"
        # and judged by what it resolved to, should anything still hand it over as a link
        verdict = gate.check(Command("open", text="helper"), mode="drive", resolved=("uri", target, target))
        assert verdict.decision == "deny"


def test_names_with_a_colon_and_web_links_still_open():
    assert classify_target("https://example.com/a b")[0] == "url"
    gate = SafetyGate(True)
    assert gate.check(Command("open", text="Word: report"), mode="drive").decision == "allow"
    assert gate.check(Command("open", text="https://example.com"), mode="drive").decision == "allow"


# --------------------------------------------------------------------------- H9.1: refused link types first


@pytest.mark.parametrize("target", ["ms-msdt:/cmd", "javascript:x/a.js", "search-ms:x\\cmd.exe",
                                    "ms-msdt:powershell", "vbscript:x/run.bat"])
def test_a_refused_link_type_is_refused_even_when_it_also_names_a_tool(target):
    for confirmations in (True, False):
        gate = SafetyGate(confirmations)
        assert gate.check(Command("open", text=target), mode="background").decision == "deny", target
        assert gate.check(Command("open", text="x"), mode="drive", resolved=("uri", target, target)).decision == "deny"


# --------------------------------------------------------------------------- H9.2: Practice never touches a share


@pytest.mark.parametrize("target", ["\\\\server\\share\\x.docx", "//server/share/x", "file://server/share/x"])
def test_practice_never_looks_up_a_network_share(target):
    shell = Shell(resolved=("path", target, "x"))
    ex, _ = executor(shell=shell)
    result = asyncio.run(ex.run(Command("open", text=target), TurnContext(mode="dry-run")))
    assert result.ok and shell.resolve_calls == [] and shell.launched == [] and shell.opened == []


def test_practice_still_looks_up_a_local_name():
    shell = Shell(resolved=None)
    ex, _ = executor(shell=shell)
    result = asyncio.run(ex.run(Command("open", text="notepad"), TurnContext(mode="dry-run")))
    assert result.error == "no_target" and shell.resolve_calls == ["notepad"]


# --------------------------------------------------------------------------- H9.3: held and shifted keys are typed text


def test_shift_semicolon_is_a_colon():
    ctx = TurnContext(mode="drive")
    Executor._note_text(parse_line('type "rd /s /q c"'), ctx)
    Executor._note_text(parse_line("press shift+;"), ctx)
    assert ctx.recent_text == "rd /s /q c:"
    assert SafetyGate().check(parse_line("press enter"), mode="drive",
                              recent_text=ctx.recent_text + "\\").decision == "deny"


def test_a_held_key_is_typed_text():
    ctx = TurnContext(mode="drive")
    Executor._note_text(parse_line('type "rd /s /q c"'), ctx)
    Executor._note_text(parse_line("hold ;"), ctx, ("shift",))
    assert ctx.recent_text == "rd /s /q c:"
    Executor._note_text(parse_line("hold mouse"), ctx)
    Executor._note_text(parse_line("hold shift"), ctx)
    assert ctx.recent_text == "rd /s /q c:"
    Executor._note_text(parse_line("hold enter"), ctx)
    assert ctx.recent_text == ""


def test_a_held_ctrl_makes_a_key_a_shortcut_and_shift_alone_capitalises():
    ctx = TurnContext(mode="drive")
    Executor._note_text(parse_line("press c"), ctx, ("ctrl",))
    assert ctx.recent_text == ""
    Executor._note_text(parse_line("press shift+a"), ctx)
    Executor._note_text(parse_line("press 1"), ctx, ("lshift",))
    assert ctx.recent_text == "A!"


def test_the_executor_passes_held_keys_when_noting_text():
    ex, _ = executor(inp=Input(held=("shift",)))
    ctx = TurnContext(mode="drive", frame=FRAME, window=Shell().window, recent_text="rd /s /q c")
    assert run_line(ex, "press ;", ctx).ok
    assert ctx.recent_text == "rd /s /q c:"


# --------------------------------------------------------------------------- H8: archives

import io  # noqa: E402
import os  # noqa: E402
import tracemalloc  # noqa: E402
import zipfile  # noqa: E402
from pathlib import Path  # noqa: E402

from voxling.core import ziplimit  # noqa: E402
from voxling.skills import files, office  # noqa: E402

_BOMB_BYTES = 200 * 1024 * 1024


def _bomb(kind: int, name: str = "a.bin") -> bytes:
    """A small zip whose one member decompresses to 200 MB of zeros (a few hundred bytes for BZIP2)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=kind) as zf:
        zf.writestr(name, b"\0" * _BOMB_BYTES)
    return buf.getvalue()


@pytest.fixture(scope="module")
def bombs() -> dict[int, bytes]:
    return {kind: _bomb(kind) for kind in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA)}


def _peak_mb(fn) -> float:
    tracemalloc.start()
    try:
        fn()
        return tracemalloc.get_traced_memory()[1] / 2 ** 20
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("kind", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_a_member_is_decompressed_a_little_at_a_time(bombs, kind):
    data = bombs[kind]
    assert len(data) < 64 * 1024
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        info = zf.getinfo("a.bin")
        total = 0

        def stream():
            nonlocal total
            for block in ziplimit.iter_member(zf, info):
                assert len(block) <= ziplimit.CHUNK
                total += len(block)

        assert _peak_mb(stream) < 16
        assert total == _BOMB_BYTES

        def capped():
            with pytest.raises(ziplimit.ZipLimitError):
                ziplimit.read_member(zf, info, 1024 * 1024)

        assert _peak_mb(capped) < 16


@pytest.mark.parametrize("kind", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_every_supported_compression_reads_back_exactly(kind):
    payload = os.urandom(5000) + b"hello" * 40000
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=kind) as zf:
        zf.writestr("x", payload)
        zf.writestr("empty", b"")
    with zipfile.ZipFile(buf) as zf:
        assert ziplimit.read_member(zf, zf.getinfo("x"), len(payload)) == payload
        assert ziplimit.read_member(zf, zf.getinfo("empty"), 10) == b""


def test_a_member_that_lies_about_its_size_or_crc_is_refused():
    payload = b"abc" * 100000
    for kind in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA, zipfile.ZIP_DEFLATED):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=kind) as zf:
            zf.writestr("x", payload)
        with zipfile.ZipFile(buf) as zf:
            info = zf.getinfo("x")
            info.file_size = 1000  # the header claims less than the stream holds
            with pytest.raises(ziplimit.ZipLimitError):
                ziplimit.read_member(zf, info, 10 ** 9)
            info.file_size = len(payload)
            info.CRC ^= 1
            with pytest.raises(ziplimit.ZipLimitError):
                ziplimit.read_member(zf, info, 10 ** 9)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    for name in ("Desktop", "Documents", "Downloads"):
        (tmp_path / name).mkdir()
    return tmp_path


def _files_ctx(home: Path) -> SkillContext:
    return SkillContext(settings=None, home=home)


def test_unzip_of_a_bzip2_bomb_never_fills_the_memory(home, bombs, monkeypatch):
    (home / "Downloads" / "bomb.zip").write_bytes(bombs[zipfile.ZIP_BZIP2])
    monkeypatch.setattr(files, "_zone_of", lambda path: b"")
    result = {}

    def extract():
        result["r"] = asyncio.run(REGISTRY["files.unzip"].run({"path": "Downloads\\bomb.zip"}, _files_ctx(home)))

    assert _peak_mb(extract) < 32
    assert result["r"].ok and (home / "Downloads" / "bomb" / "a.bin").stat().st_size == _BOMB_BYTES


def test_unzip_stops_when_a_member_is_larger_than_it_says(home):
    archive = home / "Downloads" / "liar.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_BZIP2) as zf:
        zf.writestr("a.bin", b"\0" * 100000)
    data = bytearray(archive.read_bytes())
    # patch the declared size (local header and central directory) down to 10 bytes
    for sig, offset in ((b"PK\x03\x04", 22), (b"PK\x01\x02", 24)):
        at = data.find(sig)
        data[at + offset:at + offset + 4] = (10).to_bytes(4, "little")
    archive.write_bytes(bytes(data))
    result = asyncio.run(REGISTRY["files.unzip"].run({"path": "Downloads\\liar.zip"}, _files_ctx(home)))
    assert not result.ok and "larger than it says" in result.error


@pytest.mark.parametrize("folder,name", [(".ssh", "backup.zip"), ("Documents", "id_rsa"), (".aws", "keys.zip")])
def test_unzip_never_reads_a_key_store(home, folder, name):
    (home / folder).mkdir(exist_ok=True)
    archive = home / folder / name
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("id_rsa", "secret")
    args = {"path": str(archive), "to_folder": str(home / "Documents" / "out")}
    risk = REGISTRY["files.unzip"].risk(args, _files_ctx(home))
    assert (risk.level, risk.kind) == ("deny", "privacy")
    result = asyncio.run(REGISTRY["files.unzip"].run(args, _files_ctx(home)))
    assert not result.ok and not (home / "Documents" / "out").exists()


def test_unzip_from_a_protected_folder_asks_and_is_never_skipped(home):
    windir = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    args = {"path": str(windir / "x.zip"), "to_folder": str(home / "Documents" / "out")}
    risk = REGISTRY["files.unzip"].risk(args, _files_ctx(home))
    assert (risk.level, risk.kind) == ("confirm", "privacy")


def test_an_office_package_with_a_bomb_part_is_refused_without_filling_the_memory(tmp_path, bombs):
    path = tmp_path / "deck.pptx"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("_rels/.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/'
                    'package/2006/relationships"><Relationship Id="r1" Type="http://schemas.openxmlformats.org/'
                    'officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
                    '</Relationships>')
        zf.writestr(zipfile.ZipInfo("ppt/presentation.xml"), b"<x/>" + b" " * _BOMB_BYTES,
                    compress_type=zipfile.ZIP_BZIP2)
    path.write_bytes(buf.getvalue())
    pkg = office._Package(path)
    try:
        info = pkg.zip.getinfo("ppt/presentation.xml")
        info.file_size = 1000  # a header that lies gets past the size check up front

        def read():
            with pytest.raises(office.OfficeError):
                pkg.xml("ppt/presentation.xml")

        assert _peak_mb(read) < 16
    finally:
        pkg.close()


def test_office_reads_from_protected_folders_ask_with_a_kind_that_is_never_skipped(tmp_path):
    from voxling.skills.runner import ALWAYS_ASK_KINDS

    ctx = SkillContext(settings=None, home=tmp_path)
    windir = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    risk = office._source_risk([str(windir / "report.docx")], ctx)
    assert risk.level == "confirm" and risk.kind in ALWAYS_ASK_KINDS


# --------------------------------------------------------------------------- H8: Excel formulas


@pytest.mark.parametrize("formula", [
    "=cmd|'/c dir'\n!A0", "=cmd|'/c dir'\r\n!A0", "+cmd |\n'/c calc'\n!A1",
    '=PY("import os",0)', '=_xlfn._xlws.PY("x",0)', '=SQL.REQUEST("DSN=x",,,"select 1")',
])
def test_formulas_that_run_code_are_refused(formula):
    risk = office._formula_risk([formula])
    assert risk is not None and (risk.level, risk.kind) == ("deny", "command")


@pytest.mark.parametrize("formula", [
    '=CUBEVALUE("Sales","[Measures].[x]")', '=CUBEMEMBER("conn","[x]")',
    "='//host/share/[a.xlsx]Sheet1'!A1", "=HYPERLINK(\"//host/share/x\")",
])
def test_formulas_that_reach_another_computer_ask(formula):
    risk = office._formula_risk([formula])
    assert risk is not None and (risk.level, risk.kind) == ("confirm", "network")


@pytest.mark.parametrize("formula", ["=SUM(A1:A3)", '=A1&"|"', "='C:/Users/me/[a.xlsx]Sheet1'!A1", "=PYTHAG(1)"])
def test_ordinary_formulas_are_still_written(formula):
    assert office._formula_risk([formula]) is None
