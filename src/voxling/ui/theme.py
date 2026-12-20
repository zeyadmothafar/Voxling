"""Voxling's design tokens: one place for colour, type, spacing and motion.

Every widget takes its look from here so the app reads as one system in light
and dark. Nothing in this file creates a widget.

Direction: liquid glass. Voxling is a drop of living glass resting on the
desktop, not a window. Every surface is ``voxling.ui.glass``: the desktop shows
through, blurred and vivid, bent at a lens rim and lit from the top left.
Shapes are capsules and soft squircles. Text sits directly on the glass, so
the glass tints itself until body text holds 4.5:1 over whatever is behind.
One accent: Voxling orange, the orange of the logo (``BRAND``, #FE5014). Pure
brand orange is a light colour (white on it is only 3.3:1), so it is used as
it is only where it is a mark or a stroke, or under dark text; the accent
fills that carry white words are deepened to a burnt orange, and accent text
on light glass is a dark orange (see ``shell_glass``). The orb is that orange
as light: molten liquid in a clear glass ball (``LIQUID``, ``ORB_COLORS``),
the one thing that moves on its own. Its waiting states are amber, error red
and done green, and each also carries a painted shape, because the resting
orange and amber are neighbours.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass

from PySide6.QtGui import QColor, QFont, QFontDatabase


@dataclass(frozen=True)
class Palette:
    name: str
    bg: str  # window background
    surface: str  # cards, fields
    surface_hover: str
    border: str
    text: str
    text_muted: str
    text_faint: str
    accent: str
    accent_hover: str
    accent_text: str  # text on accent
    ok: str
    warn: str
    danger: str
    shadow: str  # rgba string for soft shadows


# The orange of the logo (docs/assets/voxling-logo.png, sampled #FE4F14 to #FE5014).
BRAND = "#FE5014"

LIGHT = Palette(
    name="light",
    bg="#F7F7F5",
    surface="#FFFFFF",
    surface_hover="#F0F0EC",
    border="#E3E2DC",
    text="#15171A",
    text_muted="#5B616B",
    text_faint="#9AA0A8",
    accent="#C23F0C",  # the brand orange deepened: white on it 5.2:1; a focus ring 3.26:1 on the darkest light glass
    accent_hover="#A3340A",
    accent_text="#FFFFFF",
    ok="#1F9D55",
    warn="#C98200",
    danger="#D83A3A",
    shadow="rgba(16, 20, 30, 0.14)",
)

DARK = Palette(
    name="dark",
    bg="#101216",
    surface="#191C22",
    surface_hover="#22262E",
    border="#2B3039",
    text="#ECEEF2",
    text_muted="#A3A9B4",
    text_faint="#6B7280",
    accent=BRAND,  # the logo's own orange: near-black on it 5.8:1; a focus ring 4.28:1 on the lightest dark glass
    accent_hover="#FF7038",
    accent_text="#0B0F1A",
    ok="#34C77B",
    warn="#F5A524",
    danger="#F26464",
    shadow="rgba(0, 0, 0, 0.45)",
)

# Companion state colours (same in both themes: they sit on top of any app).
STATE_COLORS: dict[str, str] = {
    "idle": "#5B8CFF",
    "listening": "#5B8CFF",
    "thinking": "#8FA8FF",
    "working": "#5B8CFF",
    "paused": "#F5A524",
    "error": "#F26464",
    "done": "#34C77B",
}

# What Voxling draws on the screen (circle, arrow, highlight): the brand orange
# over a dark under-stroke, with a pale core so it still reads over orange.
INK_STROKE = BRAND
INK_CORE = "#FFE1D2"

# The liquid: the molten orange inside the orb, the logo's orange as light in
# glass. Nowhere else. Each look is (deep, hot, bright): the liquid's body, its
# surface and rim glow, and its crest, caustic and core. The resting orange is
# the logo's red-orange; amber (reconnecting, paused) is a clearly yellower
# hue, and those states also carry a painted sign or arc, a word beside the
# orb, and (paused) a liquid lying flat and still, so they never depend on
# colour alone.
LIQUID: tuple[str, str, str] = ("#E4470F", "#FF7A2E", "#FFC27A")  # ember, brand-hot, gold
AURORA = LIQUID  # old name, for anything that imported it
# What the orb is doing, as colour. Live states first, then the task states.
ORB_COLORS: dict[str, tuple[str, str, str]] = {
    "off": LIQUID,  # the resting bead: the liquid, dimmed by the orb itself
    "connecting": LIQUID,
    "listening": LIQUID,
    "hearing": ("#F04A10", "#FF8A3D", "#FFD08A"),  # a touch hotter while the user speaks
    "thinking": ("#C2360A", "#FF6A22", "#FFB45C"),  # a deeper ember round a gold core
    "speaking": ("#E4470F", "#FF8A3D", "#FFE0B0"),  # a pale, hot core
    "acting": ("#E4470F", "#FF7A2E", "#FFE1D2"),  # the ink's pale core as its moving light
    "reconnecting": ("#EFA514", "#F8C04A", "#FFE6A8"),  # amber, well clear of the orange
    "error": ("#D63838", "#F26464", "#FFB4A6"),  # red
    "paused": ("#EFA514", "#F8C04A", "#FFE6A8"),  # amber
    "done": ("#1FA862", "#34C77B", "#A6F5CC"),  # green
}

# Secondary text that sits directly on glass. The palettes' text_muted drops to
# about 3.3:1 on thin glass over a busy desktop; these hold 4.5:1 (measured).
TEXT_MUTED_ON_GLASS = {"light": "#4B5059", "dark": "#C9CED6"}

# Glass radii (logical px). Capsules use half their height.
R_ORB = 28
R_CONTROL = 14  # buttons, fields
R_CARD = 20  # cards inside a pane
R_PANE = 28  # floating panes: the Ask panel, menus, pills
R_WINDOW = 22  # large windows: settings, history, setup

# Motion. Ease out, exponentially: fast away from the start, settling gently.
EASE_OUT = (0.16, 1.0, 0.3, 1.0)  # cubic bezier
DUR_PRESS = 110  # a control acknowledging a press
DUR_STATE = 200  # routine state change
DUR_PANE = 380  # a pane arriving (it leaves in two thirds of that)
DUR_ORB = 520  # the orb changing what it is doing

# Spacing scale (px) and radii.
SP = (0, 4, 8, 12, 16, 20, 24, 32, 40)
RADIUS_SM = 6
RADIUS = 10
RADIUS_LG = 14

# Motion (ms). Keep UI motion short; only the companion's flight is longer.
DUR_FAST = 120
DUR = 180
DUR_SLOW = 260
DUR_FLIGHT = 420

FONT_FAMILIES = ("Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI", "Arial")
MONO_FAMILIES = ("Cascadia Mono", "Consolas", "Courier New")
# Segoe UI Variable has no Arabic letters (and is missing on Windows 10). Segoe
# UI has them on every supported Windows; Tahoma is the older fallback. While
# the interface is in Arabic these lead, and every font lists them as
# fallbacks so Arabic text in an English interface also renders well.
ARABIC_FAMILIES = ("Segoe UI", "Tahoma", "Arial")


def system_is_dark() -> bool:
    """True when Windows apps are set to dark mode."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return int(value) == 0
    except OSError:
        return False


