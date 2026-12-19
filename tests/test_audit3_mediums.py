"""Audit 3, other mediums: settings bounds and other small reliability fixes."""
from __future__ import annotations

import json
import math

from voxling.core.config import Settings, load_settings


def _load(tmp_path, raw: str):
    path = tmp_path / "settings.json"
    path.write_text(raw, encoding="utf-8")
    return load_settings(path)


def test_non_finite_and_out_of_range_numbers_in_settings_do_not_reach_the_app(tmp_path):
    d = Settings()
    # json.loads reads NaN and Infinity; a hand-edited file can hold them, or absurd numbers
    s = _load(tmp_path, '{"tts_rate": NaN, "max_turns": -5, "max_seconds": 1e400, "jpeg_quality": 100000,'
                        ' "max_edge": 0, "live_max_minutes": 99999999999999999999999, "confirm_timeout_s": -1,'
                        ' "element_limit": 3.5, "live_silence_end_s": Infinity}')
    assert math.isfinite(s.tts_rate) and s.tts_rate == d.tts_rate
    assert s.max_turns >= 1
    assert s.max_seconds == d.max_seconds  # inf is not an int: the default
    assert 1 <= s.jpeg_quality <= 100
    assert s.max_edge >= 320
    assert s.live_max_minutes <= 120
    assert s.confirm_timeout_s >= 5
    assert s.element_limit == d.element_limit  # 3.5 is the wrong type
    assert s.live_silence_end_s == d.live_silence_end_s
    s = _load(tmp_path, '{"tts_rate": -inf}'.replace("-inf", "-Infinity"))
    assert s.tts_rate == d.tts_rate
    s = _load(tmp_path, '{"tts_rate": 40}')
    assert 0.5 <= s.tts_rate <= 2.0


def test_in_range_numbers_in_settings_are_kept(tmp_path):
    s = _load(tmp_path, json.dumps({"tts_rate": 1.3, "max_turns": 25, "jpeg_quality": 85, "live_max_minutes": 45,
                                    "max_edge": 1920, "confirm_timeout_s": 60}))
    assert (s.tts_rate, s.max_turns, s.jpeg_quality, s.live_max_minutes, s.max_edge, s.confirm_timeout_s) == (
        1.3, 25, 85, 45, 1920, 60)


def test_unknown_choice_values_in_settings_fall_back_to_the_default(tmp_path):
    d = Settings()
    bad = {"mode": "god-mode", "drive_fallback": "yolo", "theme": "neon", "motion": "fast",
           "interaction": "telepathy", "live_speaker": "bone", "live_noise_filter": "max",
           "planner_speed": "ludicrous", "effort": "infinite", "decider": "oracle",
           "arabic_dialect": "klingon", "ui_language": "../../etc"}
    s = _load(tmp_path, json.dumps(bad))
    for name in bad:
        assert getattr(s, name) == getattr(d, name), name


def test_known_choice_values_in_settings_are_kept(tmp_path):
    good = {"mode": "drive", "drive_fallback": "never", "theme": "dark", "motion": "off", "interaction": "push",
            "live_speaker": "headphones", "live_noise_filter": "strong", "planner_speed": "careful",
            "effort": "high", "decider": "ollama", "arabic_dialect": "egyptian", "ui_language": "ar"}
    s = _load(tmp_path, json.dumps(good))
    for name, value in good.items():
        assert getattr(s, name) == value, name


def test_the_settings_choice_lists_match_the_modules_that_use_them():
    from voxling.brain.decide import DECIDERS
    from voxling.brain.live.prompt import ARABIC_DIALECTS
    from voxling.brain.providers.base import EFFORT_SCALE
    from voxling.core.config import CHOICES
    from voxling.core.types import MODES
    from voxling.ui import settings as ui

    assert CHOICES["mode"] == MODES and CHOICES["decider"] == DECIDERS and CHOICES["effort"] == EFFORT_SCALE
    assert set(CHOICES["arabic_dialect"]) == {"match", *ARABIC_DIALECTS}
    assert set(CHOICES["drive_fallback"]) == {v for v, _ in ui.FALLBACK_CHOICES}
    assert set(CHOICES["planner_speed"]) == set(ui.SPEED_HELP)
    assert set(CHOICES["live_speaker"]) == set(ui.SPEAKER_HELP)
    assert set(CHOICES["live_noise_filter"]) == set(ui.NOISE_HELP)
    assert set(CHOICES["interaction"]) == set(ui.INTERACTION_HELP)
    assert set(CHOICES["motion"]) == set(ui.MOTION_HELP)


