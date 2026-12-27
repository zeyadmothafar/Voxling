"""Damaged and locked files (core/safe_file.py): settings, workflows, memory and connections are restored from
their copy, set aside when damaged, never written over unread, and a deleted memory never comes back.

Everything lives in the temporary VOXLING_HOME of tests/conftest.py. Locks are real Windows ones.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from voxling import app
from voxling.brain import memory
from voxling.brain import workflows as WF
from voxling.connections.store import ConnectionsConfig, config_path, load_config, save_config
from voxling.core import private, safe_file, userdata
from voxling.core.config import Settings, load_settings, save_settings, settings_path

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows file locks")
BOM = b"\xef\xbb\xbf"


@pytest.fixture(autouse=True)
def told(monkeypatch):
    """What the user would be told; and short waits, so a file that stays locked does not slow the tests."""
    heard: list[tuple[str, str]] = []
    safe_file.take_events()
    safe_file.listen(lambda kind, what: heard.append((kind, what)))
    monkeypatch.setattr(safe_file, "DAMAGE_WAIT_S", 0.0)
    monkeypatch.setattr(safe_file, "LOCK_WAIT_S", 0.05)
    monkeypatch.setattr("voxling.core.config.SETTINGS_WAIT_S", 0.05)
    yield heard
    safe_file.listen(None)
    safe_file.take_events()


@contextlib.contextmanager
def locked(path: Path):
    """``path`` opened by "another program" that shares nothing: no reading, writing or replacing."""
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                              wintypes.DWORD, wintypes.HANDLE]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k.CreateFileW(str(path), 0x80000000, 0, None, 3, 0, None)
    assert h not in (None, wintypes.HANDLE(-1).value)
    try:
        yield
    finally:
        k.CloseHandle(h)


def _settings() -> Settings:
    s = Settings(onboarded=True, private_always=True, spend_limit_day=7.0, memory_cloud=False, ui_language="fr")
    s.app_permissions = {"whatsapp": "block", "signal": "hide", "keepass": "allow"}
    return s


def _workflow(name: str) -> WF.Workflow:
    return WF.make_workflow(name, WF.steps_from_text(["Open Excel"]))


def _names() -> list[str]:
    return [w.name for w in WF.WorkflowStore().all()]


class Kept:
    """One of the four files: save something, change it, and read what the app sees."""

    def __init__(self, kind, path, first, second, seen):
        self.kind, self.path, self.first, self.second, self.seen = kind, path, first, second, seen


def _settings_with(day: float) -> None:
    s = _settings()
    s.spend_limit_day = day
    save_settings(s)


KEPT = {
    "settings": Kept("settings", settings_path, lambda: _settings_with(7), lambda: _settings_with(8),
                     lambda: load_settings().spend_limit_day),
    "workflows": Kept("workflows", WF.store_path, lambda: WF.WorkflowStore().add(_workflow("Morning")),
                      lambda: WF.WorkflowStore().add(_workflow("Invoices"), replace=True), _names),
    "memory": Kept("memory", memory._file, lambda: memory.save_preferences("likes tea"),
                   lambda: memory.save_preferences("likes tea\nlikes short answers"), memory.read_preferences),
    "connections": Kept("connections", config_path,
                        lambda: save_config(ConnectionsConfig(enabled={"notion": True})),
                        lambda: save_config(ConnectionsConfig(enabled={"notion": True, "todoist": True})),
                        lambda: load_config().enabled),
}
DAMAGE = {
    "cut short": lambda raw: raw[:len(raw) // 2],
    "empty": lambda raw: b"",
    "zeros": lambda raw: b"\0" * len(raw),
    "not utf-8": lambda raw: b"\xff\xfe\xfd" + raw,
    "another kind of file": lambda raw: b"[1, 2]",
}


@pytest.fixture(params=list(KEPT))
def kept(request):
    return KEPT[request.param]


def _aside(path: Path) -> list[Path]:
    return [p for p in safe_file.family(path) if safe_file.DAMAGED in p.name]


# --------------------------------------------------------------------------- every file, every kind of damage


@pytest.mark.parametrize("damage", list(DAMAGE))
def test_a_damaged_file_comes_back_from_its_copy(kept, damage, told):
    kept.first()
    kept.second()
    want, path = kept.seen(), kept.path()
    good = path.read_bytes()
    broken = DAMAGE[damage](good)
    path.write_bytes(broken)
    assert kept.seen() == want  # the newest state, not the one before it
    assert path.read_bytes() == good, "the file itself is repaired"
    assert [p.read_bytes() for p in _aside(path)] == [broken], "the damaged one is kept"
    assert told == [(kept.kind, "restored")]
    kept.seen()
    assert told == [(kept.kind, "restored")], "told once"


def test_a_damaged_file_without_a_copy_is_kept_and_said(kept, told):
    empty = kept.seen()
    kept.first()
    path = kept.path()
    safe_file.copy_path(path).unlink()
    broken = path.read_bytes()[:8]
    path.write_bytes(broken)
    assert kept.seen() == empty
    assert [p.read_bytes() for p in _aside(path)] == [broken]
    assert told == [(kept.kind, "reset")]
    kept.seen()
    kept.first()
    kept.seen()
    assert told == [(kept.kind, "reset")] and len(_aside(path)) == 1


def test_a_copy_that_is_damaged_too_is_not_used(kept, told):
    empty = kept.seen()
    kept.first()
    kept.path().write_bytes(b"{")
    safe_file.copy_path(kept.path()).write_bytes(b"\0\0")
    assert kept.seen() == empty and told == [(kept.kind, "reset")]


def test_a_byte_order_mark_is_fine(kept, told):
    kept.first()
    want, path = kept.seen(), kept.path()
    raw = path.read_bytes()
    path.write_bytes(BOM + raw)  # saved in Notepad
    assert kept.seen() == want
    path.write_bytes(raw.decode("utf-8").encode("utf-16"))  # and as "Unicode"
    assert kept.seen() == want
    assert told == [] and not _aside(path)


def test_a_first_run_says_nothing_and_makes_nothing(kept, told):
    path = kept.path()
    kept.seen()
    assert told == [] and safe_file.family(path) == []


@windows_only
def test_a_file_locked_for_a_moment_is_waited_for(kept, told, monkeypatch):
    monkeypatch.setattr(safe_file, "LOCK_WAIT_S", 2.0)
    monkeypatch.setattr("voxling.core.config.SETTINGS_WAIT_S", 2.0)
    kept.first()
    want, path = kept.seen(), kept.path()
    safe_file.copy_path(path).unlink()  # so only the file itself can answer
    ready = threading.Event()

    def hold() -> None:
        with locked(path):
            ready.set()
            time.sleep(0.25)

    t = threading.Thread(target=hold)
    t.start()
    ready.wait(5)
    assert kept.seen() == want
    t.join()
    assert told == [] and not _aside(path)


@windows_only
def test_a_file_that_stays_locked_gives_its_copy_and_is_left_alone(kept, told):
    kept.first()
    want, path = kept.seen(), kept.path()
    raw = path.read_bytes()
    with locked(path):
        assert kept.seen() == want
    assert path.read_bytes() == raw and told == [] and not _aside(path)
    kept.second()  # and later changes are saved as usual
    assert kept.seen() != want


@windows_only
def test_nothing_is_saved_over_a_file_that_was_never_read(kept, told):
    """The first start of this version (no copy yet) while a backup program holds the file."""
    empty = kept.seen()
    kept.first()
    kept.second()
    want, path = kept.seen(), kept.path()
    raw = path.read_bytes()
    safe_file.copy_path(path).unlink()
    with locked(path):
        assert kept.seen() == empty
        with contextlib.suppress(OSError, WF.WorkflowError):
            kept.first()
    assert told == [(kept.kind, "locked")]
    if kept.kind in ("settings", "connections"):  # what the app holds in memory was made without the file
        with pytest.raises(safe_file.NotRead):
            kept.first()
    if kept.kind == "memory":
        assert not memory.save_preferences("a new note")
    assert path.read_bytes() == raw
    assert kept.seen() == want, "all of it is there at the next read"


# --------------------------------------------------------------------------- saving


def test_the_copy_is_always_the_newest_state(kept):
    kept.first()
    kept.second()
    path = kept.path()
    assert safe_file.copy_path(path).read_bytes() == path.read_bytes()
    assert sorted(p.name for p in safe_file.family(path)) == [path.name, path.name + ".bak"]


def test_a_file_changed_by_hand_or_by_an_older_voxling_updates_the_copy(kept):
    kept.first()
    path = kept.path()
    first = path.read_bytes()
    kept.second()
    path.write_bytes(first)  # what 0.5.4 does: it writes the file and knows of no copy
    want = kept.seen()
    path.write_bytes(b"")
    assert kept.seen() == want


@pytest.mark.parametrize("step", range(4))
def test_a_crash_at_any_step_of_a_save_leaves_a_readable_file(kept, step, monkeypatch, told):
    """The steps of a save: flush, swap in, write the copy, swap the copy in."""
    kept.first()
    before = kept.seen()

    class Crash(BaseException):
        pass

    with monkeypatch.context() as m:
        calls = {"n": -1}

        def crashing(real):
            def run(*a, **k):
                calls["n"] += 1
                if calls["n"] == step:
                    raise Crash
                return real(*a, **k)
            return run

        m.setattr(safe_file.os, "fsync", crashing(os.fsync))
        m.setattr(safe_file.os, "replace", crashing(os.replace))
        m.setattr(safe_file.os, "unlink", lambda *a: None)  # a real crash tidies nothing
        try:
            kept.second()
            crashed = False
        except Crash:
            crashed = True
    assert crashed == (step < 3)
    json.loads(kept.path().read_bytes())
    after = kept.seen()
    kept.second()
    assert after in (before, kept.seen()) and told == []


def test_killed_while_saving_over_and_over(tmp_path):
    # The first save is finished before "go": on a busy PC it can take longer than the shortest wait, and a kill before
    # it leaves no file at all, which is not what is tested here.
    code = ("import sys\nfrom voxling.core.config import Settings, save_settings\ni = 0\n"
            "save_settings(Settings(spend_limit_day=1.0, onboarded=True))\nprint('go', flush=True)\n"
            "while True:\n    i += 1\n    save_settings(Settings(spend_limit_day=float(i % 90 + 1), onboarded=True))\n")
    for wait in (0.05, 0.12, 0.21):
        p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, env=dict(os.environ))
        try:
            assert p.stdout.readline().strip() == b"go"
            time.sleep(wait)
        finally:
            p.kill()
            p.wait()
            p.stdout.close()
        for _ in range(20):  # another program (a virus scanner) may hold the file for a moment after the kill
            try:
                raw = settings_path().read_bytes()
                break
            except PermissionError:
                time.sleep(0.05)
        else:
            raw = settings_path().read_bytes()
        assert json.loads(raw)["onboarded"] is True
        assert load_settings().spend_limit_day >= 1 and not _aside(settings_path())


def test_saves_close_together_from_many_threads(told):
    def many(k: int) -> None:
        for i in range(15):
            save_settings(Settings(spend_limit_day=float(k * 100 + i + 1), onboarded=True))
            assert load_settings().onboarded

    threads = [threading.Thread(target=many, args=(k,)) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    path = settings_path()
    assert load_settings().spend_limit_day in {k * 100 + 15.0 for k in range(4)}
    assert safe_file.copy_path(path).read_bytes() == path.read_bytes()
    assert told == [] and len(safe_file.family(path)) == 2


def test_a_leftover_of_an_old_crash_is_tidied(kept):
    kept.first()
    path = kept.path()
    old, new = path.with_name(path.name + ".abc.tmp"), path.with_name(path.name + ".def.tmp")
    for p in (old, new):
        p.write_text("x")
    os.utime(old, (time.time() - 3600,) * 2)
    kept.second()
    assert not old.exists() and new.exists(), "a new one may be another Voxling's save under way"


def test_a_damaged_file_that_cannot_be_kept_aside_is_not_written_over(kept, monkeypatch, told):
    kept.first()
    want, path = kept.seen(), kept.path()
    path.write_bytes(b"{")

    def full(*_a):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(safe_file, "_keep_aside", full)
        assert kept.seen() == want and kept.seen() == want
        with contextlib.suppress(OSError, WF.WorkflowError):
            kept.second()
        assert path.read_bytes() == b"{"
    assert told == [(kept.kind, "restored")], "told once, however often it is read"
    kept.second()
    assert len(_aside(path)) == 1 and kept.seen() != want


# --------------------------------------------------------------------------- settings: the protections


def test_protections_still_readable_in_a_damaged_file_are_kept():
    s = _settings()
    s.confirmations, s.allow_all, s.drive_fallback, s.history_enabled = False, "always", "never", False
    save_settings(s)
    path = settings_path()
    raw = path.read_bytes()
    safe_file.copy_path(path).unlink()
    path.write_bytes(raw[:raw.rindex(b'"apps_used"')])  # everything before the last setting is still there
    for back in (load_settings(), load_settings()):  # and again at the next start
        assert back.app_permissions == {"whatsapp": "block", "signal": "hide"}, "never an \"allow\""
        assert back.private_always and back.spend_limit_day == 7.0 and back.memory_cloud is False
        assert back.history_enabled is False and back.drive_fallback == "never"
        assert back.confirmations and back.allow_all == "off", "what loosens goes back to its safe default"
        assert back.ui_language == "fr" and not back.onboarded


def test_protections_cut_in_the_middle():
    from voxling.core.config import _rescue_protections as rescue

    assert rescue(b'{"app_permissions": {"what\\"s": "block", "x": 1, "signal": "hi')["app_permissions"] == {
        'what"s': "block"}
    got = rescue(b'{"spend_limit_day": 0.0, "spend_limit_month": 40.5, "private_always": tr')
    assert got["spend_limit_month"] == 40.5 and "spend_limit_day" not in got and "private_always" not in got
    assert rescue(b"\0" * 50) == rescue(b"") == {"settings_version": 4}
    assert "history_enabled" not in rescue(b'{"history_enabled": true, "drive_fallback": "always"}')


def test_one_damaged_entry_does_not_lose_the_others():
    save_settings(_settings())
    path = settings_path()
    raw = json.loads(path.read_bytes())
    raw["app_permissions"]["x"] = 1
    raw["max_turns"] = "many"
    path.write_text(json.dumps(raw), encoding="utf-8")
    back = load_settings()
    assert back.app_permissions == _settings().app_permissions and back.spend_limit_day == 7.0
    assert back.max_turns == Settings.max_turns


def test_looking_only_changes_nothing(told):
    """The doctor, and reading the old Vayke settings while Vayke still runs."""
    save_settings(_settings())
    path = settings_path()
    path.write_bytes(b"{")
    before = {p: p.read_bytes() for p in safe_file.family(path)}
    assert load_settings(repair=False).spend_limit_day == 7.0
    assert {p: p.read_bytes() for p in safe_file.family(path)} == before and told == []


# --------------------------------------------------------------------------- workflows and connections: one bad entry


def test_an_unreadable_workflow_is_kept_aside_before_a_save_drops_it(told):
    for name in ("Morning", "Invoices"):
        WF.WorkflowStore().add(_workflow(name))
    path = WF.store_path()
    raw = json.loads(path.read_bytes())
    raw["workflows"].insert(1, {"name": "From a newer Voxling", "steps": [{"kind": "dream"}]})
    raw["workflows"].append(7)
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert _names() == ["Morning", "Invoices"] and not _aside(path)
    WF.WorkflowStore().add(_workflow("New"))
    assert _names() == ["Morning", "Invoices", "New"]
    assert [json.loads(p.read_bytes()) for p in _aside(path)] == [raw]


@windows_only
def test_a_workflow_is_not_saved_deleted_or_moved_while_the_file_is_locked():
    store = WF.WorkflowStore()
    wid = store.add(_workflow("Morning")).id
    store.add(_workflow("Invoices"))
    raw = store.path.read_bytes()
    with locked(store.path):
        assert _names() == ["Morning", "Invoices"]
        for change in (lambda: store.add(_workflow("New")), lambda: store.delete(wid), lambda: store.move(wid, 1)):
            with pytest.raises(WF.WorkflowError, match="Nothing was changed"):
                change()
    assert store.path.read_bytes() == raw


def test_a_damaged_connection_does_not_lose_the_others():
    mine = {"id": "mine", "name": "Mine", "transport": "http", "url": "https://example.com/mcp", "auth": "none"}
    path = config_path()
    bad = {"id": "bad", "transport": "stdio", "command": "x", "args": 5}
    raw = {"enabled": {"notion": True, "x": "yes"}, "allow_own": True, "own": [bad, mine, 3]}
    path.write_text(json.dumps(raw), encoding="utf-8")
    cfg = load_config()
    assert [s.id for s in cfg.own] == ["mine"] and cfg.enabled == {"notion": True}
    save_config(cfg)
    save_config(cfg)
    assert [json.loads(p.read_bytes()) for p in _aside(path)] == [raw], "the entry that was left out is kept"


# --------------------------------------------------------------------------- memory: what is deleted stays deleted


def test_a_deleted_memory_never_comes_back():
    memory.save_preferences("likes tea\nlives in Cairo")
    memory.save_preferences("likes tea")
    path = memory._file()
    assert not any(b"Cairo" in p.read_bytes() for p in safe_file.family(path))
    path.write_bytes(b"{")
    assert memory.read_preferences() == "likes tea"


def test_clearing_memory_removes_every_file_kept_beside_it():
    memory.save_preferences("likes tea")
    path = memory._file()
    path.write_bytes(path.read_bytes()[:-3])
    assert memory.read_preferences() == "likes tea" and len(safe_file.family(path)) == 3
    path.with_name(path.name + ".tmp").write_text("likes tea")  # left by a crash of an older version
    assert memory.save_preferences("", user=True)
    assert safe_file.family(path) == [] and memory.read_preferences() == ""


def test_a_line_deleted_later_goes_from_the_damaged_file_too():
    memory.save_preferences('likes "tea"\nlives in القاهرة')
    path = memory._file()
    path.write_bytes(path.read_bytes()[:-1])
    memory.read_preferences()
    assert memory.save_preferences('likes "tea"\nlives in القاهرة\nnew') and len(_aside(path)) == 1
    assert memory.save_preferences("lives in القاهرة\nnew")
    assert _aside(path) == [] and memory.read_preferences() == "lives in القاهرة\nnew"


def test_memory_removed_while_an_older_voxling_ran_does_not_return():
    memory.save_preferences("likes tea")
    memory._file().unlink()  # what "Clear" in 0.5.4 does: it knows of no copy
    memory.check_file()
    assert memory.read_preferences() == "" and safe_file.family(memory._file()) == []


def test_one_line_memory_never_holds_does_not_hide_the_others():
    memory._file().write_text(json.dumps({"preferences": "likes tea\nmy password is banana\nlikes jazz"}),
                              encoding="utf-8")
    assert memory.read_preferences() == "likes tea\nlikes jazz"


def test_private_mode_uses_and_writes_no_memory():
    memory.save_preferences("likes tea")
    path = memory._file()
    path.write_bytes(b"{")
    private.start()
    try:
        assert memory.read_preferences() == "" and not memory.save_preferences("a secret plan")
        assert not any(b"secret" in p.read_bytes() for p in safe_file.family(path))
    finally:
        private.end()
    assert memory.read_preferences() == "likes tea"


def test_delete_my_data_takes_the_copies_too(monkeypatch):
    class Keys:
        def delete_all(self):
            return 0

    for k in KEPT.values():
        k.first()
        k.path().write_bytes(b"{")
        k.seen()
    home = settings_path().parent
    (home / "settings.txt").write_text("the user's own")
    monkeypatch.setattr("voxling.ui.autostart.current_command", lambda key=None: None)
    monkeypatch.setattr("voxling.ui.autostart.legacy_names", lambda key=None: [])
    assert userdata.remove_user_data(secrets=Keys()) == []
    assert [p.name for p in home.iterdir()] == ["settings.txt"]


def test_file_skills_never_touch_the_copies(tmp_path, monkeypatch):
    from voxling.skills.base import is_voxling_data
    from voxling.skills.files import is_secret_file

    save_settings(Settings())
    memory.save_preferences("likes tea")
    settings_path().write_bytes(b"{")
    load_settings()
    assert len(safe_file.family(settings_path())) == 3
    assert all(is_voxling_data(p) for p in safe_file.family(settings_path()))
    assert all(is_secret_file(Path("C:/elsewhere") / p.name) for p in safe_file.family(memory._file()))


# --------------------------------------------------------------------------- what the user is told


class _Signal:
    def __init__(self):
        self.sent = []

    def emit(self, *a):
        self.sent.append(a)


class _Bridge:
    def __init__(self):
        self.notice = _Signal()


def test_the_start_tells_it_all_in_one_notice_and_once():
    safe_file.listen(None)
    save_settings(_settings())
    WF.WorkflowStore().add(_workflow("Morning"))
    for p in (settings_path(), WF.store_path()):
        p.write_bytes(b"{")
    safe_file.copy_path(settings_path()).unlink()
    load_settings()
    app._check_saved_files()
    bridge = _Bridge()
    app._tell_saved_files(bridge)
    (level, message, hint), = bridge.notice.sent
    assert level == "warn" and message.startswith("Your settings file was damaged, so Voxling reset it.")
    assert "restored them from its copy" in message
    assert "Settings > Safety" in hint and "spending limits" in hint
    app._tell_saved_files(bridge)
    assert len(bridge.notice.sent) == 1
    memory.save_preferences("likes tea")  # damage found later, while Voxling runs, is told then
    memory._file().write_bytes(b"{")
    memory.read_preferences()
    assert len(bridge.notice.sent) == 2 and "saved preferences" in bridge.notice.sent[1][1]


def test_a_start_with_nothing_wrong_says_nothing():
    safe_file.listen(None)
    load_settings()
    app._check_saved_files()
    bridge = _Bridge()
    app._tell_saved_files(bridge)
    assert bridge.notice.sent == []


def test_every_event_has_its_words_in_every_language():
    from voxling.ui import i18n

    kinds = {(kind, what) for kind in KEPT for what in ("restored", "reset")}
    assert kinds <= set(app.SAVED_FILE_NOTICES)
    before = i18n.current()
    try:
        for code in ("ar", "es", "fr", "nl"):
            i18n.set_language(code)
            for message, hint in app.SAVED_FILE_NOTICES.values():
                assert i18n.tr(message) != message and (not hint or i18n.tr(hint) != hint)
            both = app.saved_files_notice([("settings", "restored"), ("memory", "restored")])
            assert i18n.tr(str(both[0])) != both[0]
    finally:
        i18n.set_language(before)