def palette(theme: str = "system") -> Palette:
    if theme == "dark":
        return DARK
    if theme == "light":
        return LIGHT
    return DARK if system_is_dark() else LIGHT


_families_cache: dict[tuple[str, ...], str] = {}


def _first_available(families: tuple[str, ...]) -> str:
    if families in _families_cache:
        return _families_cache[families]
    try:
        have = set(QFontDatabase.families())
    except Exception:
        have = set()
    for f in families:
        if f in have:
            if have:
                _families_cache[families] = f
            return f
    return families[-1]


def _arabic_ui() -> bool:
    try:
        from . import i18n

        return i18n.current() == "ar"
    except Exception:
        return False


def ui_families() -> list[str]:
    """The UI font and its fallbacks, in order, for the current language."""
    lead = _first_available(ARABIC_FAMILIES if _arabic_ui() else FONT_FAMILIES)
    out = [lead]
    for f in ARABIC_FAMILIES:
        if f not in out:
            out.append(f)
    return out


def language_changed() -> None:
    """The interface language changed (fonts are chosen per language)."""
    _families_cache.clear()


def font(size: float = 10.0, weight: int = 400, mono: bool = False) -> QFont:
    """A UI font. Sizes are points: 9 caption, 10 body, 11 emphasis, 14 title, 20 display."""
    if mono:
        f = QFont(_first_available(MONO_FAMILIES))
    else:
        families = ui_families()
        f = QFont(families[0])
        f.setFamilies(families)
    f.setPointSizeF(size)
    f.setWeight(QFont.Weight(weight))
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


