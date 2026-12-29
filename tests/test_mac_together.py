"""The Mac window with the real voice, key and service code behind it: Voxling's service is played on this computer, and
only the microphone and the speaker are stand-ins."""
from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QAbstractSpinBox, QDialog

from voxling.brain.live import gemini, openai_realtime
from voxling.core import branding, service
from voxling.core.config import Settings
from voxling.mac import live, plan, window
from voxling.ui import i18n

from . import voxling_service_fake as F
from .test_mac_plan import cloud  # noqa: F401
from .test_mac_window import buttons, make, until  # noqa: F401

WRONG = "vox_" + "Wrong000" * 5
SOUND, KEY_, AGAIN = "Open System Settings", "Check the key", "Try again"


def settings(cloud, **kw):  # noqa: F811
    return Settings(base_urls={"voxling": cloud.url}, **kw)


@pytest.fixture
def speak(cloud, make, monkeypatch):  # noqa: F811
    """Press Start talking and wait for the card that says what went wrong."""
    sound = SimpleNamespace(start=lambda *a: None, stop=lambda: None, flush=lambda: None)
    monkeypatch.setattr(live, "MicStream", lambda **kw: sound)
    monkeypatch.setattr(live, "SpeakerStream", lambda: sound)
    monkeypatch.setattr(window, "microphone_status", lambda: "allowed")

    def start(language="en", key=F.KEY, code="voxling"):
        i18n.set_language(language)
        w = make((code,), settings(cloud, ui_language=language, onboarded=True))
        w.store[code] = key
        w.talk.click()
        until(lambda: w._troubled and w.job is None)
        return w

    start.cloud = cloud
    return start


def broken(*_):
    raise OSError("no such device")


def card(w):
    until(lambda: AGAIN in buttons(w) or KEY_ in buttons(w))  # it is laid out a moment after the words
    return w.response.toPlainText(), [name for name in buttons(w) if name in (SOUND, KEY_, AGAIN)]


# ---- what went wrong with the voice


@pytest.mark.parametrize("code, what, fixes", [
    ("voxling_key_unknown", "Voxling does not know this key.", {KEY_, AGAIN}),
    ("voxling_key_inactive", "Your Voxling plan is not active.", {KEY_}),
    ("voxling_allowance_used", "You have used all of this month's Voxling allowance.", {KEY_}),
    ("voxling_first_days", "You have used as much of your Voxling plan as you can in its first days.", {KEY_}),
    ("voxling_busy", "Voxling's service is busy right now.", {AGAIN}),
])
def test_a_refusal_of_the_service_reaches_the_card(speak, code, what, fixes):
    speak.cloud.refuse = code
    text, offered = card(speak())
    assert text.startswith(what) and set(offered) == fixes and "Settings > Your key" not in text


def test_a_service_that_cannot_be_reached_reaches_the_card(speak, monkeypatch):
    async def connect(url, **options):
        raise OSError("no route")

    monkeypatch.setattr(gemini, "ws_connect", connect)
    assert card(speak()) == ("Voxling could not reach its service. Check your internet connection and try again.", [AGAIN])


@pytest.mark.parametrize("part, said", [("MicStream", live.MIC_ERROR), ("SpeakerStream", live.SPEAKER_ERROR)])
def test_a_microphone_or_a_speaker_that_does_not_open_reaches_the_card(speak, monkeypatch, part, said):
    monkeypatch.setattr(live, part, lambda **kw: SimpleNamespace(start=broken, stop=lambda: None))
    text, offered = card(speak())
    assert text == said and set(offered) == {SOUND, AGAIN}


@pytest.mark.parametrize("code", ["voxling_key_unknown", "voxling_allowance_used", "unreachable", "microphone"])
def test_the_card_follows_the_language_of_the_window(speak, monkeypatch, code):
    """The Arabic window of the first test on a real Mac said it in English."""
    async def connect(url, **options):
        raise OSError("no route")

    if code == "microphone":
        monkeypatch.setattr(live, "MicStream", lambda **kw: SimpleNamespace(start=broken, stop=lambda: None))
    elif code == "unreachable":
        monkeypatch.setattr(gemini, "ws_connect", connect)
    else:
        speak.cloud.refuse = code
    text = speak("ar").response.toPlainText()
    assert re.search("[\u0600-\u06ff]", text)
    assert not re.search(r"[A-Za-z]{2,}", re.sub(r"Voxling|API|VPN|Mac", "", text)), text


# ---- the hints of the shared code


def test_no_hint_names_a_page_that_only_windows_has():
    said = [hint for table in (service.PROBLEMS, service.PROBLEMS_LIVE) for _what, hint, *_ in table.values()]
    said += [branding.KEY[1], branding.ALLOWANCE[1], service.UNREACHABLE[1]]
    said += [getattr(module, name) for module in (gemini, openai_realtime) for name in dir(module) if name.startswith("HINT_")]
    assert sum("Your key" in hint for hint in said) >= 9
    for hint in said:
        shown = plan.here(hint)
        assert "Your key" not in shown, hint
        i18n.set_language("nl")
        assert not shown or i18n.tr(shown) != shown, shown
        i18n.set_language("en")


# ---- the key


def first_steps(make, cloud):  # noqa: F811
    w = make((), settings(cloud, ui_language="en"))
    w.setup.go("voxling")

    def save(key):
        w.setup.field.setText(key)
        w.setup.check.click()
        until(lambda: w.setup.step == "permissions" or w.setup.check.isEnabled())
        return w.setup.message.text() if w.setup.step == "voxling" else "kept"

    return w.store, save


def key_window(make, cloud):  # noqa: F811
    w = make((), settings(cloud, ui_language="en", onboarded=True))
    dialog = window.VoxlingKey(w, w.store)

    def save(key):
        dialog.field.setText(key)
        dialog.save.click()
        until(lambda: dialog.field.isEnabled())
        return "kept" if dialog.saved else dialog.message.text()

    return w.store, save


@pytest.mark.parametrize("way", [first_steps, key_window])
def test_both_ways_to_a_key_ask_the_service_and_then_keep_it(cloud, make, way):  # noqa: F811
    store, save = way(make, cloud)
    asked = len(cloud.seen)
    refused = save(WRONG)
    assert refused == plan.told(service.error("voxling_key_unknown")) and store == {}
    assert save(f"  {F.KEY}\n") == "kept" and store == {"voxling": F.KEY}
    paths = [(method, path) for method, path, _key in cloud.seen[asked:]]
    assert paths and {key for *_, key in cloud.seen[asked:]} == {WRONG, F.KEY}
    assert cloud.elsewhere == []


def test_after_the_first_steps_the_voice_uses_the_new_key(cloud, make, speak):  # noqa: F811
    store, save = first_steps(make, cloud)
    assert save(F.KEY) == "kept"
    cloud.refuse = "voxling_allowance_used"
    speak(key=store["voxling"])
    assert ("LIVE", F.KEY) in [(method, key) for method, _path, key in cloud.seen]


# ---- the limits


def test_the_limits_look_like_the_other_fields(make):  # noqa: F811
    w = make()
    for box in (w.options.daily, w.options.monthly):
        assert box.buttonSymbols() is QAbstractSpinBox.ButtonSymbols.NoButtons
    assert isinstance(w.options, QDialog) and "QAbstractSpinBox" in w.styleSheet()
