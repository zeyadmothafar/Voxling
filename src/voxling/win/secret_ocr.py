"""Password fields found in the picture itself, for a window whose controls cannot be read.

``voxling.win.secret_mask`` finds secret fields through UI Automation. When that read fails (a page still
building, a slow app, a window that exposes nothing) the picture used to be withheld whole, and on
20 Dec 2026 that left the model blind in Gmail several times. This is the second way: Windows' own OCR
(``voxling.win.ocr``, on this PC, offline) reads the window in front, and

* a line that is mostly masking dots (``••••``, ``●●●``, ``****``) is painted over;
* a line that names a secret (password, PIN, code, card number, key, in English, Arabic, Spanish, French
  and Dutch: ``voxling.win.uia.looks_secret``) gets a band painted over it: the whole width of the window,
  from half a line above the label to ``BAND_LINES`` lines below it, where its field is (beside the label,
  or under it);
* everything else goes out as it is.

The picture is withheld after all (``SecretsUnknown``) when OCR is not there, fails or is slow, when the
window has no known place, when a script the user may see has no OCR installed (Windows reads one language
per pass: with the user's languages including Arabic and no Arabic OCR, an Arabic "كلمة المرور" label is
invisible to it, so the window is withheld), or when the window is a sign-in page (its title or text says
sign in or log in, in the same five languages) where a password field is likely and its place cannot be
trusted to a label.

Measured with Windows OCR on synthetic settings pages (20 Dec 2026): English labels found in 145 ms; the
English engine read no Arabic at all, so every installed script is read (the Arabic engine, 80 ms, also
reads Latin text); "wachtwoord" came back as "wachtvvoord", so common OCR misreadings are undone before the
words are matched (``_variants``). Masking dots are often not read at all: the label band is what covers them.

The picture OCR reads is the raw window, kept in memory on this PC only and dropped after the read: it is
never encoded or sent. Only the painted picture leaves (``voxling.win.scoped.ScopedCapture``).
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any, Callable

from voxling.core.types import Rect, WindowInfo
from voxling.win.capture import SecretsUnknown

log = logging.getLogger("voxling.secret_mask")

OCR_S = 1.5  # one OCR read of the window, at most
BAND_LINES = 3.5  # a label's band reaches this many of its line heights below it
DOT_RUN = 4  # masking characters in a row that make a line a masked field
PAD = 4  # screen px around a painted area

_DOTS = "•●∙·◦⚫⬤○*＊⁎∗✱"
_DOT_RUN = re.compile("[" + re.escape(_DOTS) + "]{%d,}" % DOT_RUN)
_ARABIC = re.compile("[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]")
_LATIN_LANGS = frozenset({"en", "es", "fr", "nl", "de", "it", "pt", "da", "sv", "nb", "fi", "pl", "cs", "tr"})
_MISREAD = (("vv", "w"), ("rn", "m"), ("0", "o"), ("1", "l"), ("|", "l"), ("5", "s"))
_SIGN_IN = re.compile(
    r"\b(?:sign[ -]?in|log[ -]?in|log on|inloggen|aanmelden|iniciar sesi[oó]n|acceder|connexion|se connecter|"
    r"identifiez-vous)\b|تسجيل (?:ال)?دخول",
    re.IGNORECASE,
)

Grab = Callable[[Rect], Any]  # screen rect -> PIL image of it (raw, unpainted; stays on this PC)
Recognize = Callable[..., Any]  # (image, timeout=) -> voxling.win.ocr.OcrResult


def masked_line(text: str) -> bool:
    """A line of OCR text that is a masked field's dots."""
    t = (text or "").replace(" ", "")
    return bool(t) and bool(_DOT_RUN.search(t)) and sum(ch in _DOTS for ch in t) >= max(DOT_RUN, len(t) * 0.6)


def _variants(text: str) -> list[str]:
    """``text`` and the same with common OCR misreadings undone ("wachtvvoord", "passw0rd", "Pa5sword")."""
    out = [text]
    fixed = text
    for wrong, right in _MISREAD:
        fixed = re.sub(rf"(?<=[A-Za-z]){re.escape(wrong)}|{re.escape(wrong)}(?=[A-Za-z])", right, fixed)
    if fixed != text:
        out.append(fixed)
    return out


# Long secret words, matched with one wrong letter allowed (OCR read "contraseña" as "contraseöa").
_LONG_WORDS = ("password", "passwords", "passcode", "passphrase", "contrasena", "contrasenas", "wachtwoord",
               "wachtwoorden", "pincode", "toegangscode", "verificatiecode", "beveiligingscode", "bevestigingscode",
               "inlogcode", "kaartnummer", "cryptogramme", "cardnumber", "securitycode", "verificationcode")
_WORD = re.compile(r"[^\W\d_]{7,}")


def names_secret(text: str) -> bool:
    """Does an OCR line name a secret (``voxling.win.uia.looks_secret``), allowing for small misreadings?"""
    from voxling.win.ocr import _distance, norm
    from voxling.win.uia import looks_secret

    if any(looks_secret(t) for t in _variants(text or "")):
        return True
    for word in _WORD.findall(text or ""):
        w = norm(word)
        if any(abs(len(w) - len(k)) <= 1 and _distance(w, k, 1) <= 1 for k in _LONG_WORDS):
            return True
    return False


def sign_in_page(title: str, lines: list[str]) -> bool:
    return bool(_SIGN_IN.search(title or "")) or any(_SIGN_IN.search(t or "") for t in lines[:80])


