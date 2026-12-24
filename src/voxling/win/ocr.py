"""Text on the screen, read with the OCR engine built into Windows (``Windows.Media.Ocr``).

Free, offline and fast (a 1600 x 900 window takes tens of milliseconds). Used where an app exposes
nothing to UI Automation: a canvas, a game, a custom-drawn toolbar, a web canvas.

    from voxling.win.ocr import recognize, available
    result = recognize(pil_image)                 # the user's Windows languages
    result = recognize(png_bytes, ["ar", "en"])  # the first of these with OCR installed
    for box in result.find("Sign in"): ...        # x1, y1, x2, y2 in image px

Threading: WinRT async calls are only waited on from one worker thread of this module, which joins
the multi-threaded apartment (a single-threaded apartment, such as the Qt thread, cannot block on
them). Engines are made on that thread, one per language, and kept. Every call waits at most its
time limit. A worker that Windows leaves stuck past it is abandoned (a daemon thread, so it never
holds up exit) and the next call gets a fresh one; after ``MAX_STUCK`` stuck workers OCR is off
until Voxling restarts.

Arabic, Hebrew and other right-to-left scripts: Windows gives the words of a line in visual order,
left to right. ``OcrLine.words`` keeps that order (their boxes read across the screen), while
``OcrLine.text`` and ``OcrResult.text`` are in reading order, and ``find`` matches phrases in
reading order.
"""
from __future__ import annotations

import concurrent.futures
import io
import logging
import queue
import re
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Sequence

log = logging.getLogger("voxling.ocr")

Box = tuple[int, int, int, int]  # x1, y1, x2, y2

SMALL_EDGE = 1200  # a source whose longest side is at most this is read at 2x (small text needs ~10 px)
TIMEOUT_S = 5.0  # one recognition, including the first engine's start-up
MAX_EDGE_FALLBACK = 10000  # what Windows accepts when it does not say (OcrEngine.max_image_dimension)


# --------------------------------------------------------------------------- results


@dataclass
class OcrWord:
    text: str
    box: Box  # x1, y1, x2, y2 in image px


@dataclass
class OcrLine:
    text: str  # reading order
    box: Box
    words: list[OcrWord] = field(default_factory=list)  # left to right on the image


@dataclass
class OcrResult:
    lines: list[OcrLine]
    width: int  # of the image given to ``recognize``
    height: int
    language: str  # BCP-47 tag of the engine that read it, "" when none could

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)

    def find(self, phrase: str) -> list[Box]:
        """Boxes of every place ``phrase`` appears: case-insensitive, punctuation and diacritics ignored,
        a small OCR mistake forgiven. A phrase of several words matches consecutive words of one line.
        Best matches first (a whole line that reads exactly the phrase before a part of a longer line),
        then in reading order."""
        return [m.box for m in self.matches(phrase)]

    def matches(self, phrase: str) -> list[OcrMatch]:
        """Like ``find``, with how well and where each match fits."""
        want = [w for w in (norm(t) for t in phrase.split()) if w]
        if not want:
            return []
        out: list[OcrMatch] = []
        for li, line in enumerate(self.lines):
            out.extend(_line_matches(want, line, li))
        out.sort(key=lambda m: (-m.score, not m.whole_line, m.box[1] // 12, m.box[0]))
        return out


@dataclass
class OcrMatch:
    box: Box
    score: float  # 1.0 exact words; less for a forgiven OCR mistake
    whole_line: bool  # the match is the whole line ("Submit" alone, not "Click Submit to send")
    line: int  # index into OcrResult.lines
    text: str  # the words matched, as read


# --------------------------------------------------------------------------- text matching

_ARABIC_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي",
                              "ـ": None})
_RTL = re.compile(r"[֐-ࣿיִ-﷿ﹰ-﻿]")
_ARABIC_SKELETON = str.maketrans({**{c: "ٮ" for c in "بتثنيى"}, **{c: "ح" for c in "جحخ"}, "ذ": "د", "ز": "ر",
                                  "ش": "س", "ض": "ص", "ظ": "ط", "غ": "ع", "ق": "ف"})
