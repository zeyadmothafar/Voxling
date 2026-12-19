"""Media playback (group "media").

Play, pause, next, previous and stop press the keyboard's media keys through
``SendInput`` (``voxling.win.input``), tagged as Voxling's own input like every
other key Voxling presses; Windows hands them to whichever app owns the media
session (Spotify, a browser tab, Media Player...).

"What's playing" reads the Global System Media Transport Controls (WinRT
``Windows.Media.Control``): through Python WinRT when that package is
installed, else through Windows PowerShell's WinRT bridge (hidden). The same
read lets "play" and "pause" do nothing when the music is already in that
state, instead of toggling it the wrong way.

After a key, the same read checks that it worked (the completion contract,
``SkillResult.verified``): play and pause read the playback status, next and
previous whether the title changed, polling for at most ``READ_BACK_S``. Only
the fast WinRT read is used for that; through PowerShell (seconds per read) the
result stays unverified.

Every Windows call goes through ``MediaBackend``; tests swap it with
``set_backend(fake)`` so no real key is pressed. Track titles are returned to
the model but never logged.
"""
from __future__ import annotations

import asyncio
import logging
import re
import subprocess
import time
from typing import Any, Awaitable, Callable

from ..core.text import N_
from .base import SkillContext, SkillResult
from .system import BackendError, PowerShellError, _call, _fail, _obj, _ok, add, powershell_json, winrt_wait

log = logging.getLogger("voxling.skills.media")

KEYS = {"play_pause": "playpause", "next": "nexttrack", "previous": "prevtrack", "stop": "mediastop"}
READ_BACK_S = 0.6  # how long a key's read-back polls "what's playing" at most
READ_BACK_STEP_S = 0.15
_STATUS = {0: "closed", 1: "opened", 2: "changing", 3: "stopped", 4: "playing", 5: "paused"}

_PS_NOW_PLAYING = r"""
$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType=WindowsRuntime]
$mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
$s = $mgr.GetCurrentSession()
if ($null -eq $s) { return [pscustomobject]@{ session = $false } }
$status = ([string]$s.GetPlaybackInfo().PlaybackStatus).ToLower()
$p = $null
try { $p = Await ($s.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties]) } catch { }
[pscustomobject]@{ session = $true; app = [string]$s.SourceAppUserModelId; status = $status;
  title = [string]$p.Title; artist = [string]$p.Artist; album = [string]$p.AlbumTitle }
"""

_APP_NAMES = {
    "spotify": "Spotify", "zunemusic": "Media Player", "zunevideo": "Movies & TV", "msedge": "Microsoft Edge",
    "chrome": "Google Chrome", "firefox": "Firefox", "308046b0af4a39cb": "Firefox", "vlc": "VLC",
    "itunes": "iTunes", "applemusic": "Apple Music", "opera": "Opera", "brave": "Brave", "foobar2000": "foobar2000",
    "musicbee": "MusicBee", "aimp": "AIMP", "deezer": "Deezer", "tidal": "TIDAL",
}