def secret_rects(result: Any, window_rect: Rect) -> list[Rect]:
    """Screen rects to paint over, from an OCR result of the window ``window_rect`` (boxes in its px)."""
    wx, wy, ww, wh = window_rect
    sx = ww / max(1, int(getattr(result, "width", 0) or ww))
    sy = wh / max(1, int(getattr(result, "height", 0) or wh))
    out: list[Rect] = []
    for line in getattr(result, "lines", None) or ():
        x1, y1, x2, y2 = line.box
        left, top, right, bottom = wx + x1 * sx, wy + y1 * sy, wx + x2 * sx, wy + y2 * sy
        if masked_line(line.text):
            out.append(_rect(left - PAD, top - PAD, right + PAD, bottom + PAD, window_rect))
        elif names_secret(line.text):
            h = max(8.0, bottom - top)
            out.append(_rect(wx, top - h * 0.5 - PAD, wx + ww, bottom + h * BAND_LINES + PAD, window_rect))
    return [r for r in out if r[2] > 0 and r[3] > 0]


def _rect(left: float, top: float, right: float, bottom: float, within: Rect) -> Rect:
    wx, wy, ww, wh = within
    l, t = max(wx, int(left)), max(wy, int(top))
    r, b = min(wx + ww, int(right + 0.999)), min(wy + wh, int(bottom + 0.999))
    return (l, t, max(0, r - l), max(0, b - t))


class OcrSecrets:
    """``SecretMask``'s second way: ``(window) -> rects`` or ``SecretsUnknown`` (withhold the picture)."""

    def __init__(self, grab: Grab, recognize: Recognize, *, limit_s: float = OCR_S,
                 scripts: Callable[[], set[str]] | None = None) -> None:
        self.grab = grab
        self.recognize = recognize
        self.scripts = scripts  # the scripts OCR can read here ("latin", "arabic"); None: not known
        self.limit_s = limit_s
        self.stats = {"reads": 0, "painted": 0, "withheld": 0, "read_s": 0.0}

    def __call__(self, window: WindowInfo, why: str) -> list[Rect]:
        rect = tuple(window.rect)
        if rect[2] <= 0 or rect[3] <= 0:
            raise self._withhold("the window has no known place", why)
        if self.scripts is not None and _ARABIC.search(window.title or "") and "arabic" not in self.scripts():
            raise self._withhold("its title is Arabic and no Arabic OCR is installed", why)
        started = time.perf_counter()
        try:
            image = self.grab(rect)
            result = self.recognize(image, timeout=self.limit_s)
        except Exception as exc:  # noqa: BLE001 - OCR missing, slow or failing: the picture stays home
            raise self._withhold(f"OCR could not read it ({type(exc).__name__})", why) from None
        finally:
            self.stats["reads"] += 1
            self.stats["read_s"] += time.perf_counter() - started
        lines = [getattr(line, "text", "") for line in getattr(result, "lines", None) or ()]
        if sign_in_page(window.title, lines):
            raise self._withhold("it is a sign-in page", why)
        rects = secret_rects(result, rect)
        self.stats["painted"] += len(rects)
        return rects

    def _withhold(self, how: str, why: str) -> SecretsUnknown:
        self.stats["withheld"] += 1
        log.debug("secret areas by OCR: withheld (%s; %s)", how, why)
        from voxling.win.secret_mask import UNKNOWN

        return SecretsUnknown(UNKNOWN)


def for_screen(capture: Any) -> OcrSecrets | None:
    """The OCR way for Voxling's real screen capture (None for anything else, or without Windows OCR)."""
    from voxling.win.capture import ScreenCapture

    inner = getattr(capture, "unscoped", capture)
    if not isinstance(inner, ScreenCapture) or not hasattr(inner, "_grab_raw"):
        return None
    try:
        from voxling.win import ocr
    except Exception:  # noqa: BLE001 - no WinRT: pictures of unreadable windows stay withheld
        return None

    def grab(rect: Rect) -> Any:
        from PIL import Image

        from voxling.core.types import Display

        x, y, w, h = rect
        raw = inner._grab_raw(Display(id=0, x=x, y=y, width=w, height=h))
        return Image.frombuffer("RGB", (w, h), bytes(raw), "raw", "BGRX", 0, 1)

    plan: dict[str, Any] = {}

    def engines() -> list[str]:
        """The OCR languages to read with, one per script; raises when a script the user may see has none."""
        if "tags" not in plan:
            installed = ocr.installed_languages() if ocr.available() else []
            profile = ocr.profile_languages()
            latin = next((t for t in installed if t.split("-")[0].lower() in _LATIN_LANGS), "")
            arabic = next((t for t in installed if t.split("-")[0].lower() == "ar"), "")
            wants_arabic = any(t.split("-")[0].lower() == "ar" for t in profile)
            plan["scripts"] = {k for k, v in (("latin", latin), ("arabic", arabic)) if v}
            plan["tags"] = [t for t in (latin, arabic) if t]
            plan["missing"] = (not latin) or (wants_arabic and not arabic)
            log.info("secret areas by OCR: reading with %s%s", ", ".join(plan["tags"]) or "nothing",
                     " (a script the user reads has no OCR: unreadable windows stay withheld)" if plan["missing"] else "")
        if plan["missing"]:
            raise RuntimeError("a script has no OCR")
        return plan["tags"]

    def scripts() -> set[str]:
        try:
            engines()
        except Exception:  # noqa: BLE001
            pass
        return set(plan.get("scripts") or ())

    def recognize(image: Any, *, timeout: float) -> Any:
        from types import SimpleNamespace

        tags = engines()
        end = time.monotonic() + timeout
        lines: list[Any] = []
        for tag in tags:
            left = end - time.monotonic()
            if left <= 0.05:
                raise TimeoutError("OCR ran out of time")
            lines += ocr.recognize(image, [tag], timeout=left).lines
        return SimpleNamespace(lines=lines, width=image.width, height=image.height)

    return OcrSecrets(grab, recognize, scripts=scripts)