# Letters OCR mixes up, folded the same way before comparing.
_LOOKALIKE = str.maketrans({"0": "o", "1": "l", "|": "l", "!": "l", "5": "s", "$": "s"})


def norm(text: str) -> str:
    """Case, width, accents, Arabic diacritics and letter variants, and punctuation folded away."""
    text = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text or "")).casefold()
    text = "".join(ch for ch in text if not unicodedata.combining(ch))  # accents, tashkeel
    text = text.translate(_ARABIC_FOLD).replace("’", "'")
    return "".join(ch for ch in text if ch.isalnum())


def is_rtl(text: str) -> bool:
    letters = [ch for ch in text if ch.isalpha()]
    return bool(letters) and sum(1 for ch in letters if _RTL.match(ch)) * 2 > len(letters)


def _distance(a: str, b: str, limit: int) -> int:
    """Levenshtein distance, stopping early once it is over ``limit``."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        low = i
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            low = min(low, cur[j])
        if low > limit:
            return limit + 1
        prev = cur
    return prev[-1]


def _skeleton(text: str) -> str:
    """Arabic letters without their dots, which OCR often loses or misplaces (ج ح خ all read as ح)."""
    return text.translate(_ARABIC_SKELETON)


def similar(a: str, b: str) -> float:
    """1.0 for the same (normalised) text, a little less for one or two OCR slips, else 0.

    Numbers must agree ("2025" is not "2026"); a letter OCR mistakes for a digit ("1" for "l") is
    forgiven."""
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    la, lb = a.translate(_LOOKALIKE), b.translate(_LOOKALIKE)
    if la == lb:
        return 0.95
    da, db = re.sub(r"\D", "", a), re.sub(r"\D", "", b)
    if da and db and da != db:
        return 0.0
    if _RTL.search(a) or _RTL.search(b):
        la, lb = _skeleton(la), _skeleton(lb)
        if la == lb:
            return 0.92
    n = max(len(a), len(b))
    limit = 0 if n <= 3 else 1 if n <= 7 else 2
    if limit == 0:
        return 0.0
    d = _distance(la, lb, limit)
    return 0.0 if d > limit else 0.9 - 0.05 * (d - 1)


def _union(boxes: Sequence[Box]) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _joined(target: str, got: list[str]) -> float:
    """The phrase against words run together or split apart ("Sign-in" / "Signin", "notes.txt")."""
    s = similar(target, "".join(got))
    return s if s == 1.0 else s * 0.97


def _line_matches(want: list[str], line: OcrLine, li: int) -> list[OcrMatch]:
    words = list(reversed(line.words)) if is_rtl(line.text) else list(line.words)  # reading order
    got = [norm(w.text) for w in words]
    target = "".join(want)
    found: list[OcrMatch] = []
    used: set[int] = set()
    n = len(want)
    # Windows of the phrase's length, then one longer or shorter (OCR splits "Sign-in" and joins "Signin").
    for size in dict.fromkeys((n, n + 1, n - 1)):
        if size < 1 or size > len(got):
            continue
        for i in range(len(got) - size + 1):
            span = range(i, i + size)
            if any(k in used for k in span) or not got[i] or not got[i + size - 1]:
                continue
            if size == n:
                parts = [similar(w, g) for w, g in zip(want, got[i:i + size])]
                s = min(parts) if all(parts) else 0.0
                if not s:
                    s = _joined(target, got[i:i + size])
            else:
                s = _joined(target, got[i:i + size])
            if s <= 0:
                continue
            used.update(span)
            chosen = words[i:i + size]
            found.append(OcrMatch(box=_union([w.box for w in chosen]), score=s,
                                  whole_line=size == len([g for g in got if g]),
                                  line=li, text=" ".join(w.text for w in chosen)))
    return found


# --------------------------------------------------------------------------- the engine

# Workers that may be stuck in Windows at one time. With that many out, nothing is read until one of them comes
# back; it used to be a count for the whole run of Voxling, so two slow answers (the first one while the engine was
# still starting) ended text recognition until the app was started again (24 Dec 2026).
MAX_STUCK = 2

_engines: dict[str, Any] = {}  # recognizer tag -> OcrEngine; touched only on the worker thread
_profile: list[str] | None = None  # the user's languages, read once (worker thread)
_available: bool | None = None
_ask_again_at = 0.0  # not before then (``available``)


def _join_mta() -> None:
    try:
        import winrt.runtime as rt

        rt.init_apartment(rt.MTA)
    except Exception:  # noqa: BLE001 - already in an apartment, or an older runtime: both are fine
        pass


class _Worker:
    """One daemon thread in the multi-threaded apartment, running the jobs it is given in order."""

    def __init__(self) -> None:
        self.jobs: queue.SimpleQueue = queue.SimpleQueue()
        self.thread = threading.Thread(target=self._loop, name="voxling-ocr", daemon=True)
        self.thread.start()

    def _loop(self) -> None:
        _join_mta()
        while True:
            item = self.jobs.get()
            if item is None:
                return
            future, fn, args = item
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(fn(*args))
            except BaseException as exc:  # noqa: BLE001 - handed to the caller
                future.set_exception(exc)

    def submit(self, fn: Any, *args: Any) -> concurrent.futures.Future:
        future: concurrent.futures.Future = concurrent.futures.Future()
        self.jobs.put((future, fn, args))
        return future

    def stop(self) -> None:
        self.jobs.put(None)  # ends the thread once whatever it is stuck in returns


_worker_lock = threading.Lock()
_current: _Worker | None = None
_stuck = 0  # workers abandoned so far
_left: list[_Worker] = []  # ... of them, those Windows has not let go of yet


def _still_out() -> int:
    """How many abandoned workers are still inside Windows. One whose call came back has ended its thread (``stop``)
    and is forgotten here. Call with ``_worker_lock`` held."""
    back = [w for w in _left if not w.thread.is_alive()]
    if back:
        _left[:] = [w for w in _left if w.thread.is_alive()]
        log.info("Windows text recognition: %d worker(s) left behind came back; %d still out", len(back), len(_left))
    return len(_left)


class NotAnswering(RuntimeError):
    """Windows holds ``MAX_STUCK`` recognition workers and has let none of them go yet."""


def _worker() -> _Worker:
    global _current
    with _worker_lock:
        if _still_out() >= MAX_STUCK:
            raise NotAnswering("Windows text recognition is not answering.")
        if _current is None:
            _current = _Worker()
        return _current


def _abandon(worker: _Worker) -> None:
    """Leave a worker Windows did not let go of; the next call starts a fresh one."""
    global _current, _stuck, _engines
    with _worker_lock:
        if _current is not worker:
            return
        _current = None
        _stuck += 1
        _engines = {}  # made on the stuck thread: the new one makes its own
        _left.append(worker)
        out = _still_out()
    worker.stop()  # its thread ends as soon as Windows answers the call it is in
    log.warning("Windows text recognition did not answer in time; its worker was left behind (%d so far, %d still out)",
                _stuck, out)


def _run(fn: Any, *args: Any, timeout: float = TIMEOUT_S) -> Any:
    """``fn(*args)`` on the OCR worker, waiting at most ``timeout`` seconds. Raises TimeoutError."""
    worker = _worker()
    future = worker.submit(fn, *args)
    try:
        return future.result(timeout)
    except concurrent.futures.TimeoutError:
        future.cancel()  # not started: it never will; started: Windows has it, and the worker goes
        _abandon(worker)
        raise


def _profile_languages() -> list[str]:
    """The user's Windows languages, preferred first (worker thread)."""
    global _profile
    if _profile is None:
        tags: list[str] = []
        try:
            from winrt.windows.globalization import ApplicationLanguages

            tags = [str(t) for t in ApplicationLanguages.languages if t]
        except Exception:  # noqa: BLE001
            log.debug("could not read the Windows languages", exc_info=True)
        _profile = tags
    return list(_profile)