def color(hex_or_rgba: str, alpha: float | None = None) -> QColor:
    """'#RRGGBB' or 'rgba(r, g, b, a)' -> QColor, optionally overriding alpha (0..1)."""
    s = hex_or_rgba.strip()
    if s.startswith("rgba"):
        parts = [p.strip() for p in s[s.index("(") + 1 : s.rindex(")")].split(",")]
        c = QColor(int(parts[0]), int(parts[1]), int(parts[2]))
        c.setAlphaF(float(parts[3]))
    else:
        c = QColor(s)
    if alpha is not None:
        c.setAlphaF(max(0.0, min(1.0, alpha)))
    return c


def stylesheet(p: Palette) -> str:
    """The base Qt stylesheet. Windows use object names for variants:
    QPushButton#primary, QPushButton#ghost, QPushButton#danger, QLabel#title,
    QLabel#muted, QLabel#caption, QFrame#card."""
    return f"""
    QWidget {{
        color: {p.text};
        font-family: {", ".join(f'"{name}"' for name in ui_families())};
        font-size: 10pt;
    }}
    QWidget#window, QDialog, QMainWindow {{ background: {p.bg}; }}
    QFrame#card {{
        background: {p.surface};
        border: 1px solid {p.border};
        border-radius: {RADIUS}px;
    }}
    QLabel#title {{ font-size: 14pt; font-weight: 600; }}
    QLabel#display {{ font-size: 20pt; font-weight: 600; }}
    QLabel#muted {{ color: {p.text_muted}; }}
    QLabel#caption {{ color: {p.text_faint}; font-size: 9pt; }}
    QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox {{
        background: {p.surface};
        border: 1px solid {p.border};
        border-radius: {RADIUS_SM}px;
        padding: 7px 10px;
        selection-background-color: {p.accent};
        selection-color: {p.accent_text};
    }}
    QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus {{
        border: 1px solid {p.accent};
    }}
    QComboBox::drop-down {{ border: none; width: 22px; }}
    QComboBox QAbstractItemView {{
        background: {p.surface};
        border: 1px solid {p.border};
        selection-background-color: {p.surface_hover};
        selection-color: {p.text};
        outline: none;
    }}
    QPushButton {{
        background: {p.surface};
        border: 1px solid {p.border};
        border-radius: {RADIUS_SM}px;
        padding: 7px 14px;
    }}
    QPushButton:hover {{ background: {p.surface_hover}; }}
    QPushButton:disabled {{ color: {p.text_faint}; }}
    QPushButton#primary {{
        background: {p.accent};
        border: 1px solid {p.accent};
        color: {p.accent_text};
        font-weight: 600;
    }}
    QPushButton#primary:hover {{ background: {p.accent_hover}; border-color: {p.accent_hover}; }}
    QPushButton#primary:disabled {{ background: {p.border}; border-color: {p.border}; color: {p.text_faint}; }}
    QPushButton#ghost {{ background: transparent; border: 1px solid transparent; color: {p.text_muted}; }}
    QPushButton#ghost:hover {{ background: {p.surface_hover}; color: {p.text}; }}
    QPushButton#danger {{ color: {p.danger}; }}
    QCheckBox, QRadioButton {{ spacing: 8px; }}
    QScrollArea {{ border: none; background: transparent; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: {p.border}; border-radius: 4px; min-height: 28px; }}
    QScrollBar::handle:vertical:hover {{ background: {p.text_faint}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar:horizontal {{ height: 0; }}
    QToolTip {{
        background: {p.surface};
        color: {p.text};
        border: 1px solid {p.border};
        padding: 4px 8px;
    }}
    QMenu {{
        background: {p.surface};
        border: 1px solid {p.border};
        padding: 6px;
    }}
    QMenu::item {{ padding: 6px 22px 6px 12px; border-radius: {RADIUS_SM}px; }}
    QMenu::item:selected {{ background: {p.surface_hover}; }}
    QMenu::separator {{ height: 1px; background: {p.border}; margin: 6px 4px; }}
    """