def test_open_with_never_starts_the_app_in_the_file_s_folder(tmp_path, monkeypatch):
    """A DLL planted next to a downloaded file must not be loaded by the app that opens it."""
    from types import SimpleNamespace

    from voxling.skills import apps
    from voxling.win import shell as sh

    program = tmp_path / "Program Files" / "Editor" / "editor.exe"
    program.parent.mkdir(parents=True)
    program.write_bytes(b"MZ")
    download = tmp_path / "Downloads" / "notes.txt"
    download.parent.mkdir()
    download.write_text("x", encoding="utf-8")
    seen = {}

    def execute(info_ref):
        info = info_ref._obj
        seen.update(file=info.lpFile, directory=info.lpDirectory, params=info.lpParameters)
        return 1

    fake_api = SimpleNamespace(user32=SimpleNamespace(AllowSetForegroundWindow=lambda _w: 1),
                               shell32=SimpleNamespace(ShellExecuteExW=execute))
    monkeypatch.setattr(sh, "_api", lambda: fake_api)

    class NoCom:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    monkeypatch.setattr(sh, "_Com", NoCom)
    backend = apps.WindowsAppsBackend(shell=SimpleNamespace(_claim_last_input=lambda: None))
    backend.open_with("exe", str(program), str(download))
    assert seen["file"] == str(program) and str(download) in seen["params"]
    folder = (seen["directory"] or "").rstrip("\\/").lower()
    assert folder != str(download.parent).lower(), "the downloaded file's folder is never the app's working folder"
    assert folder in ("", str(program.parent).lower())


# --------------------------------------------------------------------------- Office teardown


def test_private_word_is_not_called_into_after_it_quit():
    """After Word's Quit its process is gone: releasing our proxy then is a call into a dead COM server
    (RPC_S_CALL_FAILED, 0x800706be, which faulthandler prints as a fatal exception)."""
    import ctypes

    from voxling.skills import office

    events: list[str] = []

    class Proxy(ctypes.c_void_p):  # a COM pointer stand-in: Release on drop while it still points somewhere
        def __init__(self, name):
            super().__init__(0x1000)
            self.name = name

        def Release(self):
            events.append(f"release {self.name}")

        def __del__(self):
            if self:
                self.Release()

    class Word:
        def __init__(self):
            self.Documents = []
            self.__dict__["_comobj"] = Proxy("word")
            self.__dict__["_tinfo"] = Proxy("tinfo")
            self.__dict__["_tcomp"] = Proxy("tcomp")

        def Quit(self, *args):
            events.append("quit")

    app = Word()
    comobj = app._comobj
    layer = office.RealCom(private=True)
    layer._owned = {office.WORD: app}
    del app
    layer._quit_owned()
    assert events[-1] == "quit" and "release tinfo" in events and "release tcomp" in events
    assert events.index("release tinfo") < events.index("quit"), "type information goes while Word still runs"
    del comobj
    assert "release word" not in events, "nothing is released into Word once it has quit"


def test_private_word_that_did_not_quit_is_still_released():
    import ctypes

    from voxling.skills import office

    events: list[str] = []

    class Proxy(ctypes.c_void_p):
        def Release(self):
            events.append("release")

        def __del__(self):
            if self:
                self.Release()

    class Word:
        def __init__(self):
            self.Documents = []
            self.__dict__["_comobj"] = Proxy(0x1000)

        def Quit(self, *args):
            raise OSError("busy")

    layer = office.RealCom(private=True)
    layer._owned = {office.WORD: Word()}
    layer._quit_owned()
    assert events == ["release"], "a Word that is still running gets its reference back"