def _installed() -> list[str]:
    from winrt.windows.media.ocr import OcrEngine

    return [str(lang.language_tag) for lang in OcrEngine.available_recognizer_languages]


def _engine_for(languages: Sequence[str]) -> tuple[Any, str]:
    """(engine, tag) for the first of ``languages`` with OCR installed (worker thread).

    A tag matches an installed recognizer exactly or by its language ("ar-JO" reads with "ar-SA").
    With none of them installed: the engine for the user's languages, else any installed one."""
    from winrt.windows.globalization import Language
    from winrt.windows.media.ocr import OcrEngine

    installed = _installed()
    if not installed:
        return None, ""
    by_lower = {t.lower(): t for t in installed}
    chosen = ""
    for tag in list(languages) + _profile_languages():
        tag = (tag or "").strip().replace("_", "-")
        if not tag:
            continue
        if tag.lower() in by_lower:
            chosen = by_lower[tag.lower()]
            break
        base = tag.split("-")[0].lower()
        same = [t for t in installed if t.split("-")[0].lower() == base]
        if same:
            chosen = same[0]
            break
    if not chosen:
        chosen = installed[0]
    engine = _engines.get(chosen)
    if engine is None:
        engine = OcrEngine.try_create_from_language(Language(chosen))
        if engine is None:
            return None, ""
        _engines[chosen] = engine
    return engine, chosen


