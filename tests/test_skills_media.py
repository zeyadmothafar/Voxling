"""Media skills against a fake backend. No real media key is ever pressed.

The only real Windows call is the read-only "what's playing" check (marked
``real``): it prints that the call worked and the type of what came back,
never a title or an app name.
"""
from __future__ import annotations

import asyncio
import sys

import pytest

from voxling.skills import base, media
from voxling.skills.base import SkillContext
from voxling.skills.system import BackendError


class FakeMedia:
    def __init__(self) -> None:
        self.pressed: list[str] = []
        self.info: dict | None = {"app": "Spotify", "status": "paused", "title": "Song", "artist": "Band",
                                  "album": "Record"}
        self.read_error: Exception | None = None
        self.press_error: Exception | None = None

    def press(self, action: str) -> None:
        if self.press_error is not None:
            raise self.press_error
        self.pressed.append(action)

    def now_playing(self):
        if self.read_error is not None:
            raise self.read_error
        return self.info


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    """Every test runs on a fake; the real key press and real input are made to raise."""
    def forbidden(*a, **k):
        raise AssertionError("a test tried to press a real media key")

    monkeypatch.setattr(media.MediaBackend, "press", forbidden)
    from voxling.win import input as winput

    monkeypatch.setattr(winput.SendInputBackend, "post", forbidden)
    monkeypatch.setattr(winput, "_send_input", forbidden)
    f = FakeMedia()
    old = media.set_backend(f)
    yield f
    media.set_backend(old)


def run(name: str, **args):
    return asyncio.run(base.get(name).run(args, SkillContext(settings=None)))


EXPECTED = {"media.play", "media.pause", "media.play_pause", "media.next", "media.previous", "media.stop",
            "media.now_playing"}


def test_registered_and_safe():
    mine = {n for n in base.REGISTRY if n.startswith("media.")}
    assert mine == EXPECTED
    for name in mine:
        s = base.get(name)
        assert s.group == "media" and s.summary and s.params["type"] == "object"
        assert s.risk({}, SkillContext(settings=None)).level == "safe"
        assert s.describe({}).endswith(".")


@pytest.mark.parametrize("name,key", [("media.next", "next"), ("media.previous", "previous"),
                                      ("media.stop", "stop"), ("media.play_pause", "play_pause")])
def test_keys(fake, name, key):
    r = run(name)
    assert r.ok and fake.pressed == [key] and r.data == {"key": key}


def test_play_when_paused_presses_the_key(fake):
    r = run("media.play")
    assert r.ok and fake.pressed == ["play_pause"]


def test_play_when_already_playing_does_nothing(fake):
    fake.info["status"] = "playing"
    r = run("media.play")
    assert r.ok and fake.pressed == [] and r.summary == 'Already playing "Song" by Band in Spotify.'


def test_pause_when_playing(fake):
    fake.info["status"] = "playing"
    r = run("media.pause")
    assert r.ok and fake.pressed == ["play_pause"] and r.summary == "Paused."


def test_pause_when_already_paused_or_nothing_does_not_start_playback(fake):
    r = run("media.pause")
    assert r.ok and fake.pressed == []
    fake.info = None
    r = run("media.pause")
    assert r.ok and fake.pressed == [] and r.summary == "Nothing is playing."


def test_pause_when_windows_cannot_say_still_presses(fake):
    fake.read_error = BackendError("Windows did not say what is playing.")
    r = run("media.pause")
    assert r.ok and fake.pressed == ["play_pause"]


def test_press_failure_is_a_plain_sentence(fake):
    fake.press_error = OSError("blocked")
    r = run("media.next")
    assert not r.ok and r.error == "Windows did not accept the media key."


def test_now_playing(fake):
    r = run("media.now_playing")
    assert r.ok and r.summary == '"Song" by Band in Spotify, paused.'
    assert r.data["playing"] is False and r.data["title"] == "Song"


def test_now_playing_nothing(fake):
    fake.info = None
    r = run("media.now_playing")
    assert r.ok and r.summary == "No app is playing media right now." and r.data == {"playing": False}


def test_now_playing_unreachable(fake):
    fake.read_error = BackendError("Windows did not say what is playing.")
    r = run("media.now_playing")
    assert not r.ok and r.error == "Windows did not say what is playing."


def test_now_playing_without_title(fake):
    fake.info = {"app": "Google Chrome", "status": "playing", "title": "", "artist": "", "album": ""}
    assert run("media.now_playing").summary == "Something in Google Chrome, playing."


@pytest.mark.parametrize("aumid,name", [
    ("Spotify.exe", "Spotify"), ("Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic", "Media Player"),
    ("MSEdge", "Microsoft Edge"), ("Chrome", "Google Chrome"), ("308046B0AF4A39CB", "Firefox"),
    ("C:\\Program Files\\Foo\\foo.exe", "foo"), ("", ""),
])
def test_app_names(aumid, name):
    assert media.app_name(aumid) == name


def test_real_press_uses_tagged_media_keys(monkeypatch):
    """MediaBackend.press goes through SendInputBackend with the media key names; nothing is sent."""
    from voxling.core.types import InputEvent
    from voxling.win import input as winput

    sent: list[list[InputEvent]] = []
    monkeypatch.setattr(winput.SendInputBackend, "post", lambda self, events: sent.append(list(events)))
    for action in ("play_pause", "next", "previous", "stop"):
        _real_press(media.MediaBackend(), action)  # the original method; the fixture patched the class
    keys = [[(e.kind, e.key) for e in batch] for batch in sent]
    assert keys == [[("key_down", k), ("key_up", k)] for k in ("playpause", "nexttrack", "prevtrack", "mediastop")]


_real_press = media.MediaBackend.press


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_media_key_events_carry_voxlings_tag():
    """Translate (never send) a media key: it is extended and tagged as Voxling's own input."""
    from voxling.core.types import InputEvent
    from voxling.win import input as winput

    down = winput.SendInputBackend().translate(InputEvent("key_down", key="playpause"))[0]
    assert down.ki.wVk == 0xB3 and down.ki.dwExtraInfo == winput.OUR_TAG
    assert down.ki.dwFlags & winput.KEYEVENTF_EXTENDEDKEY


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_real_read_now_playing():
    info = media.MediaBackend().now_playing()  # read only
    assert info is None or info["status"] in {"closed", "opened", "changing", "stopped", "playing", "paused"}
    print(f"read now playing worked: {type(info).__name__}")
