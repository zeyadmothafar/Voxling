"""The clipboard and screenshots.

Reading the clipboard asks first (it may hold a password), except when what is there is Voxling's own copy from
this request: text ``clipboard.set`` put there, or what Voxling's own Ctrl+C copied. Windows numbers every change
of the clipboard (``GetClipboardSequenceNumber``); Voxling notes the number its own copy left, and while the
clipboard still has that number, nobody else has put anything there since. Screenshots are
PNG files in Pictures\\Screenshots (or a given path) and/or an image on the
clipboard; Voxling's own windows are left out of every grab Voxling makes
(``voxling.win.capture.own_windows_hidden``), so they are never in the picture. Nothing logged here contains clipboard text.
"""
from __future__ import annotations

import asyncio
import ctypes
import io
import logging
import sys
import threading
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from voxling.core import redact
from voxling.core.text import N_, fmt

from .base import FunctionSkill, Risk, SkillContext, SkillResult, register
from .files import Refused, _deny_write, _resolve

log = logging.getLogger("voxling.skills.clipboard")

READ_MAX_CHARS = 20_000
SET_MAX_CHARS = 1_000_000
_CF_UNICODETEXT = 13
_CF_DIB = 8
_GMEM_MOVEABLE = 0x0002


# --------------------------------------------------------------------------- the Windows clipboard