def _check() -> bool:
    try:
        return bool(_installed())
    except Exception:  # noqa: BLE001
        return False


AVAILABLE_AGAIN_S = 20.0  # asked again this long after Windows did not answer the question in time


def available() -> bool:
    """Whether Windows can read text in at least one language here. Never raises.

    The answer is kept for the run once Windows has given one. When it did not answer in time (the first call of a
    conversation can come while Windows is still starting its recognizer), that is no answer: False for now, and it is
    asked again after ``AVAILABLE_AGAIN_S`` (24 Dec 2026 review: one slow answer at start-up switched text recognition
    off until Voxling was started again)."""
    global _available, _ask_again_at
    if _available is None:
        if sys.platform != "win32":
            _available = False
            return False
        if time.monotonic() < _ask_again_at:
            return False
        try:
            import winrt.windows.media.ocr  # noqa: F401
            import winrt.windows.graphics.imaging  # noqa: F401
        except Exception:  # noqa: BLE001 - not installed, too old a Windows
            _available = False
            return False
        try:
            _available = bool(_run(_check))
        except (concurrent.futures.TimeoutError, TimeoutError, NotAnswering):
            # No answer in time, or the worker is stuck: not known yet.
            _ask_again_at = time.monotonic() + AVAILABLE_AGAIN_S
            log.info("Windows text recognition did not say in time whether it is there; asked again in %.0f s",
                     AVAILABLE_AGAIN_S)
            return False
        except Exception:  # noqa: BLE001 - it answered, with an error: not there
            _available = False
    return bool(_available)


def profile_languages() -> list[str]:
    """BCP-47 tags of the user's Windows languages, preferred first (empty when unknown)."""
    if not available():
        return []
    try:
        return list(_run(_profile_languages))
    except Exception:  # noqa: BLE001
        return []


def installed_languages() -> list[str]:
    """BCP-47 tags of the OCR languages installed in Windows (empty when there are none)."""
    if not available():
        return []
    try:
        return list(_run(_installed))
    except Exception:  # noqa: BLE001
        return []


# --------------------------------------------------------------------------- recognising


