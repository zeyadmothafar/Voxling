"""How spoken replies are read aloud: the "match" default and moving untouched older settings to it."""
from __future__ import annotations

import json

import pytest

from voxling.core.config import SETTINGS_VERSION, Settings, load_settings, save_settings


def _load(tmp_path, data: dict) -> Settings:
    p = tmp_path / "settings.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return load_settings(p)


def test_a_new_install_speaks_with_the_conversation_voice(tmp_path):
    assert Settings().tts == "match"
    assert load_settings(tmp_path / "missing.json").tts == "match"


def test_an_untouched_older_default_moves_to_the_conversation_voice(tmp_path):
    s = _load(tmp_path, {"tts": "windows", "tts_voice": "", "settings_version": 3, "provider": "gemini:gemini-4-hydrogen"})
    assert s.tts == "match" and s.settings_version == SETTINGS_VERSION


@pytest.mark.parametrize("saved", [
    {"tts": "windows", "tts_voice": "HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Speech_OneCore\\Voices\\Tokens\\Naayf"},
    {"tts": "openai:nova"},
    {"tts": "off"},
    {"tts": "windows", "settings_version": SETTINGS_VERSION},  # chosen on the new Settings page
])
def test_an_explicit_choice_is_kept(tmp_path, saved):
    data = {"settings_version": 3, **saved}
    s = _load(tmp_path, data)
    assert (s.tts, s.tts_voice) == (saved["tts"], saved.get("tts_voice", ""))


def test_the_voice_settings_round_trip(tmp_path):
    p = tmp_path / "settings.json"
    for tts in ("match", "windows", "openai:sage", "gemini:Kore@gemini-3.8-flash-tts", "off"):
        s = Settings(tts=tts, tts_voice="voice-2" if tts == "windows" else "", tts_rate=1.35, tts_enabled=tts != "off",
                     live_voice="Kore")
        save_settings(s, p)
        back = load_settings(p)
        assert (back.tts, back.tts_voice, back.tts_rate, back.tts_enabled, back.live_voice) == (
            s.tts, s.tts_voice, 1.35, s.tts_enabled, "Kore")
        # Saving again never moves a choice: "windows" saved now is a choice.
        save_settings(back, p)
        assert load_settings(p).tts == tts