def app_name(aumid: str) -> str:
    """'Spotify.exe' -> 'Spotify'; 'Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic' -> 'Media Player'."""
    raw = (aumid or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    for key, name in _APP_NAMES.items():
        if key in low:
            return name
    tail = re.split(r"[!\\/]", raw)[-1]
    tail = re.sub(r"\.exe$", "", tail, flags=re.I)
    tail = re.sub(r"_[a-z0-9]{13}$", "", tail.split(".")[-1] if "." in tail else tail)
    return tail or raw


class MediaBackend:
    """Every Windows call the media skills make. Tests replace it with a fake (``set_backend``)."""

    @property
    def quick_read(self) -> bool:
        """Can ``now_playing`` answer in well under a second (Python WinRT, not PowerShell)?"""
        try:
            import winrt.windows.media.control  # noqa: F401 - optional package
        except ImportError:
            return False
        return True

    def press(self, action: str) -> None:
        from ..core.types import InputEvent
        from ..win.input import SendInputBackend

        key = KEYS[action]
        SendInputBackend().post([InputEvent("key_down", key=key), InputEvent("key_up", key=key)])

    def now_playing(self) -> dict[str, Any] | None:
        """{"app", "status", "title", "artist", "album"} of the current media session, or None when there is none.

        Raises ``BackendError`` when Windows cannot be asked at all.
        """
        try:
            import winrt.windows.media.control  # noqa: F401 - optional package
        except ImportError:
            return self._now_playing_ps()
        return self._now_playing_winrt()

    @staticmethod
    def _now_playing_winrt() -> dict[str, Any] | None:
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager

        session = winrt_wait(Manager.request_async()).get_current_session()
        if session is None:
            return None
        status = _STATUS.get(int(session.get_playback_info().playback_status), "unknown")
        title = artist = album = ""
        try:
            props = winrt_wait(session.try_get_media_properties_async())
            title, artist, album = props.title or "", props.artist or "", props.album_title or ""
        except Exception:
            pass
        return {"app": app_name(session.source_app_user_model_id or ""), "status": status, "title": title,
                "artist": artist, "album": album}

    @staticmethod
    def _now_playing_ps() -> dict[str, Any] | None:
        try:
            data = powershell_json(_PS_NOW_PLAYING, winrt=True, timeout=15.0) or {}
        except (PowerShellError, subprocess.TimeoutExpired):
            raise BackendError(N_("Windows did not say what is playing.")) from None
        if not data.get("session"):
            return None
        return {"app": app_name(str(data.get("app") or "")), "status": str(data.get("status") or "unknown"),
                "title": str(data.get("title") or ""), "artist": str(data.get("artist") or ""),
                "album": str(data.get("album") or "")}


_backend: Any = None


def backend() -> Any:
    global _backend
    if _backend is None:
        _backend = MediaBackend()
    return _backend


def set_backend(b: Any) -> Any:
    """Swap the backend (tests); returns the previous one. ``None`` goes back to the real one."""
    global _backend
    old, _backend = _backend, b
    return old


# --------------------------------------------------------------------------- skills


def describe_track(info: dict[str, Any]) -> str:
    title = info.get("title") or ""
    artist = info.get("artist") or ""
    app = info.get("app") or ""
    what = f'"{title}"' if title else "something"
    if artist:
        what += f" by {artist}"
    if app:
        what += f" in {app}"
    return what


async def _status() -> dict[str, Any] | None | bool:
    """The current session, None when there is none, or False when Windows could not be asked."""
    try:
        return await _call(backend().now_playing)
    except Exception as exc:  # the key still works without it
        log.debug("media session read failed (%s)", type(exc).__name__)
        return False


async def _press(action: str) -> None:
    try:
        await _call(backend().press, action)
    except BackendError:
        raise
    except Exception as exc:
        log.warning("media key %s failed (%s)", action, type(exc).__name__)
        raise BackendError(N_("Windows did not accept the media key.")) from None


_STILL = ("paused", "stopped", "closed", "none")  # a status where nothing plays


def _verdict(action: str, before: dict[str, Any] | None, after: dict[str, Any] | None) -> bool | None:
    """What one read after the key says: True it worked, False it plainly did not, None cannot tell (yet)."""
    status = after["status"] if after else "none"
    if action == "play":
        return True if status == "playing" else False if status in _STILL else None
    if action in ("pause", "stop"):
        return True if status in _STILL else False if status == "playing" else None
    if action == "play_pause":
        was = before["status"] if before else ""
        if was == "playing":
            return True if status in _STILL else False if status == "playing" else None
        if was in ("paused", "stopped"):
            return True if status == "playing" else False if status in _STILL else None
        return None
    # next / previous: a new title shows it worked. The same title proves nothing: "previous" restarts the
    # track a few seconds in, and a browser takes a while to load the next video.
    if before and after and (after.get("title"), after.get("artist")) != (before.get("title"), before.get("artist")):
        return True
    return None


def _seen(after: dict[str, Any] | None) -> str:
    if not after:
        return "no app is playing media"
    return f"playback reads {after['status']}" + (", with another title" if after.get("title") else "")


async def _read_after(action: str, before: dict[str, Any] | None) -> tuple[bool | None, str]:
    """Poll what's playing for at most ``READ_BACK_S`` until the key shows. Never raises."""
    until = time.monotonic() + READ_BACK_S
    verdict: bool | None = None
    after: dict[str, Any] | None = None
    while True:
        await asyncio.sleep(READ_BACK_STEP_S)
        got = await _status()
        if got is False:  # Windows could not be asked
            return None, ""
        after = got
        verdict = _verdict(action, before, after)
        if verdict is True or time.monotonic() >= until:
            break
    if verdict is None:
        return None, ""
    seen = _seen(after)
    if action in ("next", "previous") or after is None:
        return verdict, seen
    return verdict, f"playback reads {after['status']}"


def _quick() -> bool:
    try:
        return bool(getattr(backend(), "quick_read", True))
    except Exception:
        return False


async def _verified(result: SkillResult, action: str, before: dict[str, Any] | None) -> SkillResult:
    try:
        result.verified, result.seen = await _read_after(action, before)
    except Exception as exc:  # a read-back never fails the skill
        log.debug("media read-back failed (%s)", type(exc).__name__)
        result.verified, result.seen = None, ""
    return result


def _key_skill(action: str) -> Callable[[dict[str, Any], SkillContext], Awaitable[SkillResult]]:
    async def run(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        if action in ("play", "pause"):
            info = await _status()
            if isinstance(info, dict):
                if action == "play" and info["status"] == "playing":
                    return SkillResult(True, f"Already playing {describe_track(info)}.", {"status": "playing"},
                                       verified=True, seen="playback reads playing")
                if action == "pause" and info["status"] in ("paused", "stopped", "closed"):
                    return SkillResult(True, "Nothing is playing; it is already paused.", {"status": info["status"]},
                                       verified=True, seen=f"playback reads {info['status']}")
            elif info is None and action == "pause":
                return SkillResult(True, "Nothing is playing.", {"status": "none"}, verified=True,
                                   seen="no app is playing media")
            await _press("play_pause")
            res = _ok("Pressed Play." if action == "play" else "Paused.", key="play_pause")
            return await _verified(res, action, info) if info is not False and _quick() else res
        quick = _quick()
        before = await _status() if quick else False
        await _press(action)
        res = _ok({"play_pause": "Pressed Play/Pause.", "next": "Skipped to the next track.",
                   "previous": "Went back to the previous track.", "stop": "Stopped playback."}[action], key=action)
        return await _verified(res, action, before) if before is not False else res

    return run


async def _now_playing(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    try:
        info = await _call(backend().now_playing)
    except BackendError as exc:
        return _fail(exc.message)
    if info is None:
        return _ok("No app is playing media right now.", playing=False)
    state = {"playing": "playing", "paused": "paused", "stopped": "stopped"}.get(info["status"], info["status"])
    what = describe_track(info)
    return _ok(f"{what[0].upper()}{what[1:]}, {state}.", playing=info["status"] == "playing", **info)


def _register() -> None:
    nothing = _obj()  # every media skill is "safe": a key press the user asked for, or a read
    add("media.play", "Resume or start media playback (does nothing if already playing).", nothing,
        _key_skill("play"), lambda a: "Press Play.")
    add("media.pause", "Pause media playback (does nothing if nothing is playing).", nothing, _key_skill("pause"),
        lambda a: "Pause the media.")
    add("media.play_pause", "Press the Play/Pause media key (toggles).", nothing, _key_skill("play_pause"),
        lambda a: "Press Play/Pause.")
    add("media.next", "Skip to the next track.", nothing, _key_skill("next"), lambda a: "Skip to the next track.")
    add("media.previous", "Go back to the previous track.", nothing, _key_skill("previous"),
        lambda a: "Go back to the previous track.")
    add("media.stop", "Stop media playback.", nothing, _key_skill("stop"), lambda a: "Stop the media.")
    add("media.now_playing", "Say what is playing: title, artist, app, and whether it is playing or paused.",
        nothing, _now_playing, lambda a: "Read what is playing.")


_register()