def _as_image(image: Any):
    from PIL import Image

    if isinstance(image, (bytes, bytearray, memoryview)):
        image = Image.open(io.BytesIO(bytes(image)))
        image.load()
    if not isinstance(image, Image.Image):
        raise TypeError("recognize takes a PIL image or the bytes of a JPEG or PNG image.")
    return image


def _scale_for(width: int, height: int, scale: float | None, limit: int) -> float:
    longest = max(width, height, 1)
    if scale is None:
        scale = 2.0 if longest <= SMALL_EDGE else 1.0
    scale = max(0.05, float(scale))
    if longest * scale > limit:
        scale = limit / longest
    return scale


def _recognize_gray(gray: bytes, width: int, height: int, languages: tuple[str, ...]) -> tuple[list, str]:
    """(lines as plain tuples, language) for a GRAY8 picture (worker thread)."""
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap

    engine, tag = _engine_for(languages)
    if engine is None:
        return [], ""
    bitmap = SoftwareBitmap.create_copy_from_buffer(gray, BitmapPixelFormat.GRAY8, width, height)
    try:
        result = engine.recognize_async(bitmap).get()
    finally:
        try:
            bitmap.close()
        except Exception:  # noqa: BLE001
            pass
    lines = []
    for line in result.lines:
        words = []
        for w in line.words:
            r = w.bounding_rect
            words.append((str(w.text), float(r.x), float(r.y), float(r.width), float(r.height)))
        lines.append((str(line.text), words))
    return lines, tag


def _max_edge() -> int:
    from winrt.windows.media.ocr import OcrEngine

    try:
        return int(OcrEngine.max_image_dimension) or MAX_EDGE_FALLBACK
    except Exception:  # noqa: BLE001
        return MAX_EDGE_FALLBACK


_limit: int | None = None


def recognize(image: Any, languages: Sequence[str] = (), *, scale: float | None = None,
              timeout: float = TIMEOUT_S) -> OcrResult:
    """Read the text of ``image`` (a PIL image, or JPEG / PNG bytes).

    ``languages``: BCP-47 tags tried in order; the first with OCR installed reads the picture. Empty:
    the user's Windows languages. ``scale``: how much to enlarge before reading (None: 2x for a small
    picture, since Windows misses text under about 10 px). Boxes are always in ``image`` px. ``timeout``: the
    longest wait for Windows, in seconds. Raises RuntimeError when OCR is not available, TimeoutError when Windows does not answer.
    """
    global _limit
    img = _as_image(image)
    width, height = img.size
    if not available():
        raise RuntimeError("Windows text recognition is not available on this PC.")
    if width <= 0 or height <= 0:
        return OcrResult([], max(0, width), max(0, height), "")
    if _limit is None:
        _limit = _run(_max_edge)
    s = _scale_for(width, height, scale, _limit)
    gray = img.convert("L")
    if s != 1.0:
        from PIL import Image

        gray = gray.resize((max(1, round(width * s)), max(1, round(height * s))),
                           Image.LANCZOS if s > 1 else Image.BILINEAR)
    try:
        raw, tag = _run(_recognize_gray, gray.tobytes(), gray.width, gray.height, tuple(languages), timeout=timeout)
    except concurrent.futures.TimeoutError:
        raise TimeoutError("Windows text recognition did not answer in time.") from None
    sx, sy = gray.width / width, gray.height / height
    lines: list[OcrLine] = []
    for text, words in raw:
        ws = []
        for wt, x, y, w, h in words:
            box = (max(0, int(x / sx)), max(0, int(y / sy)),
                   min(width, int(round((x + w) / sx))), min(height, int(round((y + h) / sy))))
            ws.append(OcrWord(wt, box))
        if not ws:
            continue
        ws.sort(key=lambda w: w.box[0])
        line_text = " ".join(w.text for w in reversed(ws)) if is_rtl(text) else text
        lines.append(OcrLine(line_text, _union([w.box for w in ws]), ws))
    return OcrResult(lines, width, height, tag)