class WindowsClipboard:
    """Text and images on the Windows clipboard (Win32, no Qt). Every method is blocking."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise Refused(N_("The clipboard is only available on Windows."))
        u = self._u = ctypes.WinDLL("user32", use_last_error=True)
        k = self._k = ctypes.WinDLL("kernel32", use_last_error=True)
        H = wintypes.HANDLE
        u.OpenClipboard.argtypes, u.OpenClipboard.restype = [wintypes.HWND], wintypes.BOOL
        u.CloseClipboard.argtypes, u.CloseClipboard.restype = [], wintypes.BOOL
        u.EmptyClipboard.argtypes, u.EmptyClipboard.restype = [], wintypes.BOOL
        u.IsClipboardFormatAvailable.argtypes, u.IsClipboardFormatAvailable.restype = [wintypes.UINT], wintypes.BOOL
        u.GetClipboardData.argtypes, u.GetClipboardData.restype = [wintypes.UINT], H
        u.SetClipboardData.argtypes, u.SetClipboardData.restype = [wintypes.UINT, H], H
        u.RegisterClipboardFormatW.argtypes, u.RegisterClipboardFormatW.restype = [wintypes.LPCWSTR], wintypes.UINT
        k.GlobalAlloc.argtypes, k.GlobalAlloc.restype = [wintypes.UINT, ctypes.c_size_t], H
        k.GlobalLock.argtypes, k.GlobalLock.restype = [H], ctypes.c_void_p
        k.GlobalUnlock.argtypes, k.GlobalUnlock.restype = [H], wintypes.BOOL
        k.GlobalFree.argtypes, k.GlobalFree.restype = [H], H
        k.GlobalSize.argtypes, k.GlobalSize.restype = [H], ctypes.c_size_t

    def _open(self) -> None:
        for _ in range(20):  # another app may hold the clipboard for a moment
            if self._u.OpenClipboard(None):
                return
            time.sleep(0.05)
        raise Refused(N_("Another app is using the clipboard; try again in a moment."))

    def get_text(self) -> str:
        self._open()
        try:
            if not self._u.IsClipboardFormatAvailable(_CF_UNICODETEXT):
                return ""
            handle = self._u.GetClipboardData(_CF_UNICODETEXT)
            if not handle:
                return ""
            ptr = self._k.GlobalLock(handle)
            if not ptr:
                return ""
            try:
                chars = self._k.GlobalSize(handle) // 2
                return ctypes.wstring_at(ptr, chars).split("\0", 1)[0]
            finally:
                self._k.GlobalUnlock(handle)
        finally:
            self._u.CloseClipboard()

    def has_image(self) -> bool:
        """Is there a picture (CF_DIB) on the clipboard? A read-back after ``set_image``."""
        self._open()
        try:
            return bool(self._u.IsClipboardFormatAvailable(_CF_DIB))
        finally:
            self._u.CloseClipboard()

    def _put(self, fmt_id: int, data: bytes) -> None:
        handle = self._k.GlobalAlloc(_GMEM_MOVEABLE, len(data))
        if not handle:
            raise Refused(N_("Windows did not have memory for the clipboard."))
        ptr = self._k.GlobalLock(handle)
        if not ptr:
            self._k.GlobalFree(handle)
            raise Refused(N_("Windows did not have memory for the clipboard."))
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            self._k.GlobalUnlock(handle)
        if not self._u.SetClipboardData(fmt_id, handle):
            self._k.GlobalFree(handle)  # on success the clipboard owns the memory
            raise Refused(N_("Windows did not accept the clipboard contents."))

    def set_text(self, text: str) -> None:
        data = text.encode("utf-16-le") + b"\0\0"
        self._open()
        try:
            self._u.EmptyClipboard()
            self._put(_CF_UNICODETEXT, data)
        finally:
            self._u.CloseClipboard()

    def set_image(self, image: Any) -> None:
        """A PIL image as CF_DIB (every app) plus "PNG" (apps that keep transparency and quality)."""
        bmp = io.BytesIO()
        image.convert("RGB").save(bmp, "BMP")
        dib = bmp.getvalue()[14:]  # the BITMAPFILEHEADER is not part of a DIB
        png = io.BytesIO()
        image.save(png, "PNG")
        self._open()
        try:
            self._u.EmptyClipboard()
            self._put(_CF_DIB, dib)
            png_format = self._u.RegisterClipboardFormatW("PNG")
            if png_format:
                self._put(png_format, png.getvalue())
        finally:
            self._u.CloseClipboard()


class WindowsGrabber:
    """Screen pixels through ``voxling.win.capture.ScreenCapture`` (Voxling's windows are left out of its grabs),
    with password fields and the Windows credential dialogs painted over (``voxling.win.secret_mask``)."""

    def __init__(self) -> None:
        from voxling.win.capture import ScreenCapture
        from voxling.win.secret_mask import for_this_pc

        self._cap = ScreenCapture()
        self._secrets = for_this_pc()

    def displays(self) -> list[Any]:
        return self._cap.displays()

    def foreground_rect(self) -> tuple[int, int, int, int] | None:
        from voxling.win.shell import WindowsShell

        info = WindowsShell(warm_index=False).foreground()
        return info.rect if info is not None else None

    def grab(self, rect: tuple[int, int, int, int]) -> Any:
        from PIL import Image

        from voxling.core.types import Display

        from voxling.win.capture import blank_image

        x, y, w, h = rect
        blank = self._secrets.areas(tuple(rect))  # raises SecretsUnknown before anything is captured
        try:
            raw = self._cap._grab_raw(Display(id=0, x=x, y=y, width=w, height=h))
            return blank_image(Image.frombuffer("RGB", (w, h), raw, "raw", "BGRX", 0, 1).copy(), blank, tuple(rect))
        finally:
            self._cap.close()


# Tests replace these with fakes; they are called at use time.
def CLIPBOARD() -> Any:  # noqa: N802 - a replaceable factory
    return WindowsClipboard()


# --------------------------------------------------------------------------- Voxling's own copy

OWN_COPY_S = 300.0  # how long Voxling's own copy counts as this request's (a request of several pages takes minutes)
COPY_SETTLE_S = 1.5  # an app's Ctrl+C lands on the clipboard a moment after the keys
_own_lock = threading.Lock()
_own: dict[str, Any] = {"seq": None, "when": 0.0, "job": None}


def _sequence() -> int:
    """Windows' number for the clipboard's contents: it changes whenever anything is put there."""
    if sys.platform != "win32":
        return 0
    try:
        fn = ctypes.windll.user32.GetClipboardSequenceNumber
        fn.restype = wintypes.DWORD
        return int(fn())
    except Exception:  # noqa: BLE001
        return 0


SEQUENCE: Callable[[], int] = _sequence


def _job() -> Any:
    try:
        from voxling.core.save_place import JOB

        return JOB.get()
    except Exception:  # noqa: BLE001
        return None


def note_own_copy(seq: int | None = None, *, app: bool = False, private: bool = False) -> None:
    """The clipboard now holds what Voxling itself put there (``seq``: its number then; default: now). ``app``: an
    app put it there for a step of Voxling's (Ctrl+C, a Copy button); ``private``: see ``note_copy_keys``."""
    import weakref

    seq = SEQUENCE() if seq is None else seq
    if not seq:
        return
    job = _job()
    with _own_lock:
        _own.update(seq=seq, when=time.monotonic(), job=weakref.ref(job) if job is not None else None,
                    app=app, private=private)


def note_copy_keys(before: int, *, private: bool = False) -> None:
    """Voxling pressed Ctrl+C (or clicked Copy): once the app has put its copy on the clipboard, note it as
    Voxling's own. ``private``: the control or its window names a password, a code or a key, so reading the copy
    back still asks. Runs on a short thread so the action is not slowed down."""
    if not before:
        return

    def wait() -> None:
        end = time.monotonic() + COPY_SETTLE_S
        seq = before
        while time.monotonic() < end:
            now = SEQUENCE()
            if now != seq:  # changed: wait until the app has written every format
                seq = now
                time.sleep(0.12)
                continue
            if seq != before:
                break
            time.sleep(0.05)
        if seq != before:
            note_own_copy(seq, app=True, private=private)

    threading.Thread(target=wait, name="own-copy", daemon=True).start()


def own_copy() -> bool:
    """Does the clipboard still hold Voxling's own copy from this request?"""
    with _own_lock:
        seq, when, ref = _own["seq"], _own["when"], _own["job"]
    if not seq or time.monotonic() - when > OWN_COPY_S or SEQUENCE() != seq:
        return False
    job = _job()
    if ref is not None and job is not None and ref() is not job:
        return False  # copied for an earlier request
    return True


def _holds_secret() -> bool:
    """Is Voxling's own copy one an app made (Ctrl+C, a Copy button) of something private: the control or window
    said so, or the text has a password or key in it? The text Voxling itself put there never is."""
    with _own_lock:
        app, private = _own.get("app"), _own.get("private")
    if not app or private:
        return bool(private)
    try:
        text = CLIPBOARD().get_text() or ""
    except Exception:  # noqa: BLE001 - it cannot be read now: ask
        return True
    return redact.scrub(text) != text


def _read_risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    if own_copy() and not _holds_secret():
        return Risk.safe()
    return Risk("confirm", N_("The clipboard may hold a password or other private text."), "privacy")


def GRABBER() -> Any:  # noqa: N802 - a replaceable factory
    return WindowsGrabber()


def _fail(message: str) -> SkillResult:
    return SkillResult(False, str(message), {}, message)


def _skill(name: str, summary: str, params: dict[str, Any], fn, *, risk=None, describe=None) -> None:
    async def do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        try:
            result = await asyncio.to_thread(fn, args, ctx)
        except Refused as exc:
            result = _fail(exc.message)
        except OSError as exc:
            result = _fail(fmt("Windows could not do that: {reason}.",
                               reason=(exc.strerror or str(exc)).strip().rstrip(".")))
        except Exception:
            log.exception("skill %s failed", name)
            result = _fail(N_("Something went wrong with the clipboard or the screenshot."))
        log.info("%s: ok=%s verified=%s", name, result.ok, result.verified)
        return result

    register(FunctionSkill(name, summary, params, do, describe, risk))


# =========================================================================== clipboard.read


def _read(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    text = CLIPBOARD().get_text() or ""
    if not text:
        return SkillResult(True, "The clipboard has no text.", {"text": "", "chars": 0})
    truncated = len(text) > READ_MAX_CHARS
    shown = text[:READ_MAX_CHARS]
    summary = f"The clipboard holds {len(text)} characters of text" + ("; the first part is shown." if truncated else ".")
    data = {"text": shown, "chars": len(text), "truncated": truncated}
    if own_copy():
        data["own_copy"] = True  # what Voxling itself copied in this request
    return SkillResult(True, summary, data)


_skill(
    "clipboard.read",
    "Read the text on the clipboard (what the user copied). Asks first, since it may hold a password.",
    {"type": "object", "properties": {}, "additionalProperties": False},
    _read,
    risk=_read_risk,
    describe=lambda a: "Read the text on the clipboard.",
)


# =========================================================================== clipboard.set


def _set(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    text = str(args.get("text") or "")
    if not text:
        raise Refused(N_("There is no text to put on the clipboard."))
    if len(text) > SET_MAX_CHARS:
        raise Refused(fmt("The text is too long (more than {n} characters).", n=SET_MAX_CHARS))
    board = CLIPBOARD()
    board.set_text(text)
    note_own_copy()
    from voxling.core.installs import UNKNOWN, classify, describe_kind

    kind = classify(text)
    data: dict[str, Any] = {"chars": len(text)}
    said = ""
    if kind != UNKNOWN:  # say which shell a copied command is for, so it is never called the wrong one
        data["kind"] = kind
        said = " " + describe_kind(text)
    result = SkillResult(True, f"Put {len(text)} characters on the clipboard; the user can paste them with "
                         f"Ctrl+V.{said}", data)
    try:  # the completion contract: read the text back (compared here, never logged or returned)
        now = board.get_text() or ""
        result.verified = now == text
        result.seen = (f"the clipboard holds those {len(now)} characters" if result.verified else
                       f"the clipboard holds {len(now)} characters of other text")
    except Exception as exc:  # another app may hold the clipboard: unverified, never a failure
        log.info("clipboard read-back failed (%s)", type(exc).__name__)
    return result


_skill(
    "clipboard.set",
    "Put text on the clipboard so the user can paste it (replaces what was there).",
    {"type": "object", "properties": {"text": {"type": "string", "minLength": 1, "maxLength": SET_MAX_CHARS}},
     "required": ["text"], "additionalProperties": False},
    _set,
    describe=lambda a: f"Put {len(str(a.get('text') or ''))} characters on the clipboard.",
)


# =========================================================================== clipboard.screenshot


def _default_name() -> str:
    return datetime.now().strftime("Screenshot %Y-%m-%d %H%M%S.png")


def _target_file(args: dict[str, Any], ctx: SkillContext) -> Path:
    raw = args.get("path")
    if not raw:
        return ctx.known_folder("Pictures") / "Screenshots" / _default_name()
    path = _resolve(ctx, raw)
    if path.is_dir() or not path.suffix:
        return path / _default_name()
    if path.suffix.lower() != ".png":
        path = path.with_suffix(".png")
    return path


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    for i in range(2, 10_000):
        candidate = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not candidate.exists():
            return candidate
    raise Refused(fmt('Could not find a free name next to "{path}".', path=str(path)))


def _union(rects: list[tuple[int, int, int, int]]) -> tuple[int, int, int, int]:
    left = min(r[0] for r in rects)
    top = min(r[1] for r in rects)
    right = max(r[0] + r[2] for r in rects)
    bottom = max(r[1] + r[3] for r in rects)
    return left, top, right - left, bottom - top


def _clip(rect: tuple[int, int, int, int], bounds: tuple[int, int, int, int]) -> tuple[int, int, int, int] | None:
    x, y, w, h = rect
    bx, by, bw, bh = bounds
    left, top = max(x, bx), max(y, by)
    right, bottom = min(x + w, bx + bw), min(y + h, by + bh)
    if right - left < 2 or bottom - top < 2:
        return None
    return left, top, right - left, bottom - top


def _screenshot_risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    if args.get("save", True) and args.get("path"):
        try:
            return _deny_write(_target_file(args, ctx), ctx) or Risk.safe()
        except Refused as exc:
            return Risk("deny", exc.message, "files")
    return Risk.safe()


def _screenshot(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    save = bool(args.get("save", True))
    copy = bool(args.get("copy", False))
    if not save and not copy:
        raise Refused(N_("Say whether to save the screenshot, put it on the clipboard, or both."))
    target = args.get("target") or "screen"
    path = _target_file(args, ctx) if save else None
    if path is not None:
        denied = _deny_write(path, ctx)
        if denied:
            raise Refused(denied.reason)
    grabber = GRABBER()
    displays = list(grabber.displays())
    if not displays:
        raise Refused(N_("Windows reported no displays."))
    everything = _union([d.rect for d in displays])
    if target == "window":
        rect = grabber.foreground_rect()
        region = _clip(rect, everything) if rect else None
        if region is None:
            raise Refused(N_("There is no window in front to capture."))
        what = "the window in front"
    elif target == "display":
        number = int(args.get("display") or 1)
        if not 1 <= number <= len(displays):
            raise Refused(fmt("There is no display {n}; this PC has {count}.", n=number, count=len(displays)))
        region = displays[number - 1].rect
        what = f"display {number}"
    else:
        region = everything
        what = "the whole screen" if len(displays) == 1 else f"all {len(displays)} displays"
    try:
        image = grabber.grab(region)
    except Exception as exc:
        from voxling.win.capture import SecretsUnknown

        if not isinstance(exc, SecretsUnknown):
            raise
        raise Refused(N_("Voxling could not check the window in front for password fields, so it took no "
                         "screenshot. Try again in a moment.")) from None
    width, height = image.size
    data: dict[str, Any] = {"width": width, "height": height, "target": target, "copied": False}
    done: list[str] = []
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path = _unique(path)
        image.save(path, "PNG")
        data["path"] = str(path)
        done.append(f'saved it as "{path}"')
    board = None
    if copy:
        board = CLIPBOARD()
        board.set_image(image)
        data["copied"] = True
        done.append("put it on the clipboard")
    result = SkillResult(True, f"Took a screenshot of {what} ({width}x{height}) and {' and '.join(done)}.", data)
    try:
        result.verified, result.seen = _shot_check(path, (width, height), board)
    except Exception as exc:  # a read-back never fails the skill
        log.info("screenshot read-back failed (%s)", type(exc).__name__)
    return result


def _shot_check(path: Path | None, size: tuple[int, int], board: Any) -> tuple[bool | None, str]:
    """The completion contract: the PNG is there and is a picture of that size; the clipboard holds a picture."""
    from PIL import Image

    seen: list[str] = []
    if path is not None:
        if not path.is_file():
            return False, f'there is no file "{path}"'
        with Image.open(path) as saved:
            if saved.size != tuple(size):
                return False, f'"{path.name}" is {saved.size[0]}x{saved.size[1]}, not {size[0]}x{size[1]}'
        seen.append(f'"{path.name}" is a {size[0]}x{size[1]} picture in "{path.parent}"')
    if board is not None:
        has_image = getattr(board, "has_image", None)
        if not callable(has_image):
            return None, ""  # this clipboard cannot be asked whether it holds a picture
        if not has_image():
            return False, "the clipboard holds no picture"
        seen.append("the clipboard holds a picture")
    return True, "; ".join(seen)


_skill(
    "clipboard.screenshot",
    "Take a screenshot of the whole screen, one display or the window in front; save it as a PNG (default "
    "Pictures\\Screenshots) and/or put it on the clipboard.",
    {"type": "object", "properties": {
        "target": {"type": "string", "enum": ["screen", "display", "window"], "default": "screen",
                   "description": "screen: every display; display: one display; window: the window in front."},
        "display": {"type": "integer", "minimum": 1, "maximum": 16,
                    "description": "For target display: 1 is the main display, 2 the next, and so on."},
        "save": {"type": "boolean", "default": True},
        "path": {"type": "string", "minLength": 1, "maxLength": 1024,
                 "description": "A .png file or a folder, only where the user said (default: the user's save folder)."},
        "copy": {"type": "boolean", "default": False, "description": "Also put the picture on the clipboard."},
    }, "additionalProperties": False},
    _screenshot,
    risk=_screenshot_risk,
    describe=lambda a: (f"Take a screenshot of {a.get('target') or 'the screen'}"
                        + (" and put it on the clipboard" if a.get("copy") else "")
                        + ("" if a.get("save", True) is False else " and save it as a PNG") + "."),
)
